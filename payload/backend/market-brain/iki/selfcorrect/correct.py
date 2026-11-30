# -*- coding: utf-8 -*-
"""Автокорректировка весов: править систематическое, не единичное.

==========================================================================
ГЛАВНАЯ ОПАСНОСТЬ САМОКОРРЕКЦИИ
==========================================================================

Система, правящая веса после каждого промаха, гоняется за шумом. Один
промах — не свидетельство: прогноз и не обязан совпадать каждый раз, на то он
и вероятностный. Подвинув коэффициент под последнюю ошибку, мы почти наверняка
ухудшим следующий прогноз, потому что подстроились под случайность.

Отсюда три условия, без которых правка не делается вовсе:

1. **Сдвиг систематический.** Ошибки смотрят в одну сторону подряд — значит
   дело в модели, а не в разбросе. Разнонаправленные ошибки при верной средней
   означают, что модель права, а мир шумит.
2. **Наблюдений хватает.** Ниже :data:`MIN_EVIDENCE` не правим ничего:
   на трёх сверках «систематическим» выглядит любое совпадение.
3. **Правка ограничена.** За один раз коэффициент двигается не больше чем на
   :data:`MAX_STEP`. Модель, способная переставить себя вдвое по одной пачке
   данных, так же легко переставится обратно на следующей.

==========================================================================
ЧТО ИМЕННО ПРАВИТСЯ
==========================================================================

Правятся ЧИСЛА, которые вошли в прогноз и записаны в срезе (``inputs``): доли
переноса издержек, коэффициенты каналов, пороги. Не правится структура: связь,
которой не должно быть, не чинится подкруткой её веса — её надо снимать, и
делает это лестница доверия :mod:`iki.brain.schema`, а не этот модуль.

==========================================================================
ОБЪЯСНЕНИЕ МОДЕЛИ НЕ ДВИГАЕТ ВЕСА
==========================================================================

Причинную цепочку «почему рынок повёл себя иначе» пишет локальная модель
(:mod:`iki.selfcorrect.explain`). Её текст идёт в журнал рядом с правкой и
НИКОГДА не участвует в вычислении новой величины: правдоподобное объяснение,
двигающее реальные коэффициенты, — это способ выучить выдумку. Двигает
измеренный сдвиг, и только он.

==========================================================================
ВСЁ ОБРАТИМО
==========================================================================

Каждая правка записана: что было, что стало, на скольких наблюдениях и
почему. Без этого нельзя ни откатить ухудшение, ни понять через полгода,
откуда взялся нынешний коэффициент.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .verify import Verdict

#: меньше этого числа сверок не правим ничего: на трёх наблюдениях
#: «систематическим» выглядит любое совпадение
MIN_EVIDENCE = 8

#: какую долю ошибок подряд надо смотреть в одну сторону, чтобы назвать сдвиг
#: систематическим. 0.5 означало бы «как повезёт»
SYSTEMATIC_SHARE = 0.70

#: насколько сильно коэффициент двигается за один раз, в долях от себя
MAX_STEP = 0.20

#: какую часть измеренного сдвига закрывать одной правкой. Не весь: полная
#: компенсация по конечной выборке — это подгонка под неё, и следующая пачка
#: данных потребует такой же полной правки в обратную сторону
DAMPING = 0.5


@dataclass
class Adjustment:
    """Одна правка коэффициента: что было, что стало и на чём основано."""

    key: str
    before: float
    after: float
    evidence: int
    bias: float
    reason: str
    at: float = field(default_factory=time.time)
    #: объяснение модели — рядом, но не участвует в вычислении
    explanation: str = ""

    @property
    def moved(self) -> float:
        return self.after - self.before

    def to_dict(self) -> Dict[str, Any]:
        return {"коэффициент": self.key, "было": round(self.before, 6),
                "стало": round(self.after, 6), "сдвинут на": round(self.moved, 6),
                "наблюдений": self.evidence, "измеренный сдвиг": round(self.bias, 6),
                "почему": self.reason, "когда": self.at,
                "объяснение модели (не влияло на расчёт)": self.explanation}


@dataclass
class CorrectionReport:
    """Итог одного круга самокоррекции."""

    considered: int = 0
    applied: List[Adjustment] = field(default_factory=list)
    skipped: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"рассмотрено коэффициентов": self.considered,
                "поправлено": [a.to_dict() for a in self.applied],
                "не тронуто": list(self.skipped),
                "правило": (f"правим только систематический сдвиг: не менее "
                            f"{MIN_EVIDENCE} сверок, не менее "
                            f"{SYSTEMATIC_SHARE:.0%} ошибок в одну сторону, "
                            f"шаг не больше {MAX_STEP:.0%} и закрываем "
                            f"{DAMPING:.0%} измеренного сдвига")}


def is_systematic(verdicts: Sequence[Verdict]) -> Tuple[bool, str]:
    """Систематический ли сдвиг или это разброс.

    Returns:
        Пара «да/нет, пояснение». Пояснение возвращается всегда — «не правим»
        без причины неотличимо от «забыли».
    """
    real = [v for v in verdicts if v.outcome in ("попал", "мимо")]
    if len(real) < MIN_EVIDENCE:
        return False, (f"сверок {len(real)} при минимуме {MIN_EVIDENCE} — на "
                       f"таком объёме систематическим выглядит любое совпадение")
    positive = sum(1 for v in real if v.error > 0)
    negative = sum(1 for v in real if v.error < 0)
    share = max(positive, negative) / len(real)
    if share < SYSTEMATIC_SHARE:
        return False, (f"ошибки смотрят в разные стороны ({positive} вверх, "
                       f"{negative} вниз) — модель права, шумит мир")
    where = "занижаем" if positive > negative else "завышаем"
    return True, (f"{share:.0%} ошибок в одну сторону: систематически {where}")


def propose(verdicts: Sequence[Verdict], inputs: Dict[str, float], *,
            explanation: str = "") -> CorrectionReport:
    """Посчитать правки коэффициентов по измеренному сдвигу.

    Args:
        verdicts: сверки прогнозов с фактами.
        inputs: нынешние значения коэффициентов из срезов.
        explanation: текст модели — попадёт в журнал, но не в расчёт.

    Returns:
        :class:`CorrectionReport`: что поправлено и что намеренно не тронуто.
    """
    rep = CorrectionReport(considered=len(inputs))
    ok, why = is_systematic(verdicts)
    if not ok:
        for key, val in sorted(inputs.items()):
            rep.skipped.append({"коэффициент": key, "почему": why})
        return rep

    real = [v for v in verdicts if v.outcome in ("попал", "мимо")]
    # Относительный сдвиг: на сколько в среднем модель промахивается
    # относительно того, что обещала. Абсолютный не годится — коэффициенты
    # разных величин двигались бы на разное число процентов от одного и того
    # же промаха.
    denom = sum(abs(v.predicted) for v in real) or 1.0
    rel_bias = sum(v.error for v in real) / denom

    for key, val in sorted(inputs.items()):
        if val == 0:
            rep.skipped.append({"коэффициент": key,
                                "почему": "нулевой: двигать нечего"})
            continue
        step = rel_bias * DAMPING
        cap = MAX_STEP
        step = max(-cap, min(cap, step))
        after = val * (1.0 + step)
        if abs(after - val) < 1e-12:
            rep.skipped.append({"коэффициент": key,
                                "почему": "правка меньше точности счёта"})
            continue
        rep.applied.append(Adjustment(
            key=key, before=val, after=after, evidence=len(real),
            bias=rel_bias, reason=why, explanation=explanation))
    return rep


def apply(inputs: Dict[str, float], rep: CorrectionReport) -> Dict[str, float]:
    """Применить посчитанные правки. Возвращает НОВЫЙ словарь.

    Новый, а не изменённый на месте: старые значения нужны, чтобы правку можно
    было откатить и чтобы срез прошлого прогноза остался тем, чем был.
    """
    out = dict(inputs)
    for a in rep.applied:
        out[a.key] = a.after
    return out


__all__ = ["Adjustment", "CorrectionReport", "is_systematic", "propose",
           "apply", "MIN_EVIDENCE", "SYSTEMATIC_SHARE", "MAX_STEP", "DAMPING"]
