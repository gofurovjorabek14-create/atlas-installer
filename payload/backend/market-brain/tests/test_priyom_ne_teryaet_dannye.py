# -*- coding: utf-8 -*-
"""Приём данных не должен терять их молча.

Два дефекта, пойманные на живом экране при подключении пятидесяти выгрузок.
Оба — тихая частичная удача, которая выглядит как полная.

ПЕРВЫЙ. Приём .xlsx читал двести строк вместо всего файла: из выгрузки
филиала на семь тысяч строк в платформу попадали первые двести, и на экране
это выглядело успешной синхронизацией — «200 принято», зелёная отметка.
Причём избирательно: CSV в той же функции читается целиком, и один и тот же
портфель в двух форматах давал разные числа.

ВТОРОЙ. Обнаружение сводит файлы одинаковой формы в одно предложение и
пишет «35 файлов». Подключался ровно один — тот, по которому распознали
форму. Клиент видел «подключено» и был уверен, что подключены все.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from iki.integrations.base import FileConnector
from iki.integrations.schema import ConsentScope, IntegrationBinding
from iki.local_discovery import (SAMPLE_ROWS, propose_bindings,
                                 read_file_rows)
from iki.reports.xlsx_writer import XlsxBook, _Cell, _head


def книга(путь: Path, строк: int, колонки=("Месяц", "Сумма")) -> Path:
    b = XlsxBook()
    строки = [[_Cell(f"2026-{(н % 12) + 1:02d}"), _Cell(float(н * 100))]
              for н in range(строк)]
    b.add("Лист", [_head(*колонки)] + строки)
    b.save(str(путь))
    return путь


def привязка(путь: Path) -> IntegrationBinding:
    return IntegrationBinding(
        client_id="t", platform_key="custom_file", credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="тест"),
        endpoint=str(путь), name=путь.name)


def test_GLAVNOE_priyom_xlsx_chitaet_ves_fayl(tmp_path):
    """САМАЯ ВАЖНАЯ ПРОВЕРКА ФАЙЛА.

    Семь тысяч строк должны прийти семью тысячами. Двести — это выборка для
    распознавания полей при обходе диска, и она не имеет отношения к приёму."""
    путь = книга(tmp_path / "портфель.xlsx", 7000)

    # pull() отдаёт ЛЕНИВЫЙ поток (xlsx больше не читается в ОЗУ целиком) —
    # материализуем, чтобы сосчитать: приём по-прежнему берёт весь файл.
    строки = list(FileConnector().pull(привязка(путь), lambda p: ""))

    assert len(строки) == 7000
    assert len(строки) > SAMPLE_ROWS


def test_vyborka_dlya_raspoznavaniya_ostalas_prezhney(tmp_path):
    """Правка не должна утяжелить обход: при разведке файл по-прежнему
    читается выборкой, иначе выгрузка на пятьдесят мегабайт разбирается
    целиком ради шести имён колонок."""
    путь = книга(tmp_path / "большой.xlsx", 3000)

    assert len(read_file_rows(str(путь))) == SAMPLE_ROWS
    assert len(read_file_rows(str(путь), max_rows=0)) == 3000


def test_csv_i_xlsx_dayut_odinakovoe_chislo_strok(tmp_path):
    """Один и тот же портфель в двух форматах обязан дать одни числа.
    Раньше CSV читался целиком, а XLSX обрезался — и расхождение было
    невидимым: оба источника показывали зелёную синхронизацию."""
    строк = 1200
    xlsx = книга(tmp_path / "п.xlsx", строк)
    csv = tmp_path / "п.csv"
    csv.write_text("Месяц,Сумма\n" + "\n".join(
        f"2026-{(н % 12) + 1:02d},{н * 100}" for н in range(строк)),
        encoding="utf-8")

    из_xlsx = list(FileConnector().pull(привязка(xlsx), lambda p: ""))
    из_csv = list(FileConnector().pull(привязка(csv),
                                       lambda p: Path(p).read_text(encoding="utf-8")))

    assert len(из_xlsx) == len(из_csv) == строк


def test_priyom_xlsx_lenivyy_ne_chitaet_knigu_celikom(tmp_path):
    """pull() для xlsx отдаёт ЛЕНИВЫЙ поток, а не материализованный список.

    ЗАМЕР, СТОЯЩИЙ ЗА ЭТИМ: целиковый читатель разбирал файл платежей 6,5 МБ
    в 697 МБ ОЗУ, а на 1,39 млн строк — под 4,6 ГБ, чего на машине владельца
    нет: приём такой выгрузки просто падал бы. Если однажды кто-то вернёт
    pull() к списку «чтобы было проще» — эта проверка упадёт первой, до того
    как большой файл положит машину клиента."""
    import types
    путь = книга(tmp_path / "лениво.xlsx", 300)
    поток = FileConnector().pull(привязка(путь), lambda p: "")
    assert not isinstance(поток, list), "pull() снова материализует книгу в ОЗУ"
    assert isinstance(поток, types.GeneratorType)
    # ленивость не в ущерб полноте: все строки на месте
    assert len(list(поток)) == 300


def test_predlozhenie_nesyot_vse_puti_gruppy(tmp_path):
    """Тридцать пять файлов одной формы должны подключаться все, а не один.

    Само предложение — одно (в этом и смысл группировки: размечать поля один
    раз), но список файлов обязан прийти целиком, иначе подключить их нечем."""
    for н in range(12):
        книга(tmp_path / f"филиал-{н:02d}.xlsx", 20)

    отчёт = propose_bindings(str(tmp_path), client_id="t", purpose="тест")
    предложения = [п for п in отчёт["proposals"] if п.get("binding")]

    assert len(предложения) == 1, "одинаковые формы должны сводиться в одну"
    п = предложения[0]
    assert п["files_in_group"] == 12
    assert len(п["paths"]) == 12
    assert п["paths_truncated"] == 0
    # Путь-представитель обязан быть среди них: по нему распознавали форму.
    assert п["path"] in п["paths"]


def test_obrezka_spiska_putey_nazyvaetsya_chislom(tmp_path, monkeypatch):
    """Молчаливая обрезка — тот же дефект в новом месте. Сколько путей не
    вошло, должно быть сказано числом."""
    import iki.local_discovery as ld
    monkeypatch.setattr(ld, "_МАКС_ПУТЕЙ_В_ГРУППЕ", 4)
    for н in range(9):
        книга(tmp_path / f"ф-{н}.xlsx", 20)

    отчёт = ld.propose_bindings(str(tmp_path), client_id="t", purpose="тест")
    п = [x for x in отчёт["proposals"] if x.get("binding")][0]

    assert len(п["paths"]) == 4
    assert п["paths_truncated"] == 5


def test_raznye_formy_ne_svodyatsya_v_odnu(tmp_path):
    """Группировка идёт по форме данных. Файлы с разными колонками —
    разные источники, и сводить их в одно предложение нельзя: поля у них
    размечаются по-разному."""
    книга(tmp_path / "а.xlsx", 20, колонки=("Месяц", "Сумма"))
    книга(tmp_path / "б.xlsx", 20, колонки=("Дата", "Остаток"))

    отчёт = propose_bindings(str(tmp_path), client_id="t", purpose="тест")
    предложения = [п for п in отчёт["proposals"] if п.get("binding")]

    assert len(предложения) == 2
    for п in предложения:
        assert п["files_in_group"] == 1
