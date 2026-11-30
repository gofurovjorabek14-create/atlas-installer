# -*- coding: utf-8 -*-
"""Неизменившийся файл не принимается заново.

ЗАМЕР, ИЗ-ЗА КОТОРОГО ЭТО ЗАВЕДЕНО. Демон принимал все источники безусловно,
на каждом проходе. Тридцать пять выгрузок по семь тысяч строк — 245 000
записей, дописываемых в журнал ЗАНОВО каждый раз. В живом журнале оказалось
497 679 строк при 245 000 разных ключей: ровно два прогона одних и тех же
данных.

Цена видна на экране, а не в теории: страница «Где течёт» отвечала 13–21
секунду НА КАЖДОМ заходе, потому что разбор журнала стоит 32 секунды, кэш
обесценивается любой дописью, а демон успевал дописать между запросами.

ПОЧЕМУ НИЧЕГО НЕ ТЕРЯЕТСЯ. Ключ записи выводится из содержимого строки,
поэтому повторный приём неизменного файла даёт ТЕ ЖЕ ключи и схлопывается в
то же самое. Работа делалась, журнал рос, а знание не менялось.

ЧТО ЗДЕСЬ ГЛАВНОЕ — ГРАНИЦЫ ПРОПУСКА. Пропустить можно ТОЛЬКО файл, про
который точно известно, что он тот же. Изменился — принимать. Сбой при
приёме — принимать снова. Источник не файл — принимать как раньше. Иначе
экономия покупается ценой устаревших данных, а это хуже медленного экрана.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from iki.integrations.schema import (ConsentScope, FieldMapping,
                                     IntegrationBinding)
from iki.integrations.store import IntegrationStore, сбросить_кэш
from iki.integrations_daemon import IntegrationsDaemon


class ХабЗаглушка:
    """Считает, сколько раз его позвали принимать."""

    def __init__(self):
        self.позвали = 0

    def sync(self, binding, transport):
        self.позвали += 1

        class Отчёт:
            accepted = 7
            rejected = 0
            records = []
        return Отчёт()


@pytest.fixture
def обстановка(tmp_path, monkeypatch):
    сбросить_кэш()
    файл = tmp_path / "филиал.csv"
    файл.write_text("Филиал,Остаток\nФергана,1000\n", encoding="utf-8")

    хр = IntegrationStore(root=tmp_path / "журналы")
    б = IntegrationBinding(
        binding_id="b1", client_id="t", platform_key="custom_file",
        credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="тест"),
        endpoint=str(файл), name=файл.name,
        field_map=[FieldMapping(source_field="Остаток",
                                target_prop="outstanding_balance")])
    хр.put_binding(б)

    хаб = ХабЗаглушка()
    д = IntegrationsDaemon(store=хр, hub=хаб, secrets={},
                           clock=lambda: time.time())
    # Транспорт и каталог демону не нужны: приём подменён заглушкой, а
    # проверяется именно РЕШЕНИЕ принимать или нет.
    monkeypatch.setattr("iki.integrations_daemon.directory.get_platform",
                        lambda k: type("П", (), {"transport": "file"})())
    monkeypatch.setattr("iki.integrations_daemon.build_transport",
                        lambda *a, **k: object())
    yield д, хр, хаб, файл
    сбросить_кэш()


def test_GLAVNOE_vtoroy_prohod_ne_prinimaet_tot_zhe_fayl(обстановка):
    """САМАЯ ВАЖНАЯ ПРОВЕРКА ФАЙЛА.

    Именно этот повтор дал в живом журнале 497 679 строк вместо 245 000."""
    д, хр, хаб, файл = обстановка

    д._sync_one(хр.bindings()[0], time.time())
    после_первого = хаб.позвали
    итог = д._sync_one(хр.bindings()[0], time.time())

    assert после_первого == 1
    assert хаб.позвали == 1, "неизменившийся файл принят заново"
    assert итог["ok"] is True, "пропуск — это удача, а не сбой"
    assert итог["accepted"] == 0
    assert "не изменился" in итог.get("note", "")


def test_GLAVNOE_izmenivshiysya_fayl_prinimaetsya(обстановка):
    """ВТОРАЯ ГЛАВНАЯ. Экономия, из-за которой данные устаревают, — не
    экономия. Файл изменился — принимать обязательно."""
    д, хр, хаб, файл = обстановка
    д._sync_one(хр.bindings()[0], time.time())

    # Правим файл так, чтобы изменился размер.
    файл.write_text("Филиал,Остаток\nФергана,1000\nАндижан,2000\n",
                    encoding="utf-8")
    д._sync_one(хр.bindings()[0], time.time())

    assert хаб.позвали == 2


def test_GLAVNOE_posle_sboya_istochnik_oprashivaetsya_snova(обстановка,
                                                            monkeypatch):
    """ТРЕТЬЯ ГЛАВНАЯ. Если бы отпечаток запоминался и при сбое, один
    неудачный заход навсегда объявил бы файл принятым, и данные из него не
    попали бы в разбор никогда."""
    д, хр, хаб, файл = обстановка

    def падать(binding, transport):
        raise RuntimeError("источник недоступен")

    monkeypatch.setattr(хаб, "sync", падать)
    сбой = д._sync_one(хр.bindings()[0], time.time())
    assert сбой["ok"] is False

    # Возвращаем рабочий приём — источник обязан быть опрошен.
    monkeypatch.undo()
    monkeypatch.setattr("iki.integrations_daemon.directory.get_platform",
                        lambda k: type("П", (), {"transport": "file"})())
    monkeypatch.setattr("iki.integrations_daemon.build_transport",
                        lambda *a, **k: object())
    итог = д._sync_one(хр.bindings()[0], time.time())

    assert итог["ok"] is True
    assert итог["accepted"] == 7, "после сбоя приём обязан состояться"


def test_setevoy_istochnik_ne_propuskaetsya(обстановка):
    """Про сетевой источник неизвестно, изменился ли он. Пропускать то, о чём
    ничего не известно, нельзя — принимаем как раньше."""
    д, хр, хаб, файл = обстановка
    рек = dict(хр.bindings()[0])
    рек["endpoint"] = "https://пример/выгрузка"

    д._sync_one(рек, time.time())
    д._sync_one(рек, time.time())

    assert хаб.позвали == 2


def test_otpechatok_perezhivaet_perezapusk(обстановка):
    """На этой машине питание пропадает раз в двое суток. Если отпечаток
    жил бы только в памяти, каждый перезапуск дописывал бы в журнал ещё
    245 000 записей."""
    д, хр, хаб, файл = обстановка
    д._sync_one(хр.bindings()[0], time.time())

    # Новый демон и новое хранилище — как после перезапуска платформы.
    сбросить_кэш()
    хр2 = IntegrationStore(root=хр.root)
    хаб2 = ХабЗаглушка()
    д2 = IntegrationsDaemon(store=хр2, hub=хаб2, secrets={},
                            clock=lambda: time.time())
    д2._sync_one(хр2.bindings()[0], time.time())

    assert хаб2.позвали == 0, "отпечаток обязан находиться в журнале заходов"


def test_propusk_viden_v_zhurnale_zahodov(обстановка):
    """Пропуск обязан быть виден: «ничего не делали» и «сделали и ничего не
    изменилось» — разные вещи, и владелец вправе их различать."""
    д, хр, хаб, файл = обстановка
    д._sync_one(хр.bindings()[0], time.time())
    д._sync_one(хр.bindings()[0], time.time())

    заходы = хр.sync_log("b1")

    assert len(заходы) == 2
    assert all(з["ok"] for з in заходы)
    assert all(str(з.get("note") or "").startswith("файл:") for з in заходы)
