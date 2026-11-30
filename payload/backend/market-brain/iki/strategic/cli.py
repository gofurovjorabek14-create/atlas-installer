# -*- coding: utf-8 -*-
"""CLI стратегического слоя: подкоманды ``iki strategic ...``.

Ядро подключает слой одной ленивой строкой (:func:`register`), как и в случае
HTTP-маршрутов. Парсер ядра не импортирует ни один модуль слоя на этапе сборки
аргументов — импорт происходит только при фактическом вызове команды, за флагом.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .. import config


def _disabled(flag: str, name: str) -> int:
    print("%s выключен. Включите флаг:  %s=1" % (name, flag))
    return 2


def _cmd_status(args) -> int:
    from .api import ROUTES
    flags = {"IKI_WARGAME": config.wargame_default(),
             "IKI_GROUNDTRUTH": config.groundtruth_default(),
             "IKI_FFC": config.ffc_default(),
             "IKI_MANDATE": config.mandate_default(),
             "IKI_STRATEGIC": config.strategic_default(),
             "IKI_OSINT": config.osint_default()}
    print("Стратегический слой — состояние контуров:")
    for k, v in flags.items():
        print("  %-18s %s" % (k, "включён" if v else "выключен"))
    print("\nМаршруты:")
    for m, p, w in ROUTES:
        print("  %-5s %-32s %s" % (m, p, w))
    return 0


def _cmd_market(args) -> int:
    """iki strategic market — равновесие рынка N игроков и риск коалиции."""
    if not config.wargame_default():
        return _disabled("IKI_WARGAME", "Варргейминг")
    from ..engine.market_models import FirmSpec, MarketConfig, RegulatorSpec
    from ..wargame.multiplayer import play_market

    costs = [float(x) for x in (args.costs or "0.85,0.90,0.95").split(",")]
    grid = tuple(0.8 + 0.4 * i / 16.0 for i in range(17))
    firms = [FirmSpec("f%d" % i, ("мы" if i == 0 else "конкурент %d" % i),
                      i == 0, 1.0, c, grid) for i, c in enumerate(costs)]
    res = play_market(firms, MarketConfig(gamma=float(args.gamma)),
                      RegulatorSpec())
    print("равновесие: %s" % ["%.3f" % p for p in res.prices])
    print("доли:       %s" % ["%.3f" % s for s in res.shares])
    print("устойчиво:  %s" % ("да" if res.equilibrium.is_equilibrium else
                              "нет, отклоняется %s (выигрыш %.4f)"
                              % (res.equilibrium.deviator,
                                 res.equilibrium.max_gain)))
    if res.coalition:
        c = res.coalition
        print("худшая коалиция: %s — наши потери %.4f%s"
              % (", ".join(c.members), c.our_loss,
                 "" if c.stable else " (неустойчива)"))
    if not res.converged:
        print("ВНИМАНИЕ: игра не сошлась — устойчивой цены на этом рынке нет")
    return 0


def _cmd_regstress(args) -> int:
    """iki strategic regstress — прогон нормы по портфелю из JSON-файла."""
    if not config.ffc_default():
        return _disabled("IKI_FFC", "Контур FFC")
    from ..ffc import RegRule, stress_portfolio
    try:
        with open(args.portfolio, "r", encoding="utf-8") as f:
            loans = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print("не прочитан портфель: %s" % e)
        return 1
    try:
        rule = RegRule(kind=args.kind, value=float(args.value))
    except ValueError as e:
        print("норма отклонена: %s" % e)
        return 1
    r = stress_portfolio(rule, loans)
    print("норма %s = %.4g" % (rule.kind, rule.value))
    print("записей: %d   отсекается: %d (%.1f%%)"
          % (r.n_loans, r.n_cut, r.share_cut * 100.0))
    print("объём под отсечение: %.2f   недобор дохода: %.2f"
          % (r.volume_cut, r.income_lost))
    if r.theta_override is not None:
        print("theta_afford_override для движка: %.4f" % r.theta_override)
    if r.note:
        print(r.note)
    return 0


def _cmd_triggers(args) -> int:
    """iki strategic triggers — прогнать метрики через триггеры риска."""
    if not config.mandate_default():
        return _disabled("IKI_MANDATE", "Мандат")
    from ..mandate.triggers import TriggerStore, default_triggers, evaluate
    metrics: Dict[str, float] = {}
    for pair in (args.metric or []):
        if "=" not in pair:
            print("метрика задаётся как имя=значение, получено: %s" % pair)
            return 1
        k, v = pair.split("=", 1)
        try:
            metrics[k.strip()] = float(v)
        except ValueError:
            print("значение метрики не число: %s" % pair)
            return 1
    events = evaluate(default_triggers(), metrics, store=TriggerStore())
    if not events:
        print("сработавших триггеров нет")
        return 0
    for e in events:
        print("[%s] %-10s %s=%.4g (порог %.4g) → %s"
              % (e.level.upper(), e.state, e.metric, e.value, e.threshold,
                 e.note or "—"))
    return 0


def _cmd_accuracy(args) -> int:
    """iki strategic accuracy — точность стратегических прогнозов."""
    if not config.strategic_default():
        return _disabled("IKI_STRATEGIC", "Стратегический контур")
    from .ledger_bridge import strategic_accuracy
    a = strategic_accuracy(args.geo)
    print("гео %s: пар %d" % (a["geo"], a["n_pairs"]))
    if a["n_pairs"]:
        print("MAPE %.4f   покрытие интервала %s (по %d парам)"
              % (a["mape"],
                 "—" if a["coverage"] is None else "%.1f%%" % (a["coverage"] * 100),
                 a["coverage_n"]))
    else:
        print(a["note"])
    return 0


def _cmd_mfi_chain(args) -> int:
    """iki strategic chain — проверить целостность леджера прогнозов."""
    if not config.mfi_default():
        return _disabled("IKI_MFI", "Доменный слой МФО")
    from ..decision.store import DecisionStore
    from ..mfi import protect
    st = protect(DecisionStore(), args.geo)
    print("звеньев: %d   целостна: %s" % (st.n_links,
                                          "да" if st.intact else "НЕТ"))
    if not st.intact:
        print("разрыв на звене %d: %s" % (st.broken_at, st.reason))
        return 1
    print("якорь: %s" % ("есть" if st.anchored else "нет"))
    print(st.reason)
    return 0


def _cmd_mfi_backtest(args) -> int:
    """iki strategic backtest — прогнать историю и закрыть пары прогноз-факт."""
    if not config.mfi_default():
        return _disabled("IKI_MFI", "Доменный слой МФО")
    from ..mfi import join_files, run_backtest
    res = join_files(args.loans, args.payments, salt=args.salt)
    if not res.ok:
        print("склейка не выполнена:", res.reason)
        return 1
    for w in res.warnings:
        print("  предупреждение:", w)
    rep = run_backtest(list(res.loans.values()), geo=args.geo,
                       horizon_days=int(args.horizon),
                       step_days=int(args.step))
    print("срезов: %d   закрытых пар: %d" % (len(rep.points), len(rep.closed)))
    if rep.mae() is not None:
        print("MAE %.5f   покрытие интервала %s"
              % (rep.mae(),
                 "—" if rep.coverage() is None else "%.1f%%" % (rep.coverage() * 100)))
    for s in rep.skipped[:5]:
        print("  пропущено:", s)
    return 0


def _cmd_mfi_analyse(args) -> int:
    """iki strategic portfolio — сквозной разбор выгрузок МФО."""
    if not config.mfi_default():
        return _disabled("IKI_MFI", "Доменный слой МФО")
    from ..local_discovery import read_file_rows
    from ..mfi import analyse_portfolio
    try:
        loans = read_file_rows(args.loans, max_rows=0)
        payments = read_file_rows(args.payments, max_rows=0)
    except Exception as e:
        print("не прочитаны выгрузки: %s" % e)
        return 1
    rep = analyse_portfolio(loans, payments, salt=args.salt, geo=args.geo,
                            write_forecast=bool(args.write_forecast))
    print("склейка: договоров %d, платежей %d, совпало %.0f%%"
          % (rep.join.get("n_loans", 0), rep.join.get("n_payments", 0),
             100 * rep.join.get("match_rate", 0.0)))
    for w in rep.warnings[:6]:
        print("  предупреждение:", w)
    if not rep.ok:
        print("ОСТАНОВЛЕНО на шаге «%s»: %s" % (rep.stopped_at, rep.reason))
        return 1
    cov = rep.coverage
    print("поведенческие признаки читаются у %.0f%% договоров"
          % (100 * cov.get("readable_share", 0.0)))
    sc = rep.scoring
    g = sc.get("gini_holdout")
    print("скоринг: признаков %d, Gini на отложенной части %s"
          % (len(sc.get("features", [])), "—" if g is None else "%.3f" % g))
    if rep.forecast_id:
        print("прогноз записан в леджер: %s" % rep.forecast_id)
    if args.directives:
        from ..mfi.decisions import issue
        ds = issue(rep)
        if ds.directives:
            print()
            print("ДИРЕКТИВЫ:")
            for d in ds.directives:
                print("  [%s] %s" % (d["severity"].upper(), d["headline"]))
                print("      окно %d дн., владелец %s, цена бездействия %.0f–%.0f"
                      % (d["window_days"], d["owner_role"],
                         d["cost_of_inaction"][0], d["cost_of_inaction"][1]))
                for b in d["because"][:2]:
                    print("      • %s" % b)
        else:
            print()
            print(ds.note)
        for b in ds.blocked:
            print("  ОТКЛОНЕНО: %s — %s" % (b["headline"], b["reason"]))
    if args.report:
        from ..mfi.report import write_both
        out = write_both(rep, args.report, client=args.client or "")
        print("документы: %s" % ", ".join(sorted(out.values())))
    return 0


def _cmd_daemon(args) -> int:
    """iki strategic daemon — разовый проход фонового контура."""
    from .daemon import StrategicDaemon
    targets = []
    for spec in (args.target or []):
        if ":" not in spec:
            print("цель задаётся как id:url, получено: %s" % spec)
            return 1
        sid, url = spec.split(":", 1)
        targets.append({"subject_id": sid.strip(), "url": url.strip()})

    fetch = None
    if targets:
        try:
            from ..osint.connectors import live_fetch_fn
            fetch = live_fetch_fn()
        except Exception as e:
            print("доступ в сеть не настроен: %s" % type(e).__name__)

    d = StrategicDaemon(targets=targets, fetch_fn=fetch, geo=args.geo)
    cyc = d.run_once()
    print("проход %s" % cyc.note)
    if cyc.subjects_seen:
        print("субъекты: %s" % ", ".join(cyc.subjects_seen))
    for subj, dd in (cyc.distress or {}).items():
        print("  %s: индекс сжатия %.2f (%s)"
              % (subj, dd.get("value", 0.0), dd.get("status", "—")))
    for t in cyc.triggers_fired:
        print("  ТРИГГЕР [%s] %s=%.4g порог %.4g"
              % (t["level"].upper(), t["metric"], t["value"], t["threshold"]))
    if cyc.outcomes_settled or cyc.outcomes_skipped:
        print("прогнозы: закрыто %d, осталось открытыми %d (факта нет)"
              % (cyc.outcomes_settled, cyc.outcomes_skipped))
    for e in cyc.errors:
        print("  !", e)
    return 0


def _cmd_scoreboard(args) -> int:
    """iki strategic scoreboard — итоги периода из журналов."""
    if not config.strategic_default():
        return _disabled("IKI_STRATEGIC", "Стратегический контур")
    from ..mandate import OverrideLedger, TriggerStore
    from .scoreboard import build, render_text
    kw = {}
    if args.cost_of_risk:
        try:
            a, b = args.cost_of_risk.split(":")
            kw["cost_of_risk"] = (float(a), float(b))
        except ValueError:
            print("стоимость риска задаётся как база:сейчас, например 0.13:0.08")
            return 1
    sb = build(geo=args.geo, override_ledger=OverrideLedger(),
               trigger_store=TriggerStore(), **kw)
    print(render_text(sb), end="")
    return 0


def _cmd_export(args) -> int:
    """iki strategic export — забрать все данные клиента одним архивом."""
    if not config.mfi_default():
        return _disabled("IKI_MFI", "Доменный слой МФО")
    from ..mfi.export import export_zip, verify_zip
    out = export_zip(args.path, args.geo)
    print("архив: %s (%d байт)" % (out["path"], out["size_bytes"]))
    for name, meta in sorted(out["parts"].items()):
        print("  %-16s %6d записей  sha256 %s…"
              % (name, meta["records"], meta["sha256"][:12]))
    for w in out.get("warnings", []):
        print("  ", w)
    v = verify_zip(args.path)
    print("проверка архива: %s" % ("сошлась" if v.ok else "НЕ СОШЛАСЬ — " + v.reason))
    return 0 if v.ok else 1


def register(subparsers) -> None:
    """Подключить подкоманды к парсеру ядра.

    Вызывается ядром одной строкой; ни один модуль слоя при этом не
    импортируется — только при фактическом выполнении команды.
    """
    sp = subparsers.add_parser(
        "strategic", help="стратегический слой: рынок, нормы, триггеры "
                          "(за IKI_WARGAME/IKI_FFC/IKI_MANDATE)")
    sp.set_defaults(func=lambda a: (sp.print_help() or 0))
    sub = sp.add_subparsers(dest="strategic_cmd")

    st = sub.add_parser("status", help="какие контуры включены и что доступно")
    st.set_defaults(func=_cmd_status)

    mk = sub.add_parser("market", help="равновесие рынка N игроков + коалиции")
    mk.add_argument("--costs", default="0.85,0.90,0.95",
                    help="издержки игроков через запятую; первый — мы")
    mk.add_argument("--gamma", default="1.2", help="чувствительность доли к цене")
    mk.set_defaults(func=_cmd_market)

    rs = sub.add_parser("regstress", help="прогон регуляторной нормы по портфелю")
    rs.add_argument("--portfolio", required=True, help="путь к JSON-выгрузке")
    rs.add_argument("--kind", required=True,
                    help="dsti_cap|risk_weight|reserve_rate|apr_cap|ltv_cap")
    rs.add_argument("--value", required=True, help="значение нормы")
    rs.set_defaults(func=_cmd_regstress)

    tr = sub.add_parser("triggers", help="прогнать метрики через триггеры риска")
    tr.add_argument("--metric", action="append",
                    help="имя=значение (можно несколько раз)")
    tr.set_defaults(func=_cmd_triggers)

    ac = sub.add_parser("accuracy", help="точность стратегических прогнозов")
    ac.add_argument("--geo", default="UZ")
    ac.set_defaults(func=_cmd_accuracy)

    sbp = sub.add_parser("scoreboard", help="итоги периода из журналов")
    sbp.add_argument("--geo", default="UZ")
    sbp.add_argument("--cost-of-risk", dest="cost_of_risk",
                     help="стоимость риска как база:сейчас, напр. 0.13:0.08")
    sbp.set_defaults(func=_cmd_scoreboard)

    ex = sub.add_parser("export", help="экспорт всех данных клиента в ZIP")
    ex.add_argument("--path", required=True, help="куда сохранить архив")
    ex.add_argument("--geo", default="UZ")
    ex.set_defaults(func=_cmd_export)

    dm = sub.add_parser("daemon", help="разовый проход фонового контура")
    dm.add_argument("--target", action="append",
                    help="цель наблюдения как id:url (можно несколько раз)")
    dm.add_argument("--geo", default="UZ")
    dm.set_defaults(func=_cmd_daemon)

    ch = sub.add_parser("chain", help="целостность леджера прогнозов (Б5)")
    ch.add_argument("--geo", default="UZ")
    ch.set_defaults(func=_cmd_mfi_chain)

    pf = sub.add_parser("portfolio", help="сквозной разбор портфеля МФО")
    pf.add_argument("--loans", required=True)
    pf.add_argument("--payments", required=True)
    pf.add_argument("--salt", required=True)
    pf.add_argument("--geo", default="UZ")
    pf.add_argument("--report", help="каталог для .docx и .xlsx отчётов")
    pf.add_argument("--directives", action="store_true",
                    help="выпустить директивы по итогам разбора")
    pf.add_argument("--client", help="название организации для титула отчёта")
    pf.add_argument("--write-forecast", action="store_true",
                    dest="write_forecast",
                    help="записать прогноз в леджер для последующей сверки")
    pf.set_defaults(func=_cmd_mfi_analyse)

    bt = sub.add_parser("backtest",
                        help="исторический бэктест по выгрузкам МФО")
    bt.add_argument("--loans", required=True, help="журнал выдач")
    bt.add_argument("--payments", required=True, help="журнал платежей")
    bt.add_argument("--salt", required=True, help="соль псевдонимизации")
    bt.add_argument("--geo", default="UZ")
    bt.add_argument("--horizon", default="90")
    bt.add_argument("--step", default="30")
    bt.set_defaults(func=_cmd_mfi_backtest)


__all__ = ["register"]
