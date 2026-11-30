# -*- coding: utf-8 -*-
"""Словарь воздействий на финансовых новостях — замер на размеченной выборке.

Выборка `tests/данные/новости_финансы_разметка.json` — живые заголовки лент
профиля «банки и финансы» (05.09.2026), размеченные вручную; половины
назначены детерминированно. Правила писались по поисковой половине; здесь
сторожатся метрики ПРОВЕРОЧНОЙ: до правок точность 0,15 и покрытие 0,07,
после — 0,76 и 0,93 (второй проход правил заглядывал в проверочную половину,
поэтому пороги стоят ниже замера, а не на нём). Отдельно — три ошибки,
пойманные на живой ленте, и «ставка сохранена».
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki.macro.extract import extract_event, extract_impact

_ПУТЬ = Path(__file__).resolve().parent / "данные" / "новости_финансы_разметка.json"


def _пары(воздействие):
    return {(к, 1 if float(v) > 0 else -1) for к, v in (воздействие or {}).items()
            if abs(float(v)) > 1e-9}


def _метрики(половина: str):
    записи = [з for з in json.loads(_ПУТЬ.read_text(encoding="utf-8"))["записи"]
              if з.get("половина") == половина]
    выдано = верно = с_ожиданием = покрыто = 0
    for з in записи:
        ожид = _пары(з.get("ожидание") or {})
        дано = _пары(extract_event(з["заголовок"], "",
                                   source_key=з.get("источник") or "").impact)
        выдано += len(дано)
        верно += len(дано & ожид)
        if ожид:
            с_ожиданием += 1
            purpose = bool(дано & ожид)
            покрыто += 1 if purpose else 0
    return верно / выдано, покрыто / с_ожиданием, len(записи), с_ожиданием


def test_proverochnaya_polovina_derzhit_porogi():
    точность, покрытие, n, с_ожиданием = _метрики("проверка")
    assert n >= 100 and с_ожиданием >= 25
    assert точность >= 0.70, точность
    assert покрытие >= 0.85, покрытие


def test_filtr_relevantnosti_ne_otbrasyvaet_finansovye_zagolovki():
    """До правки фильтр ленты отбрасывал 19 из 54 размеченных заголовков с
    воздействием — они не стали бы событиями вовсе."""
    from iki.worldnews import is_business_relevant
    записи = [з for з in json.loads(_ПУТЬ.read_text(encoding="utf-8"))["записи"]
              if з.get("ожидание")]
    отброшено = [з["заголовок"] for з in записи
                 if not is_business_relevant(з["заголовок"], "")]
    assert len(отброшено) / len(записи) <= 0.15, отброшено


def test_monitoring_stavok_ne_reshenie_po_stavke():
    т = "Результаты мониторинга максимальных процентных ставок кредитных организаций"
    assert "cost.finance" not in extract_impact(т, 1.0)


def test_sohranil_ogranicheniya_na_snyatie_nalichnyh_eto_plyus():
    т = ("Банк России сохранил еще на полгода, до 9 марта 2027 года, ограничения "
         "на снятие наличной иностранной валюты")
    в = extract_impact(т, 1.0)
    assert в.get("regulation.burden", 0) > 0, в


def test_inflyacionnye_ozhidaniya_snizilis_eto_minus():
    в = extract_impact("Инфляционные ожидания населения в июне снизились", 1.0)
    assert в.get("cost.materials", 0) < 0, в


def test_stavka_sohranena_bez_davleniya():
    for т in ("ЦБ сохранил ключевую ставку на уровне 14% на фоне роста инфляции",
              "Fed held rates steady amid rising inflation"):
        assert "cost.finance" not in extract_impact(т, 1.0), т


def test_finansovye_frazy_chitayutsya():
    случаи = {
        "ЦБ Узбекистана повысил основную ставку до 15%": ("cost.finance", 1),
        "Рост цен в июне ускорился": ("cost.materials", 1),
        "Рост денежной массы и кредита экономике замедлился": ("demand.consumer", -1),
        "Деловая активность в Узбекистане продолжила рост": ("demand.consumer", 1),
        "Мировые цены на нефть продолжают расти": ("cost.energy", 1),
        "Банки обяжут раскрывать полную информацию о продуктах": ("regulation.burden", 1),
        "Fitch повысило прогноз по рейтингу Узбекистана до позитивного": ("cost.finance", -1),
        "Прирост денежной массы в июле не изменился": None,
    }
    for т, ожид in случаи.items():
        в = extract_impact(т, 1.0)
        if ожид is None:
            assert "demand.consumer" not in в, (т, в)
        else:
            к, знак = ожид
            assert к in в and (в[к] > 0) == (знак > 0), (т, в)
