# -*- coding: utf-8 -*-
"""Потоковое чтение журнала приёма: stream_ingest даёт то же, что ingest_log,
но не поднимая весь журнал в ОЗУ.

ЗАМЕР, СТОЯЩИЙ ЗА ЭТИМ. ingest_log держит весь журнал резидентно — 3134 байта
на запись (Python раздувает 500-байтную строку JSON в 3 КБ), и на машине
владельца (свободно ~1,5 ГБ) это потолок ~480 тыс записей: экран падал бы на
чтении своих же принятых данных при миллионах платежей. stream_ingest держит
только метки времени партий (по 8 байт). Здесь закреплено, что при этом он
отдаёт РОВНО те же записи — включая отсечение недописанной/старой партии,
логика которого теперь ОДНА на оба читателя (`_окна_партий`)."""
from __future__ import annotations

import tempfile
import types

from iki.integrations.store import IntegrationStore
from iki.integrations.schema import (ConsentScope, IntegrationBinding,
                                     LAWFUL_BASES)


def _store():
    return IntegrationStore(root=tempfile.mkdtemp())


def _привязка(bid: str) -> IntegrationBinding:
    return IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        endpoint="файл.xlsx", name="файл.xlsx", binding_id=bid)


def _запись(store, bid, pk, t, **props):
    from iki.integrations.schema import IngestRecord
    rec = IngestRecord(binding_id=bid, client_id="t", platform_key="custom_file",
                       pk=pk, props=props or {"x": pk}, pii_fields=[],
                       fetched_at=t, consent_id="c")
    store.append_ingest(rec)


def test_stream_eto_generator():
    st = _store()
    assert isinstance(st.stream_ingest(), types.GeneratorType)


def test_stream_paritet_s_ingest_log_odna_partiya():
    """Одна партия приёма: поток и лог отдают одно и то же множество записей."""
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(50):
        _запись(st, "b1", f"pk{i}", 1000.0 + i * 0.1)   # одна плотная партия
    из_лога = {(r["binding_id"], r["pk"]) for r in st.ingest_log()}
    из_потока = {(r["binding_id"], r["pk"]) for r in st.stream_ingest()}
    assert из_потока == из_лога
    assert len(из_потока) == 50


def test_stream_beryot_tolko_poslednyuyu_partiyu():
    """Повторная синхронизация файла = новая партия. Оба читателя берут
    ПОСЛЕДНЮЮ, старую версию файла отсекают одинаково — это и есть общий
    `_окна_партий`, ради которого логику свели в одно место."""
    st = _store()
    st.put_binding(_привязка("b1"))
    # старая версия файла: 40 договоров, время ~1000
    for i in range(40):
        _запись(st, "b1", f"old{i}", 1000.0 + i * 0.1)
    # новая версия того же файла спустя разрыв > допуска (120с): 45 договоров
    for i in range(45):
        _запись(st, "b1", f"new{i}", 5000.0 + i * 0.1)
    лог = {(r["binding_id"], r["pk"]) for r in st.ingest_log()}
    поток = {(r["binding_id"], r["pk"]) for r in st.stream_ingest()}
    assert поток == лог, "поток и лог разошлись на границе партий"
    # именно новая партия, старой нет
    assert all(pk.startswith("new") for _b, pk in поток)
    assert len(поток) == 45


def test_stream_udalyonnyy_istochnik_ne_vydayotsya():
    """Отключённый источник не идёт ни в лог, ни в поток — правило одно."""
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(30):
        _запись(st, "b1", f"pk{i}", 2000.0 + i * 0.1)
    st.delete_binding("b1")
    assert list(st.stream_ingest()) == []
    assert st.ingest_log() == []
