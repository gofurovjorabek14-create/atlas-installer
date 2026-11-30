# -*- coding: utf-8 -*-
"""Нечёткая сшивка наименований (этап 7 ТЗ приёма, 09.10.2026; флаг IKI_FUZZY_STITCH).

Держат:
* нормализацию: русская и узбекская кириллица, узбекская латиница (все виды
  апострофа), английская транскрипция, формы собственности, кавычки, регистр,
  буквы-двойники — и честную границу: перевод («Азия Трейд» ≠ «Osiyo Savdo»)
  транслитерацией не достигается;
* пороги и осторожные правила: лишнее слово, короткое слово, одно слово,
  номера, сокращение — дальше «ждёт подтверждения» сами не идут;
* запрет склейки при споре сильных ключей — даже по решению человека;
* «ждёт подтверждения»: хранилище, решение человека учитывается при следующей
  сшивке, доказательство словами («нечётко, похожесть 1,00, подтвердил человек»);
* без флага поведение сшивки прежнее; лица (ФИО) нечётко не сшиваются никогда;
* блокировку: сравнений много меньше n²/2, дубль не теряется;
* размеченный набор: точность ≥ 0,98 и полнота выше точной на КОНТРОЛЬНОЙ половине;
* маршруты /api/stitch/* под флагом.
"""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from iki.integrations.schema import (ConsentScope, IngestRecord,
                                     IntegrationBinding, LAWFUL_BASES)
from iki.integrations.store import IntegrationStore, сбросить_кэш
from iki.сущности import нечёткая as Н
from iki.сущности.сшивка import (доказательство_словами, досье, сшить_журнал,
                                 сшить_записи)
from tests._нечёткая_разметка import десять_тысяч, записи_пары, набор
from tests.test_sushchnosti_sshivka import _люди, _записи_двух_ведомств


# --------------------------------------------------------------- нормализация
def test_azia_treyd_tri_napisaniya_odno_imya():
    """Пример из ТЗ: транслитерация и снятие формы собственности сводят все три."""
    имена = ['ООО "Азия Трейд"', "Asia Trade LLC", "Osiyo Treyd MChJ",
             "МЧЖ «Осиё Трейд»", "ASIA TRADE Ltd."]
    нормы = {Н.норма(x) for x in имена}
    assert len(нормы) == 1, нормы
    р = Н.решить('ООО "Азия Трейд"', "Osiyo Treyd MChJ")
    assert р.статус == Н.СКЛЕИТЬ and р.похожесть == 1.0


def test_perevod_transliteratsiey_ne_dostigaetsya():
    """Честная граница: savdo — это «торговля», а не запись слова «трейд».
    Такая пара транслитерацией не сводится и сама не склеивается."""
    assert Н.норма("Азия Трейд") != Н.норма("Osiyo Savdo")
    assert Н.решить("Азия Трейд", "Osiyo Savdo").статус != Н.СКЛЕИТЬ
    assert Н.решить("Ташкентский тракторный завод",
                    "Toshkent traktor zavodi").статус != Н.СКЛЕИТЬ


@pytest.mark.parametrize("варианты", [
    ("Тошкент Тўқимачилик", "Toshkent To'qimachilik", "Toshkent Toʻqimachilik",
     "Toshkent To`qimachilik", "Toshkent Toʼqimachilik", "Toshkent To‘qimachilik",
     "Toshkent To’qimachilik", "Ташкент Тукимачилик"),
    ("Ҳамкор", "Хамкор", "Hamkor", "HAMKOR"),
    ("Қўқон Ёғ", "Qo'qon Yog'", "Qoʻqon Yogʻ"),
    ("Ғалаба", "G'alaba", "Галаба"),
    ("Хоразм Шакар", "Xorazm Shakar"),
    ("Бахтиёр", "Baxtiyor", "Bakhtiyor"),
    ("Наврўз", "Navro'z", "Navruz", "Навруз"),
    ("Ўзбекистон Темир Йўллари", "O'zbekiston Temir Yo'llari", "Узбекистон Темир Йуллари"),
    ("Экспресс Лайн", "Express Line"),
    ("Плюс Маркет", "Plyus Market", "Plus Market"),
    ("Щит", "Shit"),
    ("Цемент Джизак", "Tsement Djizak", "Sement Jizak"),
])
def test_odno_slovo_raznymi_pismennostyami(варианты):
    нормы = {Н.норма(x) for x in варианты}
    assert len(нормы) == 1, dict(zip(варианты, map(Н.норма, варианты)))


