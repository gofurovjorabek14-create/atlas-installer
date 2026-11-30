"""Авто-открытие структуры рынка — число и типы конкурентов БЕЗ ввода клиента.

Раньше клиент сам передавал ``market.n_competitors``. Теперь система выводит это
сама: из семейства продукта и географии (приоры концентрации рынка), уточняясь
любыми сигналами интейка (найденное число игроков/HHI). Детерминированно, офлайн.

Приоры — не магические числа: они отражают типичную концентрацию рынка по классу
продукта (кредит — олигополия банков; микрозаймы — множество МФО; товары — много
игроков). Если интейк принёс реальный сигнал структуры — он главнее приора.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


#: приор концентрации по семейству/классу продукта → (n_competitors, ярлык)
_CONCENTRATION: Dict[str, Any] = {
    "mortgage": (3, "олигополия банков"),
    "consumer_credit": (3, "олигополия банков"),
    "microloan": (6, "фрагментированный (много МФО)"),
    "deposit": (4, "концентрированный (крупные банки)"),
    "term_life": (3, "концентрированный (страховщики)"),
    "health_insurance": (3, "концентрированный (страховщики)"),
    "goods_luxury": (4, "дифференцированная олигополия"),
    "goods_normal": (8, "конкурентный рынок"),
    "goods_necessity": (10, "высококонкурентный (сети/ритейл)"),
}
_DEFAULT = (4, "умеренная конкуренция")

#: грубая поправка на размер/зрелость рынка географии (крупнее рынок → больше игроков)
_GEO_MULT = {"US": 1.6, "RU": 1.3, "KZ": 1.1, "UZ": 1.0, "TJ": 0.8, "KG": 0.8}


def discover_market_structure(product_ref: str, geo: str = "UZ",
                              signals: Optional[Dict[str, Any]] = None
                              ) -> Dict[str, Any]:
    """Вывести структуру рынка (число/тип конкурентов) без ввода клиента.

    ``signals`` — численные сигналы интейка; ``market.n_competitors`` или
    ``market.hhi`` в них главнее приора (реальные данные важнее модели).
    """
    signals = signals or {}
    family = _family_of(product_ref)
    n_prior, label = _CONCENTRATION.get(family, _DEFAULT)
    mult = _GEO_MULT.get((geo or "").upper(), 1.0)
    n = max(1, round(n_prior * mult))
    source = "prior(product_family×geo)"

    # реальный сигнал структуры важнее приора
    if signals.get("market.n_competitors") is not None:
        try:
            n = max(1, int(signals["market.n_competitors"]))
            source = "intake_signal"
        except (TypeError, ValueError):
            pass
    elif signals.get("market.hhi") is not None:
        try:
            hhi = float(signals["market.hhi"])          # 0..10000
            n = max(1, round(10000.0 / max(hhi, 100.0)))  # эффективное число игроков
            source = "intake_hhi"
        except (TypeError, ValueError):
            pass

    return {
        "n_competitors": n,
        "concentration": label,
        "product_family": family,
        "geo": (geo or "").upper(),
        "source": source,
        "note": (f"структура рынка выведена системой ({source}): ~{n} игроков, "
                 f"{label}"),
    }


def _family_of(product_ref: str) -> str:
    """Свести конкретный продукт к семейству-классу концентрации."""
    p = (product_ref or "").lower()
    if p in _CONCENTRATION:
        return p
    if "mortgage" in p or "ипотек" in p:
        return "mortgage"
    if "micro" in p or "микро" in p:
        return "microloan"
    if "credit" in p or "loan" in p or "кредит" in p or "рассроч" in p:
        return "consumer_credit"
    if "deposit" in p or "депозит" in p or "вклад" in p:
        return "deposit"
    if "life" in p or "жизн" in p:
        return "term_life"
    if "health" in p or "медиц" in p:
        return "health_insurance"
    if "luxury" in p or "люкс" in p:
        return "goods_luxury"
    if "necessity" in p or "необходим" in p:
        return "goods_necessity"
    if "goods" in p or "товар" in p:
        return "goods_normal"
    return "goods_normal"


__all__ = ["discover_market_structure"]
