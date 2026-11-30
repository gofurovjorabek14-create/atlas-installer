# -*- coding: utf-8 -*-
"""Замкнутый цикл: предложить → подобрать → проверить → доложить → повторить.

Здесь три части сходятся в одно. Модель предлагает форму, движок подбирает под
неё числа на обучающей части, арена судит на отложенной, и ПРИЧИНА поражения
возвращается модели следующим кругом. Выжившее ложится в базу знаний, и с этого
момента платформа умеет считать то, чего не умела, — уже без модели.

Первый круг ВСЕГДА идёт без модели: сначала проверяются стандартные формы. Это
не перестраховка, а измерение. Если предложение модели не смогло выиграть у
``c0 + c1*x``, значит на этом пробеле она ничего не добавила, и знать об этом
важнее, чем получить формулу подлиннее.

Цикл останавливается сам: круг, который не улучшил результат, — сигнал, что
модель ходит по кругу, и дальше платить её временем не за что.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .arena import Arena, Dataset, Verdict
from .fitting import fit_constants
from .knowledge import FormulaStore, LearnedFormula
from .proposer import Gap, propose, standard_forms

#: сколько кругов с моделью делать максимум
MAX_ROUNDS = 3

#: насколько круг должен улучшить результат, чтобы делать следующий
MIN_ROUND_IMPROVEMENT = 0.01


@dataclass
class Round:
    """Один круг отбора — чтобы потом было видно, кто что дал."""

    index: int
    by: str = ""
    proposed: int = 0
    judged: int = 0
    best_gain: float = 0.0
    report: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"круг": self.index, "кто предложил": self.by,
                "предложено": self.proposed, "проверено": self.judged,
                "лучший выигрыш": round(self.best_gain, 4),
                "отчёт": self.report}


@dataclass
class SearchResult:
    """Итог поиска по одному пробелу."""

    gap: str = ""
    winner: Optional[LearnedFormula] = None
    best: Optional[Verdict] = None
    rounds: List[Round] = field(default_factory=list)
    verdicts: List[Verdict] = field(default_factory=list)
    note: str = ""

    def found(self) -> bool:
        return self.winner is not None and self.winner.usable()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "пробел": self.gap,
            "найдено": self.found(),
            "формула": self.winner.source if self.winner else "",
            "уровень": self.winner.confidence if self.winner else "",
            "снято ошибки": round(self.best.gain, 4) if self.best else 0.0,
            "круги": [r.to_dict() for r in self.rounds],
            "проверено всего": len(self.verdicts),
            "примечание": self.note,
        }


def _judge_texts(arena: Arena, texts: List[str], gap: Gap) -> List[Verdict]:
    """Подобрать числа на обучающей части и вынести вердикт на отложенной."""
    out: List[Verdict] = []
    for text in texts:
        fit = fit_constants(text, list(gap.variables), arena.train.rows,
                            arena.train.target)
        if not fit.ok():
            out.append(Verdict(source=text, ok=False,
                               reason=fit.note or "числа подобрать не удалось"))
            continue
        v = arena.judge(fit.formula)          # type: ignore[arg-type]
        v.source = fit.formula.source         # type: ignore[union-attr]
        out.append(v)
    out.sort(key=lambda v: (not v.ok, -round(v.gain, 4), v.complexity))
    return out


def evolve(dataset: Dataset, gap: Gap, *, session: Any = None,
           store: Optional[FormulaStore] = None, rounds: int = MAX_ROUNDS,
           record: bool = True) -> SearchResult:
    """Прогнать пробел через полный цикл отбора.

    ``session`` может быть ``None`` — тогда работают только стандартные формы,
    и это рабочий режим, а не деградация: именно так контур живёт на машине без
    модели.
    """
    store = store if store is not None else FormulaStore()
    if not gap.stats:
        gap.stats = dataset.stats()
    incumbent = store.compiled(gap.name)
    arena = Arena(dataset, incumbent=incumbent)
    result = SearchResult(gap=gap.name)

    # ---- круг 0: без модели. Опора, которую предложениям надо побить.
    base_texts = standard_forms(gap)
    verdicts = _judge_texts(arena, base_texts, gap)
    result.verdicts += verdicts
    best = verdicts[0] if verdicts else None
    result.rounds.append(Round(
        0, by="стандартные формы", proposed=len(base_texts),
        judged=len(verdicts), best_gain=best.gain if best else 0.0,
        report=Arena.report(verdicts, limit=3)))

    # ---- круги с моделью: каждый следующий видит, почему провалился прошлый
    feedback = Arena.report([v for v in verdicts if not v.ok], limit=4)
    for i in range(1, max(0, rounds) + 1):
        if session is None or not getattr(session, "available", False):
            result.note = "модель недоступна — отбор шёл на стандартных формах"
            break
        proposal = propose(session, gap, feedback=feedback,
                           tried=store.tried(gap.name))
        if not proposal.texts:
            result.rounds.append(Round(i, by=proposal.by, proposed=0,
                                       report=proposal.note))
            result.note = proposal.note or result.note
            break
        judged = _judge_texts(arena, proposal.texts, gap)
        result.verdicts += judged
        top = judged[0] if judged else None
        result.rounds.append(Round(
            i, by=proposal.by, proposed=len(proposal.texts),
            judged=len(judged), best_gain=top.gain if top else 0.0,
            report=Arena.report(judged, limit=4)))
        feedback = Arena.report([v for v in judged if not v.ok], limit=4)

        improved = top is not None and (
            best is None or top.gain > best.gain + MIN_ROUND_IMPROVEMENT)
        if improved:
            best = top
        else:
            result.note = ("круг не улучшил результат — дальше модель ходит "
                           "по кругу")
            break

    # ---- запись: и победа, и поражение. Память «уже пробовали» экономит
    #      следующему прогону целый круг проверок.
    if record:
        for v in result.verdicts:
            if v.formula is None:
                continue
            store.record(gap.name, v, target=dataset.target,
                         dataset=dataset.name or "выборка", origin="llm")
    result.best = best
    result.winner = store.active(gap.name) if record else None
    if result.winner is None and best is not None and best.ok:
        result.winner = LearnedFormula(
            gap=gap.name, source=best.source, target=dataset.target,
            variables=list(best.formula.variables) if best.formula else [],
            gain=best.gain, rmse=best.rmse, baseline=best.baseline,
            complexity=best.complexity, confidence="reference", wins=1)
    if not result.note:
        result.note = (best.reason if best is not None
                       else "проверять было нечего")
    return result


__all__ = ["evolve", "SearchResult", "Round", "MAX_ROUNDS"]
