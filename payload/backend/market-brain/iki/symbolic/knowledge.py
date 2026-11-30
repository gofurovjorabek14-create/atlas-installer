# -*- coding: utf-8 -*-
"""База знаний формул: что платформа выучила и на каком основании.

Это и есть «остаток» от модели. Модель — временная мера: пока её нет, контур
обязан работать на том, что уже выиграло отбор. Поэтому выжившая формула не
живёт в памяти прогона, а ложится сюда — в журнал, который переживает
перезапуск, и откуда её берут все остальные части платформы.

Лестница уверенности — та же, что у графа механизмов «Мозга», и она
однонаправленна:

``candidate`` — модель предложила, отбор не прошла (или ещё не проходила).
    Хранится намеренно: это память «уже пробовали». Без неё модель предлагает
    один и тот же неверный ход десятый раз подряд, а прогон каждый раз платит
    за его проверку.
``reference`` — выиграла на отложенной части, которой не видела. Считать по ней
    можно, но исхода в работе ещё не было.
``promoted`` — выигрывала на НЕСКОЛЬКИХ независимых выборках. Только на этом
    уровне формула становится частью того, чем платформа отвечает по умолчанию.
``retired`` — проиграла там, где раньше выигрывала. Обратной дороги нет:
    вернуть её может только новая запись с другим содержанием.

Промоцию не выдаёт ни модель, ни человек — только счёт. Иначе смысл всей
конструкции теряется: получилась бы обычная генерация текста, подписанная
словом «выучено».
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..brain.schema import CANDIDATE, PROMOTED, REFERENCE, RETIRED, can_transition
from .arena import Verdict
from .grammar import FormulaError, SafeFormula, compile_formula, shape_of

#: сколько независимых выборок надо выиграть, чтобы формула стала опорной
PROMOTE_WINS = 3

#: сколько проигрышей подряд отправляют формулу в отставку
RETIRE_LOSSES = 2


@dataclass
class LearnedFormula:
    """Формула вместе с историей: где выиграла, где проиграла, чем подтверждена."""

    gap: str                                   # какой пробел закрывает
    source: str                                # лучший подобранный вариант
    shape: str = ""                            # форма без чисел — она и есть знание
    target: str = ""
    variables: List[str] = field(default_factory=list)
    gain: float = 0.0                          # лучшая доля снятой ошибки
    rmse: float = 0.0
    baseline: float = 0.0
    complexity: int = 0
    wins: int = 0
    losses: int = 0
    datasets: List[str] = field(default_factory=list)
    confidence: str = CANDIDATE
    origin: str = "llm"                        # llm | human | engine
    reason: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    id: str = ""

    def __post_init__(self) -> None:
        if not self.shape:
            self.shape = shape_of(self.source)
        if not self.id:
            self.id = self.content_id()

    def content_id(self) -> str:
        """Содержательный адрес — по ФОРМЕ, а не по подобранным числам.

        Иначе один и тот же закон, подобранный на двух выборках, считался бы
        двумя разными формулами, и повторных выигрышей не набрал бы никогда.
        """
        import hashlib
        blob = json.dumps({"gap": self.gap, "shape": self.shape},
                          ensure_ascii=False, sort_keys=True)
        return "lf_" + hashlib.md5(blob.encode("utf-8")).hexdigest()[:12]

    def usable(self) -> bool:
        """Можно ли ею считать. Кандидат — нельзя: он не проверен."""
        return self.confidence in (REFERENCE, PROMOTED)

    def compiled(self) -> Optional[SafeFormula]:
        """Вернуть исполняемую формулу. Текст проверяется ЗАНОВО при каждой
        загрузке: журнал — обычный файл, и доверять его содержимому только
        потому, что мы сами его писали, нельзя."""
        try:
            return compile_formula(self.source, self.variables)
        except FormulaError:
            return None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "LearnedFormula":
        known = {f for f in cls.__dataclass_fields__}   # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


class FormulaStore:
    """Журнал формул: дописывается, не переписывается.

    Дисциплина та же, что у :class:`iki.brain.stores.MechanismStore`: файл
    ``*.ndjson`` только дополняется, актуальным считается ПОСЛЕДНЯЯ запись по
    ``id``. Так виден весь путь формулы — когда предложена, где выиграла, за
    что снята, — а не только её нынешнее состояние.
    """

    def __init__(self, root: Optional[Path] = None):
        if root is None:
            from .. import config
            root = config.morph_dir()
        self.root = Path(root)

    def _journal(self) -> Path:
        return self.root / "formulas.ndjson"

    # ------------------------------------------------------------ чтение
    def all(self) -> List[LearnedFormula]:
        """Актуальное состояние каждой формулы (последняя запись по id)."""
        path = self._journal()
        if not path.exists():
            return []
        latest: Dict[str, LearnedFormula] = {}
        try:
            with path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        latest_one = LearnedFormula.from_dict(json.loads(line))
                    except (json.JSONDecodeError, TypeError):
                        continue
                    latest[latest_one.id] = latest_one
        except OSError:
            return []
        return list(latest.values())

    def for_gap(self, gap: str) -> List[LearnedFormula]:
        return [f for f in self.all() if f.gap == gap]

    def active(self, gap: str) -> Optional[LearnedFormula]:
        """Чем считать этот пробел прямо сейчас. ``None`` — считать нечем."""
        best: Optional[LearnedFormula] = None
        for f in self.for_gap(gap):
            if not f.usable():
                continue
            if best is None:
                best = f
                continue
            # опорная сильнее ссылочной; при равном уровне — больший выигрыш,
            # при равном выигрыше — более короткая формула
            key_new = (f.confidence == PROMOTED, round(f.gain, 4), -f.complexity)
            key_old = (best.confidence == PROMOTED, round(best.gain, 4), -best.complexity)
            if key_new > key_old:
                best = f
        return best

    def compiled(self, gap: str) -> Optional[SafeFormula]:
        got = self.active(gap)
        return got.compiled() if got is not None else None

    def tried(self, gap: str) -> List[str]:
        """Что уже предлагали и что из этого не прошло — обратно в запрос
        модели, чтобы не платить за проверку одного и того же дважды."""
        return [f.source for f in self.for_gap(gap)
                if f.confidence in (CANDIDATE, RETIRED)]

    # ------------------------------------------------------------ запись
    def _append(self, item: LearnedFormula) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        item.updated_at = time.time()
        line = json.dumps(item.to_dict(), ensure_ascii=False,
                          separators=(",", ":"))
        tmp = self._journal()
        with tmp.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())

    def record(self, gap: str, verdict: Verdict, *, target: str = "",
               dataset: str = "", origin: str = "llm") -> LearnedFormula:
        """Записать исход отбора и, если заслужено, поднять уровень.

        Уровень поднимает только счёт. Ни модель, ни вызывающий код не могут
        передать сюда «сразу опорную» — иначе лестница перестала бы что-либо
        значить.
        """
        f = verdict.formula
        source = verdict.source or (f.source if f is not None else "")
        existing = {x.id: x for x in self.for_gap(gap)}
        item = LearnedFormula(
            gap=gap, source=source, target=target,
            variables=list(f.variables) if f is not None else [],
            complexity=verdict.complexity, origin=origin)
        prev = existing.get(item.id)
        if prev is not None:
            item = LearnedFormula.from_dict(prev.to_dict())

        if verdict.ok:
            item.wins += 1
            item.losses = 0
            if verdict.gain > item.gain:
                # лучший подобранный вариант — тот, что и будет считать
                item.gain = verdict.gain
                item.rmse = verdict.rmse
                item.baseline = verdict.baseline
                item.source = source
                item.complexity = verdict.complexity
                if f is not None:
                    item.variables = list(f.variables)
            if dataset and dataset not in item.datasets:
                item.datasets.append(dataset)
            level = PROMOTED if len(item.datasets) >= PROMOTE_WINS else REFERENCE
        else:
            item.losses += 1
            level = RETIRED if (item.usable() and item.losses >= RETIRE_LOSSES) \
                else item.confidence
        item.reason = verdict.reason
        if can_transition(item.confidence, level):
            item.confidence = level
        self._append(item)
        return item

    def retire(self, formula_id: str, why: str) -> Optional[LearnedFormula]:
        """Снять формулу вручную (например, после разбора реального промаха)."""
        for f in self.all():
            if f.id != formula_id:
                continue
            if not can_transition(f.confidence, RETIRED):
                return f
            f.confidence, f.reason = RETIRED, why
            self._append(f)
            return f
        return None

    # ------------------------------------------------------------ сводка
    def stats(self) -> Dict[str, Any]:
        items = self.all()
        by_level: Dict[str, int] = {}
        for f in items:
            by_level[f.confidence] = by_level.get(f.confidence, 0) + 1
        gaps = sorted({f.gap for f in items})
        return {"всего": len(items), "по уровням": by_level, "пробелы": gaps,
                "рабочих": sum(1 for f in items if f.usable())}


__all__ = ["LearnedFormula", "FormulaStore", "PROMOTE_WINS", "RETIRE_LOSSES",
           "CANDIDATE", "REFERENCE", "PROMOTED", "RETIRED"]
