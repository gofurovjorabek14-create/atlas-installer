"""Оркестратор реактивной динамики рынка (Фаза 1) — единая точка входа.

Связывает игрово-динамическое ядро (:mod:`iki.engine.market_game`) со спросом
(``vector._components`` / ``build_arrays``) и социальной диффузией (общий
``dynamics._diffuse_step``). Главный цикл ``simulate_reactive`` гоняет T периодов:
на каждом периоде конкуренты отвечают best-response, СМИ/доверие эволюционируют,
регулятор срабатывает по порогам, а спрос считает ТОТ ЖЕ детерминированный
движок при обновлённом состоянии рынка. Горизонт даёт и переходный пик, и
равновесие после ответа конкурентов.

``simulate_dynamics`` НЕ трогается — соц-диффузия становится одной из петель.
Всё детерминированно (seed влияет только на граф, как и раньше), без LLM и сети.
При бедных данных ``firms_from_intake`` деградирует до монополии → поведение
близко к текущей одношаговой диффузии (реактив никогда не хуже статики).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ..models import AgentProfile, ProductSpec, Scenario
from .dynamics import DYNAMICS_PERIODS, _INERTIA, _diffuse_step
from .engine import decide_many
from .social import SocialGraph, build_graph
from .survey import CONVICTION_CAP, _susceptibility
from .vector import build_arrays, _components
from .market_game import (apply_regulator, best_response, market_share,
                          price_volatility, state_to_overrides, update_sentiment_trust,
                          converged)
from .market_models import (EquilibriumResult, FirmSpec, MarketConfig,
                            MarketState, RegulatorSpec)


# --------------------------------------------------------------------------
# Главный цикл
# --------------------------------------------------------------------------
def simulate_reactive(agents: Sequence[AgentProfile], base_scenario: Scenario,
                      product: ProductSpec, init_state: MarketState,
                      firms: List[FirmSpec], regulator: RegulatorSpec,
                      cfg: MarketConfig,
                      income_ref_map: Optional[Dict[str, float]] = None,
                      graph: Optional[SocialGraph] = None,
                      periods: int = DYNAMICS_PERIODS,
                      seed: int = 0,
                      book_overlay: Optional[Callable[..., float]] = None
                      ) -> EquilibriumResult:
    """Прогнать реактивную динамику до равновесия и вернуть полный итог.

    ``book_overlay`` (за флагом IKI_BRAIN, из :mod:`iki.brain.temporal`) — опциональный
    хук: каждый период возвращает ОГРАНИЧЕННЫЙ аддитив к ``a0_shift`` от книжной
    state-динамики (передаточные функции механизмов, раскручиваемые во времени).
    По умолчанию ``None`` → путь и арифметика байт-в-байт прежние (инвариант ТЗ)."""
    agents = list(agents)
    n = len(agents)
    p = product.to_engine_dict()
    base_scen = base_scenario.to_engine_dict()
    base_theta = p["theta_afford"]
    weights = np.array([f.weight for f in firms], dtype=float)
    trust0 = init_state.trust

    # массивы агентов строятся ОДИН РАЗ и переиспользуются все периоды
    A = build_arrays(agents, p, income_ref_map)
    if n == 0:
        return _empty_result(init_state, [f.label for f in firms])

    # граф связей для соц-диффузии (переиспользуется, если передан)
    if graph is None:
        graph = build_graph(agents, seed)
    src = np.asarray(graph.src, dtype=np.int64)
    dst = np.asarray(graph.dst, dtype=np.int64)
    w = np.asarray(graph.weight)
    den = np.zeros(n)
    np.add.at(den, src, w)
    susc_a = np.array([_susceptibility(a) for a in agents], dtype=float)

    # сигналы популяции для регулятора (фиксированы: население и платёж неизменны)
    median_dti, riba_share = _population_signals(A, base_scen, p)

    # статический одношаговый прогноз (без реактивности и соц-диффузии) —
    # эталон для измерения снятого смещения
    V_base = _components(A, base_scen, p)[-1]
    static_demand = float((V_base >= 0).mean())

    def demand_at(state: MarketState, dec_prev: np.ndarray,
                  prev_social: np.ndarray, a0_book: float = 0.0
                  ) -> Tuple[np.ndarray, np.ndarray, float, float]:
        ov = state_to_overrides(state, cfg, base_theta, trust0, weights)
        scen_t = dict(base_scen)
        scen_t["substitutes"] = ov["substitutes"]
        scen_t["a0_shift"] = ov["a0_shift"]
        if a0_book:                      # книжное давление на агентов (иначе — как было)
            scen_t["a0_shift"] = ov["a0_shift"] + a0_book
        scen_t["theta_afford_override"] = ov["theta_afford_override"]
        if ov.get("riba"):
            scen_t["riba"] = True
        V_t = _components(A, scen_t, p)[-1]
        atten = np.clip(1.0 - np.abs(V_t) / CONVICTION_CAP, 0.0, 1.0)
        social = _diffuse_step(src, dst, w, den, dec_prev, susc_a, atten,
                               prev_social, _INERTIA, n)
        dec = (V_t + social >= 0).astype(np.int64)
        return dec, social, float(dec.mean()), float(ov["_share0"])

    # -- период 0: спрос при начальном состоянии, БЕЗ соц-влияния ----------
    state = init_state
    ov0 = state_to_overrides(state, cfg, base_theta, trust0, weights)
    scen0 = {**base_scen, "substitutes": ov0["substitutes"],
             "a0_shift": ov0["a0_shift"],
             "theta_afford_override": ov0["theta_afford_override"]}
    if ov0.get("riba"):
        scen0["riba"] = True
    V0 = _components(A, scen0, p)[-1]
    dec_prev = (V0 >= 0).astype(np.int64)
    prev_social = np.zeros(n)
    demand_prev = float(dec_prev.mean())

    traj: List[float] = [demand_prev]
    our_share_traj: List[float] = [ov0["_share0"] * demand_prev]
    price_path: List[List[float]] = [list(state.prices)]
    state_traj: List[Dict[str, Any]] = [state.to_dict()]
    reg_events: List[Dict[str, Any]] = []
    converged_at = periods

    # -- периоды 1..T ------------------------------------------------------
    for t in range(1, periods + 1):
        # (1) конкуренты отвечают best-response (Гаусс–Зейдель, демпфирование)
        prices_t = list(state.prices)
        for k in range(len(firms)):
            if firms[k].is_ours:
                continue
            br = best_response(k, np.asarray(prices_t), firms, cfg, regulator)
            prices_t[k] = (1.0 - cfg.step) * prices_t[k] + cfg.step * br
        # наша цена фиксирована решением клиента
        prices_t[0] = init_state.prices[0]

        # (2) регулятор (пороги + гистерезис + датированные шоки)
        st_mid = MarketState(period=t, sentiment=state.sentiment,
                             trust=state.trust, prices=prices_t,
                             regime=state.regime, regime_params=state.regime_params,
                             reg_fired=state.reg_fired)
        st_reg, fired, shocks = apply_regulator(regulator, st_mid, median_dti,
                                                riba_share, t)

        # (3) спрос периода тем же движком при новом состоянии + соц-петля.
        #     Книжная state-динамика (если подключена) даёт ограниченный аддитив к
        #     a0_shift — «B давит на агентов» разворачивается во времени.
        a0_book = 0.0
        if book_overlay is not None:
            a0_book = float(book_overlay(t, st_reg, demand_prev))
        dec, social, demand_t, share0 = demand_at(st_reg, dec_prev, prev_social,
                                                  a0_book)

        # (4) переходы СМИ/доверия для следующего периода
        media_shock = float(shocks.get("media", 0.0))
        sent_next, trust_next = update_sentiment_trust(
            st_reg, demand_t, demand_prev, price_volatility(prices_t),
            media_shock, cfg)

        # запись телеметрии периода
        traj.append(demand_t)
        our_share_traj.append(share0 * demand_t)
        price_path.append(list(prices_t))
        state_traj.append(st_reg.to_dict())
        if fired:
            reg_events.append({"period": t, "fired": sorted(st_reg.reg_fired),
                               "shocks": shocks})

        # сходимость (правила стабильны И цены/спрос устоялись)
        prev_state_for_conv = MarketState(
            period=t - 1, sentiment=state.sentiment, trust=state.trust,
            prices=state.prices, regime=state.regime,
            regime_params=state.regime_params, reg_fired=state.reg_fired)
        cur_state_for_conv = MarketState(
            period=t, sentiment=sent_next, trust=trust_next, prices=prices_t,
            regime=st_reg.regime, regime_params=st_reg.regime_params,
            reg_fired=st_reg.reg_fired)
        if converged_at == periods and converged(
                prev_state_for_conv, cur_state_for_conv, demand_prev, demand_t,
                fired, cfg):
            converged_at = t

        # переход к следующему периоду
        state = cur_state_for_conv
        dec_prev, prev_social, demand_prev = dec, social, demand_t

    return _finalize(traj, our_share_traj, price_path, state_traj, reg_events,
                     firms, regulator, cfg, converged_at, periods,
                     static_demand, state)


# --------------------------------------------------------------------------
# Сборка равновесия
# --------------------------------------------------------------------------
def _finalize(traj, our_share_traj, price_path, state_traj, reg_events, firms,
              regulator, cfg, converged_at, periods, static_demand,
              final_state) -> EquilibriumResult:
    peak_demand = max(traj)
    peak_period = traj.index(peak_demand)
    final_prices = price_path[-1]
    nash_gap = _nash_gap(final_prices, firms, cfg, regulator)
    grid_res = _grid_resolution(firms)

    if converged_at < periods:
        equilibrium_period = converged_at
        equilibrium_demand = traj[converged_at]
        stabilized = True
        equilibrium_type = "nash" if nash_gap <= grid_res + 1e-9 else "cesaro_mean"
    else:
        window = min(cfg.window, len(traj))
        tail = traj[-window:]
        equilibrium_demand = float(np.mean(tail))
        equilibrium_period = periods
        stabilized = bool(np.std(tail) < cfg.eps_demand)
        equilibrium_type = "cesaro_mean" if stabilized else "transient"

    if len([f for f in firms if not f.is_ours]) == 0 and not regulator.enabled:
        equilibrium_type = "monopoly"  # честная деградация к диффузии

    effect_breakdown = {
        "static": round(static_demand, 4),
        "initial_reactive": round(traj[0] - static_demand, 4),
        "equilibrium_shift": round(equilibrium_demand - traj[0], 4),
        "total": round(equilibrium_demand - static_demand, 4),
    }
    return EquilibriumResult(
        equilibrium_type=equilibrium_type, prices_star=list(final_prices),
        sentiment_star=final_state.sentiment, trust_star=final_state.trust,
        regime_star=final_state.regime, iters_to_converge=converged_at,
        nash_gap=nash_gap, stabilized=stabilized, demand_traj=traj,
        our_share_traj=our_share_traj, price_path=price_path,
        state_traj=state_traj, peak_demand=peak_demand, peak_period=peak_period,
        equilibrium_demand=equilibrium_demand,
        equilibrium_period=equilibrium_period, static_demand=static_demand,
        effect_breakdown=effect_breakdown, reg_events=reg_events,
        firm_labels=[f.label for f in firms])


def _empty_result(state: MarketState,
                  firm_labels: Optional[List[str]] = None) -> EquilibriumResult:
    return EquilibriumResult(
        equilibrium_type="monopoly", prices_star=list(state.prices),
        sentiment_star=state.sentiment, trust_star=state.trust,
        regime_star=state.regime, iters_to_converge=0, nash_gap=0.0,
        stabilized=True, demand_traj=[0.0], our_share_traj=[0.0],
        price_path=[list(state.prices)], state_traj=[state.to_dict()],
        peak_demand=0.0, peak_period=0, equilibrium_demand=0.0,
        equilibrium_period=0, static_demand=0.0, effect_breakdown={},
        reg_events=[], firm_labels=list(firm_labels or []))


def _nash_gap(prices: List[float], firms: List[FirmSpec], cfg: MarketConfig,
              reg: RegulatorSpec) -> float:
    """Макс. отклонение цены конкурента от его best-response при p* — мера Нэша."""
    gap = 0.0
    arr = np.asarray(prices, dtype=float)
    for k, f in enumerate(firms):
        if f.is_ours:
            continue
        br = best_response(k, arr, firms, cfg, reg)
        gap = max(gap, abs(br - prices[k]))
    return round(gap, 5)


def _grid_resolution(firms: List[FirmSpec]) -> float:
    res = 0.0
    for f in firms:
        if not f.is_ours and len(f.grid) > 1:
            steps = [abs(f.grid[i + 1] - f.grid[i]) for i in range(len(f.grid) - 1)]
            res = max(res, max(steps))
    return res or 1e-3


def _population_signals(A: Dict, base_scen: Dict, p: Dict) -> Tuple[float, float]:
    """Медиана DTI и доля процентно-чувствительных — входы регулятора.

    Фиксированы на прогон (население и платёж неизменны), считаются векторно.
    """
    income = A["income"]
    equiv = 1.0 + 0.5 * np.maximum(A["adults"] - 1.0, 0.0) + 0.3 * A["children"]
    disp = income / equiv
    pay = base_scen.get("payment", 0.0)
    dti = np.where(disp > 0, pay / disp, 0.0)
    median_dti = float(np.median(dti))
    riba_share = float(A["muslim"].mean()) if p["family"] == "credit" else 0.0
    return median_dti, riba_share


# --------------------------------------------------------------------------
# Сборка игроков из данных интейка (А4) с деградацией до монополии
# --------------------------------------------------------------------------
_GRID_N = 15
#: архетипы конкурентов: (роль, cost, weight, objective, сдвиг цены от рынка, grid_lo, grid_hi)
_ARCHETYPES = [
    ("Дискаунтер",    0.45, 0.75, "share",  -0.10, 0.78, 1.10),  # дешевле, борется за долю
    ("Премиум-бренд", 0.70, 1.40, "profit", +0.12, 1.00, 1.35),  # дорогой сильный бренд, макс. прибыль
    ("Середняк",      0.60, 1.00, "profit",  0.00, 0.85, 1.20),  # около рынка
]


def _grid(lo: float, hi: float) -> Tuple[float, ...]:
    return tuple(round(x, 4) for x in np.linspace(lo, hi, _GRID_N))


def _fnum(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _inum(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def synthesize_competitors(comp_price: float, n: int) -> List[FirmSpec]:
    """``n`` гетерогенных конкурентов вокруг средней рыночной цены — детерминированно.

    Циклически по архетипам: дискаунтер (низкая себестоимость, цель — доля),
    премиум-бренд (дорогой, сильный бренд, максимизирует прибыль), середняк.
    Так реактивная игра становится настоящей олигополией: дискаунтер давит ценой,
    премиум держит наценку — равновесие с реальным разбросом цен и долей.
    """
    out: List[FirmSpec] = []
    n = max(1, int(n))
    for i in range(n):
        role, cost, weight, obj, off, glo, ghi = _ARCHETYPES[i % len(_ARCHETYPES)]
        price0 = float(np.clip(comp_price + off, glo, ghi))
        label = role if n <= len(_ARCHETYPES) else f"{role} {i // len(_ARCHETYPES) + 1}"
        out.append(FirmSpec(firm_id=f"rival{i}", label=label, is_ours=False,
                            price0=round(price0, 4), cost=cost,
                            grid=_grid(glo, ghi), weight=weight, objective=obj))
    return out


def real_competitors_as_dicts(entries: List[Tuple[str, str, float]],
                              comp_price: float) -> List[Dict[str, Any]]:
    """Реально отслеживаемые/обнаруженные конкуренты (``iki.competitors``) →
    формат ``market.competitors`` для :func:`build_competitors`.

    ``entries`` — ``(competitor_id, name, intensity)``, где ``intensity`` —
    число реальных сигналов о конкуренте (упоминания в новостях + структурные
    изменения его публичной страницы, см. ``iki.competitors.recent_signals``).
    Честная граница: платформа не знает РЕАЛЬНУЮ себестоимость/цель/цену
    конкурента из открытых сигналов — роль/себестоимость/цель/диапазон цены
    остаются модельным архетипом, как у ``synthesize_competitors`` (только
    для разнообразия игры, не как утверждение о реальном конкуренте). Но
    ИМЯ и ВЕС (насколько агрессивно конкурент участвует в игре) — реальные:
    вес считается ТОЛЬКО от интенсивности сигналов (не от архетипа — иначе
    конкурент с большим числом сигналов мог бы получить архетип с меньшим
    базовым весом и парадоксально выйти слабее менее заметного конкурента),
    поэтому больше реальных сигналов => монотонно больше вес => сильнее
    давит в равновесии, вместо того чтобы разведка оставалась отдельной, не
    влияющей сводкой. ``entries`` ожидается отсортированным по убыванию
    интенсивности вызывающим (см. ``autoscan.real_competitor_firms``)."""
    out: List[Dict[str, Any]] = []
    for i, (cid, name, intensity) in enumerate(entries):
        role, cost, _base_weight, obj, off, glo, ghi = _ARCHETYPES[i % len(_ARCHETYPES)]
        weight = 1.0 + min(max(intensity, 0.0), 5.0) * 0.15   # вес -- чисто от реальной интенсивности
        price0 = round(float(np.clip(comp_price + off, glo, ghi)), 4)
        out.append({"firm_id": cid or f"rival{i}", "label": name or role,
                    "rate_rel": price0, "cost": cost,
                    "weight": round(weight, 4), "objective": obj})
    return out


def build_competitors(numeric: Dict[str, Any], comp_price: float) -> List[FirmSpec]:
    """Конкуренты из интейка: явный список → N синтезированных → один.

    Обратная совместимость: без сигналов структуры рынка (``market.competitors``
    или ``market.n_competitors``) — прежняя дуополия с одним однородным конкурентом,
    выдача байт-в-байт как раньше.
    """
    comps = numeric.get("market.competitors")
    if isinstance(comps, list) and comps:
        out: List[FirmSpec] = []
        for i, c in enumerate(comps):
            c = c if isinstance(c, dict) else {}
            rr = _fnum(c.get("rate_rel", comp_price), comp_price)
            glo, ghi = round(min(0.85, rr * 0.85), 4), round(max(1.20, rr * 1.2), 4)
            out.append(FirmSpec(
                firm_id=str(c.get("firm_id", f"rival{i}")),
                label=str(c.get("label", f"Конкурент {i + 1}")), is_ours=False,
                price0=round(rr, 4), cost=_fnum(c.get("cost", 0.6), 0.6),
                grid=_grid(glo, ghi), weight=_fnum(c.get("weight", 1.0), 1.0),
                objective=str(c.get("objective", "profit"))))
        return out
    n = _inum(numeric.get("market.n_competitors", 1), 1)
    if n >= 2:
        return synthesize_competitors(comp_price, n)
    return [FirmSpec(firm_id="rival", label="Конкурент рынка", is_ours=False,
                    price0=comp_price, cost=0.6, grid=_grid(0.85, 1.20), weight=1.0)]


def firms_from_intake(machine_numeric: Dict[str, float], materials: Any,
                      product: ProductSpec, base_scenario: Scenario,
                      cfg: MarketConfig, reactive_on: bool = True
                      ) -> Tuple[MarketState, List[FirmSpec], RegulatorSpec]:
    """Собрать (начальное состояние, игроков, регулятора) из данных А4.

    Детерминированно и офлайн. Наша относительная цена = 1 + ход клиента
    (``price_change``); конкурент стартует с 1.0 и отвечает. При отсутствии
    данных о конкурентах — монополия (только наш продукт) и регулятор выключен,
    поведение близко к текущей одношаговой диффузии.
    """
    numeric = machine_numeric or {}
    dp = float(getattr(base_scenario, "price_change", 0.0) or 0.0)
    our_price = 1.0 + dp

    our = FirmSpec(firm_id="ours", label="Наш продукт", is_ours=True,
                   price0=our_price, cost=0.6, grid=(our_price,), weight=1.0)
    firms: List[FirmSpec] = [our]

    if reactive_on:
        # конкурентная ставка из сети либо дефолт = базовая (наша до хода)
        comp_price = float(numeric.get("market.competitor_rate_rel", 1.0))
        firms.extend(build_competitors(numeric, comp_price))

    sentiment0 = float(np.clip(numeric.get("media.sentiment", 0.0), -1.0, 1.0))
    trust0 = float(np.clip(numeric.get("market.trust", 0.5), 0.0, 1.0))
    state = MarketState(period=0, sentiment=sentiment0, trust=trust0,
                        prices=[f.price0 for f in firms])

    regulator = market_params_from_intake(numeric, product, reactive_on and len(firms) > 1)
    return state, firms, regulator


def market_params_from_intake(numeric: Dict[str, float], product: ProductSpec,
                              enable: bool) -> RegulatorSpec:
    """Вывести параметры регулятора из макро-данных А4 (детерминированное правило).

    Пороги и постоянные времени — не магические числа: инфляция и ставка ЦБ
    формируют консервативные значения; при пробелах — мягкие дефолты.
    """
    if not enable:
        return RegulatorSpec(enabled=False)
    inflation = float(numeric.get("central_bank.inflation_rate", 0.09))
    # выше инфляция → регулятор строже к долговой нагрузке (ниже порог DTI)
    reg_dti = float(np.clip(1.6 - 1.5 * (inflation - 0.05), 1.0, 1.8))
    tighten = float(np.clip(0.10 + 0.8 * (inflation - 0.05), 0.05, 0.30))
    shocks: Dict[int, Dict[str, float]] = {}
    if numeric.get("regulation.subsidy_flag"):
        period = int(numeric.get("regulation.period", 3))
        shocks[period] = {"regime": 1.0}
    return RegulatorSpec(enabled=True, reg_dti_threshold=reg_dti,
                         theta_tighten_tau=tighten, price_floor=None,
                         shock_schedule=shocks)


# --------------------------------------------------------------------------
# Проекция в старый формат динамики + кадры для графа процесса
# --------------------------------------------------------------------------
def project_to_dynamics_dict(eq: EquilibriumResult) -> Dict[str, Any]:
    """Спроецировать равновесие в старые ключи Report.dynamics (совместимость)."""
    return {
        "periods": max(len(eq.demand_traj) - 1, 0),
        "trajectory": [round(x, 4) for x in eq.demand_traj],
        "initial_yes": round(eq.static_demand, 4),
        "final_yes": round(eq.equilibrium_demand, 4),
        "peak_yes": round(eq.peak_demand, 4),
        "network_delta": round(eq.equilibrium_demand - eq.static_demand, 4),
        "converged_at": eq.equilibrium_period,
        "flips_total": 0,
        "equilibrium": eq.to_dict(),
    }


def reactive_period_scenarios(base_scenario: Scenario, eq: EquilibriumResult,
                              cfg: MarketConfig, firms: List[FirmSpec],
                              trust0: float, product: ProductSpec,
                              max_frames: int = 5
                              ) -> List[Tuple[str, Scenario]]:
    """Сценарии-срезы нескольких периодов для кадров графа процесса.

    Реконструирует overrides из ``state_traj`` и возвращает (метка, Scenario)
    для равномерно выбранных периодов — pipeline строит из них agent_frames
    существующей машинерией, и реактивная динамика становится видимой в графе.
    """
    weights = np.array([f.weight for f in firms], dtype=float)
    base_theta = product.to_engine_dict()["theta_afford"]
    states = eq.state_traj
    if not states:
        return []
    idxs = _spread_indices(len(states), max_frames)
    out: List[Tuple[str, Scenario]] = []
    for i in idxs:
        s = states[i]
        st = MarketState(period=s["period"], sentiment=s["sentiment"],
                         trust=s["trust"], prices=s["prices"], regime=s["regime"],
                         regime_params=s.get("regime_params", {}),
                         reg_fired=frozenset(s.get("reg_fired", [])))
        ov = state_to_overrides(st, cfg, base_theta, trust0, weights)
        scen = replace(base_scenario, substitutes=float(ov["substitutes"]),
                       a0_shift=float(ov["a0_shift"]),
                       theta_afford_override=ov["theta_afford_override"])
        label = f"Период {s['period']}: рынок реагирует"
        if i == idxs[-1]:
            label = f"Равновесие ({eq.equilibrium_type}): после ответа конкурентов"
        out.append((label, scen))
    return out


def _spread_indices(length: int, k: int) -> List[int]:
    if k <= 1:
        return [length - 1] if length > 0 else []   # один кадр — равновесие
    if length <= k:
        return list(range(length))
    step = (length - 1) / (k - 1)
    return sorted({int(round(i * step)) for i in range(k)})
