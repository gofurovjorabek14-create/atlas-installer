# -*- coding: utf-8 -*-
"""Рассуждение Атласа: от обстановки к решению, через историю. Внутри машины.

==========================================================================
ЦЕПОЧКА
==========================================================================

1. **Обстановка внутри.** Что происходит по данным самого клиента.
2. **Состояние рынка.** Что происходит снаружи — по новостям и макро-рядам.
3. **Память.** На какое событие 2000–2026 это похоже.
4. **Как развивалось.** Что случилось ПОСЛЕ того события — по рядам архива.
5. **Уроки.** Кто тогда вышел без потерь, кто заработал, кто потерял много —
   и за счёт чего именно.
6. **Сверка с сегодня.** Чем нынешняя обстановка отличается от той.
7. **Решение.** Ход, который тогда сработал, переложенный на сегодняшние
   условия.
8. **Проверка.** Прогон вариантов решения через симуляцию реакции рынка —
   какая гипотеза даёт наибольшую выгоду ИМЕННО СЕЙЧАС.

==========================================================================
ОТКУДА БЕРУТСЯ УРОКИ ИСТОРИИ
==========================================================================

Записи «кто как поступил в 2009 году и чем кончил» в архиве нет и быть не
может: такие сведения не публикуются. Поэтому уроки не ищутся в тексте, а
ВЫЧИСЛЯЮТСЯ: движок ставится в условия того момента (давление по каналам,
инфляция, ставка), и через него прогоняются те же стратегии, что доступны
сегодня. Что выиграло при тех условиях — то и «позволило выйти без потерь»,
что проиграло — то и «привело к потерям».

Это модельный вывод, а не хроника, и он так и помечен. Зато он проверяем:
условия момента взяты из архива, стратегии — те же, что предлагаются клиенту,
и любой может переиграть расчёт.

==========================================================================
ПОЧЕМУ НЕ «ДОБАВЬТЕ РАССРОЧКУ» НА КАЖДЫЙ ВОПРОС
==========================================================================

Прежний путь брал у движка САМЫЙ СИЛЬНЫЙ фактор принятия и по нему выбирал
одну заготовку из списка. У кредитных продуктов сильнейший коэффициент —
рассрочка (0,80 против 0,15–0,35 у остальных), поэтому «добавьте рассрочку»
выпадало на любой вопрос про финансы, независимо от обстановки.

Здесь заготовок нет вовсе. Варианты решения — это рычаги, которые реально
двигают рынок (ставка, цена, доверие, конкурентное давление), и выбирается
не сильнейший коэффициент, а тот вариант, который ПОБЕДИЛ в симуляции при
текущем состоянии рынка.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

#: сколько шагов выдавать. Больше пяти человек не выполняет.
MAX_STEPS = 5

#: сколько исторических аналогий разбирать. Одна — случайность, три — уже
#: картина; больше человек не удержит в голове.
MAX_PRECEDENTS = 3

#: имя «ничего не делать». Оно же — точка отсчёта для всех остальных рычагов,
#: поэтому названо один раз и сравнивается по имени, а не по строке в трёх
#: местах.
INACTION = "оставить как есть"

#: рычаги, которыми можно ответить на обстановку. Это НЕ список советов, а
#: набор органов управления: каждый прогоняется через симуляцию, и выбирает
#: не автор списка, а расчёт.
#:
#: Рычаги разделены по семействам продуктов. Раньше список был один и целиком
#: кредитный, а прогон всегда шёл по потребкредиту — независимо от того, чем
#: занимается клиент. Учебный центр получал «ужесточить отбор заёмщиков» и
#: «снизить цену продукта», посчитанные на модели принятия кредита: цифра
#: настоящая, но она про чужой рынок, и по ней шли менять цену курса.
_COMMON_LEVERS: Tuple[Tuple[str, Dict[str, float]], ...] = (
    (INACTION, {}),
    ("снизить цену продукта на 5%", {"price_change": -0.05}),
    ("поднять цену продукта на 5%", {"price_change": 0.05}),
    ("вложиться в доверие к бренду", {"market.trust": 0.10}),
)

#: рычаги, которые есть ТОЛЬКО у кредитного продукта: ставка и отбор заёмщиков
#: существуют там, где выдают деньги под процент, и больше нигде.
_CREDIT_LEVERS: Tuple[Tuple[str, Dict[str, float]], ...] = (
    ("снизить свою ставку на 2 пункта", {"market.competitor_rate_rel": -0.02}),
    ("поднять свою ставку на 2 пункта", {"market.competitor_rate_rel": 0.02}),
    ("ужесточить отбор заёмщиков", {"market.trust": -0.05,
                                    "market.competitor_rate_rel": 0.01}),
    ("расширить выдачу при том же риске", {"market.trust": 0.05,
                                           "price_change": -0.02}),
)

#: рычаги для всего, что продаётся за цену, а не за ставку.
_GOODS_LEVERS: Tuple[Tuple[str, Dict[str, float]], ...] = (
    ("подешеветь относительно конкурентов",
     {"market.competitor_rate_rel": 0.02}),
    ("подорожать относительно конкурентов",
     {"market.competitor_rate_rel": -0.02}),
    ("расширить доступность: рассрочка, пробный период",
     {"market.trust": 0.05, "price_change": -0.02}),
)

#: полный список — для обратной совместимости и для кредитного контура.
LEVERS: Tuple[Tuple[str, Dict[str, float]], ...] = (
    _COMMON_LEVERS + _CREDIT_LEVERS)

#: отрасль клиента → продукт движка, на модели которого считать отклик спроса.
#: Соответствие грубое и намеренно неполное: там, где подходящей модели нет,
#: честнее взять ближайшее семейство «товар», чем кредит.
_INDUSTRY_PRODUCT: Dict[str, str] = {
    "banking_and_finance": "consumer_credit",
    "insurance": "health_insurance",
    "real_estate_and_construction": "mortgage",
    "retail_and_ecommerce": "goods_normal",
    "education": "goods_normal",
    "telecom": "goods_normal",
    "healthcare": "goods_necessity",
    "energy_and_utilities": "goods_necessity",
    "manufacturing": "goods_normal",
    "logistics_and_supply_chain": "goods_normal",
}

#: чем считать, когда отрасль клиента не задана. Потребкредит стоял здесь
#: молча и по умолчанию — то есть любой клиент, не заполнивший профиль,
#: разбирался как банк.
DEFAULT_PRODUCT = "consumer_credit"


def product_for_client() -> str:
    """Продукт движка, на котором считать отклик спроса для этого клиента.

    Returns:
        Ключ продукта. При незаполненном профиле — :data:`DEFAULT_PRODUCT`.
    """
    try:
        from .atlas.scenario import client_supergroup
        key = client_supergroup() or ""
    except Exception:                                   # noqa: BLE001
        return DEFAULT_PRODUCT
    return _INDUSTRY_PRODUCT.get(key, DEFAULT_PRODUCT)


def levers_for(family: str) -> Tuple[Tuple[str, Dict[str, float]], ...]:
    """Рычаги, которые у этого семейства продуктов вообще существуют.

    Args:
        family: семейство продукта движка (``credit``, ``insurance``, …).

    Returns:
        Пары «название, сдвиг корней». Кредитные рычаги — только кредиту.
    """
    if family == "credit":
        return _COMMON_LEVERS + _CREDIT_LEVERS
    return _COMMON_LEVERS + _GOODS_LEVERS


# ══════════════════════════════════════════════════ вспомогательное
def _by_kind(results: Sequence[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    return [r for r in results if r.get("kind") == kind]


def _first(results: Sequence[Dict[str, Any]], kind: str) -> Optional[Dict[str, Any]]:
    got = _by_kind(results, kind)
    return got[0] if got else None


def _rank_levers(roots: Optional[Dict[str, float]], *, geo: str = "UZ",
                 n_persons: int = 400, seed: int = 3,
                 product_key: str = "") -> List[Dict[str, Any]]:
    """Прогнать все рычаги через агентную экономику ПРИ ЗАДАННОМ состоянии.

    ``roots`` — состояние мира (инфляция, ставка, давление). Именно им
    отличается «как сработало бы в 2009-м» от «как сработает сейчас»: рычаги
    те же, условия разные, и победитель меняется.

    Продукт берётся по отрасли клиента, а не подставляется потребкредитом.
    Пока он был зашит, отклик спроса у любого клиента считался на модели
    принятия кредита: у учебного центра выходили настоящие цифры про чужой
    рынок, и отличить их от своих было нечем.

    Args:
        roots: состояние мира.
        geo: география.
        n_persons: сколько агентов в стилизованной экономике.
        seed: зерно, чтобы прогон повторялся.
        product_key: продукт движка; по умолчанию — по отрасли клиента.
    """
    from .agents.economy import Economy
    from .agents.generate import generate_economy
    from .agents.kinds import register_all
    from .engine.products import get_product
    from .models import Scenario

    register_all()
    econ = Economy(generate_economy(geo, n_persons=n_persons, seed=seed,
                                    n_firms=max(8, n_persons // 40)))
    key = product_key or product_for_client()
    try:
        product = get_product(key)
    except Exception:                                   # noqa: BLE001
        key = DEFAULT_PRODUCT
        product = get_product(key)
    base = Scenario(product=product.family, product_ref=key, features={})

    out: List[Dict[str, Any]] = []
    for name, lever in levers_for(product.family):
        state = dict(roots or {})
        state.update(lever)
        agg = econ.simulate(base, product, roots=state or None)
        out.append({"lever": name, "moves": lever,
                    "product": key, "product_label": product.label,
                    "index": round(agg["economy_index"], 6)})
    out.sort(key=lambda x: -x["index"])
    # относительно «оставить как есть» — иначе абсолютный индекс ни о чём не
    # говорит: важно, лучше или хуже бездействия
    base_idx = next((x["index"] for x in out if x["lever"] == INACTION),
                    None)
    if base_idx is not None:
        for x in out:
            x["vs_inaction"] = round(x["index"] - base_idx, 6)
    return out


# ══════════════════════════════════════════════════ этапы цепочки
def read_internal(results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """1. Что происходит по данным самого клиента."""
    got = [r for r in results if r.get("kind") == "internal"]
    if not got or not got[0].get("known"):
        note = (got[0].get("note") if got else "") or ""
        return {"known": False, "actions": [], "caveats": [],
                "text": "данные организации не подключены — обстановка внутри "
                        "неизвестна, и вывод опирается только на внешнюю часть"
                        + (f" ({note})" if note else "")}
    r = got[0]
    return {"known": True, "text": r.get("finding", ""),
            "actions": list(r.get("actions") or []),
            "caveats": list(r.get("caveats") or []),
            "rows": r.get("rows", 0), "sources": list(r.get("sources") or [])}


def derived_options(actions: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Варианты, ВЫВЕДЕННЫЕ из данных клиента, с ожидаемым эффектом.

    Считаются на цифрах самой организации: перенос объёма из разреза, где доля
    потерь высока, в разрез, где она низка, экономит разницу долей на
    перенесённом объёме. Это арифметика по фактическим данным, и помечена она
    именно так — выдавать её за прогон рыночной симуляции нельзя, симуляция
    моделирует другое (отклик спроса на цену и ставку), а перераспределение
    выдачи между назначениями она не воспроизводит.
    """
    out: List[Dict[str, Any]] = []
    for a in actions:
        lev = a.get("levers") or {}
        moved = float(lev.get("exposure_moved") or 0.0)
        cut = float(lev.get("risk_reduction") or 0.0)
        people = bool(a.get("about_people"))
        # Экономия от переноса объёма считается только там, где объём МОЖНО
        # перенести. Разрез по людям и подразделениям — не такой: «перевести
        # выдачу из отдела Б в отдел А» невыполнимо, и потому произведение
        # «объём × разница долей» тут не экономия, а выдуманное число. Оно
        # выглядело точным, стояло первым в ответе и обещало деньги за
        # действие, которого не существует.
        out.append({"lever": a.get("text", ""),
                    "evaluated_by": "данные клиента",
                    "basis": a.get("rationale", ""),
                    "dimension": a.get("dimension", ""),
                    "about_people": people,
                    "months_to_effect": lev.get("months_to_effect"),
                    # это ВЕРХНЯЯ граница, а не точное число: она допускает,
                    # что переносится весь объём и что в принимающем разрезе
                    # доля потерь не вырастет. Обычно вырастет — хорошие
                    # заёмщики там не бесконечны. Подавать такую оценку точной
                    # значит подставиться на первой же проверке у клиента.
                    "saving_is_ceiling": True,
                    "expected_saving": 0.0 if people else round(moved * cut, 2),
                    # разрыв долей остаётся всегда: это и есть находка, ради
                    # которой разрез разбирали, и по ней сортируются варианты,
                    # у которых денег нет
                    "rate_gap": round(cut, 4),
                    "exposure_moved": round(moved, 2)})
    out.sort(key=lambda x: (-x["expected_saving"], -x["rate_gap"]))
    return out


