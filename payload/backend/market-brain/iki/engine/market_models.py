"""Структуры данных реактивной динамики рынка (Фаза 1, engine-spec 8+).

Плоские dataclasses игрово-динамического слоя — по образцу :mod:`iki.models`,
чтобы состояние рынка сериализовалось в ``Report.dynamics['equilibrium']`` и в
неэфемерный леджер прогнозов. Отделены от :mod:`iki.engine.market_game` (чистая
арифметика петель), чтобы структуры тестировались изолированно.

Смысл слоя: сегодня движок считает ОДНОШАГОВОЕ решение при замороженном
состоянии рынка. Здесь рынок описан вектором состояния ``MarketState``, который
эволюционирует T периодов; на каждом периоде спрос считает ТОТ ЖЕ
детерминированный движок при текущем состоянии. Конкуренты отвечают
(``FirmSpec`` + best-response), СМИ и доверие эволюционируют, регулятор
срабатывает по порогам (``RegulatorSpec``). Всё детерминированно, без LLM.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class MarketState:
    """Снимок рынка на периоде t (index 0 в ``prices`` — наш продукт)."""

    period: int
    sentiment: float            # тон СМИ ∈ [-1, 1]
    trust: float                # доверие к категории ∈ [0, 1]
    prices: List[float]         # относительные цены/ставки K фирм, prices[0] — наш
    regime: str = "normal"      # normal | tightening | subsidy
    regime_params: Dict[str, float] = field(default_factory=dict)
    reg_fired: frozenset = frozenset()   # какие триггеры уже сработали (гистерезис)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "period": self.period,
            "sentiment": round(self.sentiment, 4),
            "trust": round(self.trust, 4),
            "prices": [round(p, 4) for p in self.prices],
            "regime": self.regime,
            "regime_params": {k: round(v, 4) for k, v in self.regime_params.items()},
            "reg_fired": sorted(self.reg_fired),
        }


@dataclass
class FirmSpec:
    """Игрок рынка. ``is_ours=True`` → best-response не применяется (ход клиента)."""

    firm_id: str
    label: str
    is_ours: bool
    price0: float               # стартовая относительная цена/ставка
    cost: float                 # предельная стоимость c_k (для прибыли)
    grid: Tuple[float, ...]     # дискретная сетка допустимых цен (15–25 узлов)
    weight: float = 1.0         # базовая привлекательность бренда w_k (логит-доля)
    objective: str = "profit"   # profit | share | volume

    def to_dict(self) -> Dict[str, Any]:
        return {
            "firm_id": self.firm_id, "label": self.label, "is_ours": self.is_ours,
            "price0": round(self.price0, 4), "cost": round(self.cost, 4),
            "grid": [round(g, 4) for g in self.grid],
            "weight": round(self.weight, 4), "objective": self.objective,
        }


@dataclass
class RegulatorSpec:
    """Регулятор-игрок. ``enabled=False`` (дефолт) → молчит, поведение ≈ текущему."""

    enabled: bool = False
    reg_dti_threshold: float = 1.5      # медиана DTI выше → ужесточение
    reg_riba_share: float = 0.6         # доля рибы выше → шариат-переключатель
    price_floor: Optional[float] = None  # антидемпинговый пол (динамически)
    theta_tighten_tau: float = 0.15     # на сколько ужесточается DTI при tightening
    subsidy_sigma: float = 0.10         # на сколько смягчается DTI при субсидии
    #: датированные экзогенные шоки из А4: {период: {"media": .., "rate": ..}}
    shock_schedule: Dict[int, Dict[str, float]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "reg_dti_threshold": self.reg_dti_threshold,
            "reg_riba_share": self.reg_riba_share,
            "price_floor": self.price_floor,
            "theta_tighten_tau": self.theta_tighten_tau,
            "subsidy_sigma": self.subsidy_sigma,
            "shock_schedule": {str(k): v for k, v in self.shock_schedule.items()},
        }


@dataclass
class MarketConfig:
    """Калибруемые параметры петель (аналог SOCIAL_WEIGHT в survey.py).

    Дефолты — мягкие стягивающие петли: гарантированная сходимость и
    консервативная реактивность (до накопления реальных фактов система не
    разгоняется нереалистично). Позже — обучаемый вектор (Фаза 3).

    Инвариант ``eta_trust < 1 - rho_sent``: доверие меняется МЕДЛЕННЕЕ
    настроения — разные постоянные времени дают немонотонную реальную форму
    (перегрев на позитиве, охлаждение при ценовой войне), которую одношаговая
    модель дать не может.
    """

    gamma: float = 1.2          # чувствительность логит-доли рынка к цене
    xi: float = 0.5             # сила эндогенного канала заменителей
    mu: float = 0.20            # вклад СМИ-настроения в a0_shift
    nu: float = 0.15            # вклад доверия в a0_shift
    rho_sent: float = 0.6       # инерция настроения (быстрая петля)
    kappa_sent: float = 1.5     # чувствительность настроения к приросту спроса
    eta_trust: float = 0.25     # скорость подстройки доверия (медленная петля)
    step: float = 0.5           # демпфирование best-response (устойчивость)
    eps_price: float = 1e-3     # порог сходимости по ценам
    eps_demand: float = 5e-3    # порог сходимости по спросу
    window: int = 4             # окно усреднения Чезаро при осцилляции
    total_reach: float = 1.0    # масштаб охвата рынка (для прибыли)

    def valid(self) -> bool:
        return self.eta_trust < (1.0 - self.rho_sent)

    def to_dict(self) -> Dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)


@dataclass
class EquilibriumResult:
    """Полный итог реактивного прогона (kладётся в Report.dynamics['equilibrium'])."""

    equilibrium_type: str                 # nash | cesaro_mean | monopoly | transient
    prices_star: List[float]
    sentiment_star: float
    trust_star: float
    regime_star: str
    iters_to_converge: int
    nash_gap: float
    stabilized: bool
    demand_traj: List[float]
    our_share_traj: List[float]
    price_path: List[List[float]]
    state_traj: List[Dict[str, Any]]
    peak_demand: float
    peak_period: int
    equilibrium_demand: float
    equilibrium_period: int
    static_demand: float                  # одношаговый yes_rate (снятое смещение)
    effect_breakdown: Dict[str, float]
    reg_events: List[Dict[str, Any]]
    firm_labels: List[str] = field(default_factory=list)  # ярлыки фирм, индексы = prices_star

    def to_dict(self) -> Dict[str, Any]:
        return {
            "equilibrium_type": self.equilibrium_type,
            "prices_star": [round(p, 4) for p in self.prices_star],
            "firm_labels": list(self.firm_labels),
            "sentiment_star": round(self.sentiment_star, 4),
            "trust_star": round(self.trust_star, 4),
            "regime_star": self.regime_star,
            "iters_to_converge": self.iters_to_converge,
            "nash_gap": round(self.nash_gap, 5),
            "stabilized": self.stabilized,
            "demand_traj": [round(x, 4) for x in self.demand_traj],
            "our_share_traj": [round(x, 4) for x in self.our_share_traj],
            "price_path": [[round(p, 4) for p in row] for row in self.price_path],
            "state_traj": self.state_traj,
            "peak_demand": round(self.peak_demand, 4),
            "peak_period": self.peak_period,
            "equilibrium_demand": round(self.equilibrium_demand, 4),
            "equilibrium_period": self.equilibrium_period,
            "static_demand": round(self.static_demand, 4),
            "network_delta": round(self.equilibrium_demand - self.static_demand, 4),
            "effect_breakdown": {k: round(v, 4)
                                 for k, v in self.effect_breakdown.items()},
            "reg_events": self.reg_events,
        }
