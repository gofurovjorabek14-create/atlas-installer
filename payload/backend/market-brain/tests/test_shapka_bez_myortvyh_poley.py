# -*- coding: utf-8 -*-
"""Шапка экрана: три поля, из которых два не читал ни один расчёт.

ЧТО БЫЛО. В шапке рядом с названием стояли «Гео», «Период» и «Продукт» —
выглядели как фильтры, которыми настраивают весь экран. Поиск по файлу
интерфейса показал другое:

* значение «Период» не читалось нигде: единственное упоминание ``#per`` во
  всём файле — сама разметка;
* значение «Продукт» не читалось нигде: ``#prod`` только заполняли каталогом
  и никогда не спрашивали.

Второе хуже первого. Поле показывало «Потребительский кредит» — первый пункт
каталога — и тем обещало, что весь экран посчитан по одному продукту. Неправда
дважды: расчёт его не видел, а продукты клиента платформа и так знает из его
выгрузок («Ипотека», «Кредиты МСБ», «Автокредит» — см. iki/точечно.py), и
фиксированный список отраслей ей не нужен.

Ровно этот дефект уже ловили однажды в выпадашке разбора: владелец прядильного
производства получал разбор потребкредита, потому что список перебивал знание
платформы. Тогда починили один экран, а шапку не тронули.

«Гео» — живое (19 обращений), но переехало в «Профиль клиента»: страна у
клиента одна и не меняется от экрана к экрану.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ЭКРАН = (Path(__file__).resolve().parent.parent
         / "iki" / "api" / "web" / "app_atlas.html")


@pytest.fixture(scope="module")
def разметка() -> str:
    return ЭКРАН.read_text(encoding="utf-8")


def _шапка(html: str) -> str:
    м = re.search(r"<header class=\"topbar\">(.*?)</header>", html, re.DOTALL)
    assert м, "шапка не найдена — тест потерял то, что проверяет"
    return м.group(1)


@pytest.mark.parametrize("поле,подпись", [("per", "Период"), ("prod", "Продукт"),
                                          ("geo", "Гео")])
def test_myortvyh_pereklyuchateley_v_shapke_net(разметка, поле, подпись):
    """Ни одного из трёх в шапке быть не должно."""
    шапка = _шапка(разметка)

    assert f'id="{поле}"' not in шапка, f"«{подпись}» вернулось в шапку"


def test_tur_ne_podsvechivaet_togo_chego_net(разметка):
    """Шаги тура ссылаются на элементы по селектору. Если элемент убрали, шаг
    молча пропускается — поломки не видно, но счётчик «N из M» считает его
    наравне с живыми, и номер перескакивает через шаг, которого не показали.

    Проверяются два уже убранных элемента: нижняя панель (её удаляет
    renderDock) и выбор продукта в шапке."""
    м = re.search(r"const STEPS=\[(.*?)\n  \];", разметка, re.DOTALL)

    assert м, "список шагов тура не найден"
    шаги = м.group(1)
    for мёртвый in ("'.dock'", "'#prod'", "'#per'", "'#geo'"):
        assert f"sel:{мёртвый}" not in шаги, f"тур подсвечивает {мёртвый}"


def test_strana_beryotsya_iz_profilya_a_ne_iz_polya(разметка):
    """19 расчётов спрашивают страну через curGeo(). Убрав поле, её надо было
    откуда-то брать — иначе экран молча ушёл бы на другую страну."""
    м = re.search(r"function curGeo\(\)\s*\{(.*?)\}", разметка, re.DOTALL)

    assert м, "curGeo пропала — страну спрашивать нечем"
    тело = м.group(1)
    assert "clientProfile" in тело and "country" in тело
    assert '$("#geo")' not in тело


def test_umolchanie_strany_odno_na_ekrane_i_v_dvizhke(разметка):
    """Экран и движок обязаны подставлять одну и ту же страну, пока профиль не
    загружен. Разойдись они — спрашивали бы про разные страны, и заметить это
    было бы нечем: обе ответили бы числами."""
    from iki.client_profile import СТРАНА_ПО_УМОЛЧАНИЮ, ClientProfile

    м = re.search(r"function curGeo\(\)\s*\{(.*?)\}", разметка, re.DOTALL)
    в_экране = re.search(r'\|\|"([A-Z]{2})"', м.group(1))

    assert в_экране, "в curGeo нет запасного значения страны"
    assert в_экране.group(1) == СТРАНА_ПО_УМОЛЧАНИЮ
    assert ClientProfile().to_dict()["country"] == СТРАНА_ПО_УМОЛЧАНИЮ


def test_strana_hranitsya_v_profile_i_perezhivaet_sohranenie(tmp_path):
    """Страна — настройка развёртывания: заданная один раз, она обязана
    пережить сохранение любых других полей профиля."""
    from iki.client_profile import ClientProfileStore

    хран = ClientProfileStore(root=tmp_path)
    хран.update(country="kz")

    assert хран.get().country == "KZ"

    # Сохранение других полей страну не сбрасывает.
    хран.update(business_category="banking_and_finance")

    assert хран.get().country == "KZ"

    # И переживает перечитывание с диска.
    assert ClientProfileStore(root=tmp_path).get().country == "KZ"


def test_pustaya_strana_ne_stanovitsya_pustotoy_v_zaprose():
    """Пустое поле не должно уходить в расчёт пустой строкой: тогда внешние
    контуры искали бы страну с кодом «» и честно ничего не находили."""
    from iki.client_profile import ClientProfile

    assert ClientProfile(country="").to_dict()["country"] == "UZ"
