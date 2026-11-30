"""Детерминированный костяк графа механизмов (L0) — без вызова модели.

Два источника, оба воспроизводимы построчно и не требуют Claude:

* ``code_theory_mechanisms`` — рёбра, УЖЕ зашитые в формулу движка
  (``causal.graph.CAUSAL_EDGES``). Они не гипотезы «на веру»: движок уже так
  считает → уровень ``reference`` (структурно проверено кодом), origin=code_theory.
* ``curated_priors`` — кросс-дисциплинарные приоры, извлечённые как СТРУКТУРА
  (причина→следствие, знак, форма, величина) с провенансом книги, БЕЗ сырого
  текста в модель (жёсткий принцип 1). Уровень ``candidate`` — инертны, пока не
  пройдут предохранители (L3) и не подтвердятся исходами (L4).

Полная дистилляция всего книжного корпуса Claude (build-time) — в ``distill/``;
этот модуль даёт детерминированный, всегда-доступный минимум-костяк.
"""

from __future__ import annotations

from typing import List

from .schema import Mechanism, Provenance, CANDIDATE, REFERENCE


#: направление и локальная сила КАЖДОГО ребра движка, прочитанные из его же кода.
#: Ключ — ``(рут, engine_param)``: у ставки ЦБ два разных канала (kappa_r и a0) с
#: ПРОТИВОПОЛОЖНЫМИ знаками, поэтому одного рута для различения мало.
#:
#: Зачем это вообще. ``sign`` — единственное, что несёт направление в весе ребра
#: (``lenses._edge_weight`` = знак × |величина|). Пока у всех рёбер ``code_theory``
#: стоял ``sign=0``, а они — ЕДИНСТВЕННЫЕ reference-механизмы графа (остальные
#: 9,5 тыс. — candidate, инертны по инварианту), весь причинный слой давал ровно
#: ноль: ``per_mechanism_contributions`` возвращал нули, ``integrate.fuse`` не мог
#: сдвинуть якорь движка ни при каком сценарии, а L4-атрибуция не имела что
#: сверять с исходом. Направление при этом БЫЛО известно — оно зашито в формуле
#: движка, просто не было выписано в граф.
#:
#: Величина — локальная производная в точке do-baseline (``graph._BASELINE``),
#: взятая из тех же констант, что считает движок. Это ЛИНЕАРИЗАЦИЯ: реальные
#: функции клипованы (``_clip`` в калибровке) и нелинейны (логит-доля рынка),
#: поэтому ``magnitude_sd`` намеренно ШИРОКАЯ (см. ``_THEORY_SD_RATIO``) — приор
#: направления твёрдый, приор силы — нет.
_THEORY_EDGE_PRIOR = {
    # calibration.py: price_mult = clip(1 + 2.2·(inflation − anchor)) → kappa_p
    ("central_bank.inflation_rate", "kappa_p"): (
        +1, 2.2, "инфляция ↑ → ценовая чувствительность kappa_p ↑ "
                 "(engine/calibration.py::calibrate_product, множитель 2.2)"),
    # calibration.py: risk_mult = clip(1 + 1.6·(policy_rate − anchor)) → kappa_r
    ("central_bank.policy_rate", "kappa_r"): (
        +1, 1.6, "ставка ↑ → чувствительность к риску kappa_r ↑ "
                 "(engine/calibration.py::calibrate_product, множитель 1.6)"),
    # calibration.py: base_shift = clip(−0.6·(policy_rate − anchor)) → a0
    ("central_bank.policy_rate", "a0"): (
        -1, 0.6, "ставка ↑ → базовая склонность a0 ↓ "
                 "(engine/calibration.py::calibrate_product, множитель −0.6)"),
    # рычаг решения входит в ценовой канал напрямую, коэффициент 1
    ("price_change", "price_change"): (
        +1, 1.0, "рост цены ↑ → ценовой канал ↑ (рычаг входит в V напрямую)"),
    # graph.py: substitutes = 1 + ξ·(1 − share), share — логит-доля (γ=1.2);
    # ∂share/∂comp = γ·s·(1−s) = 1.2·0.25 в симметричном равновесии → ξ·0.3 = 0.15.
    # Дороже конкурент → наша доля ↑ → субституты ↓ → ценовой канал ↓.
    ("market.competitor_rate_rel", "substitutes"): (
        -1, 0.15, "конкурент дороже → наша доля рынка ↑ → субституты ↓ → ценовой "
                  "канал ↓ (causal/graph.py::_overrides_from_market, ξ=0.5, γ=1.2)"),
    # graph.py: a0_shift = μ·sentiment + ν·(trust − trust0), μ=0.20, ν=0.15
    ("media.sentiment", "a0_shift"): (
        +1, 0.20, "настроение СМИ ↑ → сдвиг базовой склонности ↑ "
                  "(causal/graph.py::_MU = 0.20)"),
    ("market.trust", "a0_shift"): (
        +1, 0.15, "доверие рынка ↑ → сдвиг базовой склонности ↑ "
                  "(causal/graph.py::_NU = 0.15)"),
}

