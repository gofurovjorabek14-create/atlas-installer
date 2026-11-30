# -*- coding: utf-8 -*-
"""Приём не копит строки: два потоковых прохода, запись пакетами.

ЗАМЕР. Полный приём миллиона платежей: 587 с, пик ~897 МБ — `sync` складывал
разобранные строки и IngestRecord на каждую до конца файла (O(строк)), а
писал по одной строке миллионом неделимых дописываний. На 5 млн это 4,5 ГБ.

Закреплено: (1) семантика ключа не изменилась — уникальный ключ остаётся
ключом, повтор ключа в файле (журнал событий) даёт суффикс-отпечаток, и
повторный приём того же файла схлопывается; (2) записи отчёта не копятся без
явной просьбы, и это НАЗВАНО (`records_kept`); (3) ленивый файл читается
дважды, а не буферизуется; (4) в журнал ложится ровно всё, пакетами."""
from __future__ import annotations

import tempfile
from pathlib import Path

from iki.integrations.base import FileConnector
from iki.integrations.runtime import IntegrationHub
from iki.integrations.schema import (ConsentScope, FieldMapping,
                                     IntegrationBinding, LAWFUL_BASES)
from iki.integrations.store import IntegrationStore, сбросить_кэш
from iki.reports.xlsx_writer import XlsxBook, _Cell, _head


def _store():
    сбросить_кэш()
    return IntegrationStore(root=tempfile.mkdtemp())


def _книга(путь: Path, строки) -> Path:
    b = XlsxBook()
    b.add("Лист", [_head("Договор", "Сумма")] +
          [[_Cell(д), _Cell(float(с))] for д, с in строки])
    b.save(str(путь))
    return путь


def _привязка(путь: Path, pk_field: str = "Договор") -> IntegrationBinding:
    return IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        field_map=[FieldMapping("Договор", "contract_id"),
                   FieldMapping("Сумма", "amount", transform="to_number")],
        pk_field=pk_field, endpoint=str(путь), name=путь.name,
        binding_id="b1")


def _хаб(st):
    return IntegrationHub(store=st)


def test_unikalnyy_klyuch_ostayotsya_klyuchom(tmp_path):
    st = _store()
    путь = _книга(tmp_path / "реестр.xlsx", [(f"D{i}", i) for i in range(50)])
    b = _привязка(путь)
    _хаб(st).register_binding(b)
    отчёт = _хаб(st).sync(b, lambda p: "")
    assert отчёт.accepted == 50 and отчёт.rejected == 0
    ключи = sorted(r["pk"] for r in st.ingest_log("b1"))
    assert ключи == sorted(f"D{i}" for i in range(50))     # без суффикса


def test_povtor_klyucha_dayot_suffiks_i_ne_teryaet_strok(tmp_path):
    """Журнал платежей: у договора много строк. Каждая обязана дойти."""
    st = _store()
    строки = [(f"D{i % 7}", i) for i in range(70)]         # 7 договоров × 10
    путь = _книга(tmp_path / "платежи.xlsx", строки)
    b = _привязка(путь)
    _хаб(st).register_binding(b)
    отчёт = _хаб(st).sync(b, lambda p: "")
    assert отчёт.accepted == 70
    записи = st.ingest_log("b1")
    assert len(записи) == 70
    assert all(":" in r["pk"] and r["pk"].split(":")[0].startswith("D")
               for r in записи)
    assert sum(r["props"]["amount"] for r in записи) == sum(range(70))


def test_povtornyy_priyom_togo_zhe_fayla_shlopyvaetsya(tmp_path):
    st = _store()
    строки = [(f"D{i % 7}", i) for i in range(70)]
    путь = _книга(tmp_path / "платежи.xlsx", строки)
    b = _привязка(путь)
    _хаб(st).register_binding(b)
    _хаб(st).sync(b, lambda p: "")
    _хаб(st).sync(b, lambda p: "")
    сбросить_кэш()
    assert len(st.ingest_log("b1")) == 70                  # не 140


def test_zapisi_otchyota_ne_kopyatsya_bez_prosby_i_eto_nazvano(tmp_path):
    st = _store()
    путь = _книга(tmp_path / "р.xlsx", [(f"D{i}", i) for i in range(30)])
    b = _привязка(путь)
    _хаб(st).register_binding(b)
    отчёт = _хаб(st).sync(b, lambda p: "")
    assert отчёт.accepted == 30
    assert отчёт.records == [] and отчёт.records_kept is False
    assert отчёт.to_dict()["records_kept"] is False
    отчёт2 = _хаб(st).sync(b, lambda p: "", собирать_записи=True)
    assert len(отчёт2.records) == 30 and отчёт2.records_kept is True


