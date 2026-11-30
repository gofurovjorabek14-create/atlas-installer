# -*- coding: utf-8 -*-
"""Журнал приёма не перечитывается заново на каждый запрос.

ЗАЧЕМ ЗАВЕДЕНО. Журнал читается на КАЖДЫЙ запрос экрана, а на сборку одного
отчёта руководству их пять. Замерено на подключённых выгрузках филиалов:
86 556 записей — 43,5 МБ — разбирались 2,17 с, причём повторный вызов занял
3,04 с, потому что кэша не было вовсе. Пятьдесят выгрузок по семь тысяч строк
дают четверть миллиона записей, и отчёт упирался бы в полминуты чистого
перечитывания одного и того же файла.

ЧЕГО КЭШ НЕ ИМЕЕТ ПРАВА ДЕЛАТЬ. Показывать вчерашние данные. Отпечаток —
размер и время правки файла; журнал append-only, и любая запись меняет оба.
Проверяется именно это: после дописывания старое не возвращается.
"""

from __future__ import annotations

import json
import time

import pytest

from iki.integrations.schema import ConsentScope, IngestRecord, IntegrationBinding
from iki.integrations.store import IntegrationStore, сбросить_кэш


@pytest.fixture(autouse=True)
def чистый_кэш():
    сбросить_кэш()
    yield
    сбросить_кэш()


def запись(х, b, pk: str, значение: float) -> None:
    х.append_ingest(IngestRecord(
        binding_id=b.binding_id, client_id="t", platform_key="custom_file",
        pk=pk, props={"месяц": "2026-01", "сумма": значение},
        pii_fields=[], fetched_at=0.0, consent_id="c"))


def привязка(х) -> IntegrationBinding:
    b = IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="тест"),
        endpoint="f", name="f", enabled=True)
    х.put_binding(b)
    return b


def test_povtornoe_chtenie_ne_razbiraet_fayl_zanovo(tmp_path):
    """ГЛАВНОЕ: второй вызов при неизменном файле берёт разобранное."""
    х = IntegrationStore(root=tmp_path)
    b = привязка(х)
    for н in range(50):
        запись(х, b, f"k{н}", float(н))

    первый = х.ingest_log(None)
    второй = х.ingest_log(None)

    assert len(первый) == 50
    # Тот же объект списка — значит разбор не повторялся.
    assert х._read("ingest.ndjson") is х._read("ingest.ndjson")
    assert len(второй) == 50


def test_GLAVNOE_posle_dopisyvaniya_kesh_ne_vozvrashchaet_staroe(tmp_path):
    """САМАЯ ВАЖНАЯ ПРОВЕРКА ФАЙЛА.

    Кэш, показывающий вчерашние данные, хуже отсутствия кэша: платформа
    отвечает быстро и неправильно, а заметить это нечем — числа выглядят
    как обычно."""
    х = IntegrationStore(root=tmp_path)
    b = привязка(х)
    запись(х, b, "k1", 1.0)

    assert len(х.ingest_log(None)) == 1

    # Время правки может не измениться в пределах разрешения часов, но
    # размер меняется всегда: журнал append-only.
    запись(х, b, "k2", 2.0)

    assert len(х.ingest_log(None)) == 2


def test_shlopnutyy_itog_tozhe_keshiruetsya(tmp_path):
    """Кэшировать разбор было мало, и это выяснилось замером.

    На 243 740 записях «тёплое» чтение заняло 29,6 с против 23,2
    «холодного»: дорог не разбор JSON, а схлопывание — полная сортировка
    журнала по времени приёма, разбор на партии и обход по ключу. Эта работа
    переделывалась заново на каждый вызов, а экран зовёт пять эндпоинтов."""
    х = IntegrationStore(root=tmp_path)
    b = привязка(х)
    for н in range(30):
        запись(х, b, f"k{н}", float(н))

    первый = х.ingest_log(None)
    второй = х.ingest_log(None)

    # Тот же объект списка — значит схлопывание не повторялось.
    assert первый is второй


def test_syroy_razbor_ne_derzhitsya_vmeste_so_shlopnutym(tmp_path):
    """Кэш, из-за которого становится медленнее, — не кэш.

    Сырые записи занимают столько же памяти ещё раз. На четверти миллиона
    записей это дало второй вызов на 30,7 с против 21,1 у первого: машина
    работала под давлением памяти, держа обе копии."""
    import iki.integrations.store as st

    х = IntegrationStore(root=tmp_path)
    b = привязка(х)
    for н in range(20):
        запись(х, b, f"k{н}", float(н))

    х.ingest_log(None)

    assert str(х._p("ingest.ndjson")) not in st._КЭШ


def test_novoe_podklyuchenie_sbrasyvaet_itog(tmp_path):
    """Результат зависит не только от журнала приёма: удалённый источник
    выпадает из выдачи. Значит отпечаток биндингов входит в ключ."""
    х = IntegrationStore(root=tmp_path)
    b1 = привязка(х)
    запись(х, b1, "k1", 1.0)

    assert len(х.ingest_log(None)) == 1

    х.delete_binding(b1.binding_id)

    assert х.ingest_log(None) == []


def test_kesh_razlichaet_raznye_hranilishcha(tmp_path):
    """Два клиента на одной машине не должны видеть журналы друг друга.
    Кэш живёт на уровне модуля, поэтому ключ обязан включать путь."""
    а, б = tmp_path / "а", tmp_path / "б"
    ха, хб = IntegrationStore(root=а), IntegrationStore(root=б)
    ba, bb = привязка(ха), привязка(хб)
    запись(ха, ba, "k1", 1.0)
    for н in range(7):
        запись(хб, bb, f"k{н}", float(н))

    assert len(ха.ingest_log(None)) == 1
    assert len(хб.ingest_log(None)) == 7


def test_pustoy_zhurnal_ne_kesh_iruetsya_kak_oshibka(tmp_path):
    """Отсутствующий файл — это ноль записей, а не сбой, и после появления
    первой записи она обязана быть видна сразу."""
    х = IntegrationStore(root=tmp_path)

    assert х.ingest_log(None) == []

    b = привязка(х)
    запись(х, b, "k1", 1.0)

    assert len(х.ingest_log(None)) == 1


def test_sbros_kesha_zastavlyaet_perechitat(tmp_path):
    """Журнал могли поправить извне — скриптом переноса, копированием с
    флешки. Сброс должен заставить перечитать."""
    х = IntegrationStore(root=tmp_path)
    b = привязка(х)
    запись(х, b, "k1", 1.0)
    первый = х._read("ingest.ndjson")

    сбросить_кэш()

    assert х._read("ingest.ndjson") is not первый
    assert len(х._read("ingest.ndjson")) == 1
