"""Векторный путь движка (numpy) — та же формула, на порядок быстрее.

Математика идентична скалярному ``engine.decide`` (engine-spec 3–6): V как
сумма слагаемых base/price/income/risk/afford/demo/comply/feat, логит,
решение/уверенность/ключевой фактор. Разница только в исполнении: все агенты
считаются массивами numpy за один проход вместо цикла по одному.

Включается автоматически, когда установлен numpy (extra ``fast``); чистый
Python остаётся эталоном и резервом (переменная окружения ``IKI_ENGINE=pure``
форсирует скалярный путь — тесты паритета сверяют оба).
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

import numpy as np

from ..config import G, HARAM_KAPPA, LAMBDA, PHI
from ..geo import PROFESSIONS
from ..models import AgentProfile, Decision, ProductSpec, Scenario
from .engine import _apply_basket_config, _key_factor_label

_PROF_VOLATILITY = {p.key: p.volatility for p in PROFESSIONS}

#: порядок слагаемых в матрице вкладов (без base — он общий и в выбор
#: ключевого фактора не участвует, как в скалярном пути)
_TERMS = ("price", "income", "risk", "afford", "demo", "comply", "feat")


def build_arrays(agents: Sequence[AgentProfile], p: Dict,
                 income_ref_map: Optional[Dict[str, float]] = None,
                 subsistence_map: Optional[Dict[str, float]] = None) -> Dict:
    """Один раз превратить профили агентов в numpy-массивы характеристик.

    Массивы зависят только от популяции (и региональной медианы дохода), но не
    от сценария — поэтому строятся ОДИН раз и переиспользуются для сколь угодно
    большого числа сценариев (проверка гипотез гоняет по одной и той же
    выборке десятки сценариев). Именно повторное построение этих массивов и
    материализация решений на каждый сценарий делали проверку гипотез на
    сотнях тысяч агентов неприемлемо медленной.
    """
    n = len(agents)
    return {
        "n": n,
        "income": np.fromiter((max(a.income, 1.0) for a in agents), float, n),
        "age": np.fromiter((a.age for a in agents), float, n),
        "risk": np.fromiter((a.risk_aversion for a in agents), float, n),
        "obs": np.fromiter((a.observance for a in agents), float, n),
        "children": np.fromiter((a.children for a in agents), float, n),
        "adults": np.fromiter(
            (2.0 if a.married else 1.0 for a in agents), float, n),
        "married": np.fromiter((a.married for a in agents), bool, n),
        "business": np.fromiter((a.business_owner for a in agents), bool, n),
        "muslim": np.fromiter((a.religion == "muslim" for a in agents), bool, n),
        "vol": np.fromiter(
            (_PROF_VOLATILITY.get(a.profession, 0.3) for a in agents), float, n),
        "ref": (np.fromiter(
            (income_ref_map.get(a.region) or p["income_ref"] for a in agents),
            float, n) if income_ref_map else np.full(n, p["income_ref"])),
        # прожиточный минимум по региону (для корзины): официальное значение из
        # subsistence_map, иначе None → _components возьмёт долю медианы (fallback)
        "subs": (np.fromiter(
            ((subsistence_map.get(a.region) if subsistence_map.get(a.region)
              is not None else float("nan")) for a in agents), float, n)
            if subsistence_map else None),
    }


def _components(A: Dict, scen: Dict, p: Dict):
    """Слагаемые полезности по массивам агентов A и сценарию (формулы 1:1 со
    скалярным ``engine.decide``). Возвращает семь слагаемых и итоговый V —
    общее ядро для полного пути (``decide_many_np``) и лёгкого пути
    (``yes_rates_np``); одна формула на оба пути гарантирует идентичность."""
    n = A["n"]
    income, ref, risk = A["income"], A["ref"], A["risk"]
    fam = p["family"]

    dp = scen["price_change"]
    m_share = 1.0 + PHI * (scen.get("price", 0.0) / income)
    if fam == "credit":
        m_inc = (income / ref) ** p["b_inc"]
    else:
        m_inc = (ref / income) ** p["b_inc"]
    s = p["eps_base"] * m_inc * m_share * scen.get("substitutes", 1.0)
    L = 1.0 + (LAMBDA - 1.0) * risk if dp > 0 else np.ones(n)
    c_price = -p["kappa_p"] * s * dp * L

    c_income = p["kappa_y"] * p["eta"] * np.log(income / ref)

    sign = 1.0 if fam in ("insurance", "deposit") else -1.0
    c_risk = sign * p["kappa_r"] * risk

    equiv = 1.0 + 0.5 * np.maximum(A["adults"] - 1.0, 0.0) + 0.3 * A["children"]
    pay = scen.get("payment", 0.0)
    # theta_afford_override — регуляторный DTI периода (реактивная динамика);
    # None → базовый порог продукта (синхронно с engine.decide).
    theta_over = scen.get("theta_afford_override")
    theta_afford = p["theta_afford"] if theta_over is None else theta_over
    if p.get("basket_on"):
        # 1:1 со скалярным decide: доход/эквив − BASKET_MULT × прожиточный минимум.
        # subs из subsistence_map, где NaN/нет — доля региональной медианы (ref).
        subs_arr = A.get("subs")
        share_ref = p["subsistence_share"] * ref
        subs = share_ref if subs_arr is None else np.where(
            np.isnan(subs_arr), share_ref, subs_arr)
        disp = income / equiv - p["basket_mult"] * subs
        # безопасное деление: где disp<=0 — ratio=inf (барьер и так сработает)
        ratio = np.full(n, np.inf)
        np.divide(pay, disp, out=ratio, where=disp > 0)
        has_pay = pay > 0
        c_afford = np.where(has_pay & ((disp <= 0) | (ratio > theta_afford)),
                            -G, 0.0)
    else:
        disp = income / equiv
        c_afford = np.where((disp > 0) & (pay / disp > theta_afford), -G, 0.0)

    # demo_term: жизненный цикл, брак, волатильность, предприниматели, дети
    age_z = (A["age"] - 40.0) / 25.0
    c_demo = np.zeros(n)
    if fam == "credit":
        c_demo += -0.25 * age_z
    elif fam in ("insurance", "deposit"):
        c_demo += 0.20 * age_z
    c_demo += np.where(A["married"], 0.10 if fam == "credit" else 0.05, 0.0)
    if fam == "credit":
        c_demo += -0.40 * A["vol"]
    elif fam == "insurance":
        c_demo += 0.20 * A["vol"]
    if fam in ("credit", "general"):
        c_demo += np.where(A["business"], 0.10, 0.0)
    kids_k = {"credit": -0.05, "insurance": 0.06,
              "deposit": 0.02}.get(fam, -0.03)
    c_demo += kids_k * A["children"]

    riba = scen.get("riba", False) and not scen.get("sharia_alt", False)
    haram = scen.get("haram", False)
    comply_k = (p["kappa_c"] if riba else 0.0) + \
        (HARAM_KAPPA if haram else 0.0)
    c_comply = np.where(A["muslim"], -comply_k * A["obs"], 0.0) if comply_k \
        else np.zeros(n)

    feat_const = float(sum(p["beta"].get(k, 0.0) * v
                           for k, v in scen.get("features", {}).items()))
    c_feat = np.full(n, feat_const)

    # a0_shift — экзогенный сдвиг базовой склонности от состояния рынка (СМИ/
    # доверие), реактивная динамика (Фаза 1). Дефолт 0.0 (синхронно с decide).
    base0 = p["a0"] + scen.get("a0_shift", 0.0)
    V = (base0 + c_price + c_income + c_risk + c_afford + c_demo
         + c_comply + c_feat)
    return c_price, c_income, c_risk, c_afford, c_demo, c_comply, c_feat, V


def yes_rates_np(agents: Sequence[AgentProfile], scenarios: Sequence[Scenario],
                 product: ProductSpec,
                 income_ref_map: Optional[Dict[str, float]] = None,
                 subsistence_map: Optional[Dict[str, float]] = None
                 ) -> List[float]:
    """Доля «да» по каждому сценарию — БЕЗ материализации ``Decision`` на агента.

    Массивы агентов строятся один раз, затем каждый сценарий — это один
    векторный проход и ``.mean()``. Для проверки гипотез (нужен только агрегат)
    это на порядки дешевле, чем ``decide_many`` на каждый сценарий."""
    if not scenarios:
        return []
    p = product.to_engine_dict()
    _apply_basket_config(p)
    if len(agents) == 0:
        return [0.0 for _ in scenarios]
    A = build_arrays(agents, p, income_ref_map, subsistence_map)
    out: List[float] = []
    for sc in scenarios:
        V = _components(A, sc.to_engine_dict(), p)[-1]
        out.append(float((V >= 0).mean()))
    return out


def decide_many_np(agents: Sequence[AgentProfile], scenario: Scenario,
                   product: ProductSpec,
                   income_ref_map: Optional[Dict[str, float]] = None,
                   subsistence_map: Optional[Dict[str, float]] = None
                   ) -> List[Decision]:
    """Векторный аналог ``engine.decide_many`` (идентичная формула)."""
    n = len(agents)
    if n == 0:
        return []
    p = product.to_engine_dict()
    _apply_basket_config(p)
    scen = scenario.to_engine_dict()

    A = build_arrays(agents, p, income_ref_map, subsistence_map)
    (c_price, c_income, c_risk, c_afford, c_demo, c_comply, c_feat, V) = \
        _components(A, scen, p)
    dec = (V >= 0).astype(int)
    conf = 1.0 / (1.0 + np.exp(-np.abs(V)))

    # -- ключевой фактор: барьер, иначе крупнейший вклад в сторону решения
    terms = np.stack([c_price, c_income, c_risk, c_afford, c_demo,
                      c_comply, c_feat], axis=1)
    direction = np.where(dec == 1, 1.0, -1.0)[:, None]
    key_idx = np.argmax(terms * direction, axis=1)
    key_idx = np.where(c_afford < 0, _TERMS.index("afford"), key_idx)

    # метки ключевых факторов: комбинаций (term, decision, знак risk) мало —
    # считаем label один раз на комбинацию, а не 200 000 раз
    label_cache: Dict[tuple, str] = {}

    # массовая конвертация в python-типы одним вызовом (в разы быстрее
    # поэлементных float()/int() на сотнях тысяч агентов)
    Vr = np.round(V, 4).tolist()
    confr = np.round(conf, 3).tolist()
    terms_rows = np.round(terms, 4).tolist()
    dec_l = dec.tolist()
    keys_l = [_TERMS[i] for i in key_idx.tolist()]
    base_r = round(p["a0"] + scen.get("a0_shift", 0.0), 4)  # синхронно с decide c["base"]

    # На гигантских выборках (>config.CONTRIB_FULL_LIMIT, потолок 1,5 млн)
    # полные вклады слагаемых не сохраняются: их читает только граф процесса
    # по маленькой подвыборке, а 1,5 млн словарей — это гигабайты памяти.
    # Ключевой фактор и уверенность сохраняются всегда.
    from .. import config as _cfg
    full_contrib = n <= _cfg.CONTRIB_FULL_LIMIT

    out: List[Decision] = []
    for i in range(n):
        key = keys_l[i]
        row = terms_rows[i]
        ck = (key, dec_l[i], row[2] >= 0)
        label = label_cache.get(ck)
        if label is None:
            label = _key_factor_label(key, {"risk": row[2]}, scen, dec_l[i])
            label_cache[ck] = label
        if full_contrib:
            contrib = dict(zip(_TERMS, row))
            contrib["base"] = base_r
        else:
            contrib = {}
        out.append(Decision(
            decision=dec_l[i], confidence=confr[i],
            key_factor=label, V=Vr[i], contrib=contrib, key_term=key,
        ))
    return out
