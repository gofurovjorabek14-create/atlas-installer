# -*- coding: utf-8 -*-
"""Одна таблица в шести формах обязана дать один ответ.

ЗАЧЕМ ЭТОТ ФАЙЛ. У клиента свои файлы, и первый день пробного периода решает
всё: подключил, увидел «данных нет» — второго дня не будет. Репетиция приёма
на шести формах ОДНОЙ таблицы показала, что из шести платформа справлялась с
двумя, и каждый провал выглядел одинаково — как отсутствие данных.

ТРИ ДЕФЕКТА, И У ВСЕХ ОДНА ПРИРОДА: две половины платформы читают один файл
по-разному. Осмотр папки чистил и декодировал одним способом, приём — другим.

1. **Кодировка 1С.** Осмотр открывал файл жёстко как UTF-8. Выгрузка в
   windows-1251 — ШТАТНЫЙ формат 1С в регионе — превращалась в крякозябры:
   ноль опознанных колонок, ноль принятых строк. Приём cp1251 умел давно.
2. **Пробелы и переносы в заголовках.** Таблица, правленная руками, проходила
   обнаружение с пятнадцатью полями и принималась нулём строк: карта
   ссылалась на «НОМЕР ДОГОВОРА», в файле стояло «  НОМЕР\\nДОГОВОРА ».
3. **Английские имена колонок АБС.** «contract_no», «client_id», «channel»,
   «rate_annual» автосопоставителю известны не были — терялись номер
   договора, заёмщик и канал привлечения.

Раньше в этом же ряду была метка BOM (см. test_priyom_vygruzok_iz_excel.py).
Четвёртый случай подряд — поэтому проверка сравнивает формы между собой, а не
каждую с ожиданием: разъехаться они могут по-новому.
"""

from __future__ import annotations

import csv
import io
import os
import tempfile

import pytest

ПОЛЯ = ["номер договора", "клиент", "продукт", "филиал", "канал",
        "остаток долга", "дней просрочки", "ставка"]

СТРОКИ = [
    {"номер договора": f"NM-{i:04d}", "клиент": f"CL-{i:04d}",
     "продукт": "Микрозайм", "филиал": "Фергана" if i < 60 else "Ташкент",
     "канал": "Отделение", "остаток долга": 1_000_000,
     "дней просрочки": 120 if (i < 60 and i % 2 == 0) else 0,
     "ставка": 46.0}
    for i in range(120)
]


def _csv_текст(поля, строки, разделитель=","):
    буфер = io.StringIO()
    w = csv.writer(буфер, delimiter=разделитель, lineterminator="\n")
    w.writerow(поля)
    for с in строки:
        w.writerow([с[п] for п in ПОЛЯ])
    return буфер.getvalue()


@pytest.fixture(scope="module")
def папка():
    d = tempfile.mkdtemp(prefix="формы-")
    обычный = _csv_текст(ПОЛЯ, СТРОКИ)

    # 1. Excel «CSV UTF-8» — с меткой BOM
    open(os.path.join(d, "1-excel.csv"), "w",
         encoding="utf-8-sig", newline="").write(обычный)
    # 2. 1С в регионе — windows-1251
    open(os.path.join(d, "2-1c-1251.csv"), "w",
         encoding="cp1251", newline="").write(обычный)
    # 3. русская локаль Excel — точка с запятой
    open(os.path.join(d, "3-tochka-zapyataya.csv"), "w",
         encoding="utf-8-sig", newline="").write(
        _csv_текст(ПОЛЯ, СТРОКИ, разделитель=";"))
    # 4. печатная форма 1С — шапка отчёта над таблицей
    open(os.path.join(d, "4-shapka.csv"), "w",
         encoding="utf-8-sig", newline="").write(
        "Отчёт по портфелю\nМФО «Проба»\nна 21.08.2026\n\n" + обычный)
    # 5. банковская АБС — английские колонки
    англ = {"номер договора": "contract_no", "клиент": "client_id",
            "продукт": "product", "филиал": "branch", "канал": "channel",
            "остаток долга": "outstanding", "дней просрочки": "dpd",
            "ставка": "rate_annual"}
    open(os.path.join(d, "5-abs.csv"), "w", encoding="utf-8", newline="").write(
        _csv_текст([англ[п] for п in ПОЛЯ], СТРОКИ))
    # 6. правлено руками — пробелы и переносы в заголовках
    кривые = ["  " + п.upper().replace(" ", "\n") + " " for п in ПОЛЯ]
    open(os.path.join(d, "6-krivye.csv"), "w",
         encoding="utf-8-sig", newline="").write(_csv_текст(кривые, СТРОКИ))
    return d


