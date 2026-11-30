# -*- coding: utf-8 -*-
"""Замкнутый круг: зафиксировали → дождались → сверили → поправили.

==========================================================================
ПОЧЕМУ КРУГ, А НЕ ЦЕПОЧКА
==========================================================================

Прогноз без сверки — это мнение. Сверка без правки — это счётчик промахов.
Правка без записи — это модель, про которую через полгода никто не скажет,
откуда в ней нынешние числа.

Круг замыкается только когда есть все четыре звена, и каждое из них
записывается в журнал: срез, факт, сверка, правка. Журнал append-only — как
и остальные журналы платформы, — потому что задним числом «уточнённая»
точность становится прекрасной навсегда.

==========================================================================
ЖУРНАЛ — ЭТО И ЕСТЬ ТОЧНОСТЬ
==========================================================================

Вопрос «какая у вас точность» имеет ответ ровно настолько, насколько заполнен
этот журнал. Пока пар прогноз-факт нет, честный ответ — «не знаем», и контур
отвечает именно так, а не рисует калибровку по нулю наблюдений.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import correct, explain as explain_mod, verify as verify_mod
from .snapshot import Snapshot
from .verify import Calibration, Fact, Verdict


class Journal:
    """Append-only журнал круга: срезы, сверки, правки.

    Хранится рядом с остальными долговечными данными платформы. Не под TTL:
    это накопленная точность, а не отчёт, который можно пересобрать.
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        if root is None:
            try:
                from .. import config
                root = config.data_dir() / "selfcorrect"
            except Exception:                           # noqa: BLE001
                root = Path("selfcorrect")
        self.root = Path(root)

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.ndjson"

    def _append(self, name: str, obj: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self._path(name), "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    def _read(self, name: str) -> List[Dict[str, Any]]:
        p = self._path(name)
        if not p.exists():
            return []
        out: List[Dict[str, Any]] = []
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
        return out

    # -- срезы -----------------------------------------------------------
    def save_snapshot(self, snap: Snapshot) -> str:
        if not snap.snapshot_id:
            snap.snapshot_id = snap.fingerprint()
        self._append("snapshots", snap.to_dict())
        return snap.snapshot_id

    def snapshots(self) -> List[Snapshot]:
        return [Snapshot.from_dict(d) for d in self._read("snapshots")]

    def due(self, at: Optional[float] = None) -> List[Snapshot]:
        """Срезы, горизонт которых наступил, а сверки ещё не было."""
        moment = time.time() if at is None else at
        done = {d.get("snapshot_id") for d in self._read("verdicts")}
        return [s for s in self.snapshots()
                if s.horizon_at <= moment
                and (s.snapshot_id or s.fingerprint()) not in done]

    # -- сверки ----------------------------------------------------------
    def save_verdict(self, v: Verdict) -> None:
        self._append("verdicts", v.to_dict())

    def verdicts(self) -> List[Dict[str, Any]]:
        return self._read("verdicts")

    # -- правки ----------------------------------------------------------
    def save_correction(self, rep: correct.CorrectionReport) -> None:
        self._append("corrections", {"когда": time.time(), **rep.to_dict()})

    def corrections(self) -> List[Dict[str, Any]]:
        return self._read("corrections")


@dataclass
class Round:
    """Итог одного круга самокоррекции."""

    verified: List[Verdict] = field(default_factory=list)
    calibration: Optional[Calibration] = None
    explanation: Optional[explain_mod.Explanation] = None
    correction: Optional[correct.CorrectionReport] = None
    new_inputs: Dict[str, float] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "сверено": len(self.verified),
            "сверки": [v.to_dict() for v in self.verified],
            "калибровка": (self.calibration.to_dict()
                           if self.calibration else None),
            "разбор расхождения": (self.explanation.to_dict()
                                   if self.explanation else None),
            "правки": (self.correction.to_dict() if self.correction else None),
            "новые коэффициенты": dict(self.new_inputs),
            "примечание": self.note,
        }

    def text(self) -> str:
        if not self.verified:
            return ("Сверять нечем: ни один горизонт не наступил либо фактов "
                    "не поступило. Точность неизвестна — и это честный ответ, "
                    "а не ноль.")
        c = self.calibration
        parts = [f"Сверено прогнозов: {len(self.verified)}."]
        if c:
            parts.append(f"Попаданий в интервал {c.observed * 100:.0f}% при "
                         f"заявленных {c.stated * 100:.0f}%"
                         + (" — модель самоуверенна." if c.overconfident
                            else "."))
            if c.mape is not None:
                parts.append(f"Средняя ошибка {c.mape:.1f}%.")
        if self.correction and self.correction.applied:
            parts.append(f"Поправлено коэффициентов: "
                         f"{len(self.correction.applied)}.")
        elif self.correction:
            why = (self.correction.skipped[0]["почему"]
                   if self.correction.skipped else "оснований не нашлось")
            parts.append(f"Правок не делалось: {why}")
        if self.explanation and self.explanation.known:
            parts.append("Разбор модели: " + self.explanation.text())
        return " ".join(parts)


