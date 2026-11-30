# -*- coding: utf-8 -*-
"""Журнал приёма выше порога не поднимается в ОЗУ — и отдаёт ТЕ ЖЕ записи.

ЗАМЕР, СТОЯЩИЙ ЗА ЭТИМ. `ingest_log` держал 3134 байта на запись: миллион
строк — 3,1 ГБ. Когда серверу понадобилось 7,9 ГБ при 7,8 доступных, Windows
ушла в файл подкачки, и экраны открывались минутами. Выше порога `ingest_log`
теперь отдаёт `ЖурналПриёма` — в памяти только смещения строк по 8 байт.

Здесь закреплено, что ленивый путь — это не «примерно то же», а ровно то же:
множество записей, окно последней партии, отсечение отключённого источника,
схлопывание по ключу (повторная синхронизация в пределах допуска НЕ удваивает
суммы), и что объект ведёт себя как список везде, где контуры так его читают
(`len`, `[0]`, `[-1]`, срезы, двойной обход)."""
from __future__ import annotations

import tempfile

import pytest

from iki.integrations import store as _store_mod
from iki.integrations.schema import (ConsentScope, IntegrationBinding,
                                     IngestRecord, LAWFUL_BASES)
from iki.integrations.store import IntegrationStore, ЖурналПриёма, сбросить_кэш


@pytest.fixture(autouse=True)
def _чистый_кэш():
    сбросить_кэш()
    yield
    сбросить_кэш()


def _store():
    return IntegrationStore(root=tempfile.mkdtemp())


def _привязка(bid: str, platform_key: str = "custom_file") -> IntegrationBinding:
    return IntegrationBinding(
        client_id="t", platform_key=platform_key, credentials_ref="",
        consent=ConsentScope(client_id="t", purpose="risk",
                             lawful_basis=list(LAWFUL_BASES)[0], granted=True),
        endpoint="файл.xlsx", name="файл.xlsx", binding_id=bid)


def _запись(store, bid, pk, t, **props):
    rec = IngestRecord(binding_id=bid, client_id="t", platform_key="custom_file",
                       pk=pk, props=props or {"x": pk, "amount": 10.0},
                       pii_fields=[], fetched_at=t, consent_id="c")
    store.append_ingest(rec)


def _оба(st, **kw):
    """(списком, лениво) — одно хранилище, два порога."""
    сбросить_кэш()
    with _порог(10**9):
        списком = st.ingest_log(**kw)
    сбросить_кэш()
    with _порог(0):
        лениво = st.ingest_log(**kw)
    return списком, лениво


class _порог:
    def __init__(self, n):
        self.n = n

    def __enter__(self):
        import os
        self.было = os.environ.get("IKI_INGEST_RESIDENT_ROWS")
        os.environ["IKI_INGEST_RESIDENT_ROWS"] = str(self.n)

    def __exit__(self, *_):
        import os
        if self.было is None:
            os.environ.pop("IKI_INGEST_RESIDENT_ROWS", None)
        else:
            os.environ["IKI_INGEST_RESIDENT_ROWS"] = self.было


def _ключи(записи):
    return [(r["binding_id"], r["pk"]) for r in записи]


def test_vyshe_poroga_otdayotsya_zhurnal_a_ne_spisok():
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(30):
        _запись(st, "b1", f"pk{i}", 1000.0 + i * 0.1)
    списком, лениво = _оба(st)
    assert isinstance(списком, list)
    assert isinstance(лениво, ЖурналПриёма)
    assert not isinstance(лениво, list)


def test_paritet_zapisey_i_poryadka_odna_partiya():
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(80):
        _запись(st, "b1", f"pk{i}", 1000.0 + i * 0.1, amount=float(i))
    списком, лениво = _оба(st)
    assert len(лениво) == len(списком) == 80
    assert list(лениво) == списком          # те же словари, тот же порядок


def test_povedenie_spiska_len_indeksy_srezy_dvoynoy_obhod():
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(25):
        _запись(st, "b1", f"pk{i}", 1000.0 + i * 0.1)
    _, з = _оба(st)
    assert len(з) == 25 and bool(з)
    assert з[0]["pk"] == "pk0" and з[-1]["pk"] == "pk24"
    assert [r["pk"] for r in з[:3]] == ["pk0", "pk1", "pk2"]
    assert [r["pk"] for r in з[-2:]] == ["pk23", "pk24"]
    assert [r["pk"] for r in з[::12]] == ["pk0", "pk12", "pk24"]
    assert з[5:5] == []
    with pytest.raises(IndexError):
        з[25]
    # обход не одноразовый: экран зовёт пять контуров подряд по одному объекту
    первый = [r["pk"] for r in з]
    второй = [r["pk"] for r in з]
    assert первый == второй and len(первый) == 25
    assert sum(1 for _ in з) == 25


