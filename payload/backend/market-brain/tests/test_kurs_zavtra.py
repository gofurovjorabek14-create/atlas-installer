# -*- coding: utf-8 -*-
"""Завтрашний кросс ЦБ — тождество с замеренной ошибкой, и отказ без истории.

Сеть подменяется: фальшивый загрузчик отдаёт ЦБ и ЕЦБ на любые даты по
известной формуле, так что «завтра» известно заранее и ошибка обязана быть
около нуля. Второй мир — ЦБ считает кроссы иначе — тогда наивный прогноз
не хуже, и обеспечение падает до ПРАВИЛА.
"""

import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import курс_завтра as кз


def _мир(сдвиг_цб: float = 0.0):
    """ЦБ: доллар растёт по дню; ЕЦБ: единиц за доллар зависит от дня.
    Кросс на день = доллар ЭТОГО дня / фиксинг накануне (+ сдвиг, если ЦБ
    считает иначе) — так ЦБ РУз и считает: завтрашний доллар он печатает
    сегодня, фиксинг берёт вчерашний."""
    def доллар(д: dt.date) -> float:
        return 12000.0 + (д - dt.date(2026, 1, 1)).days * 3.0

    def фиксинг(д: dt.date, к: str) -> float:
        база = {"EUR": 0.92, "RUB": 90.0, "KZT": 480.0, "CNY": 7.2}[к]
        return база * (1 + 0.001 * ((д - dt.date(2026, 1, 1)).days % 7))

    def качать(адрес: str) -> str:
        м = re.search(r"(20\d\d-\d\d-\d\d)", адрес)
        д = dt.date.fromisoformat(м.group(1))
        if "cbu.uz" in адрес:
            вчера = д - dt.timedelta(days=1)
            строки = [{"Ccy": "USD", "Rate": f"{доллар(д):.2f}", "Nominal": "1"}]
            for к in кз.ВАЛЮТЫ:
                кросс = доллар(д) / фиксинг(вчера, к) * (1 + сдвиг_цб)
                строки.append({"Ccy": к, "Rate": f"{кросс:.4f}", "Nominal": "1"})
            return json.dumps(строки)
        return json.dumps({"date": д.isoformat(),
                           "rates": {к: фиксинг(д, к) for к in кз.ВАЛЮТЫ}})
    return качать


def test_tozhdestvo_dayot_oshibku_okolo_nulya():
    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=_мир(), дней_проверки=25)
    assert п["есть"]
    for с in п["кроссы"]:
        assert с["есть"], с
        assert с["ошибка_медиана_%"] < 0.001
        assert с["наивная_ошибка_%"] > с["ошибка_медиана_%"]
        assert с["обеспечение"] == "ТОЖДЕСТВО"


def test_kogda_cb_schitaet_inache_obespechenie_padaet():
    """ЦБ ставит кросс с постоянным сдвигом 3% — расчёт промахивается на 3%,
    наивный «как сегодня» точнее: тождество не подтверждено."""
    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=_мир(0.03),
                   дней_проверки=25)
    евро = next(с for с in п["кроссы"] if с["валюта"] == "EUR")
    assert евро["есть"] and евро["обеспечение"] == "ПРАВИЛО"
    # И число НЕ печатается как прогноз: фраза говорит «не точнее» и отдаёт
    # сегодняшний курс, а не расчётный.
    фраза = next(с for с in п["словами"] if с.startswith("евро"))
    assert "не точнее" in фраза and "сегодняшний курс" in фраза


def test_bez_zavtrashnego_dollara_otkaz():
    """До публикации завтрашнего доллара кросс не считается — именно на
    сегодняшнем долларе первая редакция проигрывала «как сегодня»."""
    def без_завтра(адрес: str) -> str:
        if "cbu.uz" in адрес and "2026-06-02" in адрес:
            raise OSError("ещё не опубликован")
        return _мир()(адрес)

    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=без_завтра)
    assert п["есть"] is False and "на завтра" in п["почему"]


def test_sdvig_fiksinga_nazvan_i_proveren_tem_zhe_sdvigom():
    """Frankfurter отдаёт вчерашний фиксинг (выходные, до 16:00) — ошибка
    меряется тем же сдвигом, и сдвиг стоит в ответе."""
    def вчерашний_фиксинг(адрес: str) -> str:
        if "frankfurter" in адрес:
            м = re.search(r"(20\d\d-\d\d-\d\d)", адрес)
            д = dt.date.fromisoformat(м.group(1)) - dt.timedelta(days=1)
            return _мир()(адрес.replace(м.group(1), д.isoformat()))
        return _мир()(адрес)

    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=вчерашний_фиксинг,
                   дней_проверки=25)
    assert п["есть"]
    евро = next(с for с in п["кроссы"] if с["валюта"] == "EUR")
    assert евро["есть"] and евро["фиксинг_за"] == "2026-05-31"


def test_bez_istorii_otkaz():
    качать = _мир()

    def мало(адрес: str) -> str:
        м = re.search(r"(20\d\d-\d\d-\d\d)", адрес)
        if dt.date.fromisoformat(м.group(1)) < dt.date(2026, 5, 25):
            raise OSError("нет архива")
        return качать(адрес)

    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=мало, дней_проверки=25)
    assert п["есть"]
    assert all(not с["есть"] and "проверочных дней" in с["почему"]
               for с in п["кроссы"])


def test_ecb_molchit_otkaz_s_imenem():
    def без_ецб(адрес: str) -> str:
        if "frankfurter" in адрес:
            raise OSError("тишина")
        return _мир()(адрес)

    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=без_ецб)
    assert п["есть"] is False and "ЕЦБ" in п["почему"]


def test_slovami_bez_tochki_v_drobyah():
    п = кз.прогноз(сегодня=dt.date(2026, 6, 1), качать=_мир(), дней_проверки=25)
    for строка in п["словами"]:
        assert not re.search(r"\d\.\d", строка), строка
