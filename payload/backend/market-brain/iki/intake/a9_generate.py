"""Интейк-Алгоритм 9 — создание агентов и сценариев для чёрного ящика.

По указанию Алгоритма 8:

1. создаёт необходимое число агентов (зависит от тарифа пользователя;
   для MVP — 200 000, config.MVP_AGENTS) и наделяет их характеристиками по
   принципам Алгоритма 8 (механика — стратифицированная IPF-выборка ядра,
   population/generator.py, плюс поправки принципов);
2. создаёт несколько десятков сценариев для чёрного ящика — каждый сценарий
   строится НА БАЗЕ данных, найденных Алгоритмом 4 (в основном прогнозов),
   и несёт ссылки ``based_on`` на конкретные материалы/факты базы: по ним
   Алгоритм 10 проверит, что сценарий не выдуман.
"""

from __future__ import annotations

from typing import List, Optional

from .. import config
from ..models import AgentProfile, Scenario
from ..population.generator import generate_population
from ..tariffs import get_tier
from .a4_search import MaterialBase
from .a8_principles import to_geo_profile
from .models import (DistributionPrinciples, IntakeTask, MachineInput,
                     ScenarioDraft)


def agents_count_for(tier: Optional[str]) -> int:
    """Число агентов: по тарифу пользователя; без тарифа — MVP 200 000."""
    if tier:
        return get_tier(tier).default_agents
    return config.MVP_AGENTS


def create_agents(principles: DistributionPrinciples, n: int,
                  seed: int = 0) -> List[AgentProfile]:
    """Создать n агентов и наделить характеристиками по принципам А8."""
    geo_like = to_geo_profile(principles)
    agents = generate_population(geo_like, n, seed)
    # сдвиг риск-аверсии из принципов (ставка ЦБ) — поверх базовой механики
    shift = principles.risk_shift
    if shift:
        for a in agents:
            a.risk_aversion = round(min(max(a.risk_aversion + shift, 0.02),
                                        0.98), 2)
    return agents


# --------------------------------------------------------------------------
# Сценарии: строятся на базе данных Алгоритма 4
# --------------------------------------------------------------------------
def _mk(scenario_base: Scenario, description: str, *, dp: Optional[float] = None,
        features: Optional[dict] = None, drop_features: tuple = (),
        sharia: Optional[bool] = None, haram: Optional[bool] = None,
        payment_mult: float = 1.0,
        price_mult: float = 1.0, substitutes: Optional[float] = None) -> Scenario:
    s = Scenario(
        product=scenario_base.product, product_ref=scenario_base.product_ref,
        description=description,
        price_change=scenario_base.price_change if dp is None else round(dp, 4),
        price=scenario_base.price * price_mult,
        payment=scenario_base.payment * payment_mult,
        substitutes=(scenario_base.substitutes if substitutes is None
                     else substitutes),
        riba=scenario_base.riba,
        sharia_alt=scenario_base.sharia_alt if sharia is None else sharia,
        haram=scenario_base.haram if haram is None else haram,
        features=dict(scenario_base.features),
    )
    for k in drop_features:
        s.features.pop(k, None)
    if features:
        s.features.update(features)
    return s


def _change_noun(family: str) -> str:
    """Как назвать управляемую величину для этого продукта."""
    return {"credit": "ставку", "deposit": "ставку по вкладу",
            "insurance": "тариф"}.get(family, "цену")


def _price_phrase(dp: float, family: str) -> str:
    """Человеческая формулировка изменения: «снизить цену на 10%»."""
    noun = _change_noun(family)
    if abs(dp) < 0.0005:
        return f"оставить {noun} без изменений"
    verb = "поднять" if dp > 0 else "снизить"
    return f"{verb} {noun} на {abs(dp):.0%}"


def _cap(text: str) -> str:
    return (text[0].upper() + text[1:]) if text else text