def read_external(results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """2. Состояние рынка снаружи."""
    macro = _first(results, "macro")
    ch = (macro or {}).get("channels") or []
    if not ch:
        return {"known": False,
                "text": "заметного внешнего давления не зафиксировано",
                "channels": []}
    return {"known": True,
            "text": "; ".join(f"{c['label']} {c['direction']}" for c in ch),
            "channels": ch}


def recall(results: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """3. На какие события 2000–2026 это похоже."""
    prec = _first(results, "precedent")
    return list((prec or {}).get("precedents") or [])[:MAX_PRECEDENTS]


def unfolding(precedent: Dict[str, Any]) -> Dict[str, Any]:
    """4. Что случилось ПОСЛЕ того момента — по рядам архива."""
    known = [o for o in (precedent.get("outcomes") or []) if o.get("known")]
    if not known:
        return {"known": False,
                "text": "чем кончился тот момент, по рядам архива не установлено"}
    parts = []
    for o in known[:3]:
        way = "выросла" if o.get("direction", 0) > 0 else "снизилась"
        # Область ряда обязательна в подписи: без неё три РАЗНЫХ ряда
        # («gdp_growth» по Германии, ЕС и Казахстану) выглядят одной и той же
        # фразой, повторённой трижды, и читается это как сбой, а не как три
        # независимых подтверждения.
        scope = str(o.get("scope") or "").strip()
        label = f"{o.get('metric')}@{scope}" if scope else str(o.get("metric"))
        change = o.get("change")
        delta = f" на {abs(float(change)):.2f}" if isinstance(change, (int, float)) else ""
        parts.append(f"«{label}» {way}{delta} за {o.get('horizon_days')} дн.")
    return {"known": True, "text": "; ".join(parts), "outcomes": known}


def lessons(precedent: Dict[str, Any], *, geo: str = "UZ") -> Dict[str, Any]:
    """5. Кто вышел без потерь, кто заработал, кто потерял — и за счёт чего.

    Вычисляется прогоном тех же рычагов в условиях ТОГО момента. Хроники
    «кто как поступил» не существует, а модельный ответ проверяем и честно
    помечен как модельный.
    """
    state = dict(precedent.get("pressure") or {})
    roots = {f"macro.{k}": v for k, v in state.items()}
    try:
        ranked = _rank_levers(roots, geo=geo)
    except Exception as e:
        return {"known": False, "text": f"переиграть тот момент не удалось: {e}"}
    if not ranked:
        return {"known": False, "text": "переиграть тот момент нечем"}
    winner, loser = ranked[0], ranked[-1]
    held = [x for x in ranked if abs(x.get("vs_inaction", 0)) < 1e-4]
    return {
        "known": True,
        "gained": winner["lever"],
        "gained_by": winner.get("vs_inaction"),
        "lost": loser["lever"],
        "lost_by": loser.get("vs_inaction"),
        "held": [x["lever"] for x in held][:2],
        "text": (f"в тех условиях выигрывал ход «{winner['lever']}», "
                 f"а «{loser['lever']}» приводил к наибольшим потерям"),
        "ranked": ranked,
    }


def reconcile(today: Dict[str, Any], precedent: Dict[str, Any]) -> Dict[str, Any]:
    """6. Чем сегодня отличается от того момента.

    Без этого шага история превращается в гадание: похожая обстановка не
    значит одинаковая, и переносить решение вслепую нельзя.
    """
    then = dict(precedent.get("pressure") or {})
    now = {c["channel"]: c["value"] for c in (today.get("channels") or [])}
    diffs = []
    for key in sorted(set(then) | set(now)):
        a, b = float(then.get(key, 0.0)), float(now.get(key, 0.0))
        if abs(a - b) >= 0.15:
            diffs.append({"channel": key, "then": round(a, 3), "now": round(b, 3)})
    if not diffs:
        return {"text": "обстановка сопоставима по всем каналам — перенос "
                        "решения оправдан", "diffs": []}
    named = ", ".join(d["channel"] for d in diffs[:3])
    return {"text": f"отличия по каналам: {named} — решение переносится с "
                    f"поправкой на них", "diffs": diffs}


def verify(today: Dict[str, Any], *, geo: str = "UZ"
           ) -> Tuple[List[Dict[str, Any]], bool]:
    """8. Прогон вариантов через симуляцию СЕГОДНЯШНЕГО рынка.

    Состояние рынка приходит ИЗ ВНЕШНИХ ИСТОЧНИКОВ: макро-контур опрашивает
    новости, решения центробанков и аналитику и сворачивает их в давление по
    каналам. Человек это состояние не задаёт — такого поля нет ни в интерфейсе,
    ни в вызове.

    Второе значение — было ли состояние ИЗМЕРЕНО. Если макро-контур ещё не
    собрал повестку, прогон идёт при нейтральном состоянии, и выдавать такой
    результат за проверку против реального рынка нельзя: это разные вещи, и
    ответ обязан их различать.
    """
    now = {f"macro.{c['channel']}": c["value"]
           for c in (today.get("channels") or [])}
    try:
        return _rank_levers(now or None, geo=geo), bool(now)
    except Exception:
        return [], False


# ══════════════════════════════════════════════════ сборка
def analyse(question: str, results: Sequence[Dict[str, Any]], *,
            geo: str = "UZ") -> Dict[str, Any]:
    """Полная цепочка: обстановка → память → уроки → решение → проверка."""
    internal = read_internal(results)
    external = read_external(results)
    memory = recall(results)

    chain: List[Dict[str, Any]] = []
    for p in memory:
        chain.append({
            "date": p.get("date"),
            "similarity": p.get("similarity"),
            "headlines": (p.get("headlines") or [])[:2],
            "unfolding": unfolding(p),
            "lessons": lessons(p, geo=geo),
            "reconcile": reconcile(external, p),
        })

    tested, measured = verify(external, geo=geo)
    own = derived_options(internal.get("actions") or [])
    return {"internal": internal, "external": external, "own_options": own,
            "precedents": chain, "tested": tested,
            "market_state_measured": measured,
            "market_state_source": ("внешние источники через макро-контур"
                                    if measured else
                                    "нейтральное состояние — внешняя повестка "
                                    "ещё не собрана")}


#: слова, которыми спрашивают про ОБЪЁМ, а не про потери. Без этого различения
#: платформа на вопрос «выдача падает, как вернуть» отвечала разбором потерь —
#: то есть отвечала не на то, что спросили, и выглядело это как подмена темы.
_VOLUME_WORDS = ("выдач", "объём", "объем", "спрос", "заёмщик", "заемщик",
                 "клиент", "продаж", "выручк", "оборот", "поток", "падает",
                 "снижается", "меньше", "теряем клиентов", "отток")

#: слова, которыми просят БЫСТРО. Это отдельный вопрос: у части разрезов
#: «быстро» физически невозможно — портфель не обновляется быстрее, чем
#: оборачиваются сделки, и честнее это сказать, чем пообещать.
_SPEED_WORDS = ("сразу", "быстро", "срочно", "немедленно", "в ближайш",
                "скорее", "как можно раньше", "сейчас же")


#: слова, которыми спрашивают про ЛЮДЕЙ И ПОДРАЗДЕЛЕНИЯ, а не про продукт.
#: «Как работает наш отдел продаж», «что с преподавателями» — это вопросы о
#: работе людей, и рыночный рычаг вроде «снизить цену на 5%» на них не
#: отвечает вообще.
_PEOPLE_WORDS = (
    "отдел", "департамент", "подразделен", "сотрудник", "персонал", "кадр",
    "команд", "менеджер", "преподавател", "учител", "врач", "оператор",
    "смена", "штат", "нагрузк", "текучест", "увольня", "нанима", "найм",
    "мотивац", "кпэ", "kpi", "продавц", "работник", "коллектив", " оп ", "оп?",
)

#: слова про ПРОЦЕСС и качество работы, а не про цену.
_PROCESS_WORDS = (
    "процесс", "качеств", "скорость обработ", "срок", "воронк", "конверси",
    "доходимост", "доходят", "бросают", "заявк", "обслуживан", "жалоб",
    "ошибк", "простой", "загрузк", "успеваемост", "посещаемост", "дисциплин",
    "расписан", "обучен",
)

#: слова, для которых рыночный ценовой прогон — ПО ТЕМЕ.
_PRICE_WORDS = (
    "цен", "ставк", "тариф", "стоимост", "скидк", "прайс", "подорожа",
    "подешеве", "маржинальност", "чек",
)

#: насколько выигрыш к бездействию должен быть заметен, чтобы называть его
#: ходом. Ниже — это шум прогона: +0.0044 значит «на четыре сотых процента
#: лучше, чем ничего не делать», и подавать такое как рекомендацию нельзя.
#: Клиент прочтёт «снизьте цену» и снизит.
MIN_MEANINGFUL_GAIN = 0.01


def question_intent(question: str) -> Dict[str, bool]:
    """О чём спрашивают: объём, скорость, люди, процесс, цена.

    Различать это обязательно. Рыночный прогон умеет ровно одно: считать, как
    отзовётся спрос на изменение цены, ставки или доверия. Если спросили про
    работу отдела, а он ответит лучшим из ценовых рычагов, получится точный
    ответ на НЕЗАДАННЫЙ вопрос — и отличить его от настоящего читателю нечем.
    """
    low = str(question or "").lower()
    return {"volume": any(w in low for w in _VOLUME_WORDS),
            "speed": any(w in low for w in _SPEED_WORDS),
            "people": any(w in low for w in _PEOPLE_WORDS),
            "process": any(w in low for w in _PROCESS_WORDS),
            "price": any(w in low for w in _PRICE_WORDS)}


def market_move_is_on_topic(question: str) -> bool:
    """Уместен ли ЦЕНОВОЙ рычаг как ответ на этот вопрос.

    Args:
        question: вопрос клиента как он задан.

    Порядок проверок здесь — не формальность, а разбор трёх разных случаев.

    Названное подразделение перебивает всё: «как работает отдел продаж, у нас
    и цены выше рынка» — вопрос про отдел, а не про цену.

    Явно названная цена или ставка перебивает процесс: «поднять ли цену, если
    конверсия падает» — это решение по цене, и считать его движок умеет.

    Процесс без упоминания цены — не наш вопрос: «почему студенты не доходят
    до конца курса» ценовым рычагом не решается.

    А нераспознанный вопрос прогону НЕ мешает. Отказ, выданный на всё, чего не
    удалось распознать, — это тот же отказ отвечать, только вежливее. Молчать
    надо там, где точно спросили о другом, а не там, где непонятно.

    Args:
        question: вопрос клиента как он задан.

    Returns:
        ``True`` — вопрос про цену или спрос либо не распознан.
        ``False`` — вопрос про людей или процессы.
    """
    i = question_intent(question)
    if i["people"]:
        return False
    if i["price"]:
        return True
    if i["process"]:
        return False
    return True


def domain_step(results: Sequence[Dict[str, Any]]) -> str:
    """Область каталога, к которой отнесён вопрос — одной строкой ответа.

    Args:
        results: результаты аспектов разбора.

    Returns:
        Готовая строка либо пустая, если каталог не дал совпадения — тогда в
        ответе про область не говорится ничего, и это честнее домысла.
    """
    got = _first(results, "domain")
    if not got or not got.get("known"):
        return ""
    d = got.get("domain") or {}
    where = f"{d.get('supergroup', '')} → {d.get('cluster', '')} → {d.get('target', '')}"
    line = f"Область вопроса по каталогу: {where}."
    metric = str(d.get("metric") or "").strip()
    if metric:
        line += f" Показатель, которым здесь меряют результат: {metric}."
    causes = [c for c in (d.get("causes") or []) if str(c).strip()]
    if causes:
        line += (" На этот исход в каталоге заведены причины: "
                 + "; ".join(causes) + ". Это описание области, а не вывод из "
                 "ваших цифр — чтобы проверить, какая из причин работает "
                 "именно у вас, нужна отчётность в этом разрезе.")
    others = [m for m in (d.get("matched") or [])[1:3]]
    if others:
        line += " Рядом также: " + "; ".join(others) + "."
    if d.get("preferred_supergroup"):
        if not d.get("in_client_industry"):
            line += (" Отрасль вашей организации в профиле — другая; если это "
                     "ошибка, поправьте профиль, тогда разбор пойдёт по вашей.")
    else:
        # Пустой профиль — не мелочь: отрасль выбирается только по словам
        # вопроса, и «отдел продаж» школы уходит туда, где это словосочетание
        # встречается чаще. Молчать об этом нельзя — читатель решит, что
        # платформа знает, кто он.
        line += (" Отрасль вашей организации не указана, поэтому область "
                 "выбрана только по словам вопроса, и модель отклика спроса "
                 "взята общая. Укажите отрасль в «Профиле клиента» — разбор "
                 "пойдёт по вашей.")
    return line


def _no_move(best_now: Dict[str, Any], question: str,
             gain: Any, on_topic: bool, significant: bool) -> Dict[str, Any]:
    """Сказать «хода нет», когда хода нет.

    Отдельная функция, а не ветка в тексте: молчание про отсутствие ответа —
    это и есть тот отказ, который выглядит как ответ. Здесь причина
    называется вслух, а поле действия остаётся ПУСТЫМ, чтобы наверху ничего
    не подставилось само.

    Args:
        best_now: лучший рыночный вариант прогона — он остаётся справочно.
        question: исходный вопрос, чтобы назвать его тему.
        gain: выигрыш к бездействию, если считался.
        on_topic: относится ли ценовой рычаг к теме вопроса.
        significant: заметен ли выигрыш на фоне шума.

    Returns:
        Тот же словарь решения, но с пустым ``lever``: действия нет.
    """
    parts: List[str] = []
    if not on_topic:
        i = question_intent(question)
        about = "работу подразделений и людей" if i["people"] else "процессы"
        parts.append(
            f"Прямого ответа у меня нет, и я не буду подставлять вместо него "
            f"чужой. Вы спросили про {about}. Мой расчётный контур считает "
            f"одно: как отзовётся спрос на изменение цены, ставки, условий или "
            f"доверия к вам. Загрузка отдела, качество работы людей и "
            f"внутренние процессы в этот расчёт не входят — на них ценовой "
            f"рычаг не отвечает.")
        parts.append(
            "Чтобы я ответил на ЭТОТ вопрос, нужны ваши внутренние цифры в "
            "разрезе подразделений: результат по каждому сотруднику или группе "
            "за периоды. Тогда разбор пойдёт по вашим данным, а не по рынку.")
    else:
        parts.append(
            "Хода, который заметно лучше бездействия, расчёт не нашёл — и "
            "выдавать за ход то, что от бездействия почти не отличается, я не "
            "стану.")
        if gain is not None:
            parts.append(
                f"Лучший из просчитанных вариантов — «{best_now['lever']}», но "
                f"его выигрыш {float(gain):+.4f} лежит в полосе разброса самого "
                f"прогона. Это не преимущество, а шум.")
    if on_topic and not significant:
        parts.append("Смотрите на разбор потерь и на внешнюю картину ниже: "
                     "решение сейчас там, а не в рычаге.")
    return {"text": " ".join(parts), "lever": "",
            "why": "", "gain": None,
            "evaluated_by": "рыночный прогон",
            "market_move": best_now.get("lever", ""),
            "agrees_with_history": False}


def _solution(chain: Sequence[Dict[str, Any]],
              tested: Sequence[Dict[str, Any]],
              own: Sequence[Dict[str, Any]] = (),
              question: str = "") -> Dict[str, Any]:
    """7. Готовое решение: что сработало тогда, проверенное на сегодня.

    Первенство отдаётся ходу, ВЫВЕДЕННОМУ из данных организации, если он есть
    и даёт заметную экономию. Причина простая: общий рычаг вроде «снизить
    ставку» клиент знает и без платформы, а «перенести объём вот из этого
    разреза вот в этот» он не знает — это видно только из его же цифр, и
    именно за это он платит. Рыночный прогон при этом не отбрасывается: он
    отвечает на другой вопрос — как отзовётся спрос, — и идёт следом.
    """
    intent = question_intent(question)

    # Спросили про людей и подразделения — отвечаем находкой по людям, если
    # она есть в их же данных. Она была и раньше, но добраться до неё было
    # нечем: отбор шёл по ожидаемой экономии, у разреза по людям её нет (объём
    # между отделами не переносят), и находка оказывалась в самом низу — под
    # ценовым рычагом, который к вопросу не относился вовсе.
    if intent["people"] or intent["process"]:
        candidates = [o for o in own if o.get("about_people")] or \
                     [o for o in own if (o.get("rate_gap") or 0) > 0]
        # Из находок по людям берётся та, чей разрез НАЗВАН в вопросе.
        # Спросили про отделы — отвечаем по отделам, даже если разрез по
        # отдельным сотрудникам вышел резче: более резкая находка про другое
        # читается всё той же подменой темы, только тоньше.
        low = str(question or "").lower()
        named = [o for o in candidates
                 if str(o.get("dimension") or "").strip()
                 and str(o["dimension"]).lower()[:5] in low]
        people_move = (named or candidates or [None])[0]
        if people_move is not None:
            parts = [f"Что делать: {people_move['lever']}."]
            parts.append("Почему именно это: "
                         + str(people_move.get("basis") or "").strip())
            return {"text": " ".join(parts), "lever": people_move["lever"],
                    "why": str(people_move.get("basis") or "").strip(),
                    "gain": None, "evaluated_by": "данные клиента",
                    "months_to_effect": people_move.get("months_to_effect"),
                    "market_move": "", "agrees_with_history": False}

    # спросили про объём -- отвечаем про объём. Ход про потери останется в
    # ответе следующим шагом, но возглавлять его он не должен: это подмена темы
    volume_move = next((o for o in own
                        if o.get("months_to_effect") is not None), None)
    if volume_move and (intent["volume"] or intent["speed"]):
        parts = [f"Что делать: {volume_move['lever']}."]
        parts.append("Почему именно это: "
                     + str(volume_move.get("basis") or "").strip())
        if intent["speed"]:
            parts.append(f"Насчёт «сразу»: выдача пойдёт вверх с первого же "
                         f"месяца, но портфель целиком подтянется за "
                         f"{volume_move['months_to_effect']:.0f} мес. Быстрее "
                         f"не выйдет — столько живут ваши кредиты. Ускорить это "
                         f"можно только одним: короткими продуктами.")
        loss_move = next((o for o in own if o.get("expected_saving", 0) > 0), None)
        if loss_move:
            parts.append(f"Отдельная задача, не связанная с объёмом: "
                         f"{loss_move['lever']}.")
        return {"text": " ".join(parts), "lever": volume_move["lever"],
                "why": str(volume_move.get("basis") or "").strip(),
                "gain": None, "evaluated_by": "данные клиента",
                "months_to_effect": volume_move["months_to_effect"],
                "market_move": (tested[0]["lever"] if tested else ""),
                "agrees_with_history": False}

    own_best = next((o for o in own if o.get("expected_saving", 0) > 0), None)
    if own_best:
        parts = [f"Что делать: {own_best['lever']}."]
        if own_best.get("expected_saving"):
            money = f"{own_best['expected_saving']:,.0f}".replace(",", " ")
            parts.append(f"Сколько это даёт: до {money} — но это верхняя планка. "
                         f"Столько выйдет, только если перевести весь объём и "
                         f"если на новом месте списаний не прибавится. Обычно "
                         f"прибавляется, поэтому считайте это потолком, а не "
                         f"планом.")
        parts.append("Почему именно это: "
                     + str(own_best.get("basis") or "").strip())
        if tested:
            parts.append(f"Сопутствующий рыночный ход по прогону сегодняшнего "
                         f"состояния — «{tested[0]['lever']}».")
        return {"text": " ".join(p for p in parts if p), "lever": own_best["lever"],
                "why": str(own_best.get("basis") or "").strip(),
                "gain": own_best.get("expected_saving"),
                "evaluated_by": "данные клиента",
                "market_move": (tested[0]["lever"] if tested else ""),
                "agrees_with_history": False}

    if not tested:
        return {"text": "", "lever": ""}

    # Ниже — последнее средство: из данных организации ход не вывелся, и
    # остаётся только рыночный прогон. У него ДВА условия, без которых он не
    # имеет права возглавлять ответ.
    #
    # Первое: вопрос должен быть про цену или спрос. На «как работает наш
    # отдел продаж и отдел преподавателей» лучший из ценовых рычагов —
    # это точный ответ на незаданный вопрос, и читателю нечем отличить его от
    # настоящего.
    #
    # Второе: выигрыш должен быть заметен. +0.0044 — это шум прогона, а на
    # экране он выглядит ровно как вывод, и по нему идут менять цену.
    best_now = tested[0]
    gain = best_now.get("vs_inaction")
    on_topic = market_move_is_on_topic(question)
    significant = gain is None or abs(float(gain)) >= MIN_MEANINGFUL_GAIN

    if not on_topic:
        return _no_move(best_now, question, gain, on_topic, significant)
    # Победило бездействие — это тоже ответ, и притом определённый: сейчас
    # лучше не трогать. Заворачивать его в «хода нет» значило бы потерять
    # разницу между «мы посчитали и трогать не надо» и «мы не считали».
    if best_now["lever"] == INACTION:
        return {"text": "Сейчас лучше не трогать. Ни один из просчитанных "
                        "ходов не даёт выигрыша к бездействию при нынешней "
                        "обстановке — вмешательство обошлось бы дороже, чем "
                        "принесло.",
                "lever": INACTION, "gain": gain, "agrees_with_history": False}
    if not significant:
        return _no_move(best_now, question, gain, on_topic, significant)

    hist = [c["lessons"]["gained"] for c in chain
            if c.get("lessons", {}).get("known")]
    agrees = best_now["lever"] in hist
    parts = [f"Ход: «{best_now['lever']}»."]
    if best_now.get("vs_inaction") is not None:
        parts.append(f"Выигрыш к бездействию: {best_now['vs_inaction']:+.4f}.")
    # На чём считали — обязательная часть вывода, а не подпись мелким шрифтом.
    # Модель принятия у кредита и у курса разная, и читатель имеет право
    # видеть, какую применили к нему.
    if best_now.get("product_label"):
        parts.append(f"Считано на модели принятия «{best_now['product_label']}» "
                     f"— она выбрана по отрасли вашей организации.")
    if hist:
        if agrees:
            parts.append("В похожих условиях прошлого выигрывал тот же ход — "
                         "история и сегодняшняя проверка сходятся.")
        else:
            parts.append(f"В прошлом при похожей обстановке выигрывал другой ход "
                         f"(«{hist[0]}») — сегодняшние условия отличаются, "
                         f"и расчёт отдаёт первенство этому.")
    return {"text": " ".join(parts), "lever": best_now["lever"],
            "gain": best_now.get("vs_inaction"), "agrees_with_history": agrees}


def synthesize(question: str, results: Sequence[Dict[str, Any]], *,
               geo: str = "UZ") -> Dict[str, Any]:
    """Ответ целиком. Единственная точка сборки."""
    a = analyse(question, results, geo=geo)
    chain, tested = a["precedents"], a["tested"]
    sol = _solution(chain, tested, a.get("own_options") or [], question)

    steps: List[str] = []
    if sol.get("text"):
        steps.append(sol["text"])
    # К какой области относится вопрос — сразу после вывода. Это первое, по
    # чему читатель поймёт, что его вопрос вообще разобрали правильно: если
    # школа видит «Образование → работа с персоналом», она верит остальному,
    # а если видит кредитный портфель — не верит ничему.
    dom = domain_step(results)
    if dom:
        steps.append(dom)
    # оговорки самих данных (ошибка выжившего, догадка о колонке потерь) идут
    # рядом с выводом, а не прячутся в конец: они меняют его читаемость
    for c in (a.get("internal") or {}).get("caveats") or []:
        steps.append("Что важно знать про данные: " + c)
    for c in chain[:2]:
        les, unf = c.get("lessons", {}), c.get("unfolding", {})
        if les.get("known"):
            steps.append(
                f"Похожая обстановка уже была — {c['date']} "
                f"(совпадение {round((c.get('similarity') or 0) * 100)}%). "
                f"{les['text']}." +
                (f" Дальше было так: {unf['text']}." if unf.get("known") else ""))
    # Причинная оценка вмешательства двигает те же рыночные корни (ставку,
    # цену, инфляцию). На вопрос про работу подразделений она отвечает ровно
    # так же мимо, как и сам рычаг, и вдобавок печатает служебные имена
    # («economy_index», «central_bank.policy_rate») — на экране это выглядит
    # не как оговорка, а как сбой.
    impact = impact_steps(results) if market_move_is_on_topic(question) else []
    steps.extend(impact)
    # «Чего делать НЕ стоит» — тоже ценовой рычаг, и на вопрос про работу
    # подразделений он такой же непрошеный, как и «что делать». Раньше эта
    # строка проходила мимо любой проверки темы и возвращала кредитный ход в
    # ответ сразу после того, как его оттуда убрали.
    if len(tested) > 1 and market_move_is_on_topic(question):
        worst = tested[-1]
        steps.append(f"Чего делать НЕ стоит: «{worst['lever']}». При нынешней "
                     f"обстановке это худший из просчитанных вариантов — хуже, "
                     f"чем не делать ничего.")
    if not internal_known(a):
        steps.append("Подключите свою отчётность: пока вывод опирается только "
                     "на внешнюю картину, ваших цифр в нём нет.")

    caveats = _caveats(a)
    if impact:
        caveats.append(
            "Вклад отдельных условий в причинной оценке посчитан так, чтобы "
            "справедливо разделить общий эффект между ними. Но это не "
            "означает, что каждое условие по отдельности даст ровно свою долю.")

    return {
        "strategy": sol.get("text") or a["external"]["text"],
        # Само действие и срок — ОТДЕЛЬНЫМИ полями, а не только внутри общего
        # текста. Руководитель читает сверху вниз и до второго абзаца может не
        # дойти; ему нужно увидеть ход и срок сразу, а обоснование — ниже и
        # для того, кто спросит «почему».
        "action": sol.get("lever", ""),
        "months_to_effect": sol.get("months_to_effect"),
        "why": sol.get("why", ""),
        "priority_steps": steps[:MAX_STEPS],
        "caveats": caveats,
        "not_modeled": [r.get("aspect", "") for r in results
                        if r.get("label") in ("unavailable", "fallback")],
        "synthesis_by": "iki-local",
        "chain": a,
    }


def impact_steps(results: Sequence[Dict[str, Any]]) -> List[str]:
    """Причинная оценка движка — словами, а не в никуда.

    Аспект ``impact`` считается движком (do-оператор по причинному графу) и
    до сих пор не доходил до ответа ни одной строкой: расчёт выполнялся и
    выбрасывался. Снаружи это выглядело так, будто причинного контура нет
    вовсе.
    """
    out: List[str] = []
    for r in _by_kind(results, "impact"):
        agg = r.get("economy_aggregate") or {}
        total = agg.get("total_effect")
        if total is None:
            continue
        metric = r.get("target_metric") or "economy_index"
        phi = agg.get("phi") or {}
        top = sorted(phi.items(), key=lambda kv: -abs(kv[1]))[:3]
        who = "; ".join(f"«{k}» {v:+.4f}" for k, v in top)
        way = "в плюс" if total > 0 else "в минус"
        out.append(f"Если условия сдвинутся, расчёт даёт движение {way} по "
                   f"показателю «{metric}» на {abs(total):.4f}"
                   + (f". Сильнее всего влияют: {who}." if who else "."))
    return out


def internal_known(a: Dict[str, Any]) -> bool:
    return bool((a.get("internal") or {}).get("known"))


def _caveats(a: Dict[str, Any]) -> List[str]:
    out = ["Варианты сравнивались на модели рынка. Это прикидка «что будет, "
           "если», а не обещание: реальный рынок сложнее модели."]
    if a.get("precedents"):
        out.append("Что «сработало тогда» — это не выписка из хроники, а "
                   "пересчёт: та обстановка прогнана через модель заново. "
                   "Записей о том, кто как поступал на самом деле, нигде нет.")
    if not internal_known(a):
        out.append("Ваши данные не подключены, поэтому вывод сделан только по "
                   "внешней картине — без вашей отчётности.")
    if not a.get("market_state_measured"):
        out.append("Сегодняшняя обстановка на рынке ещё не собрана, поэтому "
                   "варианты сравнивались при нейтральном рынке. Сравнение "
                   "станет точнее, когда платформа соберёт новости — это "
                   "первые часы после установки.")
    out.append("Всё посчитано на этом компьютере. Ни вопрос, ни ваши данные, "
               "ни их части никуда не отправлялись.")
    return out


__all__ = ["synthesize", "analyse", "lessons", "unfolding", "reconcile",
           "verify", "recall", "read_internal", "read_external",
           "LEVERS", "MAX_STEPS", "MAX_PRECEDENTS"]
