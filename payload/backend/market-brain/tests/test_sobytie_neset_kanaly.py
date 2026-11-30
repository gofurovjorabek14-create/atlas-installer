# -*- coding: utf-8 -*-
"""Событие ленты рождается с каналами воздействия и географией.

До правки 05.09.2026 событие несло только `root_key` (5 из 242 с ключом), а
разбор в девять каналов жил в `iki/macro/extract.py` и до ленты не доезжал.
Сторожится: новость про ставку получает канал стоимости денег и географию;
старая запись журнала без новых полей читается; словарь один — разбор
события совпадает с разбором архива на том же тексте.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki.events import WorldEvent, разобрать_воздействие
from iki.worldnews import NewsItem
from iki.macro.extract import extract_event


def _новость(заголовок: str, выдержка: str = "") -> NewsItem:
    return NewsItem(source_key="uz.cbu.press", title=заголовок, summary=выдержка,
                    link="https://cbu.uz/x", fetched_at=1_700_000_000.0)


def test_novost_pro_stavku_neset_kanal_i_geo():
    с = WorldEvent.from_news_item(_новость(
        "ЦБ Узбекистана повысил ключевую ставку до 15% годовых"))
    assert "cost.finance" in с.impact and с.impact["cost.finance"] > 0
    # География приходит словом разбора («узбекистан»), не кодом страны.
    assert any("узбек" in г.lower() for г in с.geos), с.geos
    д = с.to_dict()
    assert д["impact"] == с.impact and д["geos"] == с.geos


def test_strana_iz_lenty_kogda_v_zagolovke_ne_nazvana():
    """«Для бизнеса снизят предоплату за газ» — страна не названа, лента
    узбекская: география от источника, а не пустота."""
    с = WorldEvent.from_news_item(_новость("Для бизнеса снизят предоплату за газ"))
    assert "узбекистан" in [г.lower() for г in с.geos]
    чужая = NewsItem(source_key="intl.bis", title="Rates held steady",
                     link="https://bis.org/x", fetched_at=1.0)
    assert WorldEvent.from_news_item(чужая).geos == []


def test_staraya_zapis_bez_poley_chitaetsya():
    с = WorldEvent.from_dict({"event_id": "x", "ts": 1.0, "headline": "тест"})
    assert с.impact == {} and с.geos == []


def test_razbor_sobytiya_sovpadaet_s_razborom_arhiva():
    т = "Россия продлила запрет на экспорт дизеля до конца сентября"
    ожидание = extract_event(т, "", source_key="uz.spot")
    воздействие, гео = разобрать_воздействие(т, "", source_key="uz.spot")
    assert воздействие == dict(ожидание.impact) and гео == list(ожидание.geos)


def test_osechka_razbora_ne_ronyaet_priyom(monkeypatch):
    import iki.macro.extract as э

    def падает(*a, **k):
        raise RuntimeError("сломан")

    monkeypatch.setattr(э, "extract_event", падает)
    с = WorldEvent.from_news_item(_новость("Курс доллара вырос"))
    assert с.impact == {} and с.geos == [] and с.headline == "Курс доллара вырос"
