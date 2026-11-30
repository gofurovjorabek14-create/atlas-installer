# -*- coding: utf-8 -*-
"""HTTP-маршруты стратегического слоя. Один вход из ядра — одна ленивая строка.

Ядро (``iki/api/server.py``) не знает ни одного модуля этого слоя: оно вызывает
:func:`handle` и получает либо ответ, либо ``None`` — «маршрут не мой». Такой
вид припайки сохраняет инвариант направления зависимостей и позволяет снять
слой целиком, не трогая сервер.

Каждый маршрут за своим флагом. Флаг выключен → 404 с внятной причиной, а не
пустой ответ и не молчаливая заглушка: «выключено» и «сломано» должны выглядеть
по-разному.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .. import config
from ..просрочка import ПЛОХОЙ_ОТ_ДНЕЙ as _ПЛОХОЙ_ОТ_ДНЕЙ

#: маршруты слоя. Ядро печатает их в справке, если спросит.
ROUTES = (
    ("GET", "/api/strategic/status", "состояние слоя: какие контуры включены"),
    ("GET", "/api/strategic/triggers", "текущие триггеры риска и их состояние"),
    ("POST", "/api/strategic/evaluate", "оценить ходы против конкурента"),
    ("POST", "/api/strategic/market", "равновесие рынка N игроков + коалиции"),
    ("POST", "/api/strategic/distress", "индекс сжатия конкурента по наблюдениям"),
    ("POST", "/api/strategic/scoring", "ПДН с теневым доходом и латентным долгом"),
    ("POST", "/api/strategic/regstress", "прогон регуляторной нормы по портфелю"),
    ("POST", "/api/strategic/mandate", "проверка решения против мандата"),
    ("GET", "/api/strategic/accuracy", "точность стратегических прогнозов"),
    ("POST", "/api/strategic/mfi/portfolio", "разбор портфеля МФО: винтажи, поведение, флаги"),
    ("POST", "/api/strategic/mfi/backtest", "исторический бэктест — пары прогноз↔факт"),
    ("GET", "/api/strategic/mfi/chain", "целостность леджера прогнозов"),
    ("POST", "/api/strategic/mfi/analyse", "сквозной разбор портфеля до прогноза"),
    ("GET", "/api/strategic/scoreboard", "итоги периода из журналов"),
    ("GET", "/api/strategic/watchlist", "за кем следим, что накоплено, что видно"),
)


#: Названия контуров в ИМЕНИТЕЛЬНОМ падеже — для фразы «… не включён».
#: Раньше сюда приходили обрывки («наблюдения», «ground truth», «доменный
#: слой МФО»), и получалось «наблюдения выключен»: множественное число с
#: единственным глаголом, прямо на экране. Фраза строится так, чтобы падежа
#: от переменного имени не требовалось ВООБЩЕ — то самое правило, которым на
#: этом проекте снято уже четыре таких дефекта подряд.
def _off(name: str, flag: str) -> Tuple[Dict[str, Any], int]:
    """Отказ выключенного контура — на языке владельца, а не переменной среды.

    ДЕФЕКТ. На экране «За кем следим» стояло: «наблюдения выключен
    (IKI_GROUNDTRUTH)». Два дефекта в четырёх словах: имя переменной среды,
    которое правило 5 запрещает поимённо, и рассогласование по числу.

    ПОЧЕМУ ЭТО ДОЖИЛО ДО СЕГОДНЯ. Общий помощник для таких отказов в платформе
    ЕСТЬ — `server.Handler._выключено`, — и сторож
    `tests/test_vyklyucheno_ponyatno.py::test_ни_один_отказ_не_остался_техническим`
    его стережёт. Но сторож читал ОДИН файл, `server.py`, а этот отказ живёт
    в другом. Сторож, смотрящий в одно место из двух, защищает половину.

    ПОЧЕМУ ЗДЕСЬ НЕ НАЗЫВАЕТСЯ МЕСТО ВКЛЮЧЕНИЯ. `ГДЕ_ВКЛЮЧИТЬ` в server.py
    ни одного из этих флагов не знает и подставил бы умолчание
    «Администрирование → Настройки» — раздела с таким именем в кабинете нет
    (замер: ноль совпадений в app_atlas.html). Отправить человека туда, чего
    он не найдёт, хуже, чем не отправлять никуда: он решит, что раздел сломан.
    Поэтому сказано то, что верно наверняка.
    """
    подпись = str(name or "контур").strip().rstrip(".")
    return {
        "error": ("Раздел «%s» на этой установке не включён. Это не поломка: "
                  "часть контуров поставляется выключенными, и включает их "
                  "тот, кто ставил платформу." % подпись),
        # Для поддержки — отдельными полями, машиночитаемо: инженер ничего не
        # теряет, а в строку для человека переключатель не попадает.
        "выключено": подпись,
        "флаг": flag,
    }, 404


def _status() -> Tuple[Dict[str, Any], int]:
    return {"wargame": config.wargame_default(),
            "groundtruth": config.groundtruth_default(),
            "ffc": config.ffc_default(),
            "mandate": config.mandate_default(),
            "mfi": config.mfi_default(),
            "strategic": config.strategic_default(),
            "osint": config.osint_default(),
            "routes": [{"method": m, "path": p, "what": w} for m, p, w in ROUTES]}, 200


def _firms_from(payload: Dict[str, Any]):
    """Собрать фирмы из тела запроса. Сетка цен генерируется, если не задана."""
    from ..engine.market_models import FirmSpec
    out = []
    for i, f in enumerate(payload.get("firms") or []):
        grid = tuple(float(x) for x in (f.get("grid") or ()))
        if not grid:
            lo, hi = float(f.get("grid_lo", 0.8)), float(f.get("grid_hi", 1.2))
            grid = tuple(lo + (hi - lo) * k / 16.0 for k in range(17))
        out.append(FirmSpec(firm_id=str(f.get("firm_id", "f%d" % i)),
                            label=str(f.get("label", "")),
                            is_ours=bool(f.get("is_ours", i == 0)),
                            price0=float(f.get("price0", 1.0)),
                            cost=float(f.get("cost", 0.85)), grid=grid,
                            weight=float(f.get("weight", 1.0)),
                            objective=str(f.get("objective", "profit"))))
    return out


def _cfg_from(payload: Dict[str, Any]):
    from ..engine.market_models import MarketConfig, RegulatorSpec
    c = payload.get("cfg") or {}
    cfg = MarketConfig(gamma=float(c.get("gamma", 1.2)),
                       total_reach=float(c.get("total_reach", 1.0)))
    return cfg, RegulatorSpec()


def _evaluate(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.wargame_default():
        return _off("разбор ходов конкурентов", "IKI_WARGAME")
    from ..wargame import Move, RivalBelief, rank_moves
    firms = _firms_from(payload)
    if len(firms) < 2:
        return {"error": "нужно минимум две фирмы"}, 400
    cfg, reg = _cfg_from(payload)
    b = payload.get("belief") or {}
    # тип не передан — берётся честное незнание (равномерный апостериор),
    # а не молчаливое допущение о характере конкурента
    probs = {k: float(v) for k, v in (b.get("type_probs") or {}).items()}
    base = RivalBelief.unknown(str(b.get("rival_id", firms[1].firm_id)))
    belief = RivalBelief(rival_id=base.rival_id,
                         cost_lo=float(b.get("cost_lo", firms[1].cost)),
                         cost_hi=float(b.get("cost_hi", firms[1].cost)),
                         type_probs=probs or dict(base.type_probs),
                         evidence_ids=tuple(b.get("evidence_ids") or ())
                         ).normalized()
    moves = [Move(kind=str(m.get("kind", "speed")),
                  magnitude=float(m.get("magnitude", 0.0)),
                  segment=str(m.get("segment", "all")),
                  cost_to_us=float(m.get("cost_to_us", 0.0)),
                  reversible_within_days=int(m.get("reversible_within_days", 30)))
             for m in (payload.get("moves") or [])]
    if not moves:
        return {"error": "список ходов пуст"}, 400
    evals = rank_moves(moves, firms=firms, cfg=cfg, reg=reg,
                       our_idx=int(payload.get("our_idx", 0)),
                       rival_idx=int(payload.get("rival_idx", 1)),
                       belief=belief)
    return {"evaluations": [e.to_dict() for e in evals]}, 200


def _market(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.wargame_default():
        return _off("разбор ходов конкурентов", "IKI_WARGAME")
    from ..wargame.multiplayer import play_market
    firms = _firms_from(payload)
    if len(firms) < 2:
        return {"error": "нужно минимум две фирмы"}, 400
    cfg, reg = _cfg_from(payload)
    res = play_market(firms, cfg, reg, our_idx=int(payload.get("our_idx", 0)),
                      check_coalitions=bool(payload.get("coalitions", True)))
    return res.to_dict(), 200


def _distress(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.groundtruth_default():
        return _off("сбор наблюдений о заёмщиках", "IKI_GROUNDTRUTH")
    from ..groundtruth import (CHANNELS, Method, Observation, distress_index,
                               to_series)
    obs: List[Any] = []
    for r in (payload.get("observations") or []):
        try:
            obs.append(Observation(subject_id=str(r["subject_id"]),
                                   channel=str(r["channel"]),
                                   method=Method(str(r["method"])),
                                   observed_at=float(r["observed_at"]),
                                   value=float(r["value"]),
                                   source_url=str(r.get("source_url", ""))))
        except Exception as e:
            return {"error": "наблюдение отклонено: %s" % e}, 400
    subject = str(payload.get("subject_id", ""))
    series = {ch: to_series(obs, subject, ch) for ch in CHANNELS}
    idx = distress_index(series, n_episodes=int(payload.get("n_episodes", 0)),
                         echo_channels=tuple(payload.get("echo_channels") or ()))
    return idx.to_dict(), 200


def _scoring(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.groundtruth_default():
        return _off("сбор наблюдений о заёмщиках", "IKI_GROUNDTRUTH")
    from ..groundtruth import BehaviorFeatures, dsti, estimate_latent_debt
    from ..groundtruth.shadow import PaymentBehavior, estimate_income
    b = payload.get("behavior") or {}
    beh = BehaviorFeatures(months_observed=int(b.get("months_observed", 0)),
                           split_ratio=b.get("split_ratio"),
                           min_pay_switch=b.get("min_pay_switch"),
                           lag_from_inflow=b.get("lag_from_inflow"))
    latent = estimate_latent_debt(beh, float(payload.get("prior_mean", 0.25)),
                                  float(payload.get("prior_sd", 0.10)))
    inc = estimate_income(declared=float(payload.get("declared_income", 0.0)),
                          employment=str(payload.get("employment", "unknown")),
                          behavior=PaymentBehavior(
                              n_months=int(b.get("months_observed", 0)),
                              payments=tuple(b.get("payments") or ()),
                              on_time_ratio=b.get("on_time_ratio"),
                              seasonal_dips=int(b.get("seasonal_dips", 0)),
                              prepayments=int(b.get("prepayments", 0))))
    res = dsti(our_payment=float(payload.get("payment", 0.0)),
               declared_income=float(payload.get("declared_income", 0.0)),
               income_credibility=inc.credibility, latent=latent,
               cap=float(payload.get("cap", 0.5)))
    return {"dsti": res.to_dict(), "latent_debt": latent.to_dict(),
            "shadow_income": inc.to_dict()}, 200


def _regstress(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.ffc_default():
        return _off("сверка прогноза с фактом", "IKI_FFC")
    from ..ffc import RegRule, stress_portfolio
    r = payload.get("rule") or {}
    try:
        rule = RegRule(kind=str(r.get("kind", "")), value=float(r.get("value", 0.0)),
                       applies_to=dict(r.get("applies_to") or {}),
                       stage=str(r.get("stage", "discussed")),
                       source_url=str(r.get("source_url", "")))
    except ValueError as e:
        return {"error": str(e)}, 400
    return stress_portfolio(rule, payload.get("loans") or []).to_dict(), 200


def _mandate(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.mandate_default():
        return _off("проверка решений против мандата", "IKI_MANDATE")
    from ..mandate import MandatePolicy, Verdict, check
    secret = str(payload.get("secret", ""))
    if not secret:
        return {"error": "подпись мандата не передана — проверка невозможна"}, 400
    pols = []
    for p in (payload.get("policies") or []):
        try:
            pols.append(MandatePolicy(
                policy_id=str(p["policy_id"]), scope=str(p["scope"]),
                threshold={k: float(v) for k, v in (p.get("threshold") or {}).items()},
                action=Verdict(str(p.get("action", "advisory"))),
                override_roles=tuple(p.get("override_roles") or ()),
                quorum=int(p.get("quorum", 1)),
                signed_by=tuple(p.get("signed_by") or ()),
                expires_at=float(p.get("expires_at", 0.0)),
                signature=str(p.get("signature", ""))))
        except Exception as e:
            return {"error": "политика отклонена: %s" % e}, 400
    res = check({k: float(v) for k, v in (payload.get("metrics") or {}).items()},
                pols, secret=secret, scope=payload.get("scope"))
    return res.to_dict(), 200


def _watchlist() -> Tuple[Dict[str, Any], int]:
    """За кем контур следит, сколько накопил и что уже видно.

    ПОЧЕМУ ЭТОТ МАРШРУТ ОТДЕЛЬНО ОТ ``/status``. ``/status`` отвечает на
    технический вопрос — какие флаги подняты. Руководителю нужен другой:
    за кем мы следим, давно ли, и хватает ли уже данных, чтобы верить
    индексу сжатия. Это единственный маршрут слоя, который можно показать
    на экране целиком, не переводя.

    Отдельно перечисляются конкуренты БЕЗ наблюдения. Список из двух имён,
    когда в реестре их пять, читается как «остальные чисты» — а на деле
    означает «за остальными не следит никто».
    """
    if not config.groundtruth_default():
        return _off("наблюдение за конкурентами", "IKI_GROUNDTRUTH")
    from ..groundtruth import CHANNELS, distress_index, to_series
    from ..groundtruth.schema import ObservationStore
    from ..мост_конкурентов import цели_из_реестра

    мост = цели_из_реестра()
    try:
        наблюдения = ObservationStore().all()
    except Exception as e:
        return {"error": "журнал наблюдений не прочитан: %s" % type(e).__name__,
                "под_наблюдением": [], "без_наблюдения": мост["пропущено"]}, 200

    под: List[Dict[str, Any]] = []
    for цель in мост["цели"]:
        свои = [о for о in наблюдения if о.subject_id == цель["subject_id"]]
        узел: Dict[str, Any] = {
            "имя": цель.get("имя") or цель["subject_id"],
            "наблюдений": len(свои),
            "каналов": len({о.channel for о in свои}),
            "первое": min((о.observed_at for о in свои), default=None),
            "последнее": max((о.observed_at for о in свои), default=None),
        }
        if свои:
            ряды = {ч: to_series(наблюдения, цель["subject_id"], ч)
                    for ч in CHANNELS}
            узел["сжатие"] = distress_index(ряды).to_dict()
        else:
            # Ноль наблюдений — это «ещё не смотрели», а не «активности нет».
            # Индекс на пустоте не считается вовсе, чтобы не выдать 0.0 за
            # измерение спокойствия конкурента.
            узел["сжатие"] = None
            узел["почему_пусто"] = ("наблюдений пока нет — контур собирает "
                                    "их раз в час, первые выводы после "
                                    "четырёх заходов")
        под.append(узел)

    return {"под_наблюдением": под, "без_наблюдения": мост["пропущено"],
            "словами": мост["словами"]}, 200


def _triggers() -> Tuple[Dict[str, Any], int]:
    if not config.mandate_default():
        return _off("проверка решений против мандата", "IKI_MANDATE")
    from ..mandate.triggers import TriggerStore, default_triggers
    return {"triggers": [t.to_dict() for t in default_triggers()],
            "recent_events": TriggerStore().events(50)}, 200


def _accuracy(query: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.strategic_default():
        return _off("стратегический разбор", "IKI_STRATEGIC")
    from .ledger_bridge import strategic_accuracy
    return strategic_accuracy(str(query.get("geo", "UZ"))), 200


def _mfi_portfolio(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.mfi_default():
        return _off("разбор кредитного портфеля", "IKI_MFI")
    from ..mfi import (build_vintages, compute_all, coverage, join_journals,
                       review_flags)
    salt = str(payload.get("salt", ""))
    if not salt:
        return {"error": "соль псевдонимизации не передана — ПДн не обрабатываются"}, 400
    res = join_journals(payload.get("loans") or [], payload.get("payments") or [],
                        salt=salt)
    if not res.ok:
        return {"error": res.reason, "join": res.to_dict()}, 400
    profiles = compute_all(res.payments)
    v = build_vintages(res.loans.values())
    flags = []
    # Порог просрочки — общий (:mod:`iki.просрочка`): здесь стояло 30, а в
    # находках портфеля и в марже после риска — 90.
    rows = [{"officer": l.officer_key, "product": l.product,
             "bad": bool(l.dpd and l.dpd >= _ПЛОХОЙ_ОТ_ДНЕЙ)}
            for l in res.loans.values()]
    if rows:
        flags = [f.to_dict() for f in review_flags(rows, "officer", "bad")]
    return {"join": res.to_dict(), "coverage": coverage(profiles).to_dict(),
            "vintages": v.to_dict(), "review_flags": flags}, 200


def _mfi_backtest(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.mfi_default():
        return _off("разбор кредитного портфеля", "IKI_MFI")
    from ..mfi import join_journals, run_backtest
    salt = str(payload.get("salt", ""))
    if not salt:
        return {"error": "соль псевдонимизации не передана"}, 400
    res = join_journals(payload.get("loans") or [], payload.get("payments") or [],
                        salt=salt)
    if not res.ok:
        return {"error": res.reason}, 400
    rep = run_backtest(list(res.loans.values()),
                       geo=str(payload.get("geo", "UZ")),
                       horizon_days=int(payload.get("horizon_days", 90)),
                       step_days=int(payload.get("step_days", 30)),
                       write_ledger=bool(payload.get("write_ledger", True)))
    return rep.to_dict(), 200


def _mfi_analyse(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.mfi_default():
        return _off("разбор кредитного портфеля", "IKI_MFI")
    from ..mfi import analyse_portfolio
    salt = str(payload.get("salt", ""))
    if not salt:
        return {"error": "соль псевдонимизации не передана — ПДн не "
                         "обрабатываются"}, 400
    rep = analyse_portfolio(
        payload.get("loans") or [], payload.get("payments") or [], salt=salt,
        geo=str(payload.get("geo", "UZ")),
        product_ref=str(payload.get("product_ref", "microloan")),
        opening_balance=payload.get("opening_balance"),
        planned_disbursement=payload.get("planned_disbursement"),
        fixed_costs=payload.get("fixed_costs"),
        capital=float(payload.get("capital", 0.0)),
        prior=payload.get("prior"),
        write_forecast=bool(payload.get("write_forecast", False)))
    out = rep.to_dict()
    if payload.get("directives"):
        from ..mfi.decisions import issue
        out["decisions"] = issue(rep).to_dict()
    return out, (200 if rep.ok else 400)


def _mfi_chain(query: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.mfi_default():
        return _off("разбор кредитного портфеля", "IKI_MFI")
    from ..decision.store import DecisionStore
    from ..mfi import protect
    geo = str(query.get("geo", "UZ"))
    return protect(DecisionStore(), geo).to_dict(), 200


def _scoreboard(query: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    if not config.strategic_default():
        return _off("стратегический разбор", "IKI_STRATEGIC")
    from ..mandate import OverrideLedger, TriggerStore
    from .scoreboard import build
    kw: Dict[str, Any] = {}
    if query.get("cost_of_risk_base") and query.get("cost_of_risk_now"):
        kw["cost_of_risk"] = (float(query["cost_of_risk_base"]),
                              float(query["cost_of_risk_now"]))
    if query.get("share_base") and query.get("share_now"):
        kw["market_share"] = (float(query["share_base"]),
                              float(query["share_now"]))
    sb = build(geo=str(query.get("geo", "UZ")),
               override_ledger=OverrideLedger(), trigger_store=TriggerStore(),
               **kw)
    return sb.to_dict(), 200


#: Маршруты доменного слоя МФО: винтажи, скоркарта, решение о выдаче, сверка
#: прогноз↔факт по кредитному портфелю. Восемнадцать модулей `iki/mfi/`, и все
#: до одного про кредитный портфель — темы, которой у десяти отраслей из
#: одиннадцати не бывает.
_ПО_КРЕДИТНОЙ_МЕРЕ = (
    "/api/strategic/mfi/portfolio",
    "/api/strategic/mfi/backtest",
    "/api/strategic/mfi/chain",
    "/api/strategic/mfi/analyse",
    "/api/strategic/scoring",
)


def _не_ваша_отрасль(path: str) -> Optional[Tuple[Dict[str, Any], int]]:
    """Отказ вместо разбора, если кредитной меры у этой отрасли не бывает.

    Слой открывался ЛЮБОЙ отрасли: проверок отрасли здесь было ноль, и
    директору учебного центра доступны винтажи выдачи, скоркарта заёмщика и
    решение о выдаче займа. Флаг `IKI_MFI` включает СЛОЙ, а не отвечает на
    вопрос «бывает ли у клиента портфель».

    Отрасль не выбрана — работает как раньше: платформа не угадывает.

    Ответ намеренно 200, а не 404: маршрут существует и отвечает по делу,
    просто ответ — отказ. Код 404 читался бы как «платформа сломана».
    """
    if path not in _ПО_КРЕДИТНОЙ_МЕРЕ:
        return None
    try:
        from ..industry_profile import ПОРТФЕЛЬ
        from ..отрасль_клиента import раздел_не_ваш
        чужое = раздел_не_ваш(ПОРТФЕЛЬ)
    except Exception:                                        # noqa: BLE001
        return None
    if not чужое:
        return None
    return ({"считается": False, "не_ваша_мера": True,
             "отрасль": чужое["имя_отрасли"], "словами": чужое["словами"]},
            200)


def handle(method: str, path: str, payload: Optional[Dict[str, Any]] = None,
           query: Optional[Dict[str, Any]] = None
           ) -> Optional[Tuple[Dict[str, Any], int]]:
    """Единственная точка входа из ядра.

    ``None`` — «этот путь не мой», ядро продолжает свой разбор. Так слой
    добавляет маршруты, не переписывая маршрутизацию сервера.
    """
    p = payload or {}
    q = query or {}
    table: Dict[Tuple[str, str], Callable[[], Tuple[Dict[str, Any], int]]] = {
        ("GET", "/api/strategic/status"): _status,
        ("GET", "/api/strategic/triggers"): _triggers,
        ("GET", "/api/strategic/accuracy"): lambda: _accuracy(q),
        ("POST", "/api/strategic/evaluate"): lambda: _evaluate(p),
        ("POST", "/api/strategic/market"): lambda: _market(p),
        ("POST", "/api/strategic/distress"): lambda: _distress(p),
        ("POST", "/api/strategic/scoring"): lambda: _scoring(p),
        ("POST", "/api/strategic/regstress"): lambda: _regstress(p),
        ("POST", "/api/strategic/mandate"): lambda: _mandate(p),
        ("POST", "/api/strategic/mfi/portfolio"): lambda: _mfi_portfolio(p),
        ("POST", "/api/strategic/mfi/backtest"): lambda: _mfi_backtest(p),
        ("GET", "/api/strategic/mfi/chain"): lambda: _mfi_chain(q),
        ("POST", "/api/strategic/mfi/analyse"): lambda: _mfi_analyse(p),
        ("GET", "/api/strategic/scoreboard"): lambda: _scoreboard(q),
        ("GET", "/api/strategic/watchlist"): _watchlist,
    }
    fn = table.get((method.upper(), path))
    if fn is None:
        return None
    отказ = _не_ваша_отрасль(path)
    if отказ is not None:
        return отказ
    try:
        return fn()
    except Exception as e:
        # ошибка слоя не имеет права уронить сервер клиента
        return {"error": "%s: %s" % (type(e).__name__, e)}, 500


__all__ = ["handle", "ROUTES"]