def test_formy_sobstvennosti_kavychki_i_registr_snimayutsya():
    варианты = ["МЧЖ «Барака»", "Baraka MChJ", "BARAKA MCHJ", "BARAKA LLC",
                "ООО Барака", "Барака ЯТТ", "Baraka YaTT", "Baraka AJ", "АЖ Барака",
                "Baraka QK", "Барака ҚК", "ХК Барака", "Baraka XK", "ЧП «Барака»",
                "ИП Барака", "Baraka Ltd.", "Baraka JSC", "Baraka Inc.", "Baraka GmbH",
                "Baraka Co.", "ОАО “Барака”", "ЗАО „Барака“", "Baraka OAJ",
                "Масъулияти чекланган жамият «Барака»",
                "Mas'uliyati cheklangan jamiyati \"Baraka\"",
                "Общество с ограниченной ответственностью «Барака»",
                "Baraka Limited Liability Company", "СП ООО 'Барака'", "‘Baraka’",
                "фирма Барака", "Baraka company"]
    assert {Н.норма(x) for x in варианты} == {"baraka"}, \
        {x: Н.норма(x) for x in варианты if Н.норма(x) != "baraka"}
    # имя, целиком состоящее из формы собственности, не обнуляется
    assert Н.норма("ООО") != ""


def test_bukvy_dvoyniki_i_perestanovka_slov():
    assert Н.норма("Caмарканд Нон") == Н.норма("Самарканд Нон")   # латинская C
    assert Н.норма("Нон Самарканд") == Н.норма("Samarqand Non")
    assert Н.решить("Hamkorbank", "Ҳамкор Банк").статус == Н.СКЛЕИТЬ


# -------------------------------------------------------- пороги и осторожность
def test_porogi_obyavleny_i_razumny():
    assert 0.5 < Н.НИЖНИЙ_ПОРОГ < Н.ВЕРХНИЙ_ПОРОГ < 1.0
    assert Н.ВЕРХНИЙ_ПОРОГ >= 0.90


def test_azia_treyd_i_azia_treyding_grupp_raznye():
    р = Н.решить("Азия Трейд", "Азия Трейдинг Групп")
    assert р.статус == Н.НЕ_ТРОГАТЬ, р


def test_opechatka_v_dlinnom_slove_skleivaetsya():
    р = Н.решить("Zarafshonqurilish Savdo MChJ", "ООО «Зарафшанкурлиш Савдо»")
    assert р.статус == Н.СКЛЕИТЬ, р
    assert Н.ВЕРХНИЙ_ПОРОГ <= р.похожесть < 1.0
    # двойная буква — не опечатка, а вариант написания: сводится нормализацией
    assert Н.норма("Toshkentmetall Savdo") == Н.норма("Тошкентметал Савдо")


@pytest.mark.parametrize("а,б", [
    ("Olma Savdo", "Olmos Savdo"),               # короткое слово — другое слово
    ("Шахзод", "Шахзода"),                       # одно слово
    ("'Буюк Ипак Сервис' МЧЖ", "„Buyuk Ipak Service Lux“ LLC"),   # лишнее слово
    ("ООО «Тош. Текстиль»", "Toshkent Tekstil"),  # сокращение
])
def test_spornoe_sama_ne_skleivaetsya(а, б):
    р = Н.решить(а, б)
    assert р.статус != Н.СКЛЕИТЬ, р
    if р.статус == Н.ЖДЁТ:
        assert р.почему and "похожесть" in р.почему


def test_raznye_nomera_ne_trogat():
    р = Н.решить("Navruz Savdo 1", "Navruz Savdo 2")
    assert р.статус == Н.НЕ_ТРОГАТЬ and "номера" in р.почему


def test_lishnee_slovo_nazvano_kak_v_istochnike():
    р = Н.решить("Буюк Ипак Сервис", "Buyuk Ipak Service Lux")
    assert "Lux" in р.почему, р.почему          # не нормальная форма «luh»


