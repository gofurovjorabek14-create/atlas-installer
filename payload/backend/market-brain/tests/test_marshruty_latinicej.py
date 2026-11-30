# -*- coding: utf-8 -*-
"""Адреса маршрутов — только латиницей, и интерфейс зовёт существующие.

ПОВОД. Маршрут назывался «/api/торговля/разбор-папки». Браузер шлёт такой путь
percent-encoded (%D1%82…), сервер сравнивает с кириллической строкой — совпадения
нет НИКОГДА. Экран отвечал «не найдено» при исправной папке с 427 сделками.
Тесты молчали: они звали обработчик напрямую, минуя HTTP. Поймано живой проверкой.

Здесь два сторожа: адреса маршрутов латиницей и каждый fetch(...) из интерфейса
попадает в существующий маршрут сервера."""
from __future__ import annotations

import re
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parents[1]
СЕРВЕР = (КОРЕНЬ / "iki" / "api" / "server.py").read_text(encoding="utf-8")
ЭКРАН = (КОРЕНЬ / "iki" / "api" / "web" / "app_atlas.html").read_text(encoding="utf-8")

_КИРИЛЛИЦА = re.compile(r"[а-яёА-ЯЁ]")


def _маршруты_сервера() -> set:
    """Все строковые адреса, с которыми сервер сравнивает path."""
    из = set()
    for m in re.finditer(r'path\s*==\s*"([^"]+)"', СЕРВЕР):
        из.add(m.group(1))
    for m in re.finditer(r'path\.startswith\("([^"]+)"\)', СЕРВЕР):
        из.add(m.group(1))
    return из


def test_adresa_marshrutov_bez_kirillicy():
    """Кириллический адрес не доедет: браузер шлёт его в процентной записи."""
    плохие = [а for а in _маршруты_сервера()
              if а.startswith("/api/") and _КИРИЛЛИЦА.search(а)]
    assert not плохие, f"маршруты с кириллицей в адресе: {плохие}"


def test_ekran_zovyot_sushchestvuyushchie_marshruty():
    """Каждый fetch(«/api/…») с экрана обязан попадать в маршрут сервера."""
    маршруты = _маршруты_сервера()
    вызовы = set(re.findall(r'fetch\("(/api/[^"?]+)', ЭКРАН))
    нет_такого = []
    for в in вызовы:
        if в in маршруты:
            continue
        # маршруты с префиксом (startswith) считаются найденными
        if any(в.startswith(м) for м in маршруты if м.endswith("/")):
            continue
        нет_такого.append(в)
    assert not нет_такого, f"экран зовёт несуществующие маршруты: {нет_такого}"


def test_marshrut_torgovli_na_meste():
    """Разбор папки купли-продажи — тот самый, что чинили: должен быть латиницей."""
    assert "/api/trade/parse-folder" in _маршруты_сервера()
    assert 'fetch("/api/trade/parse-folder"' in ЭКРАН
