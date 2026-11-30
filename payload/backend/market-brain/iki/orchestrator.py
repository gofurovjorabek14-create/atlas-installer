# -*- coding: utf-8 -*-
"""Оркестратор-ядро «ока»: декомпозиция → маршрутизация → сценарии → синтез.

Первый камень универсальной системы принятия решений. На вопрос любой сложности:

1. **Декомпозиция** — разбить вопрос на составные аспекты (слой Claude; без ключа —
   честная эвристика: реальный сценарный прогон экономики + пометка «полная
   декомпозиция требует слоя рассуждения»).
2. **Маршрутизация** — каждый аспект направить в подходящую возможность:
   * ``economy`` — СТИЛИЗОВАННАЯ агентная модель экономики (iki.agents): агенты —
     не только люди, но фирмы/фонды/домохозяйства/организации; политика проходит
     через типы (фирма→занятость→люди→ДХ). Гоняем N сценариев-стратегий.
   * ``adoption`` — детерминированный движок принятия продукта.
   * ``routing`` — безопасный маршрут доставки/эвакуации гражданских (iki.routing).
   * ``impact`` — причинная оценка эффекта политики Y на метрику X: ТОЧНАЯ
     Шепли-атрибуция (iki.causal) поверх стилизованной агентной экономики
     (iki.agents) — «что будет с X при Y» / «как Y повлияет на Z».
   * ``reason`` — рассуждение (Claude) / честный офлайн-ответ.
   * ``data`` — сбор открытых материалов (новости).
3. **Сценарии** — по каждому применимому аспекту прогнать варианты стратегий.
4. **Синтез** — собрать в стратегию С ЯВНОЙ уверенностью по частям и отдельным
   разделом «что НЕ смоделировано».

ЧЕСТНОСТЬ — инвариант. Каждый под-результат помечен, КАК он получен и с какой
уверенностью. Стилизованная модель НИКОГДА не выдаётся за достоверный оракул —
особенно государству. Это исследовательско-сценарный разбор, а не факт о будущем.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

# --------------------------------------------------------------------------
# СТИЛИЗОВАННАЯ агентная модель экономики: N сценариев-стратегий
# --------------------------------------------------------------------------
#: шаблоны «рычагов реформы» — знаковые перт-ходы по корням (стилизация, не факт)
_STRATEGY_LEVERS: List[tuple] = [
    ("Базовый сценарий (без изменений)", {}),
    ("Смягчение монетарной политики (ставка −2 пп)", {"central_bank.policy_rate": -0.02}),
    ("Ужесточение против инфляции (ставка +3 пп)", {"central_bank.policy_rate": 0.03}),
    ("Укрепление доверия к системе", {"market.trust": 0.12}),
    ("Позитивная информационная среда", {"media.sentiment": 0.10}),
    ("Доверие + мягкая ставка", {"market.trust": 0.10, "central_bank.policy_rate": -0.015}),
    ("Снижение инфляции", {"central_bank.inflation_rate": -0.02}),
    ("Конкурентное давление на ставки", {"market.competitor_rate_rel": -0.05}),
    ("Жёсткая стабилизация (ставка+, инфляция−)",
     {"central_bank.policy_rate": 0.025, "central_bank.inflation_rate": -0.015}),
    ("Проинвестиционный пакет (доверие+настроение)",
     {"market.trust": 0.08, "media.sentiment": 0.08}),
]


def economy_scenarios(geo: str = "UZ", *, n_scenarios: int = 8,
                      n_persons: int = 800, seed: int = 3) -> Dict[str, Any]:
    """Прогнать N стратегий через СТИЛИЗОВАННУЮ агентную экономику; ранжировать.

    Возвращает по каждому сценарию отклик по типам субъектов и экономический
    индекс, плюс лучший/худший. Это стилизованная модель (агенты и связи —
    упрощение реальной экономики), помечена как таковая.
    """
    from .agents.economy import Economy
    from .agents.kinds import register_all
    from .agents.generate import generate_economy
    from .engine.products import get_product
    from .models import Scenario

    register_all()
    ents = generate_economy(geo, n_persons=n_persons, seed=seed,
                            n_firms=max(8, n_persons // 40))
    econ = Economy(ents)
    product = get_product("consumer_credit")            # нейтральная линза
    base = Scenario(product=product.family, product_ref="consumer_credit",
                    features={})

    strategies = _STRATEGY_LEVERS[:max(1, min(n_scenarios, len(_STRATEGY_LEVERS)))]
    runs: List[Dict[str, Any]] = []
    for name, roots in strategies:
        agg = econ.simulate(base, product, roots=roots or None)
        runs.append({
            "strategy": name,
            "levers": roots,
            "economy_index": agg["economy_index"],
            "by_kind": {k: {"adopt_rate": v["adopt_rate"],
                            "mean_propensity": v["mean_propensity"], "n": v["n"]}
                        for k, v in agg["by_kind"].items()},
        })
    runs.sort(key=lambda r: -r["economy_index"])
    # ВЫВОД СЛОВАМИ — иначе экран печатает прочерк над готовым расчётом.
    #
    # Найдено на живом экране: раздел «Какие изменения могут ждать рынок»
    # показывал «—», хотя перебор сценариев отработал полностью. Причина не в
    # расчёте: кабинет читает поле `finding`, а его здесь не было — считалось,
    # что довольно `best`/`worst`/`runs`. Тот же класс, что преследует весь
    # проект: знание есть, до читателя не доезжает.
    #
    # Разрыв между лучшим и худшим сценарием назван прямо: он и есть цена
    # выбора. Если разрыва нет, так и сказано — это ответ, а не пробел.
    _лучш, _худш = runs[0], runs[-1]
    _разрыв = _лучш["economy_index"] - _худш["economy_index"]
    if abs(_разрыв) < 1e-9:
        _словами = ("Перебор сценариев разницы не дал: на этой модели рычаги "
                    "ведут к одному и тому же. Выбор между ними здесь ничего "
                    "не меняет — искать надо другие рычаги")
    else:
        _рычаги = ", ".join(str(р) for р in (_лучш.get("levers") or [])[:3])
        _словами = (
            f"Из {len(runs)} перебранных сценариев лучший — «{_лучш['strategy']}»"
            + (f" (рычаги: {_рычаги})" if _рычаги else "")
            + f", худший — «{_худш['strategy']}». Разрыв между ними "
              f"{_разрыв:.2f} по сводному показателю экономики: это и есть "
              f"цена выбора. Модель стилизована — она перебирает «что если», "
              f"а не обещает будущее")
    return {
        "finding": _словами,
        "method": "стилизованная агентная модель экономики (iki.agents)",
        "n_entities": econ.entities.__len__(),
        "n_scenarios": len(runs),
        "actor_kinds": sorted({e.kind for e in econ.entities}),
        "best": runs[0], "worst": runs[-1], "runs": runs,
        "confidence": "средняя-низкая: модель СТИЛИЗОВАНА (упрощение реальной "
                      "экономики), результат — сценарный перебор «что если», не "
                      "факт о будущем",
        "label": "stylized_simulation",
    }


# --------------------------------------------------------------------------
# ПРИЧИННАЯ АТРИБУЦИЯ: точная Шепли-декомпозиция эффекта политики на метрику
# --------------------------------------------------------------------------
#: разумные границы величины политики — вне диапазона тихо обрезаем, не
#: придумываем произвольно большую интервенцию
_ROOT_CLAMPS: Dict[str, tuple] = {
    "central_bank.inflation_rate": (-0.10, 0.10),
    "central_bank.policy_rate": (-0.10, 0.10),
    "price_change": (-0.5, 0.5),
    "market.competitor_rate_rel": (0.5, 2.0),
    "media.sentiment": (-1.0, 1.0),
    "market.trust": (0.0, 1.0),
}


def _clamp_policy_roots(policy_roots: Optional[Dict[str, float]]) -> Dict[str, float]:
    """Оставить только канонические руты (iki.causal.graph.ROOT_KEYS), зажать
    величину в разумный диапазон; неизвестные ключи молча отбрасываются."""
    out: Dict[str, float] = {}
    for k, v in (policy_roots or {}).items():
        if k not in _ROOT_CLAMPS:
            continue
        lo, hi = _ROOT_CLAMPS[k]
        out[k] = max(lo, min(hi, float(v)))
    return out


def impact_scenarios(question: str, geo: str = "UZ", *,
                     policy_roots: Optional[Dict[str, float]] = None,
                     target_metric: str = "economy_index",
                     n_persons: int = 800, seed: int = 3) -> Dict[str, Any]:
    """Точная Шепли-атрибуция эффекта политики Y на метрику X — ДВА среза.

    ``person_adoption`` — доля «да» одной популяции (iki.causal.attribution
    поверх верифицированного движка принятия решения — как раньше, без
    изменений). ``economy_aggregate`` — та же ТОЧНАЯ атрибуция, но метрика —
    ``target_metric`` гетерогенной экономики (iki.agents.economy.Economy.
    eval_world), включая рекалибровку по рыночным рутам. Оба среза — точная
    арифметика Шепли (Σφ = Δ), но остаются дележом ВНУТРИ стилизованной
    модели, а не измерением реальной экономики.

    Без ``policy_roots`` — ValueError: без явной политики (или слоя
    рассуждения, который её извлечёт из вопроса) причинную атрибуцию честно
    не построить — платформа не гадает вектор интервенции по тексту офлайн.
    """
    factual_roots = _clamp_policy_roots(policy_roots)
    if not factual_roots:
        raise ValueError("impact_scenarios требует непустой policy_roots (хотя бы "
                         "один из канонических рутов) — без явной политики "
                         "причинную атрибуцию честно не построить")

    from .agents.economy import Economy, METRIC_REGISTRY
    from .agents.generate import generate_economy
    from .agents.kinds import register_all
    from .causal.attribution import attribute
    from .engine.products import get_product
    from .geo import get_geography
    from .models import Scenario
    from .population.generator import generate_population

    register_all()
    product = get_product("consumer_credit")            # нейтральная линза
    base_scenario = Scenario(product=product.family, product_ref="consumer_credit",
                             features={})
    geography = get_geography(geo)
    income_ref_map = {r: info[1] for r, info in geography.regions.items()}

    person_agents = generate_population(geography, n_persons, seed)
    person_res = attribute(person_agents, base_scenario, product, factual_roots,
                           income_ref_map)

    metric_fn = METRIC_REGISTRY.get(target_metric, METRIC_REGISTRY["economy_index"])
    ents = generate_economy(geo, n_persons=n_persons, seed=seed,
                            n_firms=max(8, n_persons // 40))

    def _econ_eval(sub, world):
        return Economy(sub).eval_world(base_scenario, product, world,
                                       metric_fn=metric_fn,
                                       income_ref_map=income_ref_map)

    econ_res = attribute(ents, base_scenario, product, factual_roots,
                         income_ref_map, world_eval_fn=_econ_eval,
                         metric_key=target_metric)

    # ВЫВОД СЛОВАМИ — тот же дефект, что и у сценарного перебора: расчёт
    # отработал, а кабинет напечатал прочерк, потому что читает поле `finding`.
    # Здесь оно и собирается: какая причина сколько дала, от крупной к мелкой.
    _вклады = []
    try:
        for _имя, _вес in sorted(
                (econ_res.to_dict().get("contributions") or {}).items(),
                key=lambda п: -abs(float(п[1] or 0)))[:4]:
            _вклады.append(f"{_имя}: {float(_вес):+.3f}")
    except Exception:                                        # noqa: BLE001
        _вклады = []
    _итог = (f"Показатель «{target_metric}». Причины по вкладу: "
             + "; ".join(_вклады)
             if _вклады else
             f"Показатель «{target_metric}»: разложить эффект по причинам не "
             f"из чего — ни одна из них не сдвинулась настолько, чтобы её "
             f"вклад отличался от нуля")
    return {
        "finding": _итог,
        "target_metric": target_metric,
        "policy_roots": factual_roots,
        "person_adoption": person_res.to_dict(),
        "economy_aggregate": econ_res.to_dict(),
        # ПОДПИСЬ НАПИСАНА ДЛЯ КЛИЕНТА, А НЕ ДЛЯ АВТОРА. Стояло: «экзогенные
        # руты — точный дележ; рыночные руты (доверие/настроение/конкурент) —
        # pinned (частная производная при фиксированном равновесии)».
        # «Руты» — калька от roots, «pinned» — английское слово в документе,
        # который клиент уносит со встречи; имена модулей в скобках отвечают
        # на вопрос автора, а не читателя. Смысл сохранён целиком: что
        # поделено точно, что посчитано при неподвижном рынке и почему это
        # не обещание будущего.
        "method": "точная Шепли-атрибуция поверх стилизованной агентной "
                 "экономики",
        "confidence": "внешние причины поделены точно; рыночные (доверие, "
                     "настроение, конкурент) посчитаны при неподвижном "
                     "рынке — это чувствительность, а не обещание будущего",
    }


# --------------------------------------------------------------------------
# Декомпозиция / маршрутизация / синтез
# --------------------------------------------------------------------------
def _reasoning_available(analyst: Any) -> bool:
    """Есть ли внешний рассуждающий слой. Всегда ``False``: его в Атласе нет.

    Функция оставлена одной строкой намеренно — она держит форму кода и
    остаётся точкой, по которой видно решение. Раньше здесь проверялось имя
    аналитика, и при заданном ключе вопрос вместе с разбором данных клиента
    уезжал в чужой сервис. Отправлять больше некому: клиент удалён из дерева.
    """
    return False


def decompose(question: str, geo: str, analyst: Any = None) -> List[Dict[str, str]]:
    """Разбить вопрос на аспекты — собственными контурами платформы.

    Args:
        question: вопрос клиента.
        geo: география разбора.
        analyst: исторический аргумент, не используется. Внешнего слоя
            рассуждения в Атласе нет.

    Returns:
        Список аспектов. Первым всегда идёт разбор собственных данных
        организации: любой ответ начинается с её цифр, а не с общих
        соображений о рынке.
    """
    # Разбор идёт контурами, которые работают сами по себе: собственные данные
    # организации, макро-обстановка, исторические прецеденты, причинные
    # механизмы, сценарный прогон. Прежняя ветка звала внешнюю модель и без
    # ключа подставляла заглушку «полная декомпозиция по аспектам»: человек
    # задавал вопрос о своём бизнесе и получал ответ «нужен ключ».
    from .offline_decompose import build as _offline_build
    aspects = _offline_build(question)
    aspects.append({
        "text": question, "kind": "economy",
        "why": "прогон через стилизованную агентную экономику"})
    return aspects


def _run_aspect(aspect: Dict[str, str], geo: str, analyst: Any,
                n_scenarios: int) -> Dict[str, Any]:
    kind = aspect["kind"]

    # ── аспекты, которые платформа считает САМА, без языковой модели ──────
    if kind == "internal":
        # что происходит по данным САМОЙ организации. Шаг был объявлен в
        # цепочке, но не производился никем: ответ строился на одной внешней
        # части, то есть платформа рассуждала о рынке клиента, ни разу не
        # заглянув в его собственные цифры.
        try:
            from . import internal_contour
            # без модели: разбор синхронный, человек ждёт у экрана. Гипотезы
            # локальной модели стоили 193 секунды из 195 всего аспекта и
            # обрывали запрос по таймауту — ответ не доходил вовсе.
            res = internal_contour.analyse(with_model=False)
            res.update({"aspect": aspect["text"],
                        "method": "внутренний контур: подтверждённые источники, "
                                  "разбор на месте",
                        "confidence": "фактическая" if res.get("known") else "—",
                        "label": "measured" if res.get("known") else "absent"})
            return res
        except Exception as e:
            return {"aspect": aspect["text"], "kind": kind, "label": "fallback",
                    "known": False, "method": "внутренний контур недоступен",
                    "confidence": "—", "finding": "", "note": str(e)}

    if kind == "domain":
        # к какой отрасли и функции относится сам вопрос. Каталог существовал,
        # был заведён в причинный граф — и не спрашивался из пути ответа ни
        # разу: он висел на отдельной ручке. Из-за этого школа получала разбор
        # кредитного портфеля.
        try:
            from .atlas.scenario import describe_query_domain
            # сопоставляется САМ вопрос клиента, а не подпись аспекта:
            # подпись одна и та же у всех, по ней каталог найдёт одно и то же
            d = describe_query_domain(aspect.get("question") or aspect["text"])
            if not d.get("known"):
                return {"aspect": aspect["text"], "kind": kind,
                        "method": "каталог бизнес-доменов",
                        "confidence": "—", "label": "absent", "known": False,
                        "finding": "в каталоге отраслей совпадений не нашлось — "
                                   "тема вопроса вне описанных областей"}
            # Совпадение находится по ФУНКЦИИ, а отрасль — это просто та строка
            # каталога, где функция записана. Пока отрасль не подтверждена
            # (профилем клиента или большинством ближайших совпадений),
            # называть её нельзя. Замерено: вопрос про ставку по
            # потребкредитам уезжал в «Здравоохранение → доля ФОТ
            # медперсонала», вопрос про просрочку — в «Энергетику и ЖКХ», а
            # вопрос про поставщика цемента — в «Банкинг и финансы». Функция
            # при этом каждый раз была угадана верно, её и называем.
            if d.get("отрасль_надёжна"):
                # Подпись кластера уже несёт имя отрасли («Операционная
                # эффективность — Банкинг и финансы»), и без обрезки выходило
                # «Банкинг и финансы → Операционная эффективность — Банкинг и
                # финансы → …». Одно и то же слово трижды в одной строке
                # читается как сбой, а не как подробность.
                кластер = (d["cluster"] or "").split(" — ")[0].strip()
                где = f"{d['supergroup']} → {кластер} → {d['target']}"
                находка = (f"вопрос относится к области: {где} "
                           f"(это ваша отрасль)")
            else:
                # Название отрасли зашито и в подпись кластера («Финансы и
                # бюджетирование — Здравоохранение»), поэтому убрать её из
                # одного места мало: банк всё равно прочитал бы про
                # здравоохранение, просто строкой ниже.
                кластер = (d["cluster"] or "").split(" — ")[0].strip()
                где = f"{кластер} → {d['target']}"
                оговорка = ("отрасль по вопросу не опознана: совпадение "
                            "нашлось по задаче, а не по отрасли. Заполните "
                            "отрасль в профиле — разбор станет точнее")
                находка = f"вопрос про задачу: {где} ({оговорка})"
            return {"aspect": aspect["text"], "kind": kind,
                    "method": "сопоставление с каталогом отраслей и функций",
                    "confidence": f"совпадение {d['confidence']}",
                    "label": "measured", "known": True,
                    "finding": находка,
                    "domain": d}
        except Exception as e:                          # noqa: BLE001
            return {"aspect": aspect["text"], "kind": kind, "label": "fallback",
                    "known": False, "method": "каталог бизнес-доменов недоступен",
                    "confidence": "—", "finding": str(e)}

    if kind == "macro":
        # что происходит во внешнем мире прямо сейчас, человеческими словами
        try:
            from . import brief
            from .learning.precedent import PrecedentFinder
            pressure = PrecedentFinder.live_pressure()
            top = brief.describe_pressure(pressure)
            if not top:
                return {"aspect": aspect["text"], "kind": kind,
                        "method": "макро-контур", "confidence": "фактическая",
                        "label": "measured",
                        "finding": "заметного внешнего давления сейчас не "
                                   "зафиксировано — это ответ, а не пробел"}
            words = "; ".join(f"{t['label']} {t['direction']}" for t in top)
            return {"aspect": aspect["text"], "kind": kind,
                    "method": "макро-контур: повестка, сопоставленная с вашими данными",
                    "confidence": "фактическая", "label": "measured",
                    "finding": words, "channels": top}
        except Exception as e:
            return {"aspect": aspect["text"], "kind": kind, "label": "fallback",
                    "method": "макро-контур недоступен", "confidence": "—",
                    "finding": str(e)}

    if kind == "precedent":
        # на что похоже в истории и чем те моменты кончались
        try:
            from .learning import precedent as prec
            from .learning.archive import to_date
            import time as _t
            finder = prec.PrecedentFinder()
            # Обстановку СЕГОДНЯШНЕГО дня архив описать не может: он кончается
            # там, где кончаются загруженные данные, и на запрос «что сейчас»
            # честно отдаёт пустоту. Пустая цель поиска — это гарантированный
            # пустой ответ, поэтому вся историческая память платформы молчала
            # всегда, хотя и архив, и поиск исправны. Живую обстановку знает
            # макро-контур; ради этого метод live_pressure и заведён.
            live = prec.PrecedentFinder.live_pressure()
            found = finder.find(to_date(_t.time()), limit=3,
                                pressure=live or None)
            if not found:
                return {"aspect": aspect["text"], "kind": kind,
                        "method": "поиск прецедентов в архиве 2000–2026",
                        "confidence": "фактическая", "label": "measured",
                        "finding": "похожих моментов в архиве не нашлось — "
                                   "обстановка нетипична либо архив за "
                                   "сопоставимые периоды пуст"}
            parts = [f"{p.date} (близость {round(p.similarity * 100)}%)"
                     for p in found]
            return {"aspect": aspect["text"], "kind": kind,
                    "method": "поиск прецедентов в архиве 2000–2026",
                    "confidence": "фактическая; это НЕ прогноз, а аналогия",
                    "label": "measured",
                    "finding": "ближайшие похожие моменты: " + "; ".join(parts),
                    "precedents": [p.to_dict() for p in found]}
        except Exception as e:
            return {"aspect": aspect["text"], "kind": kind, "label": "fallback",
                    "method": "архив недоступен", "confidence": "—",
                    "finding": str(e)}

    if kind == "mechanisms":
        # какие причинные связи вообще действуют по этим темам
        try:
            from .brain.stores import MechanismStore
            mechs = MechanismStore().load_active()
            roots = set((aspect.get("policy_roots") or {}).keys())
            picked = [m for m in mechs
                      if not roots or m.cause_key in roots or m.effect_key in roots]
            promoted = [m for m in picked if getattr(m, "confidence", "") == "promoted"]
            reference = [m for m in picked if getattr(m, "confidence", "") == "reference"]
            shown = (promoted + reference)[:6]
            if not shown:
                return {"aspect": aspect["text"], "kind": kind,
                        "method": "причинный граф", "confidence": "фактическая",
                        "label": "measured",
                        "finding": ("подтверждённых связей по этим темам пока нет: "
                                    f"в графе {len(mechs)} механизмов, но все они "
                                    "кандидаты с нулевым весом. Вес даётся только "
                                    "реальными исходами этой установки")}
            # ГРАФ ПЕЧАТАЛСЯ ИМЕНАМИ ПЕРЕМЕННЫХ. Дословно в отчёте клиента
            # стояло: «central_bank.policy_rate → risk (усиливает,
            # reference); … market.competitor_rate_rel → price (гасит,
            # reference)». Последнее имя названо в правилах платформы
            # поимённо как то, чего клиент видеть не должен, — и оно же
            # стояло в документе, который он уносит со встречи.
            #
            # Русские имена есть у ВСЕХ этих ключей: узлы движка и корни
            # графа лежат в `iki/по_русски.py`, состояние связи — там же
            # («reference» → «опорный»). Свой словарь здесь не заводится:
            # он стал бы вторым источником имён рядом с первым.
            from .по_русски import по_русски as _имя

            def _узел(ключ: object) -> str:
                ключ = str(ключ or "")
                return _имя(ключ, запасное=ключ)

            lines = [f"{_узел(m.cause_key)} → {_узел(m.effect_key)} "
                     f"({'усиливает' if m.sign > 0 else 'гасит'}, "
                     f"{_узел(getattr(m, 'confidence', ''))})" for m in shown]
            return {"aspect": aspect["text"], "kind": kind,
                    "method": "причинный граф: связи с ненулевым весом",
                    "confidence": "фактическая", "label": "measured",
                    "finding": "; ".join(lines),
                    "mechanisms_total": len(mechs), "mechanisms_used": len(shown)}
        except Exception as e:
            return {"aspect": aspect["text"], "kind": kind, "label": "fallback",
                    "method": "причинный граф недоступен", "confidence": "—",
                    "finding": str(e)}

    if kind == "economy":
        try:
            econ = economy_scenarios(geo, n_scenarios=n_scenarios)
            return {"aspect": aspect["text"], "kind": kind,
                    "method": econ["method"], "confidence": econ["confidence"],
                    "label": "stylized_simulation",
                    "best_strategy": econ["best"]["strategy"],
                    "actor_kinds": econ["actor_kinds"],
                    "n_scenarios": econ["n_scenarios"], "scenarios": econ["runs"]}
        except Exception as e:
            return {"aspect": aspect["text"], "kind": "reason",
                    "method": "не удалось построить модель — рассуждение",
                    "confidence": "низкая", "note": str(e), "label": "fallback"}
    if kind == "routing":
        # безопасная доставка/эвакуация: реальный расчёт маршрута. Без переданной
        # сети — на демо-сети (движок реальный, данные-пример; реальные дороги+
        # угрозы подключаются данными/суверенным контуром). Честно помечаем.
        try:
            from .routing import plan_safe_delivery, sample_network
            net = sample_network()
            plan = plan_safe_delivery(net, "DEPOT", "TARGET", k=3)
            return {"aspect": aspect["text"], "kind": kind,
                    "method": "движок безопасной маршрутизации (обход опасных участков)",
                    "confidence": "расчёт на ДЕМО-сети — реальные дороги/угрозы "
                                  "подключаются данными", "label": "routing_sample",
                    "safest": plan["safest"], "fastest": plan["fastest"],
                    "alternatives_n": len(plan["alternatives"])}
        except Exception as e:
            return {"aspect": aspect["text"], "kind": "reason", "label": "fallback",
                    "method": "маршрутный движок недоступен — рассуждение",
                    "confidence": "низкая", "note": str(e)}
    if kind == "impact":
        # причинная оценка эффекта политики: точная Шепли-атрибуция (iki.causal)
        # поверх стилизованной агентной экономики. Без policy_roots (Claude их не
        # вернул/офлайн) честно проваливаемся в рассуждение — не гадаем вектор
        # интервенции по одному тексту.
        try:
            res = impact_scenarios(aspect["text"], geo,
                                   policy_roots=aspect.get("policy_roots"))
            return {"aspect": aspect["text"], "kind": kind,
                    "method": res["method"], "confidence": res["confidence"],
                    "label": "causal_attribution",
                    "target_metric": res["target_metric"],
                    "policy_roots": res["policy_roots"],
                    "person_adoption": res["person_adoption"],
                    "economy_aggregate": res["economy_aggregate"]}
        except Exception as e:
            return {"aspect": aspect["text"], "kind": "reason", "label": "fallback",
                    "method": "причинная модель недоступна — рассуждение",
                    "confidence": "низкая", "note": str(e)}
    if kind == "data":
        from .reason import _news_context
        heads = _news_context(aspect["text"], geo)
        return {"aspect": aspect["text"], "kind": kind,
                "method": "открытые новости (Google News RSS)",
                "confidence": "данные, не прогноз", "label": "data",
                "headlines": heads}
    if kind == "adoption":
        # принятие продукта — существующий движок через честный роутер
        from .reason import route_question
        r = route_question(aspect["text"], geo, explicit_product=False)
        return {"aspect": aspect["text"], "kind": kind,
                "method": "маршрут в движок принятия продукта",
                "confidence": "зависит от распознавания продукта",
                "route": r["route"], "label": "route"}
    # reason — свободное рассуждение. Раньше здесь звался внешний Claude, а без
    # ключа аспект помечался «нужен ключ». Ни того, ни другого больше нет:
    # рассуждение даёт локальная модель рядом с движком, и её текст помечен как
    # её текст. Нет модели на машине — аспект честно остаётся неразобранным,
    # а не подменяется выдуманным разбором.
    from .llm.reasoning_aspect import reason_aspect
    return reason_aspect(aspect["text"], geo)


def _synthesize(question: str, results: List[Dict[str, Any]],
                analyst: Any = None, geo: str = "UZ") -> Dict[str, Any]:
    """Собрать ответ. Единственная сборка — своя, :mod:`iki.reasoning`.

    Ветка внешнего синтеза убрана вместе с внешним слоем. Именно она была
    самой дорогой дырой в обещании приватности: наружу уезжал не вопрос, а
    ``results`` целиком — то есть разбор внутренних данных организации.
    """
    from .reasoning import synthesize as _local_synthesize
    return _local_synthesize(question, results, geo=geo)


#: сколько разбор имеет права считаться, прежде чем отдать что успел.
#: На машине клиента (локальная модель на процессоре) полный проход по всем
#: аспектам занимал больше десяти минут: соединение обрывалось по таймауту, и
#: человек не получал НИЧЕГО — ни ответа, ни объяснения, ни списка того, что
#: считалось. Частичный разбор с честным перечнем непосчитанного полезнее
#: пустого экрана через десять минут ожидания.
DEFAULT_BUDGET_SECONDS = 90.0


def orchestrate(question: str, geo: str = "UZ", *, analyst: Any = None,
                n_scenarios: int = 8,
                budget_seconds: float = DEFAULT_BUDGET_SECONDS) -> Dict[str, Any]:
    """Полный проход «ока»: декомпозиция → маршрутизация → сценарии → синтез.

    Args:
        question: вопрос клиента.
        geo: география разбора.
        analyst: исторический аргумент, не используется. Внешнего слоя нет.
        n_scenarios: сколько сценариев прогонять в агентной экономике.
        budget_seconds: предел времени на аспекты. Считаются по порядку; те,
            на что времени не хватило, возвращаются отдельным списком
            ``skipped`` — не выброшены молча, а названы поимённо. 0 снимает
            ограничение (для офлайн-прогонов и тестов).
    """
    import time as _time

    aspects = decompose(question, geo)
    results: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    начало = _time.monotonic()
    for a in aspects:
        if budget_seconds and (_time.monotonic() - начало) > budget_seconds:
            skipped.append(a)
            continue
        results.append(_run_aspect(a, geo, analyst, n_scenarios))
    потрачено = _time.monotonic() - начало
    synthesis = _synthesize(question, results, geo=geo)
    out = {
        "mode": "orchestrated",
        "question": question, "geo": geo,
        # Поле оставлено ради совместимости с кабинетом; смысл теперь один и
        # тот же всегда: внешнего рассуждающего слоя в Атласе нет.
        "reasoning_enabled": False,
        "aspects": aspects,
        "results": results,
        "skipped": skipped,
        "seconds": round(потрачено, 1),
        "budget_seconds": budget_seconds,
        "partial_note": (
            f"Посчитано {len(results)} аспектов из {len(aspects)} за "
            f"{потрачено:.0f} с; на остальные не хватило отведённых "
            f"{budget_seconds:.0f} с — они перечислены в «skipped». "
            f"Разбор на этой машине идёт локальной моделью на процессоре, и "
            f"полный проход занимает минуты; частичный ответ честнее пустого "
            f"экрана." if skipped else ""),
        "disclaimer": "Это оркестрированный РАЗБОР: часть — стилизованные модельные "
                      "сценарии, часть — причинная Шепли-атрибуция эффекта политики "
                      "поверх стилизованной модели, часть — рассуждение, часть — "
                      "данные. Каждый блок помечен, КАК получен и с какой "
                      "уверенностью. Это НЕ достоверный прогноз и НЕ замена "
                      "экспертизы — инструмент поддержки решения.",
    }
    # Голос локальной модели в ответе. До этого вызова был разрыв, который
    # дважды находили вручную: модель предлагала проверки, движок их
    # ПОДТВЕРЖДАЛ — и всё это молча оставалось в JSON, не доезжая ни до
    # кабинета, ни до отчёта. Обогащение здесь, а не в reasoning.synthesize,
    # потому что синтезов два (Claude-аналитик и локальный), а точка выдачи
    # одна: и кабинет, и вордовский отчёт читают именно результат orchestrate.
    try:
        # обогащение локальной моделью — только если бюджет ещё не выбран:
        # иначе оно одно способно добавить к ожиданию столько же, сколько
        # заняли все аспекты вместе
        if budget_seconds and потрачено > budget_seconds:
            raise TimeoutError("бюджет разбора исчерпан")
        from .llm.reading import enrich_synthesis
        enrich_synthesis(out)
    except Exception:
        # надстройка: её срыв не имеет права тронуть сам ответ
        pass
    return out


__all__ = ["orchestrate", "decompose", "economy_scenarios", "impact_scenarios"]
