# -*- coding: utf-8 -*-
"""Первый экран разводит РАЗНЫХ клиентов по их контурам.

Установок две и клиенты разные: у одного торговля (импорт и оптовая
перепродажа), у другого учебный центр. Выбор на первом экране — единственное,
что их различает, и от него зависит, какие разделы и вкладки человек увидит.

Сторожим:
  • в списке есть отрасль оптовой торговли — без неё торговец не мог выбрать
    себя вовсе: были только розница и логистика, и расчёт шёл по чужой норме;
  • образование в списке есть;
  • правило показа вкладок сверяется по КЛЮЧУ каталога, а не по русским словам
    (первая редакция сверяла со словами «трейд», «торг» — с ключом
    `wholesale_and_trade` не совпадало ничто, и фильтр молча не работал).
"""
from __future__ import annotations

import re
from pathlib import Path

from iki.client_profile import business_categories

ЭКРАН = (Path(__file__).resolve().parents[1] / "iki" / "api" / "web"
         / "app_atlas.html").read_text(encoding="utf-8")


def test_v_spiske_est_optovaya_torgovlya():
    """Клиент-торговец обязан находить себя: он не розница и не перевозчик."""
    ключи = {c["key"] for c in business_categories()}
    assert "wholesale_and_trade" in ключи, sorted(ключи)
    имя = next(c["label"] for c in business_categories()
               if c["key"] == "wholesale_and_trade")
    assert "птов" in имя  # «Оптовая…» в любом падеже


def test_v_spiske_est_obrazovanie():
    ключи = {c["key"] for c in business_categories()}
    assert "education" in ключи


def test_pravilo_pokaza_svereno_po_klyucham_kataloga():
    """Ключи в правиле показа обязаны существовать в каталоге отраслей —
    иначе фильтр сверяется с тем, чего не бывает, и не работает никогда."""
    блок = re.search(r"function can\(id\)\{(.*?)\n\}", ЭКРАН, re.S)
    assert блок, "функция can не найдена"
    ключи_каталога = {c["key"] for c in business_categories()}
    упомянуты = set(re.findall(r'"([a-z_]{4,})"', блок.group(1)))
    # то, что похоже на ключ отрасли, обязано быть в каталоге
    похожие = {к for к in упомянуты if "_" in к or к in ключи_каталога}
    неизвестные = похожие - ключи_каталога
    assert not неизвестные, f"в правиле показа ключи не из каталога: {неизвестные}"


def test_torgovlya_i_obrazovanie_razvedeny():
    """Вкладка одной отрасли не должна быть доступна другой."""
    блок = re.search(r"function can\(id\)\{(.*?)\n\}", ЭКРАН, re.S).group(1)
    цепочка = re.search(r'"цепочка":\s*\[(.*?)\]', блок, re.S)
    учёба = re.search(r'"учёба":\s*\[(.*?)\]', блок, re.S)
    assert цепочка and учёба, "оба отраслевых правила должны быть заданы"
    assert "education" not in цепочка.group(1)
    assert "wholesale_and_trade" not in учёба.group(1)
    assert "education" in учёба.group(1)
    assert "wholesale_and_trade" in цепочка.group(1)
