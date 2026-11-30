"""Каталог продуктов и стартовые (Stage 0) коэффициенты движка.

Значения выведены из экономической теории и эмпирики (engine-spec, раздел 4 и
источники раздела 9). Это априорные значения Stage 0: движок с ними запускается и
даёт корректные по направлению результаты. Stage 1 (калибровка на исторических
данных клиента) уточняет их — это остаётся ответственностью Iki (ТЗ 6.2).

Знаки и порядки величин обоснованы; точные числа — предмет калибровки. Часть
приоров семейства ``credit`` (продукт ``mortgage``) откалибрована так, чтобы
воспроизвести проработанный пример ТЗ/engine-spec 5.1 (V ≈ −1.27, 78 %).
"""

from __future__ import annotations

from typing import Dict, List

from ..models import ProductSpec


# income_ref здесь — запасное значение; в рантайме переопределяется медианным
# доходом региона агента (geo.region_income_ref), engine-spec 4.5.
_DEFAULT_INCOME_REF = 8_000_000.0


PRODUCTS: Dict[str, ProductSpec] = {
    # ------------------------------------------------------------------
    # Кредитование (engine-spec 4.1). Спрос на кредит на порядок чувствительнее
    # к сроку/рассрочке, чем к ставке → крупные beta при этих условиях.
    # ------------------------------------------------------------------
    "consumer_credit": ProductSpec(
        key="consumer_credit", family="credit", label="Потребительский кредит",
        a0=0.15, kappa_p=1.10, kappa_y=0.15, kappa_r=0.30, kappa_c=0.35,
        eps_base=0.25, b_inc=0.35, eta=0.80, theta_afford=0.45,
        income_ref=_DEFAULT_INCOME_REF,
        beta={
            "installment": 0.90, "no_installment": -0.90,
            "grace_period": 0.35, "collateral_required": -0.40,
            "digital_onboarding": 0.20, "long_term": 0.55,
        },
    ),
    "microloan": ProductSpec(
        key="microloan", family="credit", label="Микрозаём (МФО)",
        a0=0.05, kappa_p=1.30, kappa_y=0.15, kappa_r=0.25, kappa_c=0.35,
        eps_base=0.30, b_inc=0.40, eta=-0.20, theta_afford=0.50,
        income_ref=_DEFAULT_INCOME_REF,
        beta={
            "installment": 0.80, "no_installment": -0.80,
            "grace_period": 0.30, "digital_onboarding": 0.25,
        },
    ),
    "mortgage": ProductSpec(
        # Крупная финансируемая покупка жилья — продукт примера ТЗ 5.1.
        key="mortgage", family="credit", label="Ипотека / покупка жилья",
        a0=0.30, kappa_p=2.80, kappa_y=0.146, kappa_r=0.10, kappa_c=0.31,
        eps_base=0.50, b_inc=0.35, eta=1.20, theta_afford=0.45,
        income_ref=_DEFAULT_INCOME_REF,
        beta={
            "installment": 0.80, "no_installment": -0.80,
            "grace_period": 0.30, "long_term": 0.40,
        },
    ),

    # ------------------------------------------------------------------
    # Страхование, включая такафул (engine-spec 4.2). Риск-слагаемое положительно.
    # ------------------------------------------------------------------
    "term_life": ProductSpec(
        # «(term life)» в подписи — английский термин в списке, который клиент
        # открывает и читает. По-русски этот продукт называется срочным.
        key="term_life", family="insurance", label="Срочное страхование жизни",
        a0=-0.20, kappa_p=1.00, kappa_y=0.18, kappa_r=0.55, kappa_c=0.30,
        eps_base=0.40, b_inc=0.20, eta=1.10, theta_afford=0.20,
        income_ref=_DEFAULT_INCOME_REF,
        beta={"digital_onboarding": 0.15, "family_rider": 0.30},
    ),
    "health_insurance": ProductSpec(
        key="health_insurance", family="insurance", label="Медицинское страхование",
        a0=-0.10, kappa_p=1.20, kappa_y=0.18, kappa_r=0.50, kappa_c=0.30,
        eps_base=0.60, b_inc=0.20, eta=1.10, theta_afford=0.25,
        income_ref=_DEFAULT_INCOME_REF,
        beta={"digital_onboarding": 0.15, "wide_network": 0.30},
    ),

    # ------------------------------------------------------------------
    # Депозиты и сбережения (engine-spec 4.3). Риск-слагаемое положительно.
    # ------------------------------------------------------------------
    "deposit": ProductSpec(
        key="deposit", family="deposit", label="Депозит / сбережения",
        a0=0.10, kappa_p=0.80, kappa_y=0.15, kappa_r=0.45, kappa_c=0.30,
        eps_base=0.40, b_inc=0.20, eta=1.00, theta_afford=1.00,
        income_ref=_DEFAULT_INCOME_REF,
        beta={"digital_onboarding": 0.20, "capitalization": 0.25},
    ),

    # ------------------------------------------------------------------
    # Общее ценообразование, фаза 2 вне финсектора (engine-spec 4.4).
    # m_inc убывает с доходом (беднее → чувствительнее к цене).
    # ------------------------------------------------------------------
    "goods_necessity": ProductSpec(
        key="goods_necessity", family="general", label="Товар-необходимость",
        a0=0.35, kappa_p=1.00, kappa_y=0.12, kappa_r=0.0, kappa_c=0.0,
        eps_base=0.30, b_inc=0.30, eta=0.50, theta_afford=0.60,
        income_ref=_DEFAULT_INCOME_REF,
        beta={"promo": 0.30, "loyalty": 0.20},
    ),
    "goods_normal": ProductSpec(
        key="goods_normal", family="general", label="Дискреционный товар",
        a0=0.0, kappa_p=1.00, kappa_y=0.18, kappa_r=0.0, kappa_c=0.0,
        eps_base=1.10, b_inc=0.30, eta=1.00, theta_afford=0.50,
        income_ref=_DEFAULT_INCOME_REF,
        beta={"promo": 0.35, "bundle": 0.25},
    ),
    "goods_luxury": ProductSpec(
        key="goods_luxury", family="general", label="Премиум / роскошь",
        a0=-0.35, kappa_p=1.00, kappa_y=0.25, kappa_r=0.0, kappa_c=0.0,
        eps_base=2.00, b_inc=0.30, eta=1.60, theta_afford=0.40,
        income_ref=_DEFAULT_INCOME_REF,
        beta={"exclusivity": 0.30, "installment": 0.30},
    ),
}


def get_product(key: str) -> ProductSpec:
    p = PRODUCTS.get(key)
    if p is None:
        raise KeyError(
            f"Неизвестный продукт '{key}'. Доступны: {', '.join(sorted(PRODUCTS))}."
        )
    return p


def list_products() -> List[Dict[str, str]]:
    return [
        {"key": p.key, "family": p.family, "label": p.label}
        for p in PRODUCTS.values()
    ]
