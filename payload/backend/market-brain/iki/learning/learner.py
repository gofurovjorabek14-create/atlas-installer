# -*- coding: utf-8 -*-
"""Движок обучения: прогноз + факт → ошибка → причина → знание.

Единственная часть системы, которая видит ОБЕ стороны. Движок прогноза не знает
исхода, валидатор не знает прогноза — сводит их только этот модуль, и потому
только здесь возможен вывод.

Цикл ровно тот, что был описан владельцем, и он не изменился:

    прогноз → срок → факт → ошибка → разбор причин → обновление модели

Изменился один-единственный элемент: откуда берётся факт. В боевой петле его
приносит время (``iki.outcomes_auto``), в симуляции — валидатор истории. Всё
остальное — те же пороги, те же правила, тот же запрет на самоподтверждение.

==========================================================================
РАЗБОР ПРИЧИН — ЗАЧЕМ ОН ИМЕННО ТАКОЙ
==========================================================================

«Не сбылось» — не вывод. Вывод — ЧТО ИМЕННО чинить. Ошибка раскладывается по
осям, которыми прогноз и строился:

* ``direction``  — направление неверно: канал для этого показателя работает не
  в ту сторону, какую мы приписали. Самое серьёзное: правится знак связи;
* ``magnitude``  — направление верно, сила мимо полосы: правится величина;
* ``timing``     — за горизонт эффект не успел проявиться: правится горизонт,
  а не сама связь. Частая и коварная ошибка: связь верна, вывод «модель врёт»
  ложен;
* ``context``    — сработал другой канал, более сильный. Правится приоритет;
* ``no_data``    — факт установить не удалось. НЕ ошибка модели, и записывать
  её как промах нельзя: это пробел архива, и смешение этих двух вещей
  систематически занижает оценку качества.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .engine import Forecast
from .knowledge import CORROBORATED, Knowledge, OBSERVED
from .validator import RealityCheck

#: сколько подтверждений одного направления нужно, чтобы связь перестала быть
#: совпадением. Три — та же планка, что в боевой петле: ниже это анекдот.
MIN_SUPPORT = 3

#: доля попаданий, ниже которой связь считается опровергнутой, а не «слабой».
#: 0.5 — не произвол: для двоичного направления это уровень подбрасывания
#: монеты, и держать в знании то, что не лучше монеты, нельзя.
REFUTE_HIT_RATE = 0.5


@dataclass
class Verdict:
    """Итог сверки одного прогноза с фактом."""

    forecast_id: str
    metric: str
    channel: str = ""
    verdict: str = "miss"        # hit | partial | miss | no_move | no_data
    direction_hit: bool = False
    magnitude_hit: bool = False
    predicted_direction: int = 0
    observed_direction: int = 0
    observed_change: Optional[float] = None
    expected_band: Tuple[float, float] = (0.0, 0.0)
    culprit: str = "none"        # direction | magnitude | timing | context | no_data
    notes: List[str] = field(default_factory=list)
    horizon_days: int = 0
    at: float = 0.0

    @property
    def is_evidence(self) -> bool:
        """Годится ли исход как свидетельство. ``no_data`` — не годится:
        отсутствие факта не говорит о качестве модели ничего."""
        return self.verdict != "no_data"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["expected_band"] = list(self.expected_band)
        return d


class LearningEngine:
    """Сводит прогнозы с фактами и превращает расхождения в знание."""

    def __init__(self, *, min_support: int = MIN_SUPPORT):
        self.min_support = int(min_support)

    # -- один прогноз ------------------------------------------------------
    def judge(self, forecast: Forecast, reality: RealityCheck) -> Verdict:
        """Сверить один прогноз с установленным фактом.

        Валидатор к этому моменту уже дал ответ, не зная прогноза. Здесь
        происходит только сравнение — никакой «доинтерпретации» факта.
        """
        band = (min(abs(forecast.expected_low), abs(forecast.expected_high)),
                max(abs(forecast.expected_low), abs(forecast.expected_high)))
        v = Verdict(forecast_id=forecast.forecast_id, metric=forecast.metric,
                    channel=forecast.channel,
                    predicted_direction=forecast.direction,
                    expected_band=band, horizon_days=forecast.horizon_days,
                    at=time.time())

        if not reality.resolved:
            v.verdict = "no_data"
            v.culprit = "no_data"
            v.notes.append(reality.reason or "факт не установлен")
            return v

        v.observed_direction = reality.direction
        v.observed_change = reality.relative_change
        change = abs(reality.relative_change or 0.0)
        v.direction_hit = reality.direction == forecast.direction
        v.magnitude_hit = band[0] <= change <= band[1]

        if reality.direction == 0:
            v.verdict = "no_move"
            v.culprit = "timing" if forecast.horizon_days <= 30 else "direction"
            v.notes.append(
                f"показатель не вышел за пределы шума за {forecast.horizon_days} дн. — "
                + ("горизонт мог быть коротким для этого канала"
                   if v.culprit == "timing"
                   else f"канал «{forecast.channel}» до этого показателя, похоже, не доходит"))
        elif v.direction_hit and v.magnitude_hit:
            v.verdict = "hit"
            v.culprit = "none"
        elif v.direction_hit:
            v.verdict = "partial"
            v.culprit = "magnitude"
            v.notes.append(
                f"направление верное, сила мимо полосы "
                f"({change:.2%} против {band[0]:.2%}–{band[1]:.2%}) — "
                + ("полоса завышена" if change < band[0] else "полоса занижена"))
        else:
            v.verdict = "miss"
            v.culprit = "direction"
            v.notes.append(
                f"сдвиг пошёл в другую сторону ({(reality.relative_change or 0):+.2%}) — "
                f"знак связи «{forecast.channel}» для этого показателя неверен")
        return v

    # -- накопление --------------------------------------------------------
    def extract(self, verdicts: Sequence[Verdict], *, industry: str = "",
                source: str = "historical") -> List[Knowledge]:
        """Свернуть накопленные вердикты в знание, годное для федерации.

        Группировка по паре «канал + показатель»: именно это утверждение и
        проверяется, а не «модель хорошая». Единичные наблюдения отбрасываются
        порогом — знание должно стоять на повторяемости.
        """
        usable = [v for v in verdicts if v.is_evidence]
        groups: Dict[Tuple[str, str], List[Verdict]] = {}
        for v in usable:
            if not v.channel:
                continue
            groups.setdefault((v.channel, v.metric), []).append(v)

        out: List[Knowledge] = []
        for (channel, metric), items in sorted(groups.items()):
            if len(items) < self.min_support:
                continue
            hits = [v for v in items if v.direction_hit]
            hit_rate = len(hits) / len(items)
            signs = {v.predicted_direction for v in hits}
            if len(signs) != 1:
                continue            # направление не устоялось — учить нечему
            sign = signs.pop()
            moves = [abs(v.observed_change or 0.0) for v in hits] or [0.0]
            mag = sum(moves) / len(moves)
            horizon = int(sum(v.horizon_days for v in items) / len(items))

            out.append(Knowledge(
                kind="causal",
                subject=f"macro.{channel}->{metric}",
                statement=(f"давление по каналу «{channel}» двигает «{metric}» "
                           f"{'вверх' if sign > 0 else 'вниз'}"),
                direction=int(sign),
                magnitude=round(mag, 6),
                magnitude_sd=round(mag * 0.8, 6),
                support=len(items), hit_rate=round(hit_rate, 4),
                falsifier=(f"наблюдаемый сдвиг «{metric}» ПРОТИВ "
                           f"{'роста' if sign > 0 else 'снижения'} при давлении "
                           f"по каналу «{channel}»"),
                industry=industry, horizon_days=horizon, source=source,
                level=OBSERVED))

            # ошибки — тоже знание, и часто более ценное: они говорят, где
            # модель систематически промахивается, а не где ей повезло
            culprits = [v.culprit for v in items if v.culprit not in ("none", "no_data")]
            if culprits:
                top = max(set(culprits), key=culprits.count)
                share = culprits.count(top) / len(items)
                if share >= 0.5:
                    out.append(Knowledge(
                        kind="mistake",
                        subject=f"macro.{channel}->{metric}",
                        statement=_mistake_statement(top, channel, metric),
                        direction=0, magnitude=round(share, 4),
                        support=len(items), hit_rate=round(hit_rate, 4),
                        falsifier=(f"та же связь перестаёт промахиваться по оси "
                                   f"«{top}» при том же горизонте"),
                        industry=industry, horizon_days=horizon, source=source,
                        level=OBSERVED))
        return out

    # -- сводка ------------------------------------------------------------
    @staticmethod
    def accuracy(verdicts: Sequence[Verdict]) -> Dict[str, Any]:
        """Честная сводка качества. ``no_data`` считается отдельно и НЕ входит
        в знаменатель точности — иначе пробелы архива выглядели бы как промахи
        модели, и любая работа над архивом «улучшала» бы её задним числом."""
        usable = [v for v in verdicts if v.is_evidence]
        if not usable:
            return {"n": 0, "no_data": len(verdicts), "hit_rate": None,
                    "direction_rate": None,
                    "note": "фактов не установлено — судить не о чем"}
        hits = sum(1 for v in usable if v.verdict == "hit")
        dirs = sum(1 for v in usable if v.direction_hit)
        return {
            "n": len(usable),
            "no_data": len(verdicts) - len(usable),
            "hit_rate": round(hits / len(usable), 4),
            "direction_rate": round(dirs / len(usable), 4),
            "by_verdict": {k: sum(1 for v in usable if v.verdict == k)
                           for k in ("hit", "partial", "miss", "no_move")},
            "by_culprit": {k: sum(1 for v in usable if v.culprit == k)
                           for k in ("direction", "magnitude", "timing", "context")},
        }


def _mistake_statement(culprit: str, channel: str, metric: str) -> str:
    return {
        "direction": (f"знак связи «{channel}» → «{metric}» систематически "
                      f"неверен — связь требует пересмотра, а не подстройки силы"),
        "magnitude": (f"направление связи «{channel}» → «{metric}» верно, но "
                      f"полоса силы систематически мимо — величину надо править"),
        "timing": (f"эффект «{channel}» на «{metric}» не успевает проявиться за "
                   f"выбранный горизонт — правится горизонт, а не связь"),
        "context": (f"на «{metric}» сильнее влияет другой канал, чем «{channel}» — "
                    f"правится приоритет каналов"),
    }.get(culprit, f"систематическая ошибка по оси «{culprit}»")


__all__ = ["LearningEngine", "Verdict", "MIN_SUPPORT", "REFUTE_HIT_RATE"]
