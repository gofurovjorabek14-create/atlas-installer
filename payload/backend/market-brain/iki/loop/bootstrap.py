# -*- coding: utf-8 -*-
"""Бутстрап: как вывод модели превращается в постоянное правило платформы.

Модель здесь объявлена временной мерой, и это не фигура речи, а требование к
устройству. Если бы её выводы просто печатались в отчёт, платформа не училась
бы ничему: убери модель — и всё вернётся к исходному состоянию. Поэтому каждый
прогон обязан оставить след, который переживёт и модель, и перезапуск.

Следов ровно три, и каждый живёт по своим правилам:

**Заготовка плана** (:mod:`iki.morph.heuristics`) — по каким словам вопроса
какой мир собирать. Это самый ценный след: он убирает модель с самого дорогого
шага. Ссылочной заготовка становится после связного прогона, опорной — только
после подтверждённых фактом попаданий.

**Формула** (:mod:`iki.symbolic.knowledge`) — закон, описывающий то, что
насчиталось. Он и записывается отбором, здесь только проверяется, что он
действительно выиграл, и отмечается в директивах.

**Механизм** (:mod:`iki.brain.schema`) — ребро причинного графа: такая-то
внешняя величина влияет на такой-то показатель, с таким знаком. Входит
КАНДИДАТОМ и остаётся им, пока не подтвердится реальными исходами. Это
намеренно: симуляция — не факт, и повышать уровень знания по результатам
собственного прогона значило бы учить платформу верить себе.

Отдельно считается **автономия** — доля шагов, которые прошли без модели. Это
единственная честная метрика «нужна ли модель ещё»: если она растёт, платформа
действительно учится; если стоит на месте, модель работает костылём, а не
наставником, и это видно сразу, а не через год.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

#: при какой средней ошибке прогон считается попаданием
MAX_MAPE = 0.35

#: сколько прогонов берётся в окно расчёта автономии
WINDOW = 50


@dataclass
class Directive:
    """Управляющая директива: что именно контур записал в платформу."""

    kind: str                  # heuristic | formula | mechanism | none
    subject: str = ""
    detail: str = ""
    accepted: bool = False
    why: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Applied:
    """Что осталось от прогона в платформе."""

    directives: List[Directive] = field(default_factory=list)
    heuristic: str = ""
    formulas: List[str] = field(default_factory=list)
    mechanisms: List[str] = field(default_factory=list)
    autonomy: Dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"директивы": [d.to_dict() for d in self.directives],
                "заготовка": self.heuristic, "формулы": self.formulas,
                "механизмы": self.mechanisms, "автономия": self.autonomy,
                "примечание": self.note}


def _canonical(plan: Any) -> Dict[str, Any]:
    """Привести план к неподвижной точке проверяющего.

    План, собранный эвристикой, и тот же план, поднятый из заготовки, дают
    РАЗНЫЕ словари: проверяющий дозаполняет умолчания. Пока это не выровнено,
    каждый прогон записывает «новую» заготовку, счётчик попаданий не растёт, и
    лестница уверенности стоит на месте — при том, что заготовки исправно
    сохраняются и в журнале всё выглядит правильно.
    """
    from ..morph.spec import validate_plan
    if not hasattr(plan, "to_spec"):
        return {}
    return validate_plan(plan.to_spec(), getattr(plan, "question", "")).to_spec()


class Trainer:
    """Наставничество наоборот: не модель учит платформу словами, а прогон
    оставляет в платформе то, что можно применить без модели."""

    def __init__(self, *, formulas: Any = None, heuristics: Any = None,
                 root: Optional[Path] = None):
        from ..morph.heuristics import HeuristicStore
        from ..symbolic.knowledge import FormulaStore
        self.formulas = formulas if formulas is not None else FormulaStore(root)
        self.heuristics = heuristics if heuristics is not None \
            else HeuristicStore(root)
        self.root = Path(root) if root is not None else self.heuristics.root

    # ------------------------------------------------------------ оценка
    @staticmethod
    def _verdict(run: Any) -> tuple:
        """Считать ли прогон удачным и подтверждён ли он фактом.

        Без фактов подтвердить нечего: можно сказать только, что мир получился
        связным — устойчивым и описываемым компактным законом. Этого достаточно,
        чтобы заготовку сохранить, и недостаточно, чтобы сделать её опорной.
        """
        trace = getattr(run, "trace", None)
        score = getattr(run, "score", None)
        law = getattr(run, "law", {}) or {}
        stable = bool(trace is not None and trace.stable and trace.total)
        if score is not None and score.known:
            ok = stable and score.direction_hit and score.mape <= MAX_MAPE
            return ok, True, (f"сверено с фактом: средняя ошибка "
                              f"{score.mape * 100:.1f}%, направление "
                              f"{'угадано' if score.direction_hit else 'не угадано'}")
        ok = stable and bool(law.get("найдено"))
        return ok, False, ("фактов нет: прогон засчитан как связный "
                           if ok else
                           "фактов нет, и связным прогон не вышел ")

    # ------------------------------------------------------------ обучение
    def teach(self, run: Any) -> Applied:
        """Записать в платформу всё, что этот прогон заслужил."""
        applied = Applied()
        ok, confirmed, why = self._verdict(run)

        # ---- заготовка плана
        plan = getattr(run, "plan", None)
        if plan is not None and plan.agents:
            score = 0.0
            if getattr(run, "score", None) is not None and run.score.known:
                score = max(0.0, 1.0 - run.score.mape)
            try:
                h = self.heuristics.learn(
                    run.question, _canonical(plan), score=score, ok=ok,
                    confirmed=confirmed, note=why)
                applied.heuristic = h.id
                applied.directives.append(Directive(
                    kind="heuristic", subject=h.id,
                    detail=f"мир под слова: {', '.join(h.pattern[:5])}",
                    accepted=True,
                    why=f"{why}; уровень заготовки: {h.confidence}"))
            except Exception as e:
                applied.directives.append(Directive(
                    kind="heuristic", accepted=False,
                    why=f"записать не удалось: {type(e).__name__}"))

        # ---- формула
        law = getattr(run, "law", {}) or {}
        if law.get("найдено"):
            applied.formulas.append(str(law.get("формула") or ""))
            applied.directives.append(Directive(
                kind="formula", subject=str(law.get("пробел") or ""),
                detail=str(law.get("формула") or ""), accepted=True,
                why=f"снято ошибки: {law.get('снято ошибки')}, уровень "
                    f"{law.get('уровень')}"))
        elif law:
            applied.directives.append(Directive(
                kind="formula", subject=str(law.get("пробел") or ""),
                accepted=False, why=str(law.get("примечание") or "")))

        # ---- механизм причинного графа
        applied.mechanisms += self._mechanisms(run, law, applied)

        # ---- журнал и автономия
        self._log(run, ok, confirmed)
        applied.autonomy = self.autonomy()
        applied.note = why
        return applied

    # ------------------------------------------------------------ механизмы
    def _mechanisms(self, run: Any, law: Dict[str, Any],
                    applied: Applied) -> List[str]:
        """Превратить найденный закон в рёбра причинного графа — кандидатами.

        Уровень остаётся ``candidate`` независимо от того, насколько хорош
        закон. Симуляция — не факт: повышать уровень знания по результатам
        собственного прогона значило бы учить платформу верить себе.
        """
        if not law.get("найдено"):
            return []
        try:
            from ..brain.schema import Mechanism, Provenance
            from ..brain.stores import MechanismStore
        except Exception:
            return []
        source = str(law.get("формула") or "")
        gap = str(law.get("пробел") or "morph")
        readout = gap.split(".", 1)[-1] if "." in gap else "level"
        out: List[str] = []
        made: List[Any] = []
        for var in ("shock", "price", "adoption", "mean_level"):
            if var not in source:
                continue
            made.append(Mechanism(
                cause_key=f"morph.{var}", effect_key=f"morph.{readout}",
                discipline=1, mtype="systemic", form="mediated",
                magnitude=float(law.get("снято ошибки") or 0.0),
                scope={"вопрос": str(getattr(run, "question", ""))[:120]},
                provenance=Provenance(
                    origin="discovery", source_ref=gap,
                    extractor="iki.loop.bootstrap", extracted_at=time.time(),
                    verified_by="none",
                    note="выведено из симуляции, а не из фактов — уровень "
                         "кандидата не повышается")))
        if not made:
            return []
        try:
            store = MechanismStore()
            known = {m.id: m for m in store.load_active()}
            for m in made:
                known[m.id] = m
            store.publish(list(known.values()))
            out = [m.id for m in made]
            applied.directives.append(Directive(
                kind="mechanism", subject=", ".join(out), accepted=True,
                detail=f"morph.* → morph.{readout}",
                why="вошло кандидатом: подтверждение даёт только реальный исход"))
        except Exception as e:
            applied.directives.append(Directive(
                kind="mechanism", accepted=False,
                why=f"граф механизмов не обновлён: {type(e).__name__}"))
        return out

    # ------------------------------------------------------------ автономия
    def _ledger(self) -> Path:
        return self.root / "runs.ndjson"

    def _log(self, run: Any, ok: bool, confirmed: bool) -> None:
        stages = getattr(run, "stages", []) or []
        record = {
            "ts": time.time(),
            "вопрос": str(getattr(run, "question", ""))[:160],
            "план собрал": getattr(getattr(run, "plan", None), "by", ""),
            "шагов всего": len(stages),
            "шагов моделью": sum(1 for s in stages if s.by == "модель" and s.ok),
            "удача": bool(ok),
            "сверено": bool(confirmed),
        }
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with self._ledger().open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False,
                                   separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass                       # журнал автономии — метрика, не данные

    def autonomy(self, window: int = WINDOW) -> Dict[str, Any]:
        """Доля работы, которую платформа делает без модели.

        Единственная честная метрика «нужна ли модель ещё». Растёт — платформа
        учится. Стоит — модель работает костылём, и это видно сразу.
        """
        path = self._ledger()
        rows: List[Dict[str, Any]] = []
        if path.exists():
            try:
                with path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rows.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
            except OSError:
                rows = []
        rows = rows[-max(1, window):]
        if not rows:
            return {"прогонов": 0, "доля шагов без модели": 1.0,
                    "планов из заготовок": 0.0,
                    "примечание": "прогонов ещё не было"}
        total = sum(int(r.get("шагов всего") or 0) for r in rows) or 1
        by_model = sum(int(r.get("шагов моделью") or 0) for r in rows)
        from_ready = sum(1 for r in rows
                         if str(r.get("план собрал", "")).startswith("выученная"))
        wins = sum(1 for r in rows if r.get("удача"))
        return {
            "прогонов": len(rows),
            "доля шагов без модели": round(1.0 - by_model / total, 3),
            "планов из заготовок": round(from_ready / len(rows), 3),
            "удачных прогонов": round(wins / len(rows), 3),
            "примечание": ("растёт — платформа учится; стоит — модель работает "
                           "костылём, а не наставником"),
        }


__all__ = ["Trainer", "Applied", "Directive", "MAX_MAPE", "WINDOW"]
