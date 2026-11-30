# -*- coding: utf-8 -*-
"""Ленты торговые/логистические, а фильтр деловой значимости — работает.

ПОВОД. Владелец: «новости/источники подбираются неверно». На живой ленте кабинета
были «AI-picked small-cap stocks are both up +41% MTD», «Domino's Pizza swings to
FY loss», «Back to school: how to save on uniform costs» — источники подбирались
под МФО (WSJ, Investing.com, BBC Business), а не под куплю-продажу товаров.

И второе, хуже: фильтр `is_business_relevant` пропускал **78 новостей из 78** —
он искал деловое слово в ТЕЛЕ заметки, где оно найдётся всегда, а корень
«цен[а-я]*» ловил ещё и «ЦЕНтр». Фильтр, пропускающий всё, — это не фильтр."""
from __future__ import annotations

from iki.worldnews import DEFAULT_SOURCES, is_business_relevant


#: Заголовки, которые обязаны пройти: это и есть новости купли-продажи.
ПО_ДЕЛУ = [
    "Экспорт из Узбекистана за семь месяцев вырос почти на треть — до $17 млрд",
    "Курс доллара в Узбекистане опустился до нового минимума",
    "US-Canada trade war escalates as Trump threatens tariff hike on vehicles",
    "Port congestion in Ningbo delays container shipments",
    "ЦБ утвердил правила для переводов между банковскими счетами",
]

#: Заголовки, которые обязаны отсеяться: ровно то, что владелец видел на экране.
МИМО_КАССЫ = [
    "Центр современного искусства в Ташкенте готовится к открытию",
    "«Зелёная волна» рассчитана на скорость 50−55 км/ч — ЦОДД Ташкента",
    "Сборная выиграла матч со счётом 3:1",
    "Manga-inspired theme park to be built near Paris",
    "Новый сезон сериала выходит на экраны в декабре",
]


def test_lenty_torgovye_i_logisticheskie():
    """Набор источников — про торговлю и логистику, а не про фондовый рынок."""
    ключи = {и.key for и in DEFAULT_SOURCES}
    категории = {и.category for и in DEFAULT_SOURCES}
    assert {"logistics", "trade"} <= категории, категории
    # биржевой спам и общие мировые ленты убраны
    assert "intl.investing" not in ключи
    assert "intl.wsj.world" not in ключи
    assert "intl.bbc.business" not in ключи
    # локальный рынок клиента остался
    assert "uz.gazeta" in ключи and "uz.spot" in ключи
    # у каждого источника есть живой адрес и человеческое имя
    for и in DEFAULT_SOURCES:
        assert и.url.startswith("http"), и.key
        assert и.name and not и.name.startswith(и.key), и.key


def test_filtr_propuskaet_delovoe():
    for з in ПО_ДЕЛУ:
        assert is_business_relevant(з, ""), f"отсеяно по делу: {з}"


def test_filtr_otsevaet_mimo_kassy():
    for з in МИМО_КАССЫ:
        assert not is_business_relevant(з, ""), f"прошло мимо кассы: {з}"


def test_centr_ne_lovitsya_na_cenu():
    """Корень «цен» не должен ловить «Центр» — тот же класс, что «выставка»
    под «ставка»."""
    assert not is_business_relevant("Центр современного искусства", "")
    assert not is_business_relevant("Центральный парк открылся", "")
    assert is_business_relevant("Цены на металл выросли", "")


def test_telo_stati_ne_reshaet():
    """Решает ЗАГОЛОВОК: в теле деловое слово найдётся почти всегда, и фильтр,
    смотревший тело, пропускал 78 из 78."""
    тело = ("Компания сообщила, что рынок готов, а цены на билеты вырастут "
            "из-за роста расходов бизнеса.")
    assert not is_business_relevant("Открытие выставки кошек", тело)
