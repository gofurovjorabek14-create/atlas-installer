"""L2-привязки: пограничный столб между словарём книг и движком платформы.

Линзы (L2) оценивают сдвиг доли «да» рыночного сценария, применяя книжные
механизмы. Но словарь книг (`adoption`, `reinforcing_feedback`, `institution_quality`,
`leverage_point`, …) не совпадает с 6 каноническими рутами движка и его каналами.
Этот модуль — ЕДИНСТВЕННАЯ аудируемая граница между двумя словарями.

**Инвариант владельца: ключ книги приоритетнее канонического ключа платформы.**
Там, где понятие живёт в обоих словарях, авторитетна книжная семантика; ключ
платформы лишь ПРИВЯЗАН к книжному, а не наоборот. Поэтому внутри книжного графа
царит словарь книг, а движок касается его только на двух концах:

* вход — :data:`SOURCE_INJECTION`: возмущение сценария (6 рутов) впрыскивается прямо
  в книжные/канальные ключи с полярностью, ЗЕРКАЛЯЩЕЙ ``graph.CAUSAL_EDGES``.
  Исторически это был ОБХОД мостовых рёбер ``code_theory``: у них стоял
  ``sign=0``, и сигнал через них не тёк вовсе. Сейчас направление выписано и в
  сами рёбра (``seed._THEORY_EDGE_PRIOR``) — впрыск остаётся, потому что он
  ведёт возмущение ещё и в КНИЖНЫЕ ключи (`inflation`, `price_sensitivity`,
  `interest_rate`, `sentiment`, `competition`, `trust`…), которых у движка нет.
  Следствие: до канальных ключей (`price`/`risk`/`base`) сигнал доходит двумя
  путями — прямым впрыском и мостовым ребром с затуханием. На АТРИБУЦИЮ это не
  влияет (вклад ребра считается от ``U[причина]``, а причина мостов — сам рут,
  куда ничто не втекает), но силу линз на канальных цепочках слегка завышает.
* выход — :data:`BOOK_SINK_POLARITY` поверх каналов движка: книжный ключ с
  однозначным направленным смыслом (принятие/спрос vs издержка/риск) даёт знак
  вклада в долю «да». При коллизии берётся книжное определение (приоритет книги).

Ничего не выводится из исходов и ничего не мутирует движок: это статичная,
детерминированная, человеко-читаемая карта (build-time решение владельца).
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from ..causal import graph


# ==========================================================================
# Параметры распространения по книжному графу (bounded-hop + затухание)
# ==========================================================================
#: сколько хопов книжных цепочек проходит сигнал сценария (петли обратной связи
#: делают граф циклическим — жёсткая граница + затухание держат его конечным).
MAX_HOPS = 5
#: затухание на хоп (<1): каждый следующий книжный шаг вносит меньше, петли сходятся.
DAMPING = 0.5


# ==========================================================================
# ВЫХОД книжного графа → доля «да» (стоки), приоритет книжных ключей
# ==========================================================================
#: канонические каналы движка → знак вклада в долю «да» (полярность V-слагаемого).
CANONICAL_CHANNEL_POLARITY: Dict[str, int] = {
    "yes_rate": +1, "base": +1, "income": +1, "feat": +1, "demo": 0,
    "price": -1, "risk": -1, "afford": -1, "comply": -1, "substitutes": -1,
    "adoption_level": +1,
}

#: книжные ключи с ОДНОЗНАЧНЫМ направленным смыслом → знак к доле «да».
#: Только направленные понятия (принятие/спрос/доверие vs издержка/риск/трение).
#: Структурные формы (reinforcing_feedback, tipping_point, stock, leverage_point,
#: delay) СТОКАМИ не назначаются — форма не есть направление; они достигают доли
#: «да» лишь если книжный граф ведёт их в один из этих направленных ключей.
BOOK_SINK_POLARITY: Dict[str, int] = {
    # рост → больше «да» (принятие / спрос / доверие)
    "adoption": +1, "adoption_level": +1, "peer_adoption": +1,
    "market_share": +1, "demand": +1, "willingness_to_pay": +1,
    "trust": +1, "social_proof": +1, "social_norm": +1,
    "diffusion": +1, "network_diffusion": +1, "knowledge_growth": +1,
    "outcome_quality": +1,
    # рост → меньше «да» (издержка / риск / трение / сопротивление)
    "friction": -1, "switching_cost": -1, "compliance_cost": -1,
    "perceived_risk": -1, "price_sensitivity": -1, "regulation": -1,
    "extraction": -1, "policy_resistance": -1,
}


def sink_polarity(key: str) -> int:
    """Знак вклада ключа в долю «да». Книжное определение приоритетнее канала движка."""
    if key in BOOK_SINK_POLARITY:          # приоритет книги
        return BOOK_SINK_POLARITY[key]
    return CANONICAL_CHANNEL_POLARITY.get(key, 0)


# ==========================================================================
# ВХОД сценария → книжный граф (впрыск), зеркалит graph.CAUSAL_EDGES
# ==========================================================================
#: канонический рут сценария → [(книжный/канальный ключ, знак впрыска)].
#: Знаки зеркалят направления движка (graph.CAUSAL_EDGES + калибровка + приоры
#: неприятия потерь / рыночных overrides). Впрыск идёт В книжный ключ — он остаётся
#: первичным именем (приоритет книги), а сигнал движка лишь «переводится» в него.
SOURCE_INJECTION: Dict[str, List[Tuple[str, int]]] = {
    # ↑ инфляция → ↑ ценовая чувствительность (kappa_p): канал price (−к «да»)
    "central_bank.inflation_rate": [("price", +1), ("inflation", +1),
                                    ("price_sensitivity", +1)],
    # ↑ ставка → ↑ риск (kappa_r) и ↓ базовая склонность (a0)
    "central_bank.policy_rate": [("risk", +1), ("base", -1),
                                 ("interest_rate", +1)],
    # ↑ ценовой рычаг → ↑ канал price и ↑ риск (неприятие потерь, config.LAMBDA)
    "price_change": [("price", +1), ("risk", +1), ("price_increase", +1)],
    # дороже конкурент → ниже субституты для нас (наша доля рынка выше)
    "market.competitor_rate_rel": [("substitutes", -1), ("competition", +1)],
    # ↑ настроение СМИ → ↑ базовая склонность (доступность/оптимизм)
    "media.sentiment": [("base", +1), ("sentiment", +1), ("optimism", +1)],
    # ↑ доверие рынка → ↑ базовая склонность и книжный ключ trust
    "market.trust": [("base", +1), ("trust", +1), ("confidence", +1)],
}


def _merge_signed(field: Dict[str, float], key: str, value: float) -> None:
    """Слить сигнал в поле СУММИРОВАНИЕМ: разные руты движка впрыскивают в один
    канальный ключ (base←sentiment&trust, price←inflation&price_change, risk←
    policy_rate&price_change), а движок эти вклады СУММИРУЕТ — поэтому и здесь
    складываем, иначе меньший/противоположный вклад теряется (code-review #4)."""
    field[key] = field.get(key, 0.0) + value


def scenario_seeds(roots: Dict[str, float]) -> Dict[str, float]:
    """Стартовое поле активаций книжного графа из возмущения сценария.

    Для каждого канонического рута берём отклонение от do-baseline и впрыскиваем
    его со знаком в привязанные книжные ключи (:data:`SOURCE_INJECTION`). Руты без
    отклонения (сценарий их не трогает) сигнала не дают — линзы честно молчат по
    непотревоженным причинам.
    """
    base = graph.reference_vector()
    seeds: Dict[str, float] = {}
    # 1) сами канонические руты — их отклонение сеется как есть: механизмы, чья
    #    причина ПРЯМО рут движка (curated-приоры, code_theory), продолжают работать.
    for root, ref in base.items():
        dev = float(roots.get(root, ref)) - ref
        if abs(dev) >= 1e-12:
            _merge_signed(seeds, root, dev)
    # 2) впрыск возмущения в книжные ключи по SOURCE_INJECTION (обход мостов sign=0).
    for root, injections in SOURCE_INJECTION.items():
        if root in base:
            dev = float(roots.get(root, base[root])) - base[root]
        else:
            dev = float(roots.get(root, 0.0))
        if abs(dev) < 1e-12:
            continue
        for book_key, sign in injections:
            _merge_signed(seeds, book_key, sign * dev)
    # 3) ключи вне канонических рутов и вне SOURCE_INJECTION — уже книжные/граф-
    #    нативные ключи (например, gov.* из iki.brain.gov_domains: Метатрон впрыскивает
    #    напрямую в свой собственный граф, минуя перевод рут→книга, которого для него
    #    и не существует — см. iki.metatron.gov_scenario). Впрыскиваются как есть.
    for key, val in roots.items():
        if key in base or key in SOURCE_INJECTION:
            continue
        dev = float(val)
        if abs(dev) < 1e-12:
            continue
        _merge_signed(seeds, key, dev)
    return seeds


__all__ = [
    "MAX_HOPS", "DAMPING", "CANONICAL_CHANNEL_POLARITY", "BOOK_SINK_POLARITY",
    "sink_polarity", "SOURCE_INJECTION", "scenario_seeds",
]