def test_lenivyy_fayl_chitaetsya_dvazhdy_a_ne_buferizuetsya(tmp_path, monkeypatch):
    """xlsx отдаётся потоком; приём обязан открыть его второй раз, а не
    складывать первый проход в память — иначе весь смысл потока потерян."""
    st = _store()
    путь = _книга(tmp_path / "р.xlsx", [(f"D{i}", i) for i in range(40)])
    b = _привязка(путь)
    _хаб(st).register_binding(b)
    вызовов = {"n": 0}
    исходный = FileConnector.pull

    def считающий(self, binding, transport):
        вызовов["n"] += 1
        return исходный(self, binding, transport)

    monkeypatch.setattr(FileConnector, "pull", считающий)
    отчёт = _хаб(st).sync(b, lambda p: "")
    assert отчёт.accepted == 40
    assert вызовов["n"] == 2


def test_spisok_v_pamyati_ne_chitaetsya_dvazhdy_i_ne_kopiruetsya():
    """Вебхук/память/REST отдают список — он используется как есть."""
    from iki.integrations.base import MemoryConnector
    st = _store()
    b = IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        field_map=[FieldMapping("k", "contract_id"),
                   FieldMapping("v", "amount", transform="to_number")],
        pk_field="k", endpoint="", name="память", binding_id="bm")
    st.put_binding(b)
    вызовов = {"n": 0}

    class Считающий(MemoryConnector):
        def pull(self, binding, transport):
            вызовов["n"] += 1
            return super().pull(binding, transport)

    hub = IntegrationHub(store=st, connectors={"file": Считающий()})
    строки = [{"k": f"K{i % 3}", "v": i} for i in range(9)]
    отчёт = hub.sync(b, строки)
    assert вызовов["n"] == 1
    assert отчёт.accepted == 9
    assert len(st.ingest_log("bm")) == 9


def test_otkloneniya_schitayutsya_odin_raz_vo_vtorom_prohode():
    from iki.integrations.base import MemoryConnector
    st = _store()
    b = IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        field_map=[FieldMapping("k", "contract_id")],
        pk_field="k", endpoint="", name="память", binding_id="bm")
    st.put_binding(b)
    hub = IntegrationHub(store=st, connectors={"file": MemoryConnector()})
    отчёт = hub.sync(b, [{"k": "a"}, "не словарь", {"чужое": 1}, {"k": "b"}])
    assert отчёт.accepted == 2
    assert отчёт.rejected == 2
    assert отчёт.reasons == {"non_dict_row": 1, "empty_after_minimization": 1}


def test_paketnaya_zapis_klad_yot_vsyo_do_edinoy(tmp_path):
    """Больше одного пакета (ПАКЕТ=2000): последний, неполный, тоже ложится."""
    st = _store()
    n = IntegrationHub.ПАКЕТ * 2 + 17
    путь = _книга(tmp_path / "р.xlsx", [(f"D{i}", i) for i in range(n)])
    b = _привязка(путь)
    _хаб(st).register_binding(b)
    отчёт = _хаб(st).sync(b, lambda p: "")
    assert отчёт.accepted == n
    сбросить_кэш()
    assert len(st.ingest_log("b1")) == n
    assert sum(1 for _ in st.stream_ingest("b1")) == n


def test_pii_polya_otchyota_bez_povtorov():
    from iki.integrations.base import MemoryConnector
    st = _store()
    b = IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        field_map=[FieldMapping("k", "contract_id"),
                   FieldMapping("ф", "full_name", is_pii=True)],
        pk_field="k", endpoint="", name="память", binding_id="bm")
    st.put_binding(b)
    hub = IntegrationHub(store=st, connectors={"file": MemoryConnector()})
    отчёт = hub.sync(b, [{"k": f"K{i}", "ф": f"Имя {i}"} for i in range(5)])
    assert отчёт.accepted == 5
    assert отчёт.pii_fields_seen == ["full_name"]
    assert отчёт.to_dict()["pii_fields_seen"] == ["full_name"]
