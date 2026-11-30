# -*- coding: utf-8 -*-
"""Цитата из заголовка — не имя конкурента.

Дефект аудита сервер-007. `POST /api/competitors/discover` возвращал:

    {"query": "Образование",
     "candidates": [{"name": "Там лучше получать образование",
                     "mention_count": 1,
                     "example_headlines": ["Экс-россиянка хочет пост…"]}]}

Кавычки-ёлочки в русской новости стоят и вокруг названия организации, и
вокруг прямой речи. Отличить их грамматикой надёжно нельзя; повторяемостью —
можно: о сопернике пишут в нескольких заголовках, случайная фраза попадает в
один.

Цена ошибки: список кандидатов уезжает в реестр отслеживания
(:class:`CompetitorStore`) и дальше во весь стратегический контур — варгейм,
доля рынка, точка кассового надлома «конкурента».
"""
import pytest

from iki.competitors import (МИНИМУМ_УПОМИНАНИЙ, _extract_candidate_names,
                             _похоже_на_имя, discover_candidates)


def _лента(заголовки):
    """Ответ новостного индекса из готовых заголовков — вместо сети."""
    пункты = "".join(
        "<item><title>%s</title><link>http://x/%d</link>"
        "<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item>"
        % (з, i) for i, з in enumerate(заголовки))
    rss = "<rss><channel>%s</channel></rss>" % пункты
    return lambda url: rss


@pytest.mark.parametrize("текст", [
    "Там лучше получать образование",
    "Мы не будем поднимать ставки, заявил глава",
    "Это решение принято в интересах клиентов!",
])
def test_fraza_ne_imya(текст):
    assert not _похоже_на_имя(текст)


@pytest.mark.parametrize("имя", [
    "Kapitalbank", "Нурли Молия", "Национальный банк Узбекистана",
    "Ipak Yuli Bank",
])
def test_nazvanie_organizacii_imya(имя):
    assert _похоже_на_имя(имя)


def test_citata_iz_zagolovka_ne_popadaet_v_kandidaty():
    текст = 'Экс-россиянка хочет пост: «Там лучше получать образование»'
    assert "Там лучше получать образование" not in _extract_candidate_names(текст)


def test_odno_upominanie_ne_delaet_konkurenta():
    """Имя, встретившееся в выдаче один раз, — свойство заголовка."""
    лента = _лента(['В Ташкенте открылся центр «Билим Плюс»'])
    assert discover_candidates("учебные центры", fetch_fn=лента) == []


def test_povtoryayushcheesya_imya_stanovitsya_lidom():
    """Отказ одиночке не должен убивать настоящего кандидата."""
    лента = _лента([
        'В Ташкенте открылся центр «Билим Плюс»',
        'Центр «Билим Плюс» набирает преподавателей',
        'Выручка «Билим Плюс» выросла за год',
    ])
    кандидаты = discover_candidates("учебные центры", fetch_fn=лента)
    имена = [к.name for к in кандидаты]
    assert "Билим Плюс" in имена
    к = [x for x in кандидаты if x.name == "Билим Плюс"][0]
    assert к.mention_count >= МИНИМУМ_УПОМИНАНИЙ


def test_dlinnaya_citata_ne_probivaetsya_povtorom():
    """Повторяемость — второй замок, а не единственный."""
    лента = _лента(['Глава ЦБ: «Там лучше получать образование»'] * 3)
    имена = [к.name for к in discover_candidates("образование", fetch_fn=лента)]
    assert "Там лучше получать образование" not in имена
