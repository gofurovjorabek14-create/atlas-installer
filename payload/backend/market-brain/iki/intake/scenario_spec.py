"""ScenarioSpec — типизированный результат резолвера: стратегия → рычаги движка.

Свободный запрос («войти в рынок США через аутсорс работников») переводится в
СТРУКТУРУ: тип решения, гео, продукт и НАБОР РЫЧАГОВ, которые движок/экономика
реально умеют крутить. Всё, что не ложится на рычаг (визы, логистика, право), —
честно уходит в ``unmodeled``, а не выдумывается. Валидация отбрасывает любой
рычаг вне фиксированного словаря — Claude не может «изобрести» несуществующий вход.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


#: единственные допустимые рычаги — то, что движок/экономика действительно потребляют
ALLOWED_LEVERS = {
    "price_change", "central_bank.policy_rate", "central_bank.inflation_rate",
    "market.competitor_rate_rel", "media.sentiment", "market.trust",
}
#: разумные пределы величины рычага (защита от абсурдных значений)
_LEVER_BOUND = 0.6

DECISION_TYPES = (
    "price_change", "rate_change", "pricing_ease", "market_entry", "expansion",
    "new_product", "staffing", "marketing", "export", "unknown",
)


@dataclass
class ScenarioSpec:
    """Структурная спецификация сценария, выведенная резолвером из запроса."""
    query: str
    decision_type: str = "unknown"
    geo: str = "UZ"
    product: str = "consumer_credit"
    levers: Dict[str, float] = field(default_factory=dict)   # рычаг → знаковая величина
    assumptions: List[str] = field(default_factory=list)     # как поняли запрос
    unmodeled: List[str] = field(default_factory=list)       # что НЕ моделируется
    confidence: float = 0.5
    clarifying_question: Optional[str] = None                # если уверенность низка
    source: str = "offline"                                  # offline | claude

    def validate(self) -> "ScenarioSpec":
        """Отбросить рычаги вне словаря (→ unmodeled), ограничить величины, нормализовать."""
        clean: Dict[str, float] = {}
        for k, v in (self.levers or {}).items():
            if k not in ALLOWED_LEVERS:
                self.unmodeled.append(f"{k} (нет такого рычага у движка)")
                continue
            try:
                val = float(v)
            except (TypeError, ValueError):
                continue
            val = max(-_LEVER_BOUND, min(_LEVER_BOUND, val))
            if abs(val) > 1e-9:
                clean[k] = round(val, 6)
        self.levers = clean
        if self.decision_type not in DECISION_TYPES:
            self.decision_type = "unknown"
        self.geo = (self.geo or "UZ").upper()
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        # дедуп unmodeled с сохранением порядка
        seen = set(); uniq = []
        for u in self.unmodeled:
            if u not in seen:
                seen.add(u); uniq.append(u)
        self.unmodeled = uniq
        return self

    def roots(self) -> Dict[str, float]:
        """Рычаги как ДЕЛЬТЫ (знаковые ходы от baseline)."""
        return dict(self.levers)

    def absolute_roots(self) -> Dict[str, float]:
        """Рычаги как АБСОЛЮТНЫЕ уровни рутов (baseline + дельта).

        Пайплайн потребляет руты как абсолютные уровни (``rv.update``), а рычаги
        резолвера — знаковые ходы. Для рутов с ненулевым baseline (ставка 0.10,
        доверие 0.5) дельту нужно прибавить к baseline, иначе знак хода инвертируется.
        """
        from ..causal import graph
        base = graph.reference_vector()
        return {k: base.get(k, 0.0) + v for k, v in self.levers.items()}

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


__all__ = ["ScenarioSpec", "ALLOWED_LEVERS", "DECISION_TYPES"]