def test_id_pary_ustoychiv():
    assert Н.ид_пары("Asia Trade LLC", "ООО Азия Трейд") == \
        Н.ид_пары("ООО Азия Трейд", "Asia Trade LLC") == \
        Н.ид_пары("Osiyo Treyd MChJ", "ASIA TRADE")


# ------------------------------------------------------------ сильные ключи
def _зап(bid, pk, **props):
    return {"binding_id": bid, "pk": pk, "props": props}


def test_raznye_inn_zapreshchayut_skleyku_pri_lyuboy_pohozhesti():
    записи = [_зап("а", "1", company_name="ООО «Азия Трейд»", inn="301234567"),
              _зап("б", "2", supplier="Asia Trade LLC", stir="309999999")]
    с = сшить_записи(записи, нечётко=True)
    assert not any(len(x.записи) == 2 for x in с.сущности())
    assert len(с.нечёткие_запреты) == 1
    assert "ИНН" in с.нечёткие_запреты[0]["почему"]
    assert not с.ждут
    р = Н.решить("ООО «Азия Трейд»", "Asia Trade LLC",
                 сильные_а={"инн": "301234567"}, сильные_б={"инн": "309999999"})
    assert р.статус == Н.ЗАПРЕТ


def test_odin_inn_eto_tochnaya_sshivka():
    записи = [_зап("а", "1", company_name="ООО «Азия Трейд»", inn="301234567"),
              _зап("б", "2", supplier="Совсем другое имя", inn="301234567")]
    с = сшить_записи(записи, нечётко=True)
    сущ = [x for x in с.сущности() if len(x.записи) == 2]
    assert сущ and all(д["по"] == "инн" for д in сущ[0].доказательства)


def test_inn_u_odnoy_storony_skleivaetsya_reshenie_vladeltsa():
    """Решение владельца 09.10.2026: «ООО Азия Трейд» с ИНН в 1С и «Asia Trade
    LLC» без ИНН в выписке — одна организация, без человека. Прежняя политика
    (пара ждала человека) воспроизводится параметром — для замера «до/после»."""
    записи = [_зап("а", "1", company_name="ООО «Азия Трейд»", inn="301234567"),
              _зап("б", "2", supplier="Asia Trade LLC")]
    с = сшить_записи(записи, нечётко=True)
    сущ = [x for x in с.сущности() if len(x.записи) == 2]
    assert len(сущ) == 1 and not с.ждут
    assert сущ[0].ключи.get("инн") == ["301234567"]
    assert any(д["по"] == "нечётко" for д in сущ[0].доказательства)
    сравнение = Н.сравнить("ООО «Азия Трейд»", "Asia Trade LLC")
    assert Н.статус(сравнение, сильные_а={"инн": "301234567"}).статус == Н.СКЛЕИТЬ
    прежде = Н.статус(сравнение, сильные_а={"инн": "301234567"}, инн_у_одной_ждёт=True)
    assert прежде.статус == Н.ЖДЁТ and "ИНН есть только у одной" in прежде.почему


def test_bez_inn_pohozhe_na_neskolko_raznyh_inn_zhdyot():
    """«ООО Барака бывает десять штук»: запись без ИНН, похожая сразу на две
    организации с РАЗНЫМИ ИНН, сама ни к одной не пристаёт — ждёт человека;
    две организации с разными ИНН между собой — запрет."""
    записи = [_зап("а", "1", company_name="ООО Барака Савдо", inn="301111111"),
              _зап("б", "2", supplier="Baraka Savdo"),
              _зап("в", "3", organization="Барака Савдо МЧЖ", inn="302222222")]
    с = сшить_записи(записи, нечётко=True)
    assert all(len(x.записи) == 1 for x in с.сущности())
    assert len(с.ждут) == 2 and all("несколько организаций с разными ИНН" in ж["почему"]
                                    for ж in с.ждут)
    assert len(с.нечёткие_запреты) == 1
    assert с.нечёткая_сводка["неоднозначных"] == 2
    # одна организация с ИНН — выбор однозначен, склеивается сама
    один = сшить_записи(записи[:2], нечётко=True)
    assert [len(x.записи) for x in один.сущности()] == [2]


