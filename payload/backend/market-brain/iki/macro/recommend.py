# -*- coding: utf-8 -*-
"""Предупреждение уровня совета директоров: уязвимость, цена вопроса, меры.

Требование к каждому пункту одно: он должен опираться на ЧИСЛО клиента. «Риск
роста издержек» — не предупреждение, а общее место. «62% выручки (1,4 млрд) в
регионе, которого касается событие; поставщик с плечом 45 дней при горизонте
события 14 дней» — предупреждение, потому что его можно проверить и оспорить.

Что считается:

* **уязвимость** — какие именно активы, маршруты, поставщики и доли выручки
  стоят под ударом (из :mod:`correlate`, то есть из данных клиента);
* **количественная оценка** — диапазон влияния на деньги. Именно ДИАПАЗОН:
  точечная цифра здесь была бы ложной точностью, у нас нет ни эластичностей
  этого клиента, ни его контрактов. Ширина диапазона растёт вместе с
  неизвестностью (``gaps`` корреляции) — неопределённость видна, а не спрятана;
* **меры** — пошагово и в порядке исполнения, каждая привязана к тому, что
  реально есть у клиента (этот поставщик, этот регион, этот канал).

Возможность и риск считаются одинаково честно: событие, которое давит вниз на
издержки или вверх на спрос, — это окно, и молчать о нём так же неправильно,
как молчать об угрозе.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .correlate import Correlation
from .exposure import ClientExposure
from .extract import MacroEvent

#: какая доля задетой суммы разумно попадает под влияние канала за горизонт
#: события. Это НЕ эластичность конкретного клиента (её у нас нет) — это
#: обозримая рамка, одинаковая и объявленная, внутри которой считается
#: диапазон. Верх и низ разнесены намеренно широко.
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

#: во сколько раз расширяется диапазон за каждый пробел в корреляции
_GAP_WIDENING = 1.4

#: каналы, где рост значения означает УХУДШЕНИЕ для клиента
_COST_CHANNELS = frozenset({
    "cost.energy", "cost.materials", "cost.finance",
    "logistics.leadtime", "logistics.cost", "regulation.burden"})

_PLAYBOOK: Dict[str, List[str]] = {
    "cost.materials": [
        "зафиксировать закупочные цены по действующим контрактам до вступления события в силу",
        "поднять страховой запас по позициям, где поставщик один",
        "просчитать перенос в отпускную цену: на сколько и по каким позициям рынок его выдержит",
    ],
    "cost.energy": [
        "снять фактическое энергопотребление по цехам за последний месяц — где растёт быстрее выпуска",
        "перенести энергоёмкие операции в дешёвые тарифные окна",
        "заложить рост энерготарифа в себестоимость ближайшей партии",
    ],
    "cost.finance": [
        "проверить, какие кредитные линии перецениваются по плавающей ставке в горизонте события",
        "перенести планируемые заимствования до вступления новой ставки в силу",
        "пересчитать окупаемость инвестпроектов на новой стоимости денег",
    ],
    "logistics.leadtime": [
        "разместить заказы у поставщиков с длинным плечом ДО начала действия события",
        "подготовить альтернативный маршрут в обход задетого направления",
        "предупредить клиентов о сдвиге сроков заранее — дешевле, чем срыв по факту",
    ],
    "logistics.cost": [
        "пересогласовать тарифы с перевозчиками до пересмотра ими прайса",
        "укрупнить партии по задетому направлению — снизить долю ставки в единице",
    ],
    "supply.availability": [
        "проверить остатки по позициям задетого сырья и посчитать, на сколько дней их хватит",
        "начать квалификацию второго поставщика по критичным позициям",
        "договориться о приоритетной отгрузке по действующим контрактам",
    ],
    "demand.consumer": [
        "сверить план продаж с новой динамикой спроса и пересобрать прогноз",
        "перераспределить запас в сегменты, где спрос растёт",
    ],
    "fx.local": [
        "посчитать открытую валютную позицию и срок её закрытия",
        "сместить закупки в валюту, укрепляющуюся медленнее",
    ],
    "regulation.burden": [
        "проверить, попадают ли действующие контракты под новое требование",
        "оценить стоимость соответствия и срок, за который его нужно обеспечить",
    ],
}


@dataclass
class MacroAdvisory:
    """Готовое предупреждение — то, что видит руководитель."""

    advisory_id: str
    event_id: str
    headline: str
    severity: str = "info"              # info | watch | critical
    direction: str = "risk"             # risk | opportunity
    confidence: float = 0.0
    vulnerability: List[str] = field(default_factory=list)
    #: задетые регионы ЯВНЫМ полем, а не разбором текста ``vulnerability``:
    #: петля обучения меряет сдвиг именно по этому срезу, и вылавливать его
    #: подстрокой из человеческой формулировки — способ однажды промахнуться
    #: молча, стоит кому-то отредактировать фразу
    matched_geos: List[str] = field(default_factory=list)
    impact_low: float = 0.0             # деньги, нижняя граница
    impact_high: float = 0.0            # деньги, верхняя граница
    impact_basis: str = ""              # из чего посчитан диапазон
    actions: List[str] = field(default_factory=list)
    basis: List[str] = field(default_factory=list)   # стеклянный ящик
    channels: Dict[str, float] = field(default_factory=dict)
    horizon_days: int = 0
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {"advisory_id": self.advisory_id, "event_id": self.event_id,
                "headline": self.headline, "severity": self.severity,
                "direction": self.direction, "confidence": round(self.confidence, 4),
                "vulnerability": list(self.vulnerability),
                "matched_geos": list(self.matched_geos),
                "impact_low": round(self.impact_low, 2),
                "impact_high": round(self.impact_high, 2),
                "impact_basis": self.impact_basis, "actions": list(self.actions),
                "basis": list(self.basis), "channels": dict(self.channels),
                "horizon_days": self.horizon_days, "created_at": self.created_at}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MacroAdvisory":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


def _dominant_channel(event: MacroEvent) -> str:
    return max(event.impact, key=lambda k: abs(event.impact[k])) if event.impact else ""


def _direction(event: MacroEvent) -> str:
    """Риск или окно возможностей — по совокупности каналов, не по одному."""
    net = 0.0
    for channel, value in event.impact.items():
        harmful = value > 0 if channel in _COST_CHANNELS else value < 0
        net += abs(value) * (1.0 if harmful else -1.0)
    return "risk" if net >= 0 else "opportunity"


def _quantify(event: MacroEvent, corr: Correlation, exp: ClientExposure) -> tuple:
    """Диапазон влияния на деньги + чем он обоснован.

    База — сумма, которая РЕАЛЬНО стоит под ударом (задетые регионы), а не вся
    выручка: событие про один регион не бьёт по всем деньгам компании. Нет
    измеренной суммы — диапазон не выдумывается, возвращается (0, 0) и честная
    подпись, что денег в подключённых данных нет.
    """
    base = corr.exposed_value or 0.0
    if base <= 0 and exp.total_value > 0 and not corr.matched_geos:
        # гео не разложилось, но деньги известны — считаем от всей метрики,
        # прямо об этом говоря
        base = exp.total_value
    if base <= 0:
        return 0.0, 0.0, ("сумма под риском не измерена: в подключённых данных "
                          "нет числовой метрики, к которой её отнести")
    channel = _dominant_channel(event)
    low_pct, high_pct = _CHANNEL_BAND.get(channel, (0.01, 0.05))
    strength = min(1.0, abs(event.impact.get(channel, 0.0)))
    widening = _GAP_WIDENING ** len(corr.gaps)
    low = base * low_pct * strength
    high = base * high_pct * strength * widening
    field_note = f"«{exp.value_field}»" if exp.value_field else "ведущей метрике"
    where = (f" по регионам {', '.join(corr.matched_geos)}" if corr.matched_geos
             else " (гео не разложилось — взята вся метрика)")
    # разряды пробелом, а не запятой: запятая здесь уже разделяет части фразы
    amount = f"{base:,.0f}".replace(",", " ")
    basis = (f"{amount} по {field_note}{where}; канал «{channel}», "
             f"сила {strength:.2f}, полоса {low_pct:.0%}–{high_pct:.0%}"
             + (f", расширена ×{widening:.2f} за {len(corr.gaps)} неизвестных"
                if corr.gaps else ""))
    return low, high, basis


def _vulnerability(event: MacroEvent, corr: Correlation,
                   exp: ClientExposure) -> List[str]:
    out: List[str] = []
    if corr.matched_geos and corr.exposed_share > 0:
        out.append(f"{corr.exposed_share:.0%} ведущей метрики завязано на "
                   f"{', '.join(corr.matched_geos)}")
    if corr.at_risk_suppliers:
        out.append("плечо поставки длиннее горизонта события у: "
                   + ", ".join(corr.at_risk_suppliers))
    if corr.matched_commodities:
        out.append("в обороте задетое сырьё: " + ", ".join(corr.matched_commodities))
    single = [s for s in exp.suppliers if s.max_lead_time > 0]
    if len(single) == 1 and corr.at_risk_suppliers:
        out.append(f"поставщик один — «{single[0].label}», замены в контуре нет")
    if exp.n_assets and any(ch in event.impact for ch in
                            ("cost.energy", "supply.availability")):
        out.append(f"под нагрузкой {exp.n_assets} учтённых активов")
    return out


def _actions(event: MacroEvent, corr: Correlation, exp: ClientExposure) -> List[str]:
    """Меры — по каналам от сильного к слабому, без повторов."""
    ordered = sorted(event.impact, key=lambda k: -abs(event.impact[k]))
    out: List[str] = []
    for channel in ordered:
        for step in _PLAYBOOK.get(channel, []):
            if step not in out:
                out.append(step)
    if corr.at_risk_suppliers:
        out.insert(0, "разместить заказ у «" + corr.at_risk_suppliers[0]
                   + "» сейчас: его плечо длиннее горизонта события")
    if corr.gaps:
        out.append("закрыть пробел в данных, из-за которого оценка широкая: "
                   + "; ".join(corr.gaps))
    return out[:7]


def build_advisory(event: MacroEvent, corr: Correlation, exp: ClientExposure,
                   *, now: float = 0.0) -> Optional[MacroAdvisory]:
    """Событие + корреляция + срез клиента → предупреждение. Ниже порога — None.

    ``None`` здесь не отказ работать, а отказ пугать: связь слабая, значит
    сказать нечего, и тревога уровня совета директоров была бы шумом.
    """
    if not corr.is_material:
        return None
    vulnerability = _vulnerability(event, corr, exp)
    if not vulnerability:
        # связь по числам есть, но назвать уязвимость нечем — это ещё не
        # предупреждение уровня руководителя
        return None
    low, high, basis_note = _quantify(event, corr, exp)
    severity = event.severity()
    if corr.relevance < 0.35 and severity == "critical":
        severity = "watch"          # слабая связь не даёт критичности
    adv = MacroAdvisory(
        advisory_id=f"adv_{event.event_id}",
        event_id=event.event_id, headline=event.headline, severity=severity,
        direction=_direction(event), confidence=round(corr.relevance, 4),
        vulnerability=vulnerability, matched_geos=list(corr.matched_geos),
        impact_low=low, impact_high=high,
        impact_basis=basis_note, actions=_actions(event, corr, exp),
        channels=dict(event.impact),
        horizon_days=int(event.timeline.horizon_days), created_at=now)
    adv.basis = ([f"источник: {event.source_key}"] if event.source_key else []) + [
        f"релевантность {corr.relevance:.2f} = предмет {corr.subject:.2f} × "
        f"гео {corr.spatial:.2f} × время {corr.temporal:.2f}",
    ] + [f"зацепка: {a}" for a in corr.anchors] + [
        f"не хватило: {g}" for g in corr.gaps]
    return adv


def advise(pairs: Sequence[tuple], exposure: ClientExposure, *,
           now: float = 0.0) -> List[MacroAdvisory]:
    """Пары ``(событие, корреляция)`` → предупреждения, критичные впереди."""
    order = {"critical": 0, "watch": 1, "info": 2}
    out = []
    for event, corr in pairs:
        adv = build_advisory(event, corr, exposure, now=now)
        if adv is not None:
            out.append(adv)
    out.sort(key=lambda a: (order.get(a.severity, 3), -a.confidence))
    return out


__all__ = ["MacroAdvisory", "build_advisory", "advise"]
