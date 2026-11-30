"""Игрово-динамическое ядро реактивного рынка (Фаза 1) — чистая арифметика.

Здесь живут отдельные, изолированно тестируемые петли реактивной модели; их
связывает в единый цикл :mod:`iki.engine.reactive`. Никакого LLM и сети —
только numpy-арифметика поверх векторного движка спроса (``vector._components``).

Петли (engine-spec 8+):

* **логит-доля рынка** ``market_share`` — доли K фирм при их ценах;
* **best-response** ``best_response`` — конкурент выбирает цену argmax-прибыли по
  дискретной сетке (детерминированно, tie-break на меньший индекс);
* **переходы СМИ/доверия** ``update_sentiment_trust`` — две петли с разными
  постоянными времени (быстрое настроение, медленное доверие);
* **регулятор** ``apply_regulator`` — пороги с гистерезисом (демпинг-пол, DTI,
  риба-переключатель) + датированные шоки;
* **мост состояние→движок** ``state_to_overrides`` — превращает состояние рынка
  в модификаторы существующих сценарных каналов, НЕ трогая формулу движка;
* **критерий сходимости** ``converged``.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

import numpy as np

from .market_models import FirmSpec, MarketConfig, MarketState, RegulatorSpec


def market_share(prices: np.ndarray, weights: np.ndarray,
                 gamma: float) -> np.ndarray:
    """Мультиномиальная логит-доля рынка: w_k·exp(-γ·p_k) / Σ_j w_j·exp(-γ·p_j).

    Чистая numpy, O(K). Дешевле прогона агентов — конкурентный спрос не требует
    индивидуальных решений. Численно устойчива (вычитание максимума экспоненты).
    """
    z = -gamma * np.asarray(prices, dtype=float)
    z = z - z.max()                       # устойчивость экспоненты
    w = np.asarray(weights, dtype=float)
    ex = w * np.exp(z)
    s = ex.sum()
    if s <= 0:
        return np.full(len(prices), 1.0 / max(len(prices), 1))
    return ex / s


def best_response(firm_idx: int, prices: np.ndarray, firms: List[FirmSpec],
                  cfg: MarketConfig, reg: RegulatorSpec) -> float:
    """Оптимальная цена конкурента k по сетке (argmax прибыли, tie→меньший индекс).

    Наш продукт (``is_ours=True``) не оптимизируется — его цена задана решением
    клиента. Сетка обрезается снизу антидемпинговым полом регулятора, если он
    введён. Прибыль Π_k = (p − c_k)·share_k·total_reach.
    """
    firm = firms[firm_idx]
    if firm.is_ours:
        return float(prices[firm_idx])

    weights = np.array([f.weight for f in firms], dtype=float)
    floor = reg.price_floor if (reg.enabled and reg.price_floor is not None) else None
    cand = prices.astype(float).copy()

    best_price = float(prices[firm_idx])
    best_obj = -np.inf
    for p in firm.grid:                    # порядок сетки фиксирован → детерминизм
        if floor is not None and p < floor:
            continue                        # антидемпинговый пол
        cand[firm_idx] = p
        shares = market_share(cand, weights, cfg.gamma)
        share_k = float(shares[firm_idx])
        if firm.objective == "share":
            obj = share_k
        elif firm.objective == "volume":
            obj = share_k * cfg.total_reach
        else:                               # profit (по умолчанию)
            obj = (p - firm.cost) * share_k * cfg.total_reach
        if obj > best_obj:                  # строго больше → на равенстве держим меньший индекс
            best_obj = obj
            best_price = float(p)
    return best_price


def update_sentiment_trust(state: MarketState, demand_now: float,
                           demand_prev: float, price_vol: float,
                           media_shock: float, cfg: MarketConfig
                           ) -> Tuple[float, float]:
    """Переходы двух петель с разными постоянными времени.

    * настроение (быстрая, усиливающая): растёт с приростом спроса + экзо-шок СМИ;
    * доверие (медленная, стабилизирующая): тянется к 1−волатильность_цен.
    Обе детерминированны, без сэмплирования.
    """
    sentiment = (cfg.rho_sent * state.sentiment
                 + (1.0 - cfg.rho_sent)
                 * np.tanh(cfg.kappa_sent * (demand_now - demand_prev))
                 + media_shock)
    sentiment = float(np.clip(sentiment, -1.0, 1.0))
    target_trust = float(np.clip(1.0 - price_vol, 0.0, 1.0))
    trust = state.trust + cfg.eta_trust * (target_trust - state.trust)
    trust = float(np.clip(trust, 0.0, 1.0))
    return sentiment, trust


def apply_regulator(reg: RegulatorSpec, state: MarketState, median_dti: float,
                    riba_share: float, t: int
                    ) -> Tuple[MarketState, bool, Dict[str, float]]:
    """Регулятор-игрок: пороги с гистерезисом + датированные шоки периода t.

    Возвращает (новое состояние, сработал_ли_НОВЫЙ_триггер, шоки_периода).
    Гистерезис (``reg_fired``) не даёт триггеру дребезжать: сработав раз, режим
    держится — правила стабильны, что и позволяет объявлять сходимость.
    """
    shocks = dict(reg.shock_schedule.get(t, {})) if reg.enabled else {}
    if not reg.enabled:
        return state, False, shocks

    fired = set(state.reg_fired)
    regime = state.regime
    params = dict(state.regime_params)
    price_floor_now = reg.price_floor
    newly = False

    # антидемпинговый пол: цена ниже пола → фиксируем пол (гистерезис)
    if (reg.price_floor is not None
            and min(state.prices) < reg.price_floor and "dumping" not in fired):
        fired.add("dumping")
        newly = True

    # ужесточение DTI при перегреве долговой нагрузки
    if median_dti > reg.reg_dti_threshold and "dti" not in fired:
        fired.add("dti")
        regime = "tightening"
        params["theta_tau"] = reg.theta_tighten_tau
        newly = True

    # риба-переключатель при высокой доле процентных структур
    if riba_share > reg.reg_riba_share and "riba" not in fired:
        fired.add("riba")
        params["riba_forced"] = 1.0
        newly = True

    # датированный экзогенный шок-акт (напр. субсидия): разовое событие
    if "regime" in shocks and "shock@%d" % t not in fired:
        sr = shocks["regime"]
        if sr > 0:                          # субсидия
            regime = "subsidy"
            params["subsidy_sigma"] = reg.subsidy_sigma
            fired.add("shock@%d" % t)
            newly = True

    new_state = MarketState(
        period=state.period, sentiment=state.sentiment, trust=state.trust,
        prices=list(state.prices), regime=regime, regime_params=params,
        reg_fired=frozenset(fired))
    if price_floor_now is not None:
        # пол не меняет состояние-число, он влияет на сетку BR (читается там)
        pass
    return new_state, newly, shocks


def state_to_overrides(state: MarketState, cfg: MarketConfig, base_theta: float,
                       trust0: float, weights: np.ndarray) -> Dict[str, object]:
    """Мост игра→движок: состояние периода → модификаторы сценарных каналов.

    Отображение (1) engine-spec: НЕ меняет формулу ``_components``, а лишь
    подставляет ей значения существующих каналов (``substitutes``, ``a0_shift``,
    ``theta_afford_override``, ``riba``). Ядро движка остаётся нетронутым.
    """
    prices = np.asarray(state.prices, dtype=float)
    shares = market_share(prices, weights, cfg.gamma)
    share0 = float(shares[0])
    # эндогенная доступность заменителей: сильнее конкуренты → выше замена
    substitutes = float(np.clip(1.0 + cfg.xi * (1.0 - share0), 0.5, 1.5))
    # сдвиг базовой склонности от СМИ и доверия
    a0_shift = cfg.mu * state.sentiment + cfg.nu * (state.trust - trust0)

    theta_override = None
    if state.regime == "tightening":
        # theta_afford — ПОТОЛОК допустимой долговой нагрузки (барьер штрафует
        # при pay/disp > theta). Ужесточение регулятора = СТРОЖЕ = НИЖЕ потолок
        # → барьер срабатывает чаще → спрос падает.
        tau = state.regime_params.get("theta_tau", 0.15)
        theta_override = max(base_theta * (1.0 - tau), 0.01)
    elif state.regime == "subsidy":
        # субсидия = мягче = ВЫШЕ потолок → барьер реже → спрос растёт.
        sigma = state.regime_params.get("subsidy_sigma", 0.10)
        theta_override = base_theta + sigma

    overrides: Dict[str, object] = {
        "substitutes": substitutes,
        "a0_shift": float(a0_shift),
        "theta_afford_override": theta_override,
        "_share0": share0,           # служебно для отчёта (доля рынка нашего)
    }
    if state.regime_params.get("riba_forced"):
        overrides["riba"] = True     # регуляторное усиление комплаенс-салиентности
    return overrides


def price_volatility(prices: List[float]) -> float:
    """Разброс цен фирм — вход стабилизирующей петли доверия."""
    if len(prices) < 2:
        return 0.0
    return float(np.std(np.asarray(prices, dtype=float)))


def converged(prev: MarketState, new: MarketState, d_prev: float, d_new: float,
              reg_fired_this_step: bool, cfg: MarketConfig) -> bool:
    """Сходимость: цены и спрос стабильны И регулятор не срабатывал на шаге."""
    if reg_fired_this_step:
        return False
    dprice = max(abs(a - b) for a, b in zip(new.prices, prev.prices)) \
        if prev.prices else 0.0
    return dprice < cfg.eps_price and abs(d_new - d_prev) < cfg.eps_demand