# --------------------------------------------------- ждёт подтверждения и человек
def test_reshenie_cheloveka_uchityvaetsya_pri_sleduyushchey_sshivke():
    записи = [_зап("а", "1", company_name="ООО «Гулшан Транс»", inn="306666666"),
              _зап("б", "2", supplier="Гулан Транс")]
    с = сшить_записи(записи, нечётко=True)
    assert len(с.ждут) == 1 and "короткое слово" in с.ждут[0]["почему"]
    пара = с.ждут[0]["пара"]
    да = сшить_записи(записи, нечётко=True, решения={пара: Н.РЕШЕНИЕ_ДА})
    сущ = [x for x in да.сущности() if len(x.записи) == 2]
    assert len(сущ) == 1 and not да.ждут
    д = next(д for д in сущ[0].доказательства if д["по"] == "нечётко")
    assert д["подтвердил"] == "человек"
    словами = доказательство_словами(д)
    assert словами.startswith("нечётко, похожесть 0,91, подтвердил человек"), словами
    нет = сшить_записи(записи, нечётко=True, решения={пара: Н.РЕШЕНИЕ_НЕТ})
    assert not any(len(x.записи) == 2 for x in нет.сущности()) and not нет.ждут
    assert нет.нечёткая_сводка["отклонено_человеком"] == 1


def test_chelovek_ne_perebivaet_spor_inn():
    """Человек подтвердил «одна организация» для пары имён, но третья запись с
    тем же именем несёт ДРУГОЙ ИНН: через склеенную пару её не протащить."""
    записи = [_зап("а", "1", company_name="ООО Барака Савдо", inn="301111111"),
              _зап("б", "2", supplier="Baraka Savdo"),
              _зап("в", "3", organization="Барака Савдо МЧЖ", inn="302222222")]
    пара = Н.ид_пары("ООО Барака Савдо", "Baraka Savdo")
    с = сшить_записи(записи, нечётко=True, решения={пара: Н.РЕШЕНИЕ_ДА})
    группы = [sorted(p for _, p in x.записи) for x in с.сущности()]
    assert not any("1" in г and "3" in г for г in группы), группы
    assert с.нечёткие_запреты, "спор ИНН должен быть назван"


def test_skleyka_s_dokazatelstvom_slovami():
    записи = [_зап("а", "1", company_name="Zarafshonqurilish Savdo MChJ"),
              _зап("б", "2", Наименование="ООО «Зарафшанкурлиш Савдо»")]
    с = сшить_записи(записи, нечётко=True)
    сущ = [x for x in с.сущности() if len(x.записи) == 2]
    assert len(сущ) == 1 and сущ[0].вид == "организация"
    д = сущ[0].доказательства[0]
    assert д["по"] == "нечётко" and д["похожесть"] >= Н.ВЕРХНИЙ_ПОРОГ
    словами = доказательство_словами(д, {"а": "1С", "б": "Банк"})
    assert словами.startswith("нечётко, похожесть 0,9") and "«1С», запись 1" in словами


def test_otpechatki_ne_sravnivayutsya():
    """Обезличенное значение — отпечаток: похожести у него нет, и нечёткая
    сшивка его не берёт (обходить обезличивание нельзя)."""
    assert Н.наименования({"company": "отп:имя:abc:def"}) == []
    assert Н.наименования({"company": "ООО Барака", "amount": 5}) == ["ООО Барака"]


# ----------------------------------------------------- флаг: поведение прежнее
def _группы(с):
    return sorted(sorted(x.записи) for x in с.сущности())


