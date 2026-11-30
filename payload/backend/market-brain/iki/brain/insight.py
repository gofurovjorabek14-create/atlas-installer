"""Слой инсайта — превращает артефакты «Мозга» в НЕОЧЕВИДНЫЙ разбор.

Пользователь не хочет тавтологию «да, будут покупать больше» — это и так ясно.
Ценность в том, чего не видно: ЧЕРЕЗ ЧТО эффект проходит (механизм), ОТ ЧЕГО
зависит успех (условия/рычаги), КАК ответит рынок (конкуренты/регулятор/агенты —
второй порядок) и ГДЕ ломается (риски, противоречия, гасящие петли).

Всё берётся из реальных артефактов, а не сочиняется: каскад (цепочки решение→
состояния→акторы), линзы (перспективы дисциплин), контрфактика (что даёт сам
рычаг), слияние движок↔Мозг (мосты противоречий) и реактивное равновесие (сдвиг
после ответа конкурентов). Детерминированно.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _pct(x: Optional[float]) -> str:
    return f"{round(float(x) * 100, 1)}%" if x is not None else "н/д"


def _render_chain(chain: Dict[str, Any]) -> str:
    hops = chain.get("hops", [])
    if not hops:
        return ""
    parts = [hops[0]["from"]] + [h["to"] for h in hops]
    return " → ".join(parts)


def _actors_in(chains: List[Dict[str, Any]]) -> List[str]:
    seen: List[str] = []
    for ch in chains:
        for h in ch.get("hops", []):
            a = h.get("actor")
            if a and a not in seen:
                seen.append(a)
    return seen


def build_insight(brain: Dict[str, Any],
                  dynamics: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Собрать неочевидный разбор из отчёта «Мозга» (+ опц. реактивной динамики)."""
    if not brain or not brain.get("enabled"):
        return {"available": False,
                "note": "рассуждающий слой выключен — инсайт недоступен"}

    unified = brain.get("unified", {})
    lenses = brain.get("lenses", {})
    cascade = brain.get("cascade", {})
    cf = brain.get("causal", {}).get("counterfactual", {})
    chains = cascade.get("chains", [])

    fc = unified.get("forecast_integrated", unified.get("forecast_engine"))

    # 1) МЕХАНИЗМ — через что проходит эффект (верхняя цепочка каскада)
    mechanism = None
    if chains:
        top = chains[0]
        mechanism = {"path": _render_chain(top),
                     "direction": top.get("final_direction"),
                     "books": sorted({h.get("book") for h in top.get("hops", [])
                                      if h.get("book")})}

    # 2) ДРАЙВЕРЫ — какие дисциплины толкают и куда
    drivers = [{"discipline": v["name"], "direction": v["direction"],
                "reading": v.get("reading", "")}
               for v in lenses.get("views", []) if v.get("direction")]

    # 3) ВТОРОЙ ПОРЯДОК — реакция акторов (конкуренты/регулятор/агенты)
    actors = _actors_in(chains)
    second_order: List[str] = []
    for a in actors:
        second_order.append({
            "Конкурент": "конкуренты ответят ценой/долей — часть эффекта перетечёт к ним",
            "Регулятор": "регулятор может сработать по порогам — издержки соответствия вырастут",
            "Агенты (пиры)": "принятие раскручивается по сети (сарафанное радио, S-кривая)",
            "СМИ": "настроение/доверие сместят базовую склонность",
        }.get(a, f"{a}: реакция учтена в каскаде"))
    if dynamics:
        nd = dynamics.get("network_delta")
        if nd is not None:
            second_order.append(
                f"после ответа конкурентов равновесие сместилось на {_pct(nd)} "
                f"относительно статики (эффект не мгновенный)")

    # 4) РИСКИ / ГДЕ ЛОМАЕТСЯ — противоречия, гасящие петли, низкий прогноз
    risks: List[str] = []
    for b in unified.get("bridges", []):
        other = b.get("between", ["", ""])[1]
        risks.append(f"спор движок↔«{other}»: направление не однозначно "
                     f"(движок и книжная дисциплина расходятся) — держать под наблюдением")
    for ch in chains:
        if any(h.get("form") in ("balancing_feedback",) or
               h.get("to") == "balancing_feedback" for h in ch.get("hops", [])):
            risks.append("в системе есть гасящая (балансирующая) петля — эффект "
                         "упрётся в потолок, а не будет расти линейно")
            break
    if unified.get("confidence_shift") == "widen":
        risks.append("перспективы конфликтуют → интервал доверия расширен "
                     "(уверенность ниже, чем кажется по точечному числу)")
    if fc is not None and float(fc) < 0.2:
        risks.append(f"базовый спрос низкий ({_pct(fc)}) — даже верный ход не даёт "
                     f"массовости; нужен драйвер принятия, а не только сам продукт")

    # 5) УСЛОВИЯ УСПЕХА — рычаги, на которых держится рост
    conditions: List[str] = []
    for ch in chains:
        if ch.get("final_direction") == "рост" and ch.get("target") in (
                "yes_rate", "adoption", "peer_adoption", "market_share"):
            conditions.append(f"успех держится на цепочке: {_render_chain(ch)} — "
                              f"если она не сработает, роста не будет")
    up = [d["discipline"] for d in drivers if d["direction"] > 0]
    if up:
        conditions.append("должны сработать драйверы: " + ", ".join(up[:3]))

    # 6) НЕОЧЕВИДНОЕ — то, чего не видно за «будут покупать больше»
    non_obvious: List[str] = []
    if cf.get("delta") is not None:
        d = float(cf["delta"])
        non_obvious.append(
            f"сам ценовой/структурный рычаг стоит {_pct(abs(d))} принятия "
            f"({'в плюс' if d > 0 else 'в минус'}) — это его ЧИСТЫЙ вклад, "
            f"остальное задаёт среда")
    if unified.get("contradiction"):
        non_obvious.append("наивный «спрос вырастет» противоречит якорю движка: "
                           "прямой эффект и системные петли тянут в РАЗНЫЕ стороны — "
                           "это и есть развилка, а не единый ответ")
    if actors:
        non_obvious.append("эффект не достаётся вам целиком: " + ", ".join(actors)
                           + " перераспределяют часть выигрыша")
    if not non_obvious:
        non_obvious.append("ключ не в самом факте покупки, а в скорости диффузии и "
                           "в том, удержится ли эффект после ответа конкурентов")

    # честная граница: если нет механизма и драйверов — сценарий без ценового
    # рычага (вход на рынок/структурный ход). Модель читает БАЗОВЫЙ спрос.
    if mechanism is None and not drivers:
        note = ("это вопрос входа/структурного хода без ценового рычага — модель "
                "читает базовый спрос сегмента; для острого ответа задайте конкретный "
                "ход (цена/условия/канал), тогда причинный каскад раскроет второй порядок")
        risks.append("нет заданного рычага — оценка опирается на базовый спрос, "
                     "не на конкретное действие (ниже разрешение прогноза)")
        non_obvious.append(note)
        if not conditions:
            conditions.append("уточнить конкретный ход (цена/рассрочка/канал/география "
                              "входа) — от него зависит и механизм, и величина эффекта")

    # ВЕРДИКТ — успех как условие, а не как «да»
    if fc is None:
        verdict = "недостаточно данных для оценки"
    elif float(fc) >= 0.35:
        verdict = (f"скорее успех ({_pct(fc)} склонны «да»), НО при условии, что "
                   f"сработает механизм диффузии и выдержит ответ конкурентов")
    elif float(fc) >= 0.2:
        verdict = (f"успех неочевиден ({_pct(fc)}): базовый интерес умеренный, "
                   f"исход решают условия и второй порядок, а не сам продукт")
    else:
        verdict = (f"высокий риск неуспеха ({_pct(fc)}): без сильного драйвера "
                   f"принятия одного вывода продукта на рынок мало")

    return {
        "available": True,
        "verdict": verdict,
        "forecast": fc,
        "mechanism": mechanism,
        "drivers": drivers,
        "second_order": second_order,
        "risks": risks,
        "conditions_for_success": conditions,
        "non_obvious": non_obvious,
        "note": ("разбор собран из каскада, линз, контрфактики и слияния — "
                 "не тавтология, а механизм/условия/реакция/риски"),
    }


__all__ = ["build_insight"]
