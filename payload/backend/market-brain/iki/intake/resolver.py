"""Резолвер сценариев — свободная стратегия → структурная ScenarioSpec.

Входная дверь автопилота: переводит запрос словами в рычаги, которые движок
реально умеет. Разбор ОДИН и детерминированный: эвристика по намерению и
ключевым словам, с валидацией по закрытому словарю рычагов — всё, что в него не
ложится (визы, логистика, право, налоги), уходит в ``unmodeled``, а не
изобретается.

Ветка внешней модели отсюда убрана вместе с внешним слоем: через неё наружу
уходил запрос клиента с географией и продуктом. Это обрывок, но обрывок
сведений о бизнесе, а платформа обещает не отправлять наружу и обрывков.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from ..wde.model import content_hash
from .a1_parse import parse_query
from .scenario_spec import ScenarioSpec, ALLOWED_LEVERS


# --------------------------------------------------------------------------
# Эвристика оффлайн (детерминированная)
# --------------------------------------------------------------------------
_GEO_HINTS = {
    "US": ("сша", "usa", " us ", "америк", "штат", "united states"),
    "RU": ("росси", "russia", " рф "),
    "KZ": ("казахстан", "kazakhstan"),
    "UZ": ("узбекистан", "uzbekistan", "ташкент"),
}


def _detect_geo(query: str) -> Optional[str]:
    q = f" {query.lower()} "
    for code, hints in _GEO_HINTS.items():
        if any(h in q for h in hints):
            return code
    return None


def _offline_resolve(query: str, geo: Optional[str], product: Optional[str]
                     ) -> ScenarioSpec:
    parsed = parse_query(query)
    q = query.lower()
    prod = product or getattr(parsed, "product_hint", None) or "consumer_credit"
    tgeo = geo or _detect_geo(query) or getattr(parsed, "geo_hint", None) or "UZ"

    spec = ScenarioSpec(query=query, geo=tgeo, product=prod, source="offline")
    lv: Dict[str, float] = {}
    conf = 0.7

    # направление хода (разводим «ставку» и «цену», чтобы не мисроутить)
    hike = any(h in q for h in ("подня", "повыс", "ужесточ", "удорож", "дороже",
                                "увелич"))
    cut = any(h in q for h in ("сниз", "пониз", "смягч", "дешевл", "скидк", "урез"))
    price_ctx = any(h in q for h in ("цен", "дороже", "дешевл", "удорож", "скидк"))

    if any(h in q for h in ("рассроч", "installment", "0%", "беспроцент")):
        spec.decision_type = "pricing_ease"
        lv["price_change"] = -0.05
        lv["media.sentiment"] = 0.05
        spec.assumptions.append("рассрочка/льготные условия → смягчение ценового барьера")
    elif "ставк" in q:                       # монетарная политика — рут ЦБ
        spec.decision_type = "rate_change"
        d = -0.05 if (cut and not hike) else 0.05
        lv["central_bank.policy_rate"] = d
        lv["price_change"] = d               # ставка вверх → дороже кредит, и наоборот
        spec.assumptions.append(
            ("снижение" if d < 0 else "повышение") + " ставки ЦБ")
    elif hike and price_ctx:                 # ход ФИРМЫ вверх по цене (не рут ЦБ)
        spec.decision_type = "price_change"
        lv["price_change"] = 0.05
        spec.assumptions.append("повышение цены как прямой ход фирмы")
    elif cut or price_ctx:                    # снижение цены / скидка
        spec.decision_type = "price_change"
        lv["price_change"] = -0.10
        spec.assumptions.append("снижение цены как прямой ход")
    elif any(h in q for h in ("выйти на рынок", "войти", "вход в рынок", "enter",
                              "экспанс", "выход на")):
        spec.decision_type = "market_entry"
        lv["market.trust"] = 0.08
        lv["media.sentiment"] = 0.05
        spec.assumptions.append("вход на рынок: местное присутствие постепенно "
                                "строит доверие сегмента")
        spec.unmodeled += ["регуляторный вход/лицензии", "логистика и каналы сбыта"]
        conf = 0.5
    elif any(h in q for h in ("маркетинг", "реклам", "кампан", "продвиж")):
        spec.decision_type = "marketing"
        lv["media.sentiment"] = 0.12
        spec.assumptions.append("маркетинг → рост настроения/осведомлённости")
    elif any(h in q for h in ("экспорт", "export", "вывоз")):
        spec.decision_type = "export"
        spec.unmodeled += ["тарифы/пошлины", "валютный риск", "логистика"]
        conf = 0.45
    else:
        spec.decision_type = "unknown"
        conf = 0.4

    # аутсорс/локальные работники как КАНАЛ входа (не отдельный рычаг движка)
    if any(h in q for h in ("аутсорс", "outsourc", "местных работ", "локальны работ",
                            "американских работ")):
        lv["market.trust"] = max(lv.get("market.trust", 0.0), 0.08)
        spec.assumptions.append("аутсорс локальных работников → канал присутствия/"
                                "доверия на целевом рынке")
        spec.unmodeled += ["визы/миграционное право", "трудовое законодательство",
                           "стоимость и качество аутсорса"]

    spec.levers = lv
    spec.confidence = conf
    if conf < 0.5:
        spec.clarifying_question = (
            "уточните конкретный ход: цена/условия/канал входа/бюджет — от него "
            "зависит и механизм, и величина эффекта")
    return spec.validate()


_CACHE: Dict[str, ScenarioSpec] = {}


def resolve_scenario(query: str, geo: Optional[str] = None,
                     product: Optional[str] = None, mode: Optional[str] = None,
                     analyst: Any = None) -> ScenarioSpec:
    """Свободный запрос → валидированная ScenarioSpec. Разбор всегда локальный.

    Args:
        query: запрос словами.
        geo: подсказка географии.
        product: подсказка продукта.
        mode: исторический аргумент, не влияет ни на что.
        analyst: исторический аргумент, не используется.
    """
    import copy
    # Инъецированный analyst НЕ отражён в ключе кэша → не кэшируем (иначе тесты/
    # спец-клиенты кросс-контаминируют). code-review #21.
    if analyst is not None:
        return _offline_resolve(query, geo, product)

    # из кэша отдаём КОПИЮ: мутацией вызывающего кэш отравить нельзя
    key = "k_" + content_hash(query, geo, product, mode, False)[:16]
    if key in _CACHE:
        return copy.deepcopy(_CACHE[key])

    # Разбор сценария — только свой. Ветка внешнего резолвера убрана вместе с
    # внешним слоем: через неё наружу уходил запрос клиента с географией и
    # продуктом, а это сведения о бизнесе, пусть и обрывком.
    offline = _offline_resolve(query, geo, product)
    _CACHE[key] = offline
    return copy.deepcopy(offline)


__all__ = ["resolve_scenario", "ScenarioSpec"]