def test_pustoy_zhurnal_lenivo_pust():
    st = _store()
    st.put_binding(_привязка("b1"))
    _, з = _оба(st)
    assert len(з) == 0 and list(з) == [] and not з


def test_okno_posledney_partii_odinakovoe():
    """Повторная синхронизация спустя > допуска = новая партия; берётся
    только она — тем же `_группы_партий`, что и списочный путь."""
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(40):
        _запись(st, "b1", f"old{i}", 1000.0 + i * 0.1)
    for i in range(45):
        _запись(st, "b1", f"new{i}", 5000.0 + i * 0.1)
    списком, лениво = _оба(st)
    assert set(_ключи(лениво)) == set(_ключи(списком))
    assert len(лениво) == 45 and all(pk.startswith("new") for _b, pk in _ключи(лениво))


def test_nepolnaya_partiya_otsekaetsya_odinakovo():
    """Недописанная выгрузка (меньше 60% прежней) не берётся — и признак
    `_incomplete_batches` стоит у обоих путей."""
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(50):
        _запись(st, "b1", f"full{i}", 1000.0 + i * 0.1)
    for i in range(10):
        _запись(st, "b1", f"part{i}", 9000.0 + i * 0.1)
    сбросить_кэш()
    with _порог(10**9):
        списком = st.ingest_log()
        неполные_с = dict(getattr(st, "_incomplete_batches", {}))
    сбросить_кэш()
    with _порог(0):
        лениво = st.ingest_log()
        неполные_л = dict(getattr(st, "_incomplete_batches", {}))
    assert set(_ключи(лениво)) == set(_ключи(списком))
    assert len(лениво) == 50
    assert неполные_л == неполные_с == {"b1": (10, 50)}


def test_povtornaya_sinhronizatsiya_v_predelah_dopuska_ne_udvaivaet():
    """Дважды нажатое «Синхронизировать» за минуту — одна партия с каждой
    строкой по два раза. Списочный путь схлопывает по ключу; ленивый обязан
    тоже, иначе каждая сумма на экране удвоится молча."""
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(30):
        _запись(st, "b1", f"pk{i}", 1000.0 + i * 0.1, amount=1.0)
    for i in range(30):
        _запись(st, "b1", f"pk{i}", 1030.0 + i * 0.1, amount=2.0)   # < 120 с
    списком, лениво = _оба(st)
    assert len(лениво) == len(списком) == 30
    # побеждает последняя по времени приёма — как в списке
    assert all(r["props"]["amount"] == 2.0 for r in лениво)
    assert sum(r["props"]["amount"] for r in лениво) == sum(
        r["props"]["amount"] for r in списком)


def test_otklyuchyonnyy_istochnik_ne_vydayotsya_lenivo():
    st = _store()
    st.put_binding(_привязка("b1"))
    st.put_binding(_привязка("b2"))
    for i in range(20):
        _запись(st, "b1", f"a{i}", 2000.0 + i * 0.1)
        _запись(st, "b2", f"b{i}", 2000.0 + i * 0.1)
    st.delete_binding("b1")
    списком, лениво = _оба(st)
    assert set(_ключи(лениво)) == set(_ключи(списком))
    assert all(b == "b2" for b, _pk in _ключи(лениво)) and len(лениво) == 20


def test_filtr_po_istochniku_i_klientu_lenivo():
    st = _store()
    st.put_binding(_привязка("b1"))
    st.put_binding(_привязка("b2"))
    for i in range(10):
        _запись(st, "b1", f"a{i}", 3000.0 + i * 0.1)
        _запись(st, "b2", f"b{i}", 3000.0 + i * 0.1)
    списком, лениво = _оба(st, binding_id="b2")
    assert _ключи(лениво) == _ключи(списком) and len(лениво) == 10
    списком, лениво = _оба(st, client_id="никто")
    assert len(лениво) == len(списком) == 0


def test_bitaya_stroka_schitaetsya_a_ne_molchit():
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(10):
        _запись(st, "b1", f"pk{i}", 4000.0 + i * 0.1)
    with open(st._p("ingest.ndjson"), "ab") as f:
        f.write(b'44b21d6add"}\n')                      # обрывок, как в живом журнале
    сбросить_кэш()
    with _порог(0):
        з = st.ingest_log()
    assert len(з) == 10
    assert _store_mod.непрочитанные().get(str(st._p("ingest.ndjson"))) == 1