def test_bez_flaga_povedenie_prezhnee(monkeypatch):
    monkeypatch.delenv("IKI_FUZZY_STITCH", raising=False)
    люди = _люди(60)
    записи, _ = _записи_двух_ведомств(люди)
    записи += [_зап("а", "о1", company_name="ООО «Азия Трейд»"),
               _зап("б", "о2", supplier="Asia Trade LLC"),
               _зап("в", "о3", company_name="Toshkentmetall Savdo MChJ"),
               _зап("г", "о4", Наименование="ООО «Тошкентметал Савдо»")]
    по_умолчанию = сшить_записи(записи)
    assert _группы(по_умолчанию) == _группы(сшить_записи(записи, нечётко=False))
    assert not по_умолчанию._орг_имена, "без флага наименования не собираются"
    assert not по_умолчанию.ждут and "нечётко" not in по_умолчанию.сводка()
    for x in по_умолчанию.сущности():
        assert all(д["по"] != "нечётко" for д in x.доказательства)
    # с флагом — те же записи сшиваются нечётко
    monkeypatch.setenv("IKI_FUZZY_STITCH", "1")
    с_флагом = сшить_записи(записи)
    assert any(any(д["по"] == "нечётко" for д in x.доказательства)
               for x in с_флагом.сущности())


def test_lyudi_nechyotko_ne_sshivayutsya():
    """ФИО — личное поле: однофамильцы и опечатки в именах людей не сшиваются и
    под флагом. Сшивка людей с флагом и без — одна и та же."""
    люди = _люди(80)
    записи, _ = _записи_двух_ведомств(люди)
    записи += [_зап("а", "к1", full_name="Кодиров Шерзод", phone="901111111"),
               _зап("б", "к2", full_name="Кадиров Шерзод", phone="901111111"),
               # работодатель у человека — не повод сшивать его с организацией
               _зап("в", "к3", full_name="Каримов Алишер", phone="907777777",
                    employer="Asia Trade LLC"),
               _зап("г", "к4", company_name="ООО «Азия Трейд»")]
    assert _группы(сшить_записи(записи, нечётко=True)) == \
        _группы(сшить_записи(записи, нечётко=False))


# ------------------------------------------------------------------ блокировка
def test_blokirovka_sravnivaet_ne_vseh_so_vsemi():
    имена = десять_тысяч(1500, семя=3)
    имена += ["ООО «Зарафшанкурилиш Савдо»", "Zarafshonqurlish Savdo MChJ"]
    итог = Н.сопоставить(имена)
    assert итог["сравнений"] < итог["всех_пар"] / 20, итог
    n = len(имена)
    assert any({п["а"], п["б"]} == {n - 2, n - 1} and п["статус"] == Н.СКЛЕИТЬ
               for п in итог["пары"])


def test_blokirovka_obshchie_slova_i_glasnye():
    """Имя из одних общих слов (город + отрасль) и гласная не та — всё равно
    в одном блоке (на настроечной половине так терялся каждый девятый дубль)."""
    a, b = Н.разобрать("Фергана Принт"), Н.разобрать('"Fargana Prnit" MChJ')
    assert Н.ключи_блоков(a) & Н.ключи_блоков(b)
    бл = Н.блокировать([a, b])
    assert бл.пары == [(0, 1)]


def test_blokirovka_po_gorodu():
    имена = [Н.разобрать("Baraka Savdo"), Н.разобрать("Барака Савдо")]
    assert Н.блокировать(имена, группы=["Ташкент", "Ташкент"]).пары == [(0, 1)]
    assert Н.блокировать(имена, группы=["Ташкент", "Самарканд"]).пары == []


def test_plotnyy_blok_drobitsya_a_ne_teryaetsya():
    """«Savdo» у двухсот имён — блок длиннее предела: он не сравнивается
    целиком, но два похожих «…Savdo» всё равно встречаются."""
    имена = [f"Firma{i:03d}x Savdo" for i in range(200)]
    имена += ["Zarafshon Savdo", "Зарафшан Савдо"]
    р = [Н.разобрать(x) for x in имена]
    бл = Н.блокировать(р, предел=50)
    assert бл.раздроблено_блоков >= 1
    assert (200, 201) in бл.пары


