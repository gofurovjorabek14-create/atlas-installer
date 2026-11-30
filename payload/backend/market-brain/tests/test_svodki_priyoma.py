# -*- coding: utf-8 -*-
"""Сводки при приёме: экран читает готовые суммы, а не проходит по журналу.

ЗАЧЕМ. Один проход по 2–3 ТБ на обычном диске — 4–6 часов; на флешке — в
разы дольше. Значит пересчитывать всё под каждый экран нельзя в принципе:
новые данные обрабатываются один раз при приёме, сводки хранятся, экраны
читают их за секунды — так устроены банковские хранилища.

Закреплено: (1) `sync` пишет сводку партии тем же накопителем, что и
`ряды()`; (2) на большом журнале (`ЖурналПриёма`) `ряды()` берёт сводку и
даёт ТО ЖЕ, что проход, побитово; (3) повторная синхронизация даёт новое
окно — и новую сводку, старая не подхватывается; (4) без сводки (партия
принята старой версией) проход считает сам и дописывает сводку; (5) сводки
не путают источники и не берутся для отключённого."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from iki import insights
from iki.insights import НакопительРядов, СВОДКА_РЯДОВ, ряды, сбросить_кэш_рядов
from iki.integrations.runtime import IntegrationHub
from iki.integrations.schema import (ConsentScope, FieldMapping,
                                     IntegrationBinding, LAWFUL_BASES)
from iki.integrations.store import IntegrationStore, ЖурналПриёма, сбросить_кэш
from iki.reports.xlsx_writer import XlsxBook, _Cell, _head


@pytest.fixture(autouse=True)
def _лениво(monkeypatch):
    """Все проверки здесь — на ленивом журнале: сводки живут там."""
    monkeypatch.setenv("IKI_INGEST_RESIDENT_ROWS", "0")
    сбросить_кэш()
    сбросить_кэш_рядов()
    yield
    сбросить_кэш()
    сбросить_кэш_рядов()


def _store():
    return IntegrationStore(root=tempfile.mkdtemp())


def _книга(путь: Path, n: int, сдвиг: int = 0) -> Path:
    b = XlsxBook()
    строки = []
    for i in range(n):
        j = i + сдвиг
        м = j % 30                                   # 30 месяцев: ряды длиннее 14 точек
        строки.append([_Cell(f"D-{j % 37:04d}"),
                       _Cell(f"{2023 + м // 12}-{м % 12 + 1:02d}-1{j % 9}"),
                       _Cell(float(1000 + (j * 7919) % 5000)),
                       _Cell(("Ташкент", "Бухара", "Самарканд")[j % 3]),
                       _Cell(("Tadbirkor", "Oila")[j % 2]),
                       _Cell(float((j * 13) % 40) / 100.0)])
    b.add("Платежи", [_head("Договор", "Дата", "Сумма", "Филиал", "Продукт",
                            "Ставка")] + строки)
    b.save(str(путь))
    return путь


def _привязка(путь: Path, bid: str = "b1") -> IntegrationBinding:
    return IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        field_map=[FieldMapping("Договор", "contract_id"),
                   FieldMapping("Дата", "date"),
                   FieldMapping("Сумма", "amount", transform="to_number"),
                   FieldMapping("Филиал", "region"),
                   FieldMapping("Продукт", "product_ref"),
                   FieldMapping("Ставка", "rate", transform="to_number")],
        pk_field="Договор", endpoint=str(путь), name=путь.name, binding_id=bid)


def _принять(st, путь, bid="b1"):
    b = _привязка(путь, bid)
    hub = IntegrationHub(store=st)
    hub.register_binding(b)
    return hub.sync(b, lambda p: "")


def _проходом(записи, имена):
    """Ряды честным проходом, минуя сводки: эталон."""
    return insights._итог_без_сводок(записи, имена)


def test_sync_pishet_svodku_partii(tmp_path):
    st = _store()
    отчёт = _принять(st, _книга(tmp_path / "п.xlsx", 300))
    assert отчёт.accepted == 300
    сбросить_кэш()
    з = st.ingest_log()
    assert isinstance(з, ЖурналПриёма)
    assert з.источники == ["b1"] and "b1" in з.окна
    сводка = st.сводка(СВОДКА_РЯДОВ, "b1", з.окна["b1"])
    assert сводка is not None
    н = НакопительРядов.from_dict(сводка)
    assert н.выбор() == "product_ref"          # два значения — меньше, чем три филиала


def test_ryady_iz_svodki_ravny_prohodu_pobitovo(tmp_path, monkeypatch):
    st = _store()
    _принять(st, _книга(tmp_path / "п.xlsx", 600))
    сбросить_кэш()
    з = st.ingest_log()
    имена = {"b1": "платежи"}
    эталон = _проходом(з, имена)
    assert эталон, "эталон пуст — проверка ничего не проверяет"
    # проход по журналу запрещён: если сводка не подхватилась — упадёт здесь
    monkeypatch.setattr(insights, "_накопить",
                        lambda *_a, **_k: pytest.fail("ряды пошли проходом, а не по сводке"))
    сбросить_кэш_рядов()
    из_сводки = ряды(з, имена)
    assert из_сводки == эталон
    for имя in эталон:
        assert list(из_сводки[имя].items()) == list(эталон[имя].items())


def test_povtornaya_sinhronizatsiya_novoe_okno_i_novaya_svodka(tmp_path):
    st = _store()
    путь = _книга(tmp_path / "п.xlsx", 200)
    _принять(st, путь)
    сбросить_кэш()
    окно1 = st.ingest_log().окна["b1"]
    # файл изменился, партия новая (через > допуска по времени приёма)
    _книга(путь, 260, сдвиг=5)
    hub = IntegrationHub(store=st, clock=lambda: __import__("time").time() + 600.0)
    b = _привязка(путь)
    hub.register_binding(b)
    hub.sync(b, lambda p: "")
    сбросить_кэш()
    з = st.ingest_log()
    окно2 = з.окна["b1"]
    assert окно2 != окно1 and len(з) == 260
    assert st.сводка(СВОДКА_РЯДОВ, "b1", окно2) is not None
    assert ряды(з, {"b1": "п"}) == _проходом(з, {"b1": "п"})


def test_bez_svodki_prohod_schitaet_i_dopisyvaet_svodku(tmp_path, monkeypatch):
    """Партия принята версией без сводок: экран считает проходом и оставляет
    сводку, чтобы следующий заход по журналу не ходил."""
    st = _store()
    _принять(st, _книга(tmp_path / "п.xlsx", 250))
    os.remove(st._p("сводки.ndjson"))
    сбросить_кэш()
    з = st.ingest_log()
    имена = {"b1": "п"}
    первый = ряды(з, имена)
    assert первый == _проходом(з, имена)
    assert st.сводка(СВОДКА_РЯДОВ, "b1", з.окна["b1"]) is not None
    monkeypatch.setattr(insights, "_накопить",
                        lambda *_a, **_k: pytest.fail("сводка дописана, а проход всё равно идёт"))
    сбросить_кэш_рядов()
    assert ряды(з, имена) == первый


def test_dva_istochnika_svodki_ne_putayutsya(tmp_path):
    st = _store()
    _принять(st, _книга(tmp_path / "а.xlsx", 200), bid="bA")
    _принять(st, _книга(tmp_path / "б.xlsx", 150, сдвиг=3), bid="bB")
    сбросить_кэш()
    з = st.ingest_log()
    имена = {"bA": "А", "bB": "Б"}
    assert ряды(з, имена) == _проходом(з, имена)
    assert any(к.startswith("А · ") for к in ряды(з, имена))
    assert any(к.startswith("Б · ") for к in ряды(з, имена))


def test_otklyuchyonnyy_istochnik_ne_beryotsya_iz_svodok(tmp_path):
    st = _store()
    _принять(st, _книга(tmp_path / "а.xlsx", 200), bid="bA")
    _принять(st, _книга(tmp_path / "б.xlsx", 150, сдвиг=3), bid="bB")
    st.delete_binding("bB")
    сбросить_кэш()
    з = st.ingest_log()
    assert з.источники == ["bA"]
    р = ряды(з, {"bA": "А", "bB": "Б"})
    assert р == _проходом(з, {"bA": "А", "bB": "Б"})
    assert not any(к.startswith("Б · ") for к in р)


def test_na_rezidentnom_zhurnale_prohod_kak_ranshe(tmp_path, monkeypatch):
    """Ниже порога журнал — список, сводки ему не нужны и не мешают."""
    monkeypatch.setenv("IKI_INGEST_RESIDENT_ROWS", "1000000")
    st = _store()
    _принять(st, _книга(tmp_path / "п.xlsx", 120))
    сбросить_кэш()
    з = st.ingest_log()
    assert isinstance(з, list)
    assert ряды(з, {"b1": "п"}) == _проходом(з, {"b1": "п"})


def test_nakopitel_i_prohod_odno_i_to_zhe_na_ruchnyh_zapisyah():
    """Накопитель, которым пишется сводка, и `ряды()` по списку — одно."""
    записи = []
    for i in range(300):
        м = i % 30
        записи.append({"binding_id": "x", "pk": f"p{i}", "rid": f"r{i}",
                       "props": {"date": f"{2023 + м // 12}-{м % 12 + 1:02d}-01",
                                 "amount": float(i), "rate": 0.1 + (i % 5) / 100,
                                 "region": ("Север", "Юг")[i % 2],
                                 "client": f"CL-{i:05d}"},
                       "pii_fields": []})
    состояния = insights._накопить(записи)
    assert set(состояния) == {"x"} and состояния["x"].выбор() == "region"
    assert ряды(записи, {"x": "с"}) == insights._итог_без_сводок(записи, {"x": "с"})
