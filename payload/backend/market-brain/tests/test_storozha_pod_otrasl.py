# -*- coding: utf-8 -*-
"""Сторож, которого некому сторожить, — обещание наблюдения, а не строка.

Дефект аудита гран-037. `default_triggers()` отдавал СТАРТОВЫЙ НАБОР ДЛЯ МФО
любому клиенту и про отрасль не спрашивал вовсе: докстрока прямо говорила
«Стартовый набор для МФО», а в папке `iki/mandate/` не было ни одной проверки
отрасли. Учебный центр получал сторожами предельную долговую нагрузку,
просрочку 30+, покрытие ликвидности, концентрацию на сообществе заёмщиков и
сезонность мигрантских переводов из России.

Цена не в лишних строках. Сторож, который не сработает никогда, потому что
метрики у него нет, читается как «риск под присмотром» — и присмотра нет.
"""
import pytest

from iki.mandate.triggers import default_triggers

КРЕДИТНЫЕ = {"T-DSTI", "T-DPD", "T-CONC"}
ДЕНЕЖНЫЕ = {"T-LIQ", "T-REM"}
ОБЩИЕ = {"T-RIVAL", "T-REG"}


def _ид(отрасль):
    return {т.trigger_id for т in default_triggers(отрасль)}


@pytest.mark.parametrize("отрасль", [
    "education", "manufacturing", "wholesale_and_trade", "healthcare",
    "retail_and_ecommerce", "logistics_and_supply_chain",
])
def test_nekreditnoy_otrasli_ne_stavyat_kreditnyh_storozhey(отрасль):
    assert not (_ид(отрасль) & КРЕДИТНЫЕ)


def test_uchebnomu_centru_ne_storozhat_perevody_migrantov():
    """Сезонность переводов из России — мера МФО Узбекистана, не школы."""
    assert "T-REM" not in _ид("education")


def test_kreditnoy_organizacii_storozha_ostayutsya():
    """Отказ соседям не должен снимать наблюдение у тех, кому оно нужно."""
    свои = _ид("banking_and_finance")
    assert КРЕДИТНЫЕ <= свои
    assert ДЕНЕЖНЫЕ <= свои


@pytest.mark.parametrize("отрасль", [
    "", "education", "manufacturing", "banking_and_finance", "insurance",
])
def test_konkurent_i_regulyator_est_u_vseh(отрасль):
    """Общая тема остаётся общей: конкурент и регулятор есть у любого бизнеса."""
    assert ОБЩИЕ <= _ид(отрасль)


def test_otrasl_ne_vybrana_nabor_polnyy():
    """Платформа не угадывает: пустой профиль — прежнее поведение."""
    assert len(default_triggers("")) == 7