def run(snapshots: Sequence[Snapshot], facts: Dict[str, Fact], *,
        inputs: Optional[Dict[str, float]] = None,
        events: Sequence[str] = (), session: Any = None,
        at: Optional[float] = None,
        journal: Optional[Journal] = None) -> Round:
    """Прогнать круг: сверить срезы с фактами, разобрать, поправить.

    Args:
        snapshots: зафиксированные прогнозы, чей горизонт наступил.
        facts: факты по ключу ``snapshot_id``.
        inputs: нынешние коэффициенты; по умолчанию берутся из срезов.
        events: известные события периода — для разбора моделью.
        session: сессия локальной модели.
        at: момент проверки.
        journal: журнал; если передан, всё записывается.

    Returns:
        :class:`Round`.
    """
    rnd = Round()
    for s in snapshots:
        key = s.snapshot_id or s.fingerprint()
        fact = facts.get(key)
        if fact is None:
            continue
        try:
            v = verify_mod.verify(s, fact, at=at)
        except verify_mod.FactFromTheFuture as e:
            rnd.note = str(e)
            continue
        rnd.verified.append(v)
        if journal is not None:
            journal.save_verdict(v)

    if not rnd.verified:
        rnd.note = rnd.note or "фактов по этим срезам не поступило"
        return rnd

    rnd.calibration = verify_mod.calibration(rnd.verified, snapshots)

    # Разбор модели идёт ПЕРЕД правкой, чтобы попасть с ней в один журнал, —
    # но в вычислении правки не участвует. Порядок здесь и есть проверка:
    # объяснение существует к моменту правки и всё равно на неё не влияет.
    rnd.explanation = explain_mod.explain(rnd.verified, rnd.calibration,
                                          events=events, session=session)

    current = dict(inputs) if inputs else {}
    if not current:
        for s in snapshots:
            current.update(s.inputs)
    rnd.correction = correct.propose(
        rnd.verified, current,
        explanation=(rnd.explanation.text() if rnd.explanation else ""))
    rnd.new_inputs = correct.apply(current, rnd.correction)
    if journal is not None:
        journal.save_correction(rnd.correction)
    return rnd


def accuracy(journal: Journal) -> Dict[str, Any]:
    """Что известно о точности на сегодня. Ноль сверок — так и говорим."""
    rows = journal.verdicts()
    real = [r for r in rows if r.get("итог") in ("попал", "мимо")]
    if not real:
        return {"сверок": 0,
                "ответ": ("точность неизвестна: ни один прогноз ещё не сверен "
                          "с фактом. Это честный ответ, а не ноль"),
                "калибровка": None}
    hits = sum(1 for r in real if r.get("в интервал попал"))
    errs = [r["ошибка, %"] for r in real if r.get("ошибка, %") is not None]
    return {
        "сверок": len(real),
        "попаданий в интервал": hits,
        "доля попаданий": round(hits / len(real), 3),
        "средняя ошибка, %": (round(sum(errs) / len(errs), 2) if errs else None),
        "ответ": "посчитано по журналу сверок",
    }


__all__ = ["Journal", "Round", "run", "accuracy"]
