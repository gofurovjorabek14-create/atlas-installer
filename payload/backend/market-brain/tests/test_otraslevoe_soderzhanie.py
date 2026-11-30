# -*- coding: utf-8 -*-
"""Выбор отрасли меняет СОДЕРЖАНИЕ, а не только меню.

ПОВОД — прямая жалоба владельца: «когда я выбираю образование, почему мне
выходят новости про продовольствие и нефть?». Выбор отрасли на первом экране
обязан переключать и ленты новостей, и набор факторов давления. Пока отрасль
не выбрана — показывается всё: прятать по незнанию нельзя.
"""
from __future__ import annotations

from iki.client_profile import ClientProfile, resolve_news_sources, ЛЕНТЫ_ОТРАСЛИ
from iki.risk_factors import (обзор, не_мои_каналы, ПОКАЗАТЕЛИ,
                              свои_показатели_для)


def _имена(отрасль):
    # Тот же отбор, что у боевого обзор(), — а не свой пересказ фильтра:
    # собственная копия уже разошлась с боевой (смотрела только на каналы).
    return {п["имя"] for п in свои_показатели_для(отрасль)}


def test_obrazovanie_ne_vidit_neft_i_fraht():
    имена = _имена("education")
    for чужое in ("Нефть", "Газ", "Фрахт", "Ключевая ставка", "Металлы"):
        assert чужое not in имена, f"образованию показывается «{чужое}»"
    # а свои каналы остаются: курс (оплата обучения за рубежом), люди, спрос
    for своё in ("Курс доллара", "Зарплаты", "Безработица",
                 "Регуляторная нагрузка"):
        assert своё in имена, f"у образования пропало «{своё}»"


def test_obrazovanie_ne_vidit_pshenicu_i_roznichnyy_oborot():
    """Вопрос владельца с живого экрана: «зачем в сфере образования эти 2
    пункта?» — в повестке учебного центра стояли «Продовольствие» (пшеница,
    фьючерс) и «Розничный оборот». Их каналы («расходы населения», «выручка»)
    не привязаны ни к одной теме — фильтр тем их не видел. Закрыто точечным
    запретом в профиле отрасли; давление на кошелёк семей платформа показывает
    прямее — зарплатами и безработицей."""
    имена = _имена("education")
    for чужое in ("Продовольствие", "Розничный оборот"):
        assert чужое not in имена, f"образованию показывается «{чужое}»"
    # а у торговца оба остаются: розничный спрос и еда — его хлеб
    имена_торговца = _имена("wholesale_and_trade")
    for своё in ("Продовольствие", "Розничный оборот"):
        assert своё in имена_торговца, f"у торговца пропало «{своё}»"


def test_bez_vybora_pokazano_vsyo():
    """Прятать по незнанию нельзя: без отрасли — все показатели и общие ленты."""
    assert _имена("") == {п["имя"] for п in ПОКАЗАТЕЛИ}
    assert не_мои_каналы(None) == set()
    from iki.risk_factors import не_мои_показатели
    assert не_мои_показатели(None) == set()


def test_lenty_obrazovaniya_svoi():
    л = resolve_news_sources(ClientProfile(business_category="education"))
    ключи = {s.key for s in л}
    assert "intl.icef" in ключи, "нет профильной ленты про студенческие визы"
    # торгово-логистических лент у образования быть не должно
    for чужой in ("intl.gcaptain", "intl.freightwaves", "intl.joc"):
        assert чужой not in ключи, f"образованию подмешана лента {чужой}"
    # локальный контур (его рынок и курс валюты) остаётся
    assert "uz.gazeta" in ключи and "uz.cbu.press" in ключи


def test_lenty_torgovca_torgovye():
    л = resolve_news_sources(ClientProfile(business_category="wholesale_and_trade"))
    ключи = {s.key for s in л}
    assert "intl.gcaptain" in ключи or "intl.joc" in ключи
    assert "intl.icef" not in ключи


def test_yavnye_lenty_profilya_pobezhdayut_otraslevye():
    """Клиент, задавший ленты сам, получает их — отраслевой набор не давит."""
    p = ClientProfile(business_category="education",
                      news_sources=[{"key": "мой", "url": "https://x/rss"}])
    л = resolve_news_sources(p)
    assert [s.key for s in л] == ["мой"]


def test_obzor_nazyvaet_skrytoe_chislom():
    r = обзор([], {}, {}, {}, "education")
    assert r["скрыто_не_ваших"] > 0
    assert r["показателей"] + r["скрыто_не_ваших"] == len(ПОКАЗАТЕЛИ)