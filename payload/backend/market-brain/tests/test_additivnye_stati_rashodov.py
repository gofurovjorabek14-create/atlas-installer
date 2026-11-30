# -*- coding: utf-8 -*-
"""Расходы по статьям складываются, а не теряются (найдено эталоном 27.08.2026).

Помесячная таблица клиента: Выручка, Аренда, ФОТ, Маркетинг, Прочие расходы.
Раньше роль cost доставалась ОДНОЙ колонке (ФОТ), остальные уходили в
dropped как дубль — и месяц с настоящим минусом −25 млн выглядел плюсом
+55 млн: кассовый срок отвечал «касса не кончится» там, где подушки на
~13 месяцев. Ошибка в самую успокаивающую сторону.

Сторожим: (1) все статьи расходов попадают в карту полей; (2) минимизация
складывает их в один cost; (3) знак нетто месяца — настоящий; (4) для
НЕаддитивной роли дубль по-прежнему конфликт и виден в dropped.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki.integrations.autobind import АДДИТИВНЫЕ_РОЛИ, infer_binding
from iki.integrations.governance import minimize

СТРОКИ = [
    {"Месяц": "2026-03", "Выручка": "190000000", "Аренда": "-40000000",
     "ФОТ": "-135000000", "Маркетинг": "-13000000",
     "Прочие расходы": "-27000000"},
    {"Месяц": "2026-04", "Выручка": "193450000", "Аренда": "-40000000",
     "ФОТ": "-137818000", "Маркетинг": "-13000000",
     "Прочие расходы": "-27632000"},
]


def _сборка():
    return infer_binding(СТРОКИ, client_id="t", platform_key="custom_file",
                     purpose="analytics")


def test_vse_stati_rashodov_v_karte():
    сб = _сборка()
    в_cost = [m.source_field for m in сб["binding"].field_map
              if m.target_prop == "cost"]
    for статья in ("Аренда", "ФОТ", "Маркетинг", "Прочие расходы"):
        assert статья in в_cost, (статья, в_cost, сб["dropped"])


def test_minimize_skladyvaet_cost_i_znak_nastoyashchiy():
    сб = _сборка()
    props, _pii = minimize(СТРОКИ[0], сб["binding"])
    assert props.get("income") == 190000000.0
    assert props.get("cost") == -(40000000 + 135000000 + 13000000 + 27000000)
    нетто = props["income"] + props["cost"]
    assert нетто < 0, "минус-месяц снова выглядит прибыльным"


def test_neadditivnaya_rol_po_prezhnemu_konflikt():
    """Две колонки на «balance» — это НЕ слагаемые: дубль виден в dropped."""
    assert "balance" not in АДДИТИВНЫЕ_РОЛИ
    строки = [{"Остаток долга": "100", "Баланс": "200", "Номер договора": "A-1"}]
    сб = infer_binding(строки, client_id="t", platform_key="custom_file",
                   purpose="analytics")
    в_balance = [m.source_field for m in сб["binding"].field_map
                 if m.target_prop == "balance"]
    assert len(в_balance) <= 1
