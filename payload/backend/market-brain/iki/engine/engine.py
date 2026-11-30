"""Детерминированный движок принятия решений микроагентами.

Точная реализация формальной модели engine-spec (разделы 3–6): структурированная
логит-модель случайной полезности (McFadden). Для каждого агента вычисляет
знаковый индекс полезности V как сумму интерпретируемых слагаемых, переводит его
в вероятность «да» через логистическую функцию и выносит:

* решение — да (1) / нет (0);
* уверенность — sigmoid(|V|) в диапазоне 50–100 %;
* ключевой фактор — слагаемое с наибольшим вкладом в сторону решения (или
  сработавший барьер доступности).

Функция ``decide`` полностью детерминирована и **не обращается к Claude**
(ТЗ 1.1, 7.4): одинаковый вход всегда даёт одинаковый выход, токены LLM не
тратятся. Для больших популяций применяется векторно (``decide_many``).
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List

from .. import config
from ..config import G, HARAM_KAPPA, LAMBDA, PHI
from ..models import AgentProfile, Decision, ProductSpec, Scenario

# Волатильность дохода по профессии (engine-spec 4.5): нестабильный доход
# повышает эффективную риск-аверсию к долгу.
from ..geo import PROFESSIONS

_PROF_VOLATILITY: Dict[str, float] = {p.key: p.volatility for p in PROFESSIONS}


def sigmoid(z: float) -> float:
    # Численно устойчивая логистическая функция.
    if z >= 0:
        ez = math.exp(-z)
        return 1.0 / (1.0 + ez)
    ez = math.exp(z)
    return ez / (1.0 + ez)


def equiv_scale(adults: int, children: int) -> float:
    """Модифицированная шкала эквивалентности ОЭСР (engine-spec 3.2)."""
    return 1.0 + 0.5 * max(adults - 1, 0) + 0.3 * children


def price_sensitivity(p: Dict[str, Any], agent: Dict[str, Any],
                      scen: Dict[str, Any]) -> float:
    """Агент-зависимая эластичность s_i (engine-spec 3.3).

    s_i = eps_base · m_inc · m_share · m_sub, где модификатор дохода m_inc для
    кредита растёт с доходом (ликвидностные ограничения у бедных), а для обычных
    товаров убывает (беднее → чувствительнее к цене).
    """
    income = max(agent["income"], 1.0)
    income_ref = agent.get("income_ref", p["income_ref"])  # региональная медиана
    m_share = 1.0 + PHI * (scen.get("price", 0.0) / income)
    if p["family"] == "credit":
        m_inc = (income / income_ref) ** p["b_inc"]
    else:
        m_inc = (income_ref / income) ** p["b_inc"]
    return p["eps_base"] * m_inc * m_share * scen.get("substitutes", 1.0)


def demo_term(agent: Dict[str, Any], p: Dict[str, Any]) -> float:
    """Демографическое слагаемое (engine-spec 4.5).

    Возраст (жизненный цикл), брак (эффективный доход и стабильность), профессия
    (волатильность дохода → риск к долгу), предпринимательство. Регион входит в
    модель через income_ref, а не сюда.
    """
    fam = p["family"]
    t = 0.0

    # Жизненный цикл: молодые охотнее берут кредит под будущий доход, пожилые —
    # более риск-averse и склонны к сбережению/страхованию.
    age_z = (agent["age"] - 40) / 25.0
    if fam == "credit":
        t += -0.25 * age_z
    elif fam in ("insurance", "deposit"):
        t += +0.20 * age_z

    # Брак повышает эффективный доход и стабильность домохозяйства.
    if agent.get("married"):
        t += 0.10 if fam == "credit" else 0.05

    # Профессия: волатильность дохода повышает риск-аверсию к долгу и спрос на
    # страхование.
    vol = _PROF_VOLATILITY.get(agent.get("profession", ""), 0.3)
    if fam == "credit":
        t += -0.40 * vol
    elif fam == "insurance":
        t += +0.20 * vol

    # Предприниматель — иной профиль спроса на кредит/инвестпродукты.
    if agent.get("business_owner"):
        t += 0.10 if fam in ("credit", "general") else 0.0

    # Иждивенцы: каждый ребёнок сжимает дискреционный бюджет домохозяйства —
    # аппетит к новому долгу ниже, спрос на защиту семьи (страхование) и
    # сбережения выше. Дополняет барьер доступности (equiv_scale) непрерывным
    # вкладом, чтобы детность влияла на решение и без явного платежа.
    kids = agent.get("children", 0)
    if fam == "credit":
        t += -0.05 * kids
    elif fam == "insurance":
        t += +0.06 * kids
    elif fam == "deposit":
        t += +0.02 * kids
    else:  # general
        t += -0.03 * kids

    return t


def _key_factor_label(key: str, c: Dict[str, float], scen: Dict[str, Any],
                      decision: int) -> str:
    """Человекочитаемая метка ключевого фактора (ТЗ 9, engine-spec 3.4)."""
    features = scen.get("features", {})
    dp = scen.get("price_change", 0.0)
    price_up = dp > 0
    no_installment = bool(features.get("no_installment"))

    if key == "afford":
        return "долговая нагрузка / доступность"
    if key == "comply":
        if scen.get("haram"):
            return "несоответствие религиозным нормам (харам-товар)"
        return "несоответствие шариату (риба)"
    if key == "price":
        if price_up and no_installment:
            return "рост цены без рассрочки"
        return "рост цены" if price_up else "снижение цены"
    if key == "feat":
        if no_installment and price_up:
            return "рост цены без рассрочки"
        if no_installment:
            return "отсутствие рассрочки"
        if features.get("collateral_required"):
            return "требование залога"
        if features.get("installment"):
            return "доступность рассрочки"
        return "условия сделки"
    if key == "risk":
        if c.get("risk", 0.0) >= 0:
            return "склонность к защите от риска"
        return "высокая риск-аверсия к долгу"
    if key == "income":
        return "уровень дохода"
    if key == "demo":
        return "демографический профиль"
    if key == "base":
        return "базовая склонность к продукту"
    return key


def decide(agent: Dict[str, Any], scen: Dict[str, Any],
           p: Dict[str, Any]) -> Dict[str, Any]:
    """Решение по одному агенту. Чистая, детерминированная (engine-spec 6).

    :param agent: dict-профиль агента (см. AgentProfile.to_dict + adults).
    :param scen:  dict-сценарий (см. Scenario.to_engine_dict).
    :param p:     dict-параметры продукта (см. ProductSpec.to_engine_dict).
    """
    c: Dict[str, float] = {}
    # a0_shift — экзогенный сдвиг базовой склонности от состояния рынка (СМИ/
    # доверие) в реактивной динамике (Фаза 1). Дефолт 0.0 → прежнее поведение.
    c["base"] = p["a0"] + scen.get("a0_shift", 0.0)

    dp = scen["price_change"]
    s = price_sensitivity(p, agent, scen)
    # Неприятие потерь: рост цены воспринимается как потеря (engine-spec 2.5, 3.2).
    L = 1.0 + (LAMBDA - 1.0) * agent["risk_aversion"] if dp > 0 else 1.0
    c["price"] = -p["kappa_p"] * s * dp * L

    income_ref = agent.get("income_ref", p["income_ref"])  # региональная медиана
    c["income"] = p["kappa_y"] * p["eta"] * math.log(
        max(agent["income"], 1.0) / income_ref
    )

    # Знак риска — по семейству продукта (engine-spec 2.4, 3.2).
    sign = +1.0 if p["family"] in ("insurance", "deposit") else -1.0
    c["risk"] = sign * p["kappa_r"] * agent["risk_aversion"]

    equiv = equiv_scale(agent.get("adults", 1), agent.get("children", 0))
    pay = scen.get("payment", 0.0)
    # theta_afford_override — регуляторное ужесточение/смягчение DTI на период
    # (реактивная динамика, Фаза 1). None → базовый порог продукта.
    theta_over = scen.get("theta_afford_override")
    theta_afford = p["theta_afford"] if theta_over is None else theta_over
    if p.get("basket_on"):
        # располагаемое ПОСЛЕ обязательных расходов: доход/эквив − корзина.
        # subsistence — прожиточный минимум региона (или доля медианы как fallback),
        # корзина = BASKET_MULT × прожиточный минимум. disp ≤ 0 (доход не покрывает
        # даже необходимое) → платёж точно не потянуть → барьер.
        subs = agent.get("subsistence")
        if subs is None:
            subs = p["subsistence_share"] * income_ref
        # доход флортится (max(...,1.0)) везде — c["income"] выше, весь
        # векторный путь (vector.py: income floored при сборке массива); афорд
        # не был исключением только по недосмотру — при income<1 барьер иначе
        # расходился со скалярным/векторным путями
        disp = max(agent["income"], 1.0) / equiv - p["basket_mult"] * subs
        barrier = pay > 0 and (disp <= 0 or pay / disp > theta_afford)
        c["afford"] = -G if barrier else 0.0
    else:
        disp = max(agent["income"], 1.0) / equiv
        c["afford"] = -G if (disp > 0 and pay / disp > theta_afford) else 0.0

    c["demo"] = demo_term(agent, p)

    riba = scen.get("riba", False) and not scen.get("sharia_alt", False)
    haram = scen.get("haram", False)
    obs = agent.get("observance", 0.0)
    comply_k = 0.0
    if agent.get("religion") == "muslim":
        if riba:
            comply_k += p["kappa_c"]
        if haram:
            # алкоголь и прочий харам: для товаров kappa_c=0, поэтому
            # используется собственный сильный штраф (config.HARAM_KAPPA)
            comply_k += HARAM_KAPPA
    c["comply"] = -comply_k * obs

    c["feat"] = sum(
        p["beta"].get(k, 0.0) * v for k, v in scen.get("features", {}).items()
    )

    V = sum(c.values())
    d = 1 if V >= 0 else 0
    conf = sigmoid(abs(V))

    # Ключевой фактор: барьер, иначе крупнейший вклад в сторону решения.
    if c["afford"] < 0:
        key = "afford"
    else:
        direction = 1.0 if d == 1 else -1.0
        key = max(
            ((k, v) for k, v in c.items() if k != "base"),
            key=lambda kv: kv[1] * direction,
        )[0]

    return {
        "decision": d,
        "confidence": round(conf, 3),
        "key_factor": _key_factor_label(key, c, scen, d),
        "key_term": key,
        "V": round(V, 4),
        "contrib": {k: round(v, 4) for k, v in c.items()},
    }


# ==========================================================================
# Типизированные обёртки над dict-ядром
# ==========================================================================
def decide_agent(agent: AgentProfile, scenario: Scenario,
                 product: ProductSpec) -> Decision:
    """Типизированная обёртка: AgentProfile × Scenario × ProductSpec → Decision."""
    a = agent.to_dict()
    a["adults"] = agent.adults
    r = decide(a, scenario.to_engine_dict(), product.to_engine_dict())
    return Decision(
        decision=r["decision"],
        confidence=r["confidence"],
        key_factor=r["key_factor"],
        V=r["V"],
        contrib=r["contrib"],
        key_term=r["key_term"],
    )


def _use_vector() -> bool:
    """Включён ли векторный путь: numpy установлен и не форсирован pure."""
    import os
    if os.environ.get("IKI_ENGINE", "").lower() == "pure":
        return False
    try:
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def _apply_basket_config(p: Dict[str, Any]) -> None:
    """Впрыснуть флаг и константы корзины в продукт-словарь (один раз на прогон).

    Читать ``os.environ`` на каждого из 200k агентов дорого — флаг снимается здесь
    единожды, а ``decide``/векторный путь берут готовое из ``p``. При OFF ключи не
    ставятся, ``p.get('basket_on')`` → None → старая ветка (байт-в-байт)."""
    if config.basket_default():
        p["basket_on"] = True
        p["basket_mult"] = config.BASKET_MULT
        p["subsistence_share"] = config.SUBSISTENCE_SHARE_OF_MEDIAN


def decide_many(agents: Iterable[AgentProfile], scenario: Scenario,
                product: ProductSpec,
                income_ref_map: "Dict[str, float] | None" = None,
                subsistence_map: "Dict[str, float] | None" = None) -> List[Decision]:
    """Прогон сценария по всей выборке агентов.

    При установленном numpy (extra ``fast``) выполняется векторно
    (``vector.decide_many_np``, та же формула, на порядок быстрее);
    чистый Python остаётся эталоном и резервом (``IKI_ENGINE=pure``).

    ``income_ref_map`` — регион → медианный доход (engine-spec 4.5): регион входит
    в модель через income_ref, а не отдельным слагаемым.
    """
    if not isinstance(agents, list):
        agents = list(agents)
    if _use_vector():
        from .vector import decide_many_np
        return decide_many_np(agents, scenario, product, income_ref_map,
                              subsistence_map)
    scen = scenario.to_engine_dict()
    p = product.to_engine_dict()
    _apply_basket_config(p)          # флаг/константы корзины — один раз на прогон
    out: List[Decision] = []
    for agent in agents:
        a = agent.to_dict()
        a["adults"] = agent.adults
        if income_ref_map is not None:
            ref = income_ref_map.get(agent.region)
            if ref:
                a["income_ref"] = ref
        if subsistence_map is not None:
            subs = subsistence_map.get(agent.region)
            if subs is not None:
                a["subsistence"] = subs
        r = decide(a, scen, p)
        out.append(
            Decision(
                decision=r["decision"],
                confidence=r["confidence"],
                key_factor=r["key_factor"],
                V=r["V"],
                contrib=r["contrib"],
                key_term=r["key_term"],
            )
        )
    return out


def _agent_engine_dicts(agents: List[AgentProfile],
                        income_ref_map: "Dict[str, float] | None"
                        ) -> List[Dict[str, Any]]:
    """Профили агентов в dict-вид движка — построены ОДИН раз (для многократного
    прогона по разным сценариям в чистом Python)."""
    dicts: List[Dict[str, Any]] = []
    for agent in agents:
        a = agent.to_dict()
        a["adults"] = agent.adults
        if income_ref_map is not None:
            ref = income_ref_map.get(agent.region)
            if ref:
                a["income_ref"] = ref
        dicts.append(a)
    return dicts


def yes_rates_many(agents: Iterable[AgentProfile],
                   scenarios: "List[Scenario]",
                   product: ProductSpec,
                   income_ref_map: "Dict[str, float] | None" = None
                   ) -> List[float]:
    """Доля «да» по КАЖДОМУ сценарию для одной и той же выборки — без создания
    ``Decision`` на агента.

    Нужна там, где важен только агрегат (проверка гипотез, Алгоритм 4): десятки
    сценариев прогоняются по сотням тысяч агентов, но материализовать решение
    каждого агента (объект + словарь вкладов) не нужно. Массивы/словари агентов
    строятся один раз и переиспользуются — это убирает квадратичную по
    (агенты × сценарии) стоимость, из-за которой крупные выборки «зависали».

    Формула идентична ``decide`` / ``decide_many``: те же слагаемые, тот же
    порог V ≥ 0."""
    if not isinstance(agents, list):
        agents = list(agents)
    if not scenarios:
        return []
    if _use_vector():
        from .vector import yes_rates_np
        return yes_rates_np(agents, scenarios, product, income_ref_map)
    # чистый Python (эталон/резерв): dict-профили строим один раз, дальше по
    # каждому сценарию — только счёт «да», без объектов Decision
    n = max(len(agents), 1)
    p = product.to_engine_dict()
    _apply_basket_config(p)          # тот же флаг/константы, что и decide_many/
                                      # yes_rates_np — иначе при IKI_BASKET=1 этот
                                      # чистый Python путь (IKI_ENGINE=pure) не
                                      # применял барьер корзины, а векторный — да
    dicts = _agent_engine_dicts(agents, income_ref_map)
    out: List[float] = []
    for scenario in scenarios:
        scen = scenario.to_engine_dict()
        yes = sum(decide(a, scen, p)["decision"] for a in dicts)
        out.append(yes / n)
    return out