def test_otsechenie_ne_menyaet_resheniy():
    """Массовое сравнение с отсечением по границе даёт те же решения, что
    полный расчёт."""
    пары = набор()[:120]
    имена = десять_тысяч(400, семя=5)
    for i in range(0, 398, 2):
        пары_имён = (имена[i], имена[i + 1])
        полн = Н.сравнить(*пары_имён)
        масс = Н.сравнить(*пары_имён, не_ниже=Н.НИЖНИЙ_ПОРОГ)
        if полн.похожесть >= Н.НИЖНИЙ_ПОРОГ:
            assert масс.похожесть == полн.похожесть
        else:
            assert масс.похожесть < Н.НИЖНИЙ_ПОРОГ
    for п in пары:
        a = next(iter(п["а"].values()))
        b = next(iter(п["б"].values()))
        полн, масс = Н.сравнить(a, b), Н.сравнить(a, b, не_ниже=Н.НИЖНИЙ_ПОРОГ)
        assert (полн.похожесть >= Н.НИЖНИЙ_ПОРОГ) == (масс.похожесть >= Н.НИЖНИЙ_ПОРОГ)


# ------------------------------------------------------------ размеченный набор
def test_nabor_razmechen_i_determinirovan():
    п1, п2 = набор(), набор()
    assert п1 == п2
    assert len(п1) >= 600
    assert sum(п["дубль"] for п in п1) == len(п1) // 2
    виды = {п["вид"].split(",")[0] for п in п1}
    for нужный in ("не дубль: удлинённое", "не дубль: другой город",
                   "не дубль: то же имя", "не дубль: почти то же слово",
                   "дубль: другая письменность", "дубль: аббревиатура"):
        assert нужный in виды, нужный
    assert {п["половина"] for п in п1} == {"настройка", "контроль"}


def test_tochnost_i_polnota_na_kontrolnoy_polovine():
    """Требование ТЗ — на КОНТРОЛЬНОЙ половине (пороги выбраны по настроечной):
    точность ≥ 0,98, полнота выше, чем у точной сшивки. Настоящий путь: две
    записи через `сшить_записи`."""
    верно = ложно = дублей = точно = 0
    for п in набор():
        if п["половина"] != "контроль":
            continue
        дублей += п["дубль"]
        склеено = any(len(x.записи) == 2
                      for x in сшить_записи(записи_пары(п), нечётко=True).сущности())
        было = any(len(x.записи) == 2
                   for x in сшить_записи(записи_пары(п), нечётко=False).сущности())
        assert not (было and not п["дубль"]), "точная сшивка склеила не дубль"
        точно += было and п["дубль"]
        if склеено:
            верно += п["дубль"]
            ложно += not п["дубль"]
    точность = верно / max(1, верно + ложно)
    assert точность >= 0.98, (верно, ложно)
    assert верно / дублей > точно / дублей + 0.2, (верно, точно, дублей)


# --------------------------------------------------- хранилище, досье, маршруты
def _хранилище(root, записи):
    st = IntegrationStore(root=root)
    for bid, имя in (("1с", "1С: контрагенты"), ("банк", "Банковская выписка")):
        st.put_binding(IntegrationBinding(
            client_id="к", platform_key="custom_file", credentials_ref="",
            consent=ConsentScope(client_id="к", purpose="аналитика",
                                 lawful_basis=list(LAWFUL_BASES)[0], granted=True),
            endpoint=f"{bid}.xlsx", name=имя, binding_id=bid))
    for i, r in enumerate(записи):
        st.append_ingest(IngestRecord(
            binding_id=r["binding_id"], client_id="к", platform_key="custom_file",
            pk=r["pk"], props=r["props"], pii_fields=[],
            fetched_at=1000.0 + i, consent_id="c"))
    return st


_ЖУРНАЛ = [_зап("1с", "1", company_name="ООО «Азия Трейд»", inn="301234567"),
           _зап("банк", "2", supplier="Asia Trade LLC"),
           _зап("1с", "3", company_name="Toshkentmetall Savdo MChJ", inn="305555555"),
           _зап("банк", "4", supplier="ООО «Тошкентметал Савдо»", inn="305555555"),
           _зап("1с", "5", company_name="Zarafshon Qurilish"),
           _зап("банк", "6", supplier="Зарафшан Курилиш"),
           # короткое слово с опечаткой — сама не склеивается, ждёт человека
           _зап("1с", "7", company_name="ООО «Гулшан Транс»", inn="306666666"),
           _зап("банк", "8", supplier="Гулан Транс")]


