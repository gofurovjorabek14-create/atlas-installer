# -*- coding: utf-8 -*-
"""Сведение макро-события с данными клиента: что именно и насколько задето.

Событие «пошлины на металл выросли на 15%» само по себе не риск. Риском оно
становится, когда у ЭТОГО предприятия металл в закупке, поставщик с плечом
45 дней и 62% выручки завязано на регион, о котором новость. Здесь считается
именно это соответствие — по трём независимым осям:

* **предметная** (``subject``) — совпали ли сущности: сырьё, валюта, отрасль,
  и есть ли у клиента канал, по которому событие вообще давит;
* **пространственная** (``spatial``) — насколько география события пересекается
  с географией клиента, взвешенная деньгами: регион, дающий 5% выручки, и
  регион, дающий 60%, — не одно и то же;
* **временная** (``temporal``) — успевает ли клиент отреагировать: событие с
  горизонтом 7 дней при плече поставки 45 дней страшнее того же события с
  горизонтом в квартал.

Итоговая релевантность — произведение, а не сумма: ноль по любой оси означает
«нас это не касается», и складывать его с высокими оценками по другим осям
было бы способом получить тревогу на пустом месте. Сумма даёт «в среднем
похоже», произведение — «совпало по всем осям», а нужно именно второе.

Неполнота НЕ маскируется: если у события не распознано гео, пространственная
ось не выдумывается, а помечается как неизвестная и умножает уверенность на
штраф (:data:`UNKNOWN_AXIS_PENALTY`) — предупреждение выйдет, но заметно менее
уверенным, и человек увидит, почему.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .exposure import ClientExposure
from .extract import MacroEvent

#: во сколько раз падает уверенность за КАЖДУЮ ось, которую событие не назвало.
#: Не ноль (событие может быть реальным и без явного гео) и не единица (иначе
#: «ничего не известно» весило бы столько же, сколько точное совпадение).
UNKNOWN_AXIS_PENALTY = 0.5

#: ниже этой релевантности связь не считается связью — тот же принцип, что порог
#: причинной привязки в автоскане: лучше не сказать ничего, чем выдать шум.
MIN_RELEVANCE = 0.15

#: каналы воздействия, которые бьют по СРОКАМ поставки (для временной оси)
_LEADTIME_CHANNELS = ("logistics.leadtime", "supply.availability")

#: канал → какие сущности клиента делают его релевантным
_CHANNEL_ANCHORS: Dict[str, str] = {
    "cost.energy": "энергия в себестоимости",
    "cost.materials": "закупка сырья и материалов",
    "cost.finance": "стоимость заёмных денег",
    "logistics.leadtime": "сроки поставки",
    "logistics.cost": "стоимость перевозки",
    "demand.consumer": "потребительский спрос",
    "fx.local": "валютная позиция",
    "regulation.burden": "регуляторная нагрузка",
    "supply.availability": "доступность поставок",
}


@dataclass
class Correlation:
    """Одно сведение «событие ↔ клиент» со всеми составляющими напоказ."""

    event_id: str
    relevance: float = 0.0
    subject: float = 0.0
    spatial: float = 0.0
    temporal: float = 0.0
    #: конкретные зацепки: регионы, сырьё, поставщики, каналы
    anchors: List[str] = field(default_factory=list)
    matched_geos: List[str] = field(default_factory=list)
    matched_commodities: List[str] = field(default_factory=list)
    exposed_value: float = 0.0        # сколько денег клиента в зоне события
    exposed_share: float = 0.0        # их доля от всей метрики
    at_risk_suppliers: List[str] = field(default_factory=list)
    #: чего не хватило, чтобы посчитать честно (пустое = посчитано полностью)
    gaps: List[str] = field(default_factory=list)

    @property
    def is_material(self) -> bool:
        return self.relevance >= MIN_RELEVANCE

    def to_dict(self) -> Dict[str, Any]:
        return {"event_id": self.event_id, "relevance": round(self.relevance, 4),
                "subject": round(self.subject, 4), "spatial": round(self.spatial, 4),
                "temporal": round(self.temporal, 4), "anchors": list(self.anchors),
                "matched_geos": list(self.matched_geos),
                "matched_commodities": list(self.matched_commodities),
                "exposed_value": round(self.exposed_value, 2),
                "exposed_share": round(self.exposed_share, 4),
                "at_risk_suppliers": list(self.at_risk_suppliers),
                "gaps": list(self.gaps)}


def _subject_axis(event: MacroEvent, exp: ClientExposure,
                  corr: "Correlation") -> float:
    """Совпало ли ПРЕДМЕТНО: сырьё, валюта, каналы воздействия.

    Каналы воздействия дают базу (событие вообще экономически направленное),
    прямые совпадения сырья/валюты её усиливают — они означают, что давление
    приходит по тому, что у клиента реально есть в обороте.
    """
    if not event.impact:
        corr.gaps.append("событие не несёт экономического направления")
        return 0.0
    peak = max(abs(v) for v in event.impact.values())
    score = min(1.0, peak)

    hits = 0
    shared_commodities = sorted(set(event.commodities) & set(exp.commodities))
    if shared_commodities:
        corr.matched_commodities = shared_commodities
        corr.anchors += [f"сырьё в обороте: {c}" for c in shared_commodities]
        hits += len(shared_commodities)
    shared_currencies = sorted(set(event.currencies) & set(exp.currencies))
    if shared_currencies:
        corr.anchors += [f"валюта расчётов: {c.upper()}" for c in shared_currencies]
        hits += len(shared_currencies)
    for channel in sorted(event.impact):
        anchor = _CHANNEL_ANCHORS.get(channel)
        if anchor:
            corr.anchors.append(anchor)
    if hits:
        score = min(1.0, score * (1.0 + 0.25 * hits))
    elif not (exp.commodities or exp.currencies):
        corr.gaps.append("в данных клиента не распознаны ни сырьё, ни валюта")
    return score


def _spatial_axis(event: MacroEvent, exp: ClientExposure,
                  corr: "Correlation") -> float:
    """Насколько география события пересекается с географией клиента.

    Взвешивается деньгами, когда они известны: 60% выручки в задетом регионе —
    не то же самое, что 5%. Денег нет — падаем на факт пересечения (0.5):
    связь есть, но её вес не измерить, и это записывается в ``gaps``.
    """
    if not event.geos:
        corr.gaps.append("гео события не распознано")
        return UNKNOWN_AXIS_PENALTY
    if not exp.geos:
        corr.gaps.append("гео клиента не выводится из подключённых данных")
        return UNKNOWN_AXIS_PENALTY
    shared = sorted(set(event.geos) & set(exp.geos))
    if not shared:
        return 0.0
    corr.matched_geos = shared
    corr.anchors += [f"регион присутствия: {g}" for g in shared]
    if exp.total_value > 0:
        corr.exposed_value = sum(exp.value_by_geo.get(g, 0.0) for g in shared)
        corr.exposed_share = min(1.0, corr.exposed_value / exp.total_value)
        if corr.exposed_share <= 0:
            # регион назван, но ведущая метрика на него не приходится
            corr.gaps.append("задетый регион не несёт измеримой доли метрики")
            return 0.35
        return corr.exposed_share
    corr.gaps.append("доля региона не измерена: нет числовой метрики в данных")
    return 0.5


def _temporal_axis(event: MacroEvent, exp: ClientExposure,
                   corr: "Correlation") -> float:
    """Успевает ли клиент отреагировать.

    Считается только там, где у времени есть физический смысл: событие давит на
    сроки/доступность поставок, а у клиента есть плечо поставки. Тогда короткий
    горизонт при длинном плече = максимум срочности. Во всех остальных случаях
    время не выдумывается: берётся мягкая база от того, назван ли срок вообще.
    """
    horizon = max(1, int(event.timeline.horizon_days))
    hits_supply = any(ch in event.impact for ch in _LEADTIME_CHANNELS)
    leads = [s.max_lead_time for s in exp.suppliers if s.max_lead_time > 0]
    if hits_supply and leads:
        worst = max(leads)
        corr.at_risk_suppliers = [s.label or s.supplier_id for s in exp.suppliers
                                  if s.max_lead_time >= horizon][:5]
        # плечо длиннее горизонта — среагировать закупкой уже не успеть
        ratio = worst / float(horizon)
        score = min(1.0, 0.4 + 0.6 * min(1.0, ratio))
        if corr.at_risk_suppliers:
            corr.anchors.append(
                f"поставщики с плечом длиннее горизонта события: "
                f"{', '.join(corr.at_risk_suppliers)}")
        return score
    if not event.timeline.horizon_explicit:
        corr.gaps.append("срок действия события не назван")
        return UNKNOWN_AXIS_PENALTY
    # срок назван, но привязать его не к чему: чем короче окно, тем срочнее
    return min(1.0, max(0.3, 30.0 / horizon))


def correlate(event: MacroEvent, exposure: ClientExposure) -> Correlation:
    """Свести одно событие с одним клиентом. Чистая функция, без хранилищ."""
    corr = Correlation(event_id=event.event_id)
    if exposure.is_empty:
        corr.gaps.append("нет подключённых данных клиента — сводить не с чем")
        return corr
    corr.subject = _subject_axis(event, exposure, corr)
    if corr.subject <= 0:
        return corr
    corr.spatial = _spatial_axis(event, exposure, corr)
    corr.temporal = _temporal_axis(event, exposure, corr)
    corr.relevance = round(corr.subject * corr.spatial * corr.temporal, 6)
    # дубликаты зацепок ни о чём не говорят, а список раздувают
    seen, unique = set(), []
    for a in corr.anchors:
        if a not in seen:
            seen.add(a)
            unique.append(a)
    corr.anchors = unique
    return corr


def correlate_many(events: Sequence[MacroEvent], exposure: ClientExposure,
                   *, min_relevance: float = MIN_RELEVANCE
                   ) -> List[tuple]:
    """Все события → только существенные пары ``(событие, корреляция)``,
    от самой сильной связи к самой слабой."""
    pairs = []
    for ev in events:
        c = correlate(ev, exposure)
        if c.relevance >= min_relevance:
            pairs.append((ev, c))
    pairs.sort(key=lambda p: -p[1].relevance)
    return pairs


__all__ = ["Correlation", "correlate", "correlate_many", "MIN_RELEVANCE",
           "UNKNOWN_AXIS_PENALTY"]