def test_stroka_starogo_formata_razbiraetsya_polnym_json():
    """Строка, чей порядок ключей не совпадает с `IngestRecord.to_dict`,
    идёт через `json.loads` — медленнее, но не теряется."""
    st = _store()
    st.put_binding(_привязка("b1"))
    _запись(st, "b1", "pk0", 5000.0)
    import json
    старая = {"binding_id": "b1", "pk": "старый", "props": {"x": 1},
              "fetched_at": 5000.5, "client_id": "t", "platform_key": "custom_file"}
    with open(st._p("ingest.ndjson"), "ab") as f:
        f.write((json.dumps(старая, ensure_ascii=False) + "\n").encode("utf-8"))
    списком, лениво = _оба(st)
    assert set(_ключи(лениво)) == set(_ключи(списком)) == {("b1", "pk0"), ("b1", "старый")}


def test_klyuch_s_kavychkoy_i_kirillitsey_razbiraetsya():
    st = _store()
    st.put_binding(_привязка("b1"))
    _запись(st, "b1", 'Д-7 "особый" \\ ключ', 6000.0)
    _запись(st, "b1", "обычный", 6000.1)
    списком, лениво = _оба(st)
    assert _ключи(лениво) == _ключи(списком)
    assert ("b1", 'Д-7 "особый" \\ ключ') in _ключи(лениво)


def test_kesh_po_otpechatku_i_sbros_posle_dopisyvaniya():
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(5):
        _запись(st, "b1", f"pk{i}", 7000.0 + i * 0.1)
    сбросить_кэш()
    with _порог(0):
        з1 = st.ingest_log()
        з2 = st.ingest_log()
        assert з2 is з1                       # тот же объект из кэша
        _запись(st, "b1", "pk5", 7000.6)
        з3 = st.ingest_log()
    assert з3 is not з1 and len(з3) == 6 and len(з1) == 5


def test_potokovye_kontury_dayut_to_zhe_na_lenivom_zhurnale():
    """Помесячные ряды (`insights.ряды`) и находки портфеля (`найти`) —
    два главных потребителя журнала на первом экране — на ленивом журнале
    дают то же, что на списке."""
    from iki.insights import ряды
    from iki.находки_портфеля import найти
    st = _store()
    st.put_binding(_привязка("b1"))
    for i in range(120):
        _запись(st, "b1", f"pk{i}", 8000.0 + i * 0.1,
                date=f"2025-{(i % 12) + 1:02d}-15", amount=float(100 + i),
                overdue_days=0 if i % 5 else 45, outstanding_balance=1000.0 + i,
                region="Ташкент" if i % 2 else "Бухара", owner=f"X-{i % 4}")
    списком, лениво = _оба(st)
    assert ряды(лениво, {"b1": "п"}) == ряды(списком, {"b1": "п"})
    assert найти(лениво) == найти(списком)


# ── КЭШ РАЗБОРА: помнить начало партии, но не превращаться в резидентный путь ──
#
# ЗАМЕР, ради которого кэш заведён: первый экран собирает шесть контуров
# портфеля ОДНИМ входом, и они обходят журнал ПЯТНАДЦАТЬ раз — 649 980
# разборов строки ради 43 332 записей. Обход по разобранному быстрее в 60 раз;
# на журнале владельца это 3,15 с → 1,36 с при тех же находках.
#
# Здесь закреплено не «быстрее», а «то же самое»: быстрее — не оправдание.


class _кэш_мб:
    """Бюджет кэша разбора на время проверки. ``0`` — прежнее поведение."""

    def __init__(self, мб):
        self.мб = мб

    def __enter__(self):
        import os
        self.было = os.environ.get("IKI_INGEST_CACHE_MB")
        os.environ["IKI_INGEST_CACHE_MB"] = str(self.мб)

    def __exit__(self, *_):
        import os
        if self.было is None:
            os.environ.pop("IKI_INGEST_CACHE_MB", None)
        else:
            os.environ["IKI_INGEST_CACHE_MB"] = self.было


def _журнал_на(st, n=60, **props):
    if n:
        st.put_binding(_привязка("b1"))
    for i in range(n):
        _запись(st, "b1", f"pk{i}", 9000.0 + i * 0.1, amount=float(i), **props)
    сбросить_кэш()
    with _порог(0):
        return st.ingest_log()


def test_kesh_otdayot_te_zhe_zapisi_na_kazhdom_obhode():
    """Второй и третий обход идут из памяти — и обязаны совпасть с первым."""
    st = _store()
    with _кэш_мб(64):
        ж = _журнал_на(st, 60)
        первый, второй, третий = list(ж), list(ж), list(ж)
    assert первый == второй == третий
    сбросить_кэш()
    with _порог(10**9):                       # путь, где кэша нет вовсе
        assert первый == st.ingest_log()