def test_zhdushchie_v_hranilishche_i_reshenie(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_INGEST_RESIDENT_ROWS", "0")
    сбросить_кэш()
    st = _хранилище(tmp_path, _ЖУРНАЛ)
    monkeypatch.delenv("IKI_FUZZY_STITCH", raising=False)
    сшить_журнал(st)
    assert st.ждущие_сшивки() == {}, "без флага снимок не пишется"
    monkeypatch.setenv("IKI_FUZZY_STITCH", "1")
    с = сшить_журнал(st)
    снимок = st.ждущие_сшивки()
    assert len(снимок["ждут"]) == 1 and {снимок["ждут"][0]["имя_а"],
                                         снимок["ждут"][0]["имя_б"]} == {
        "ООО «Гулшан Транс»", "Гулан Транс"}
    # Азия Трейд (ИНН у одной стороны — решение владельца) и Зарафшон/Зарафшан
    assert снимок["сводка"]["склеено"] == 2
    пара = снимок["ждут"][0]["пара"]
    st.записать_решение_сшивки({"пара": пара, "решение": "склеить"})
    с = сшить_журнал(st)
    assert not st.ждущие_сшивки()["ждут"]
    assert с.нечёткая_сводка["подтверждено_человеком"] == 1
    # досье по ИНН видит банковскую запись — и словами, почему
    for инн, начало in (("301234567", "нечётко, похожесть 1,00:"),
                        ("306666666", "нечётко, похожесть 0,91, подтвердил человек")):
        ответ = досье(инн, st, сшивка=с)
        assert ответ["сущностей"] == 1
        сущ = ответ["сущности"][0]
        assert {з["источник"] for з in сущ["свои_записи"]} == {"1С: контрагенты",
                                                              "Банковская выписка"}
        assert any(т.startswith(начало) for т in сущ["доказательства_словами"]), \
            сущ["доказательства_словами"]


def test_marshruty_i_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("IKI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IKI_INTEGRATIONS", "1")
    monkeypatch.setenv("IKI_FUZZY_STITCH", "1")
    monkeypatch.setenv("IKI_INGEST_RESIDENT_ROWS", "0")
    сбросить_кэш()
    import iki.api.server as S
    monkeypatch.setattr(S.Handler, "access", None)
    _хранилище(None, _ЖУРНАЛ)
    httpd = S._DaemonThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def запрос(метод, путь, тело=None):
        с = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=120)
        с.request(метод, путь, body=json.dumps(тело) if тело is not None else None,
                  headers={"Content-Type": "application/json"})
        о = с.getresponse()
        return о.status, json.loads(о.read())
    try:
        код, н = запрос("GET", "/api/stitch/pending")
        assert код == 200 and н["ждут"] == [] and н["посчитано_at"] is None
        код, р = запрос("POST", "/api/stitch/run", {})
        assert код == 200 and р["ждут"] == 1 and р["сводка"]["склеено"] == 2
        код, н = запрос("GET", "/api/stitch/pending")
        assert код == 200 and len(н["ждут"]) == 1
        ж = н["ждут"][0]
        assert {ж["источник_а_имя"], ж["источник_б_имя"]} == {"1С: контрагенты",
                                                             "Банковская выписка"}
        assert "короткое слово" in ж["почему"]
        код, _ = запрос("POST", "/api/stitch/decide", {"пара": ж["пара"], "решение": "может быть"})
        assert код == 400
        код, _ = запрос("POST", "/api/stitch/decide", {"пара": "н_нет", "решение": "склеить"})
        assert код == 404
        код, о = запрос("POST", "/api/stitch/decide", {"пара": ж["пара"], "решение": "склеить"})
        assert код == 200 and о["ok"]
        код, н = запрос("GET", "/api/stitch/pending")
        assert н["ждут"] == [] and н["решено"] == 1
        код, р = запрос("POST", "/api/stitch/run", {})
        assert р["сводка"]["подтверждено_человеком"] == 1 and р["ждут"] == 0
        monkeypatch.delenv("IKI_FUZZY_STITCH")
        код, н = запрос("GET", "/api/stitch/pending")
        assert код == 404 and н["флаг"] == "IKI_FUZZY_STITCH"
        код, _ = запрос("POST", "/api/stitch/run", {})
        assert код == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
