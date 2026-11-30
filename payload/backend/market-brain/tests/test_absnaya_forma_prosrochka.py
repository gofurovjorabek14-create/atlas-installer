# -*- coding: utf-8 -*-
"""Форма выгрузки из АБС: просрочка в днях, а не сумма в деньгах.

НАЙДЕНО НА РЕАЛЬНОМ ФАЙЛЕ клиента («Активные кредиты», 322 договора, 57
колонок из банковской АБС). Колонка «Количество просроченных дней» частично
ловилась синонимом «units» по слову «количество» и уезжала в «штуки» —
просрочка, сердце всего риск-анализа, терялась целиком. А денежная колонка
«Просроченные» (сумма) не должна попадать в overdue_days: день и сум — разное.
"""
from __future__ import annotations

from iki.integrations.autobind import infer_field


def test_kolichestvo_prosrochennyh_dney_eto_overdue_days():
    """Число дней просрочки — в overdue_days, а не в «штуки»."""
    r = infer_field("Количество просроченных дней",
                    ["293", "124", "", "42", ""])
    assert r["target_prop"] == "overdue_days", r


def test_summa_prosrochennye_ne_uezzhaet_v_overdue_days():
    """«Просроченные» — сумма просроченной задолженности в деньгах, НЕ дни.

    Спутать их значит считать просрочку в сумах вместо дней.
    """
    r = infer_field("Просроченные", ["0.00", "150000.00", "0.00"])
    assert r["target_prop"] != "overdue_days", (
        f"денежная колонка ушла в дни просрочки: {r}")


def test_klyuchevye_polya_absnoy_formy_raspoznayutsya():
    """Минимум для риск-анализа: ключ, остаток, ставка, филиал, продукт."""
    случаи = {
        "Код": "pk",
        "Филиал": "region",
        "% ставка": "loan_rate",
        "Общая задолженность": "outstanding_balance",
        "Продукт": "product_ref",
    }
    for имя, ожид in случаи.items():
        r = infer_field(имя, ["x", "y"])
        assert r["target_prop"] == ожид, f"{имя} → {r['target_prop']}, ждали {ожид}"


def test_kreditnyy_sotrudnik_eto_owner():
    """Кто выдал заём — в owner, иначе платформа не найдёт специалиста с
    аномальной просрочкой. Замер: один сотрудник дал 74% выдач в просрочку."""
    r = infer_field("Кредитный сотрудник",
                    ["21 Mamatqulov Azamat", "21 Sayfullayev Samandar"])
    assert r["target_prop"] == "owner", r