def build_scenarios(task: IntakeTask, machine: MachineInput,
                    base: MaterialBase, base_scenario: Scenario,
                    target: Optional[int] = None) -> List[ScenarioDraft]:
    """Алгоритм 9: несколько десятков сценариев на базе данных А4.

    Каждый черновик несёт ``based_on`` — ссылки на факты и материалы базы
    (прогнозы, отчёты, акты), из которых сценарий выведен.
    """
    target = target or config.SCENARIOS_TARGET
    dp = base_scenario.price_change
    drafts: List[ScenarioDraft] = []

    # опорные ссылки на базу
    cb_inf = "central_bank.inflation_rate"
    cb_rate = "central_bank.policy_rate"
    gdp_ref = ("analytics.gdp_growth_forecast"
               if "analytics.gdp_growth_forecast" in machine.numeric
               else "analytics.forecasts")
    leg_ref = "legislation.relevant_acts"
    gov_ref = "gov_programs.active"
    from .topics import is_noise, is_usable_forecast, material_rank
    forecasts = [m for m in base.find_materials(doc_types=("forecast", "report"))
                 if not is_noise(m.title) and is_usable_forecast(m.title)]
    forecasts.sort(key=lambda m: material_rank(m.doc_type), reverse=True)
    fx_ref = "central_bank.fx_rate_usd"

    def add(scn: Scenario, refs: List[str], why: str) -> None:
        drafts.append(ScenarioDraft(scenario=scn, based_on=refs, rationale=why))

    # 1) масштаб заявленного изменения (величина из запроса пользователя);
    # если величина в запросе не распознана (dp=0) — зондирующая сетка
    # ±5–15%, чтобы ЛЮБОЙ запрос получал содержательную сценарную базу
    fam = base_scenario.product
    base_ph = _price_phrase(dp, fam)
    if dp:
        for mult, tag in ((1.0, "как вы задали"),
                          (0.5, "вдвое мягче"),
                          (1.5, "в полтора раза сильнее"),
                          (-0.5, "наоборот, в другую сторону")):
            ph = _price_phrase(dp * mult, fam)
            add(_mk(base_scenario, f"{_cap(ph)} ({tag})", dp=dp * mult),
                [gdp_ref], f"Проверяем реакцию рынка, если {ph}.")
    else:
        for probe in (0.05, 0.10, 0.15, -0.05, -0.10):
            ph = _price_phrase(probe, fam)
            add(_mk(base_scenario, _cap(ph), dp=probe),
                [gdp_ref], "Величина в запросе не указана — проверяем реакцию "
                           "рынка на разные варианты изменения.")

    # 2) неценовые условия — РЕЛЕВАНТНЫЕ семейству продукта. Рассрочка/льготный/
    #    срок/залог — понятия кредитные; раньше они лепились к ЛЮБОМУ продукту, и
    #    рекомендация вечно скатывалась к «добавьте рассрочку» даже там, где это
    #    бессмыслица (депозит, страховка, товар). Теперь кредитные условия — только
    #    кредиту; цифровое оформление и промо остаются общими.
    _CREDIT_CONDS = (("installment", "добавить рассрочку"),
                     ("no_installment", "убрать рассрочку"),
                     ("grace_period", "льготный период"),
                     ("long_term", "удлинение срока"),
                     ("collateral_required", "требование залога"))
    _GENERIC_CONDS = (("digital_onboarding", "цифровое оформление"),
                      ("promo", "промо-кампания"))
    conds = (_CREDIT_CONDS + _GENERIC_CONDS) if fam == "credit" else _GENERIC_CONDS
    for feat, label in conds:
        add(_mk(base_scenario, f"А если {label}?", features={feat: 1.0}),
            [gov_ref], f"Что даст условие «{label}» — по данным о "
                       f"программах поддержки.")

    # 3) шариатская структура (правовая база исламского банкинга) — ТОЛЬКО
    #    финансовым семействам. «Без процента» — свойство финансового
    #    договора: у кредита, депозита и страховки процент есть, и отказ от
    #    него открывает реальный сегмент. У мешка пряжи процента нет вообще,
    #    и предложение «продукт по нормам шариата (без процента)» владельцу
    #    прядильного производства — тот же кредитный словарь, из-за которого
    #    рекомендация раньше скатывалась к «добавьте рассрочку». Дозволенность
    #    самого ТОВАРА — отдельный вопрос, и он разбирается ниже (haram).
    if fam != "general":
        add(_mk(base_scenario, "Предложить продукт по нормам шариата (без процента)",
                sharia=True),
            [leg_ref], "Открывает сегмент клиентов, которым важно соответствие "
                       "шариату (по правовой базе исламских финансов).")
        add(_mk(base_scenario,
                f"Продукт по шариату и {_price_phrase(dp * 0.5, base_scenario.product)}",
                dp=dp * 0.5, sharia=True),
            [leg_ref, gdp_ref], "Сочетание: соответствие шариату при мягком "
                                "изменении цены.")

    # 3б) харам-товар: замена на дозволенную линейку (например,
    # безалкогольная альтернатива) — сегмент соблюдающих открывается
    if base_scenario.haram:
        add(_mk(base_scenario,
                "Выпустить дозволённую (безалкогольную) версию продукта",
                haram=False),
            [leg_ref, gdp_ref], "Замена продукта открывает большой сегмент "
                                "соблюдающих покупателей (по правовой базе и "
                                "прогнозам рынка).")
        add(_mk(base_scenario,
                "Дозволённая версия продукта плюс рекламная кампания",
                haram=False, features={"promo": 1.0}),
            [leg_ref, gov_ref], "Дозволённая версия с активным продвижением — "
                                "по данным о программах поддержки.")

    # 4) макро-сценарии (данные ЦБ и прогнозы)
    inflation = machine.numeric.get(cb_inf, 0.09)
    add(_mk(base_scenario,
            f"{_cap(_price_phrase(dp + inflation / 2, fam))} "
            f"с учётом инфляции {inflation:.0%}",
            dp=dp + inflation / 2),
        [cb_inf], "Тот же шаг по цене, но с поправкой на инфляцию (данные ЦБ).")
    add(_mk(base_scenario, "Если платёж вырастет вслед за ставкой ЦБ",
            payment_mult=1.0 + machine.numeric.get(cb_rate, 0.13)),
        [cb_rate], "Проверка на случай подорожания денег (жёсткая политика ЦБ).")
    add(_mk(base_scenario, "Если из-за курса себестоимость вырастет на 10%",
            price_mult=1.10),
        [fx_ref], "Курсовой сценарий по данным ЦБ о валютном курсе.")
    add(_mk(base_scenario, "Если экономика ускорится (оптимистичный прогноз)",
            substitutes=1.15),
        [gdp_ref], "Оптимистичная ветка прогнозов аналитических центров.")
    add(_mk(base_scenario, "Если спрос охладится (осторожный прогноз)",
            substitutes=0.85),
        [gdp_ref], "Консервативная ветка прогнозов.")

    # 5) комбинированные пакеты условий — тоже по семейству продукта
    if fam == "credit":
        add(_mk(base_scenario,
                f"{_cap(_price_phrase(dp * 0.5, fam))}, добавить рассрочку "
                f"и льготный период",
                dp=dp * 0.5, features={"installment": 1.0, "grace_period": 1.0},
                drop_features=("no_installment",)),
            [gov_ref, gdp_ref], "Пакет смягчающих условий по программам поддержки.")
        add(_mk(base_scenario,
                f"{_cap(base_ph)}, но с залогом и рекламной кампанией",
                features={"collateral_required": 1.0, "promo": 1.0}),
            [gov_ref], "Компенсация риска залогом при активном продвижении.")
    else:
        add(_mk(base_scenario,
                f"{_cap(base_ph)} с рекламной кампанией",
                features={"promo": 1.0}),
            [gov_ref], "Проверка эффекта активного продвижения.")

    # 6) сценарии от конкретных прогнозов базы (каждый цитирует материал)
    ladder = (-0.25, -0.15, 0.15, 0.25, 0.35, -0.35, 0.45)
    ref_dp = dp if dp else 0.10  # для запросов без величины — опорные ±10%
    for i, m in enumerate(forecasts[:max(target - len(drafts), 0)]):
        adj = ladder[i % len(ladder)]
        from .topics import clean_title
        назв = clean_title(m.title)
        # Обрезка идёт по слову, а не по 54-му символу: «...under pressure
        # from ri» и «...hold largely steady but anxi» — это оборванная
        # мысль, по которой нельзя понять, о чём прогноз, а решение
        # принимается именно по названию.
        if len(назв) > 60:
            назв = назв[:60].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"
        add(_mk(base_scenario,
                f"Если рынок пойдёт по прогнозу «{назв}»: "
                f"{_price_phrase(ref_dp * (1 + adj), fam)}",
                dp=ref_dp * (1 + adj)),
            [m.id], f"Построен на материале базы А4: {m.source_name}.")
        if len(drafts) >= target:
            break

    # гарантия минимума (config.SCENARIOS_MIN): даже при бедной базе сетка
    # дозондируется симметричными шагами ±2%, ±4%, …
    k = 1
    while len(drafts) < target:
        step = 0.02 * ((k + 1) // 2) * (1 if k % 2 else -1)
        add(_mk(base_scenario,
                f"Ещё вариант: {_price_phrase(round(dp + step, 4), fam)}",
                dp=round(dp + step, 4)),
            [gdp_ref], f"Дополнительный вариант для полноты картины "
                       f"({config.SCENARIOS_MIN}+ сценариев).")
        k += 1

    return drafts