#: во сколько раз неопределённость приора силы меньше самой силы. 0.6 — намеренно
#: широко (дом. стиль ``curated_priors``: 0.5–0.75) и намеренно НЕ ≥ 1: при
#: ``sd > |magnitude|`` предохранитель ``safeguards._overfit`` справедливо
#: сообщал бы, что величина не отличима от нуля, а мы утверждаем не величину, а
#: НАПРАВЛЕНИЕ — оно верифицировано кодом движка, не оценено по данным.
_THEORY_SD_RATIO = 0.6


def code_theory_mechanisms() -> List[Mechanism]:
    """Рёбра причина→канал, уже закодированные в движке (см. causal/graph.py).

    Направление и локальная сила берутся из :data:`_THEORY_EDGE_PRIOR` — то есть
    из ТОГО ЖЕ кода, который движок и исполняет. Это не гипотеза «на веру»:
    ``reference`` здесь означает «структурно проверено кодом», исходов эти рёбра
    по-прежнему не видели (до ``promoted`` их поднимает только L4-подтверждение
    реальными исходами, ``verified_by`` остаётся ``human``).

    Ребро, направление которого из кода однозначно НЕ следует, остаётся с
    ``sign=0`` и инертным — честнее молчать, чем выдумать знак."""
    from ..causal import graph
    out: List[Mechanism] = []
    for root, edges in graph.CAUSAL_EDGES.items():
        for (channel, engine_param, propagation) in edges:
            endo = graph.is_endogenous(root)
            sign, mag, why = _THEORY_EDGE_PRIOR.get(
                (root, engine_param), (0, None, ""))
            sd = round(mag * _THEORY_SD_RATIO, 4) if mag is not None else None
            out.append(Mechanism(
                cause_key=root, effect_key=channel, discipline=3,
                mtype="structural", sign=sign, form="mediated",
                magnitude=mag, magnitude_sd=sd,
                scope={"engine_param": engine_param, "propagation": propagation,
                       "endogenous": endo},
                confidence=REFERENCE,
                provenance=Provenance(
                    origin="code_theory",
                    source_ref="iki/causal/graph.py::CAUSAL_EDGES",
                    extractor="human", verified_by="human",
                    note=("ребро закодировано в формуле полезности движка"
                          + ("; " + why if why else
                             "; направление из кода однозначно не следует — sign=0")),
                ),
            ))
    return out