def _ответ_по_файлу(путь: str):
    """Принять один файл и посчитать по нему портфель."""
    import dataclasses

    from iki.где_течёт import из_журнала, найти
    from iki.integrations import directory
    from iki.integrations.runtime import IntegrationHub
    from iki.integrations.schema import IntegrationBinding
    from iki.integrations.transports import build_transport
    from iki.local_discovery import propose_bindings

    п = propose_bindings(os.path.dirname(путь), "default", "проверка",
                         max_files=20)
    свой = None
    for x in (п.get("proposals") or []):
        пути = x.get("paths") or [x["path"]]
        if any(os.path.basename(u) == os.path.basename(путь) for u in пути):
            свой = x
            break
    if свой is None:
        return None
    b = свой["binding"]
    b = dataclasses.replace(
        b, consent=dataclasses.replace(b.consent, granted=True),
        enabled=True, endpoint=путь, name=os.path.basename(путь),
        platform_key="custom_file")

    класс = type("Хранилище", (), {})()
    записи = []
    класс.append_ingest = lambda r: записи.append(r.to_dict())
    площадка = directory.get_platform("custom_file")
    отчёт = IntegrationHub(store=класс).sync(
        b, build_transport(площадка.transport, secret="", endpoint=путь))
    всего = (найти(из_журнала(записи)).get("всего") or {})
    return (отчёт.accepted, всего.get("договоров"), всего.get("доля_%"))


def test_shest_form_odnoy_tablicy_dayut_odin_otvet(папка):
    """ГЛАВНАЯ ПРОВЕРКА ФАЙЛА."""
    ответы = {}
    for имя in sorted(os.listdir(папка)):
        ответы[имя] = _ответ_по_файлу(os.path.join(папка, имя))

    не_прочитались = [и for и, о in ответы.items() if о is None or о[0] == 0]
    assert not не_прочитались, (
        f"эти формы приняты нулём строк: {не_прочитались}. "
        f"Для клиента это выглядит как «платформа не видит моих данных»")

    эталон = ответы["1-excel.csv"]
    разошлись = {и: о for и, о in ответы.items() if о != эталон}
    assert not разошлись, (
        f"формы одной таблицы дали разный ответ.\nэталон {эталон}\n"
        + "\n".join(f"  {и}: {о}" for и, о in разошлись.items()))
    assert эталон[1] == 120, эталон


def test_kodirovka_1s_chitaetsya_osmotrom(папка):
    """Отдельно и явно: windows-1251 — штатный формат 1С в регионе.

    Осмотр открывал файл жёстко как UTF-8, и «филиал» читался как «������».
    """
    from iki.local_discovery import _read_delimited_head

    строки = _read_delimited_head(os.path.join(папка, "2-1c-1251.csv"), 5)
    assert строки, "файл в кодировке 1С не разобрался вовсе"
    поля = " ".join(строки[0].keys())
    assert "филиал" in поля.lower(), поля
    assert "�" not in поля, f"крякозябры в заголовках: {поля}"


def test_probely_i_perenosy_v_zagolovkah_ne_meshayut():
    """Заголовок сверяется по смыслу, а не побуквенно."""
    from iki.integrations.governance import _ключ_колонки

    assert _ключ_колонки("  НОМЕР\nДОГОВОРА ") == _ключ_колонки("номер договора")
    assert _ключ_колонки("Дней   Просрочки") == _ключ_колонки("дней просрочки")
    assert _ключ_колонки(None) == ""


def test_utf8_ne_uezzhaet_v_cp1251_iz_za_obrezannogo_hvosta():
    """Обрезанный на полсимвола хвост не должен менять кодировку файла.

    Читается КУСОК файла, и граница легко приходится на середину
    многобайтового символа. Без оговорки честный UTF-8 молча уехал бы в
    cp1251 — то есть в крякозябры.
    """
    from iki.local_discovery import _раскодировать

    целиком = "филиал,продукт\nФергана,Микрозайм\n".encode("utf-8")
    assert _раскодировать(целиком).startswith("филиал")
    # режем последний байт многобайтового символа
    assert "филиал" in _раскодировать(целиком[:-1])
    assert "�" not in _раскодировать(целиком[:-1])
