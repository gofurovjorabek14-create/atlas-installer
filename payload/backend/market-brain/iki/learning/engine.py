# -*- coding: utf-8 -*-
"""Движок прогноза в симуляции. Умеет ОДНО: предсказывать по тому, что видит.

Что он получает: :class:`iki.learning.archive.PointInTimeView` — окно в прошлое
на конкретный момент. Полного архива он не получает никогда, поэтому заглянуть
вперёд не может даже по ошибке.

Чего он НЕ делает и не имеет права делать:

* не проверяет свои прогнозы — этим занят :mod:`validator`, который о прогнозе
  вообще не знает;
* не обновляет модели — этим занят :mod:`learner`;
* не читает исходы — они ему недоступны по построению.

Как он предсказывает. Не отдельной новой моделью — иначе обучалось бы одно, а в
продукте работало бы другое. Берётся ТА ЖЕ цепочка, что и в бою: события среза
разбираются существующим извлечением (``iki.macro.extract``), давление по
каналам сворачивается в состояние (``iki.macro.state``), и активные механизмы
причинного графа дают знаковый вклад (``iki.brain.lenses``). То есть в
симуляции тренируется ровно тот механизм, который потом будет работать.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .archive import PointInTimeView, to_date

#: минимальная сила давления, ниже которой прогноз не выпускается вовсе.
#: Молчание — допустимый и правильный ответ: предсказание «примерно ничего»
#: засоряет статистику и создаёт видимость работы.
MIN_PRESSURE = 0.05


@dataclass
class Forecast:
    """Прогноз на будущее относительно момента ``asked_at``.

    Формулируется ПРОВЕРЯЕМО: показатель, разрез, направление, ожидаемая полоса
    и дата проверки. Без даты проверки утверждение невозможно опровергнуть, а
    значит оно не знание.
    """

    forecast_id: str
    metric: str
    scope: str = ""
    asked_at: float = 0.0
    checkpoint_at: float = 0.0
    direction: int = 0                    # +1 | -1
    expected_low: float = 0.0             # ожидаемый |сдвиг|, доля
    expected_high: float = 0.0
    confidence: float = 0.0               # 0..1
    #: канал воздействия, из-за которого сделан прогноз — то, что потом
    #: подтверждается или опровергается фактом
    channel: str = ""
    #: чем обоснован: какие события среза и какие механизмы сработали
    basis: List[str] = field(default_factory=list)
    horizon_days: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Forecast":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


#: канал давления → сторона, в которую он двигает деловой показатель.
#: Те же знаки, что в боевой петле (``iki.macro.loop``): симуляция не заводит
#: свою систему знаков, иначе выученное не перенеслось бы в продукт.
_CHANNEL_TO_METRIC_SIGN: Dict[str, int] = {
    "cost.energy": -1, "cost.materials": -1, "cost.finance": -1,
    "logistics.leadtime": -1, "logistics.cost": -1, "regulation.burden": -1,
    "supply.availability": +1, "demand.consumer": +1, "fx.local": +1,
}

#: полоса ожидаемого сдвига по каналу — обозримая рамка, одинаковая и
#: объявленная. Не эластичность конкретной экономики: её у нас нет, и точечная
#: цифра была бы ложной точностью.
_CHANNEL_BAND: Dict[str, tuple] = {
    "cost.energy": (0.01, 0.06),
    "cost.materials": (0.02, 0.10),
    "cost.finance": (0.01, 0.05),
    "logistics.leadtime": (0.01, 0.07),
    "logistics.cost": (0.01, 0.05),
    "demand.consumer": (0.03, 0.12),
    "fx.local": (0.02, 0.09),
    "regulation.burden": (0.01, 0.04),
    "supply.availability": (0.03, 0.15),
}


class PredictionEngine:
    """Предсказатель, живущий внутри симулированного момента.

    ``mechanisms`` — активный причинный граф. Передаётся снаружи и на каждом
    отрезке МОЖЕТ БЫТЬ ДРУГИМ: именно так накопленное обучение попадает в
    следующий отрезок, а не сбрасывается.
    """

    def __init__(self, mechanisms: Optional[Sequence[Any]] = None,
                 *, context_days: int = 180):
        self.mechanisms = list(mechanisms or [])
        self.context_days = int(context_days)

    # -- состояние мира на момент -----------------------------------------
    def read_world(self, view: PointInTimeView) -> Dict[str, float]:
        """Свернуть видимую повестку в давление по каналам.

        Берётся ГЛОБАЛЬНЫЙ контекст, а не события одного региона: далёкое
        событие доходит через цепочки поставок, рынки и цены на сырьё, и модель
        обязана это видеть, иначе выучит неверную картину мира.
        """
        pressure: Dict[str, float] = {}
        for ev in view.global_context(days=self.context_days, min_severity=0.0):
            weight = self._freshness(ev.known_at, view.now) * max(0.05, ev.severity)
            for channel, value in (ev.impact or {}).items():
                pressure[channel] = pressure.get(channel, 0.0) + float(value) * weight
        return {k: round(max(-1.0, min(1.0, v)), 6)
                for k, v in sorted(pressure.items()) if abs(v) > 1e-9}

    def _freshness(self, known_at: float, now: float) -> float:
        """Вес события падает с возрастом: полугодовая новость не весит столько
        же, сколько вчерашняя."""
        age_days = max(0.0, (now - known_at) / 86400.0)
        return max(0.0, 1.0 - age_days / max(1.0, self.context_days))

    # -- причинный слой ----------------------------------------------------
    def causal_bias(self, pressure: Dict[str, float]) -> float:
        """Знаковый вклад активных механизмов при таком давлении.

        Ровно тот же расчёт, что в бою (``lenses.per_mechanism_contributions``),
        и с тем же инвариантом: ``candidate`` даёт ноль. Симуляция не имеет
        права двигать число непроверенным знанием — иначе она научила бы
        доверять тому, что не заслужило доверия.
        """
        if not self.mechanisms:
            return 0.0
        try:
            from ..brain import lenses
            from ..causal import graph
        except Exception:
            return 0.0
        roots = graph.reference_vector()
        for channel, value in pressure.items():
            roots[f"macro.{channel}"] = value
        try:
            contrib = lenses.per_mechanism_contributions(self.mechanisms, roots)
        except Exception:
            return 0.0
        return round(sum(contrib.values()), 6)

    # -- прогноз -----------------------------------------------------------
    def forecast(self, view: PointInTimeView, *, metric: str,
                 horizon_days: int, scope: str = "",
                 pressure: Optional[Dict[str, float]] = None,
                 bias: Optional[float] = None) -> Optional[Forecast]:
        """Один проверяемый прогноз. ``None`` — честное молчание.

        Молчит в двух случаях: давления нет вовсе, и давление ниже порога.
        Оба — законные ответы. Прогноз ради заполнения статистики хуже, чем
        его отсутствие: он размывает и точность, и обучение.

        ``pressure`` и ``bias`` можно передать готовыми. Оба зависят ТОЛЬКО от
        момента, а не от ряда: в один и тот же день мир один и тот же, какой
        показатель ни спрашивай. Пересчитывать их на каждый ряд и горизонт —
        значит выполнить одну и ту же работу в десятки раз; на полном архиве
        это разница между минутами и часами. Значение при этом не меняется:
        не передал — посчитается здесь же.
        """
        if pressure is None:
            pressure = self.read_world(view)
        if not pressure:
            return None
        channel = max(pressure, key=lambda k: abs(pressure[k]))
        force = pressure[channel]
        if abs(force) < MIN_PRESSURE:
            return None
        sign = _CHANNEL_TO_METRIC_SIGN.get(channel, 0)
        if sign == 0:
            return None

        direction = 1 if (force * sign) > 0 else -1
        low, high = _CHANNEL_BAND.get(channel, (0.01, 0.05))
        strength = min(1.0, abs(force))

        # накопленное знание смещает уверенность, но НЕ переворачивает знак:
        # причинный граф уточняет, а не подменяет прочитанное из мира
        if bias is None:
            bias = self.causal_bias(pressure)
        confidence = min(0.95, 0.35 + 0.4 * strength + min(0.2, abs(bias)))

        fid = "f_" + hashlib.md5(
            f"{metric}|{scope}|{view.now:.0f}|{horizon_days}|{channel}".encode()
        ).hexdigest()[:14]
        return Forecast(
            forecast_id=fid, metric=metric, scope=scope,
            asked_at=view.now,
            checkpoint_at=view.now + max(1, int(horizon_days)) * 86400.0,
            direction=direction,
            expected_low=round(low * strength, 6),
            expected_high=round(high * strength, 6),
            confidence=round(confidence, 4), channel=channel,
            horizon_days=int(horizon_days),
            basis=[f"на {to_date(view.now)} давление «{channel}» = {force:+.3f}",
                   f"событий в контексте: {len(view.recent(self.context_days))}",
                   f"вклад причинного графа: {bias:+.5f}"])


__all__ = ["PredictionEngine", "Forecast", "MIN_PRESSURE"]