def test_kesh_ne_vyhodit_za_byudzhet_a_hvost_chitaetsya_s_diska():
    """Бюджет — предел, а не пожелание: не влезло — помнится НАЧАЛО.

    Выигрыш обязан падать плавно. Обрыв («не влезло — не помним ничего»)
    сделал бы кэш бесполезным ровно там, где журнал велик, то есть там, где
    повторный разбор и дорог.
    """
    st = _store()
    with _кэш_мб(0.002):                      # ~2 КБ: хватит на пару записей
        ж = _журнал_на(st, 60)
        всё = list(ж)
        assert 0 < len(ж._разобрано) < len(ж), "ждали НАЧАЛО, а не всё и не ничего"
        assert list(ж) == всё                 # хвост дочитан и совпал
    сбросить_кэш()
    with _порог(10**9):
        assert всё == st.ingest_log()


def test_nol_v_byudzhete_vozvrashchaet_prezhneye_povedenie():
    """`IKI_INGEST_CACHE_MB=0` — журнал не помнит ничего, как до правки."""
    st = _store()
    with _кэш_мб(0):
        ж = _журнал_на(st, 40)
        всё = list(ж)
        assert list(ж) == всё
        assert ж._разобрано == []


def test_vlozhennyy_obhod_ne_zadvaivaet_zapisi():
    """Кэш растёт ПРЯМО ВО ВРЕМЯ обхода — вложенный обход законен.

    Обход самого списка (а не его номеров) выдавал бы записи, дописанные
    соседним обходом, то есть больше записей, чем в журнале. Такой дефект
    зависел бы от того, кто читает журнал одновременно, и потому не ловился
    бы повторением одного и того же вызова.
    """
    st = _store()
    with _кэш_мб(64):
        ж = _журнал_на(st, 50)
        длины = []
        for н, _внешняя in enumerate(ж):
            if н >= 3:
                break
            длины.append(len(list(ж)))
        assert длины == [len(ж)] * 3
        assert len(ж._разобрано) == len(ж)    # инвариант: кэш выровнен
        всё = list(ж)
    сбросить_кэш()
    with _порог(10**9):
        assert всё == st.ingest_log()


def test_perepletyonnye_obhody_ne_dayut_lishnih_zapisey():
    """Два обхода ПО ОЧЕРЕДИ — тот случай, где кэш растёт под ногами.

    Вложенный обход этого не ловит: пока идёт внутренний, внешний стои́т, и
    список не меняется. А вот когда обходы двигают попеременно, первый
    дописывает кэш ровно тогда, когда второй ещё не вышел из его начала.
    Обход самого списка (а не его номеров) выдал бы дописанную запись
    ДВАЖДЫ — из кэша и снова с диска. Лишняя строка в журнале — это лишний
    договор в находках, и заметить его было бы нечем.
    """
    st = _store()
    with _кэш_мб(64):
        ж = _журнал_на(st, 30)
        эталон = list(ж)
        сбросить_кэш()
        with _порог(0):
            ж2 = st.ingest_log()
        а = iter(ж2)
        собрано_а = [next(а), next(а)]         # А наполнил начало кэша
        б = iter(ж2)
        собрано_б = [next(б), next(б)]         # Б снял это начало
        собрано_а.append(next(а))              # А дописал третью — кэш вырос
        собрано_б.extend(б)                    # Б обязан НЕ повторить её
        собрано_а.extend(а)
    assert собрано_б == эталон
    assert собрано_а == эталон


