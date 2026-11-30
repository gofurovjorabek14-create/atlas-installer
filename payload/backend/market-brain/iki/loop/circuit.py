# -*- coding: utf-8 -*-
"""Сквозной контур: вопрос → мир → прогон → закон → прочтение → оценка.

Семь шагов, и у каждого записано, КТО его сделал — модель или движок. Это не
бухгалтерия ради бухгалтерии: пока не видно, что именно сказала модель, любой
результат приходится принимать на веру целиком, а принимать на веру тут нечего.

1. **Разбор вопроса.** Модель раскладывает вопрос на цель, показатель и рычаги.
   Не справилась — раскладывает движок по словам, беднее и надёжнее.
2. **Сборка мира.** Агенты собираются под вопрос: заготовка, модель или своя
   эвристика (:mod:`iki.morph.builder`).
3. **Прогон.** Детерминированная симуляция. Здесь модели нет вовсе.
4. **Сбор сырых данных.** Ряды прогона как таблица — без пересказа.
5. **Закон.** Символьный контур ищет формулу, описывающую то, что насчиталось.
   Найденная формула — это то, что остаётся от прогона навсегда: в следующий
   раз её не надо будет искать заново.
6. **Прочтение.** Модель читает СВОДКУ (не сырьё) и говорит, что произошло.
   Её текст помечен как её текст и не смешивается с числами.
7. **Оценка.** Точность считает движок. Нет фактов — так и говорится: «сверить
   не с чем». Оценка «похоже на правду» — это не оценка, а самоуспокоение.

Бюджет один на весь прогон (:class:`iki.llm.Budget`). Кончился на пятом шаге —
шестой идёт без модели, и это записано в журнал, а не спрятано.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from ..llm.session import Answer, LocalSession, digest
from ..morph.builder import default_plan, morph
from ..morph.catalog import STATE_FIELDS
from ..morph.heuristics import HeuristicStore
from ..morph.spec import MorphPlan
from ..morph.world import Trace, simulate

#: сколько точек ряда прогона считать достаточным для поиска закона
MIN_LAW_ROWS = 16


# ==========================================================================
# Части результата
# ==========================================================================
@dataclass
class Stage:
    """Один шаг контура: кто сделал, за сколько, чем кончилось."""

    name: str
    by: str = "движок"
    ok: bool = True
    seconds: float = 0.0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"шаг": self.name, "кто": self.by, "получилось": self.ok,
                "секунд": round(self.seconds, 2), "примечание": self.note}


@dataclass
class Intent:
    """Что именно спросили — в терминах, которые понимает движок."""

    goal: str = ""
    readout: str = "level"
    horizon: int = 48
    levers: List[str] = field(default_factory=list)
    by: str = "движок"

    def to_dict(self) -> Dict[str, Any]:
        return {"цель": self.goal, "показатель": self.readout,
                "горизонт": self.horizon, "рычаги": list(self.levers),
                "разобрал": self.by}


@dataclass
class Reading:
    """Прочтение результата моделью. Текст модели, помеченный как её текст."""

    text: str = ""
    by: str = "модель не участвовала"
    watch: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"разбор": self.text, "автор": self.by,
                "за чем следить": list(self.watch),
                "предупреждение": "это текст языковой модели; все числа выше "
                                  "посчитаны движком"}


@dataclass
class Score:
    """Оценка прогноза. Честная: без фактов она не выставляется."""

    known: bool = False
    mape: float = 0.0
    direction_hit: bool = False
    n: int = 0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"сверено с фактом": self.known,
                "средняя ошибка, %": round(self.mape * 100, 2) if self.known else None,
                "направление угадано": self.direction_hit if self.known else None,
                "точек сверки": self.n, "примечание": self.note}


@dataclass
class RunResult:
    """Всё, что произвёл прогон. Ничего не выброшено и ничего не приукрашено."""

    question: str = ""
    intent: Intent = field(default_factory=Intent)
    plan: Optional[MorphPlan] = None
    trace: Optional[Trace] = None
    law: Dict[str, Any] = field(default_factory=dict)
    reading: Reading = field(default_factory=Reading)
    score: Score = field(default_factory=Score)
    stages: List[Stage] = field(default_factory=list)
    spent: Dict[str, Any] = field(default_factory=dict)
    note: str = ""

    def used_model(self) -> bool:
        return any(s.by == "модель" and s.ok for s in self.stages)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "вопрос": self.question,
            "интент": self.intent.to_dict(),
            "план": self.plan.to_dict() if self.plan else {},
            "прогон": self.trace.to_dict() if self.trace else {},
            "закон": self.law,
            "прочтение": self.reading.to_dict(),
            "оценка": self.score.to_dict(),
            "шаги": [s.to_dict() for s in self.stages],
            "затраты модели": self.spent,
            "модель участвовала": self.used_model(),
            "примечание": self.note,
        }


# ==========================================================================
# Подсказки модели
# ==========================================================================
_INTENT_SYSTEM = (
    "Разложи вопрос бизнеса на составляющие. Ты НЕ отвечаешь на вопрос.\n"
    "Верни JSON: {\"goal\":\"что человек хочет получить, одной фразой\","
    "\"readout\":\"level|flow|stock|activation|stress\","
    "\"horizon\":число шагов от 12 до 240,"
    "\"levers\":[\"что он может изменить\", ...]}\n"
    "readout — какая величина в вопросе главная: level (объём, доля, "
    "координата), flow (темп, скорость), stock (запас, ликвидность), "
    "activation (принятие, охват), stress (нагрузка, риск)."
)

_READ_SYSTEM = (
    "Ты читаешь результат симуляции и объясняешь его человеку, который "
    "руководит организацией.\n"
    "Верни JSON: {\"text\":\"3-5 предложений простым языком\","
    "\"watch\":[\"за каким показателем следить\", ...]}\n"
    "Правила: не выдумывай чисел, которых нет во входных данных; не обещай "
    "результата; если направление слабое — так и скажи. Без англицизмов."
)


def _fallback_intent(question: str) -> Intent:
    """Разбор вопроса без модели — по словам. Беднее, зато всегда."""
    from ..morph.builder import _tags
    tags = _tags(question)
    readout = "level"
    if "риск" in tags:
        readout = "stress"
    elif "запас" in tags:
        readout = "stock"
    goal = "понять, что будет с показателем и что на него влияет"
    if "спад" in tags:
        goal = "остановить спад"
    elif "рост" in tags:
        goal = "усилить рост"
    levers = [t for t in tags if t in ("цена", "запас", "рынок")]
    return Intent(goal=goal, readout=readout, horizon=48, levers=levers,
                  by="движок (по словам вопроса)")


def _mape(pred: Sequence[float], real: Sequence[float]) -> float:
    pairs = [(p, y) for p, y in zip(pred, real) if abs(y) > 1e-9]
    if not pairs:
        return float("inf")
    return sum(abs(p - y) / abs(y) for p, y in pairs) / len(pairs)


def _resample(series: Sequence[float], n: int) -> List[float]:
    """Привести ряд прогона к числу точек факта — иначе их не сравнить."""
    if not series or n <= 0:
        return []
    if len(series) == n:
        return list(series)
    step = (len(series) - 1) / float(max(1, n - 1)) if n > 1 else 0.0
    return [series[min(len(series) - 1, int(round(i * step)))] for i in range(n)]


# ==========================================================================
# Контур
# ==========================================================================
class Circuit:
    """Сквозной прогон. Модель может отсутствовать на любом шаге."""

    def __init__(self, *, session: Optional[LocalSession] = None,
                 formulas: Any = None, heuristics: Any = None,
                 root: Any = None):
        from ..symbolic.knowledge import FormulaStore
        self.session = session
        self.formulas = formulas if formulas is not None else FormulaStore(root)
        self.heuristics = heuristics if heuristics is not None \
            else HeuristicStore(root)

    # ------------------------------------------------------------ шаги
    def _intent(self, question: str, result: RunResult) -> Intent:
        started = time.time()
        s = self.session
        if s is not None and getattr(s, "available", False):
            try:
                got = s.ask_json("loop:intent", _INTENT_SYSTEM,
                                 f"Вопрос: {question}", max_tokens=220,
                                 temperature=0.2)
            except Exception as e:
                # Срыв модели — потеря богатства ответа, а не потеря ответа.
                # Каждый шаг, который её трогает, обязан это выдержать.
                got = Answer(note=f"модель сорвалась: {type(e).__name__}")
            if got.ok and got.data:
                from ..morph.catalog import STATE_FIELDS
                readout = str(got.data.get("readout") or "level")
                horizon = got.data.get("horizon")
                try:
                    horizon = int(float(horizon))
                except (TypeError, ValueError):
                    horizon = 48
                intent = Intent(
                    goal=str(got.data.get("goal") or "")[:200],
                    readout=readout if readout in STATE_FIELDS else "level",
                    horizon=min(240, max(12, horizon)),
                    levers=[str(x)[:60] for x in (got.data.get("levers") or [])[:5]],
                    by="локальная модель")
                result.stages.append(Stage("разбор вопроса", "модель", True,
                                           time.time() - started))
                return intent
            note = got.note
        else:
            note = "модель недоступна"
        intent = _fallback_intent(question)
        result.stages.append(Stage("разбор вопроса", "движок", True,
                                   time.time() - started, note))
        return intent

    def _morph(self, question: str, intent: Intent,
               result: RunResult) -> MorphPlan:
        started = time.time()
        hints = (f"главный показатель: {intent.readout}; "
                 f"горизонт: {intent.horizon} шагов; "
                 f"рычаги: {', '.join(intent.levers) or 'не названы'}")
        try:
            plan = morph(question, session=self.session,
                         heuristics=self.heuristics, hints=hints)
        except Exception as e:
            plan = default_plan(question, hints=hints)
            plan.warnings.append(f"сборка сорвалась: {type(e).__name__}")
        if intent.readout in STATE_FIELDS:
            plan.readout = intent.readout
        plan.world.steps = min(240, max(12, intent.horizon))
        by = "модель" if plan.by == "локальная модель" else "движок"
        result.stages.append(Stage("сборка мира", by, bool(plan.agents),
                                   time.time() - started,
                                   f"собрал: {plan.by}; правок: "
                                   f"{len(plan.warnings)}"))
        return plan

    def _simulate(self, plan: MorphPlan, result: RunResult) -> Trace:
        started = time.time()
        trace = simulate(plan, store=self.formulas)
        result.stages.append(Stage("прогон", "движок", trace.stable,
                                   time.time() - started, trace.note))
        return trace

    def _law(self, trace: Trace, result: RunResult) -> Dict[str, Any]:
        """Найти формулу, описывающую прогон. Это и есть остаток от прогона."""
        started = time.time()
        rows = trace.rows()
        if len(rows) < MIN_LAW_ROWS:
            result.stages.append(Stage("поиск закона", "движок", False,
                                       time.time() - started,
                                       "точек прогона мало для отбора"))
            return {}
        from ..symbolic import Dataset, Gap, evolve
        variables = [k for k in ("step", "shock", "price", "adoption",
                                 "mean_level") if k in rows[0]]
        data = Dataset.from_rows(rows, "readout", variables,
                                 name=f"прогон:{trace.readout}")
        gap = Gap(name=f"morph.{trace.readout}", target="readout",
                  variables=tuple(variables),
                  note=f"как {trace.readout} зависит от шага и обстановки")
        try:
            found = evolve(data, gap, session=self.session,
                           store=self.formulas)
        except Exception as e:
            result.stages.append(Stage("поиск закона", "движок", False,
                                       time.time() - started,
                                       f"{type(e).__name__}"))
            return {}
        by = "модель" if any(r.by != "стандартные формы" and r.proposed
                             for r in found.rounds) else "движок"
        result.stages.append(Stage("поиск закона", by, found.found(),
                                   time.time() - started, found.note))
        return found.to_dict()

    def _read(self, trace: Trace, plan: MorphPlan, law: Dict[str, Any],
              result: RunResult) -> Reading:
        started = time.time()
        s = self.session
        if s is None or not getattr(s, "available", False):
            result.stages.append(Stage("прочтение", "движок", False,
                                       time.time() - started,
                                       "модель недоступна — разбор словами "
                                       "не составлялся"))
            return Reading(text="", by="модель не участвовала")
        body = {
            "вопрос": result.question,
            "что моделировали": plan.note,
            "виды агентов": [a.label for a in plan.agents],
            "результат": digest(trace.summary()),
            "найденный закон": law.get("формула", ""),
        }
        import json
        try:
            got = s.ask_json("loop:read", _READ_SYSTEM,
                             json.dumps(body, ensure_ascii=False),
                             max_tokens=420, temperature=0.3)
        except Exception as e:
            got = Answer(note=f"модель сорвалась: {type(e).__name__}")
        if not got.ok:
            result.stages.append(Stage("прочтение", "движок", False,
                                       time.time() - started, got.note))
            return Reading(text="", by="модель не ответила")
        text = str(got.data.get("text") or "")[:1200]
        watch = [str(x)[:80] for x in (got.data.get("watch") or [])[:5]]
        result.stages.append(Stage("прочтение", "модель", bool(text),
                                   time.time() - started))
        return Reading(text=text, by="локальная языковая модель", watch=watch)

    def _score(self, trace: Trace, actuals: Optional[Sequence[float]],
               result: RunResult) -> Score:
        started = time.time()
        if not actuals:
            note = ("сверять не с чем: фактов за этот период не передано. "
                    "Точность здесь не выставляется — «похоже на правду» "
                    "это не оценка")
            result.stages.append(Stage("оценка прогноза", "движок", True,
                                       time.time() - started, note))
            return Score(known=False, note=note)
        real = [float(x) for x in actuals]
        pred = _resample(trace.total, len(real))
        err = _mape(pred, real)
        hit = False
        if len(real) >= 2 and len(pred) >= 2:
            hit = ((real[-1] - real[0]) >= 0) == ((pred[-1] - pred[0]) >= 0)
        note = ("сверено с фактом" if math.isfinite(err)
                else "факты нулевые — относительную ошибку не посчитать")
        result.stages.append(Stage("оценка прогноза", "движок", True,
                                   time.time() - started, note))
        return Score(known=True, mape=err if math.isfinite(err) else 0.0,
                     direction_hit=hit, n=len(real), note=note)

    # ------------------------------------------------------------ прогон
    def run(self, question: str, *, actuals: Optional[Sequence[float]] = None,
            learn: bool = True) -> RunResult:
        """Пройти контур целиком. Отказ любого шага не роняет остальные."""
        result = RunResult(question=str(question or ""))
        result.intent = self._intent(result.question, result)
        result.plan = self._morph(result.question, result.intent, result)
        result.trace = self._simulate(result.plan, result)
        result.law = self._law(result.trace, result)
        result.reading = self._read(result.trace, result.plan, result.law,
                                    result)
        result.score = self._score(result.trace, actuals, result)
        if self.session is not None:
            result.spent = self.session.spent()
            result.spent["журнал"] = self.session.journal()

        if learn:
            from .bootstrap import Trainer
            trainer = Trainer(formulas=self.formulas,
                              heuristics=self.heuristics)
            applied = trainer.teach(result)
            result.note = applied.note
        return result


def run(question: str, **kw: Any) -> RunResult:
    """Короткий вход для вызывающего кода и командной строки."""
    session = kw.pop("session", None)
    return Circuit(session=session, **{k: v for k, v in kw.items()
                                       if k in ("formulas", "heuristics",
                                                "root")}).run(
        question, actuals=kw.get("actuals"), learn=kw.get("learn", True))


__all__ = ["Circuit", "RunResult", "Stage", "Intent", "Reading", "Score",
           "run"]