def curated_priors() -> List[Mechanism]:
    """Кросс-дисциплинарные приоры (candidate) с провенансом книги.

    Ключи роднятся с каноничными рутами/каналами движка (graph.ROOT_KEYS,
    каналы V); ключи вне движка (peer_adoption_share, regulator_tightening,
    adoption_level) — приоры для объяснения, они не мутируют движок."""
    P = Provenance
    specs = [
        # 9 Экономика — ставка ЦБ ↓ спрос на кредит; инфляция ↑ ценовую чувствит.
        dict(cause_key="central_bank.policy_rate", effect_key="yes_rate",
             discipline=9, mtype="economic", sign=-1, form="linear",
             magnitude=0.8, magnitude_sd=0.4,
             prov=P("book_distill", "Spiegelhalter, The Art of Statistics")),
        dict(cause_key="central_bank.inflation_rate", effect_key="price",
             discipline=9, mtype="economic", sign=+1, form="linear",
             magnitude=0.6, magnitude_sd=0.4,
             prov=P("book_distill", "макро-приор; Spiegelhalter")),
        # 11 Поведенческая — неприятие потерь: рост цены ↑ штраф риска (LAMBDA=2.25).
        # sign=+1 = ∂risk/∂price_change>0 (цена вверх → риск-штраф вверх → доля «да» вниз).
        dict(cause_key="price_change", effect_key="risk",
             discipline=11, mtype="behavioral", sign=+1, form="threshold",
             magnitude=2.25, magnitude_sd=0.5,
             prov=P("book_distill", "Kahneman–Tversky; отражён в config.LAMBDA")),
        # 10 Психология — настроение СМИ ↑ базовую склонность (доступность/оптимизм)
        dict(cause_key="media.sentiment", effect_key="base",
             discipline=10, mtype="psychological", sign=+1, form="linear",
             magnitude=0.2, magnitude_sd=0.15,
             prov=P("book_distill", "приор доступности; когнитивные искажения")),
        # 12 Социология — конформность/диффузия: доля принявших ↑ принятие (S-кривая)
        dict(cause_key="peer_adoption_share", effect_key="yes_rate",
             discipline=12, mtype="social", sign=+1, form="saturating",
             magnitude=0.4, magnitude_sd=0.25,
             scope={"channel": "social graph"},
             prov=P("book_distill", "норма конформности Аша; диффузия")),
        # 13 Политология — ужесточение регулятора ↑ издержки соответствия
        dict(cause_key="regulator_tightening", effect_key="comply",
             discipline=13, mtype="political", sign=+1, form="linear",
             magnitude=0.5, magnitude_sd=0.3,
             prov=P("book_distill", "институты/регулятор")),
        # 14 Теория игр — дороже конкурент ↑ наша доля (эндогенно, pinned)
        dict(cause_key="market.competitor_rate_rel", effect_key="yes_rate",
             discipline=14, mtype="game", sign=+1, form="linear",
             magnitude=0.5, magnitude_sd=0.3,
             scope={"endogenous": True},
             prov=P("book_distill", "равновесие; market_game")),
        # 5 Сложные системы — обратная связь принятия: path dependence / tipping
        dict(cause_key="adoption_level", effect_key="adoption_level",
             discipline=5, mtype="systemic", sign=+1, form="feedback",
             magnitude=None, magnitude_sd=None,
             prov=P("book_distill", "Miller & Page; Meadows — обратные связи")),
    ]
    out: List[Mechanism] = []
    for s in specs:
        prov = s.pop("prov")
        prov.extractor = "human"
        out.append(Mechanism(confidence=CANDIDATE, provenance=prov, **s))
    return out


def seed_graph() -> List[Mechanism]:
    """Полный детерминированный костяк: код-теория (reference) + приоры (candidate)
    + старый гос-каталог 50×8 (candidate, инертен без впрыска Метатрона — см.
    gov_domains.py) + новая гос-таксономия 50×50 (candidate, тот же префикс
    ключей gov. намеренно — см. gov_taxonomy_v2.py) + 3 вручную отобранных
    моста (candidate, proof-of-concept — см. gov_bridges.py) + масштабированные
    мосты (candidate, IDF-резолвинг без LLM — см. gov_bridges_v2.py) +
    бизнес-таксономия Атласа 10×10 (candidate, префикс ключей atlas. — намеренно
    ИЗОЛИРОВАН от gov-моста Метатрона, см. atlas_taxonomy.py).

    В форке Atlas пакетов gov_domains/gov_taxonomy_v2/gov_bridges*.py физически
    нет (надзорный контур сюда не переносится) -- ImportError по каждому из них
    ловится и источник тихо пропускается. Это безопасно ИМЕННО потому, что все
    эти источники candidate (см. докстринг выше: "инертен без впрыска Метатрона")
    -- на выдачу графа не влияют, пока не подтверждены исходом, так что их
    отсутствие не меняет ни один прогноз, только не даёт задела на будущее
    промоушена gov-механизмов, которого в этом продукте и не должно быть.

    + межсекторные мосты Атласа (candidate, IDF+широта-по-кластерам без LLM —
    порт discovery_engine.py на бизнес-таксономию, см. atlas_discovery.py):
    находки вида «стоимость найма в ритейле ~ стоимость найма в телекоме»
    поверх плоского впрыска 2700 доменов — ради многостороннего анализа
    каждое решение теперь видит связи МЕЖДУ секторами, не только внутри."""
    from .atlas_taxonomy import atlas_taxonomy_mechanisms
    from .atlas_discovery import bridge_mechanisms_from_discovery
    out = (code_theory_mechanisms() + curated_priors() + atlas_taxonomy_mechanisms()
          + bridge_mechanisms_from_discovery())
    try:
        from .gov_domains import gov_catalog_mechanisms
        from .gov_taxonomy_v2 import gov_taxonomy_mechanisms
        from .gov_bridges import curated_bridges
        from .gov_bridges_v2 import scaled_bridges
    except ImportError:
        return out
    return (out + gov_catalog_mechanisms() + gov_taxonomy_mechanisms()
            + curated_bridges() + scaled_bridges())


__all__ = ["code_theory_mechanisms", "curated_priors", "seed_graph"]