def test_kesh_ne_razezzhaetsya_pri_odnovremennom_chtenii():
    """Сервер многопоточный, и один журнал читают сразу несколько потоков.

    Проверка «в кэше ровно i записей — дописываю i-ю» сама по себе НЕ
    атомарна: два потока проходят её вместе и кладут две записи на одно
    смещение. Кэш разъезжается со смещениями, и обращение по номеру отдаёт
    СОСЕДНЮЮ запись — подмена данных, которую на глаз не отличить.

    ЧЕСТНО О СИЛЕ ЭТОГО СТОРОЖА. Окно гонки — два байт-кода, и оно узкое.
    Замер на сборке БЕЗ замка (12 потоков, 800 записей, переключение потоков
    ускорено до 1e-7): кэш разъехался в ОДНОМ круге из сорока. Значит десять
    кругов ловят сломанный код примерно в четверти прогонов, а не всегда, и
    выдавать это за доказательство нельзя. Замок стои́т не потому, что его
    держит проверка, а потому что проверка «в кэше ровно i записей»
    заведомо не атомарна, а цена промаха — подмена записи соседней.
    Ложных тревог круги не добавляют: при исправном замке кэш выровнен
    всегда.
    """
    import sys as _sys
    import threading as _th

    st = _store()
    with _кэш_мб(0):
        эталон = list(_журнал_на(st, 800))
    with _кэш_мб(64), _порог(0):
        было = _sys.getswitchinterval()
        _sys.setswitchinterval(1e-7)
        try:
            for круг in range(10):
                сбросить_кэш()
                ж = st.ingest_log()
                итоги = []
                потоки = [_th.Thread(target=lambda: итоги.append(list(ж)))
                          for _ in range(12)]
                for п in потоки:
                    п.start()
                for п in потоки:
                    п.join()
                assert итоги and all(и == эталон for и in итоги), (
                    f"круг {круг}: поток увидел не тот журнал")
                assert len(ж._разобрано) <= len(ж)
                # ГЛАВНОЕ: кэш выровнен со смещениями — запись номер i это
                # именно i-я, а не соседняя.
                assert all(ж[i] == эталон[i]
                           for i in range(len(ж._разобрано))), (
                    f"круг {круг}: кэш разъехался со смещениями — "
                    f"запись по номеру отдаёт соседа")
        finally:
            _sys.setswitchinterval(было)


def test_bitaya_stroka_zakryvaet_kesh_i_ne_razezzhaet_nomera():
    """Битая строка не имеет права сдвинуть кэш относительно смещений.

    Пропускайся она ВНУТРИ кэша, запись номер N стала бы отдавать соседа —
    тихая подмена данных, а не ошибка.
    """
    st = _store()
    with _кэш_мб(64):
        ж = _журнал_на(st, 40)
        здоровые = list(ж)
        сбросить_кэш()
        with _порог(0):
            ж2 = st.ingest_log()              # тот же файл, новый журнал
        номер = 25
        сдвиг = ж2._смещения[номер]
        with open(ж2._путь, "r+b") as fh:     # портим строку, не меняя длины
            fh.seek(сдвиг)
            строка = fh.readline()
            fh.seek(сдвиг)
            fh.write(b"{" + b"#" * (len(строка) - 2) + b"\n")
        вышло = list(ж2)
        assert вышло == здоровые[:номер] + здоровые[номер + 1:]
        assert len(ж2._разобрано) <= номер    # кэш закрыт ДО битой строки
        assert all(ж2[i] == здоровые[i] for i in range(номер))
        assert list(ж2) == вышло              # второй обход тот же


def test_kontury_portfelya_ne_pravyat_zapis_na_meste():
    """Основание, на котором кэш вообще стоит, — и оно ЗАМЕРЯЕТСЯ, не мнится.

    Кэш отдаёт ОДИН И ТОТ ЖЕ объект записи на каждом обходе. Правил бы его
    хоть один контур на месте — порча молча переехала бы в следующий обход, и
    соседний контур считал бы по испорченному. Это хуже медленного разбора:
    медленный виден, подменённое число — нет.
    """
    import json as _json

    from iki.находки_портфеля import в_повестку as _срезы
    from iki.пересечения import в_повестку as _пересечения
    from iki.созревание import в_повестку as _созревание
    from iki.факторы_книги import в_повестку as _лимиты

    записи = [{"binding_id": "b1", "pk": f"pk{i}", "props": {
        "overdue_days": 95 if i % 4 == 0 else 0,
        "outstanding_balance": 1000.0 + i,
        "loan_rate": 30.0 + (i % 5),
        "issue_date": f"2025-{(i % 12) + 1:02d}-10",
        "region": "Фергана" if i % 3 else "Ташкент",
        "product_ref": f"П-{i % 4}", "owner": f"X-{i % 5}",
        "employment": "мигрант" if i % 2 else "наёмный",
    }} for i in range(140)]
    до = _json.dumps(записи, sort_keys=True, ensure_ascii=False)
    for имя, вызов in (("срезы портфеля", _срезы),
                       ("взаимодействия", _пересечения),
                       ("заложенный убыток", _созревание),
                       ("лимиты книги", _лимиты)):
        try:
            вызов(записи)
        except Exception:                                    # noqa: BLE001
            pass                 # осечка контура — не предмет этой проверки
        assert _json.dumps(записи, sort_keys=True, ensure_ascii=False) == до, (
            f"контур «{имя}» правит запись на месте — кэш разбора отдаёт "
            f"один и тот же объект, и порча переедет в следующий обход")
