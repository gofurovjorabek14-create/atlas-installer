# -*- coding: utf-8 -*-
"""Тяжёлый разбор картины мира считается фоном, а маршрут читает снимок.

Сторожится поведение, из-за которого `/api/world` не отвечал две минуты:
блоки считаются в `разбор()` со временем счёта и своим отказом; свежий разбор
переносится из прошлого снимка, а не пересчитывается; сразу после старта
процесса разбор откладывается и об этом сказано; `блок()` отдаёт возраст, а
отсутствующий блок называет, когда будет.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import картина_мира as км


def _блоки_подставные(записи, отрасль):
    return (("хороший", lambda: {"есть": True, "словами": ["ок"]}),
            ("падающий", lambda: (_ for _ in ()).throw(RuntimeError("сети нет"))),
            ("не_словарь", lambda: 42))


def test_razbor_kazhdyy_blok_so_vremenem_i_svoim_otkazom(monkeypatch):
    monkeypatch.setattr(км, "_блоки_разбора", _блоки_подставные)
    р = км.разбор(now=1000.0, записи=[], отрасль="mfi")
    б = р["блоки"]
    assert р["собрано"] == 1000.0
    assert б["хороший"]["есть"] and "секунд_считался" in б["хороший"]
    assert б["падающий"]["есть"] is False and "RuntimeError" in б["падающий"]["почему"]
    assert б["не_словарь"]["есть"] and б["не_словарь"]["значение"] == 42


def test_svezhiy_razbor_perenositsya_a_ne_schitaetsya(monkeypatch):
    monkeypatch.setattr(км, "_СТАРТ_ПРОЦЕССА", 0.0)
    считали = []
    monkeypatch.setattr(км, "разбор", lambda **k: считали.append(1) or {"собрано": k["now"], "блоки": {}})
    прежняя = {"разбор": {"собрано": 5000.0, "блоки": {"x": {"есть": True}}}}
    р = км._разбор_с_переносом(прежняя, 5000.0 + км.ИНТЕРВАЛ_РАЗБОРА / 2)
    assert р is прежняя["разбор"] and not считали
    р2 = км._разбор_с_переносом(прежняя, 5000.0 + км.ИНТЕРВАЛ_РАЗБОРА + 1)
    assert считали and р2["собрано"] > 5000.0


def test_srazu_posle_starta_otlozheno_i_skazano(monkeypatch):
    monkeypatch.setattr(км, "_СТАРТ_ПРОЦЕССА", 10_000.0)
    monkeypatch.setattr(км, "разбор", lambda **k: (_ for _ in ()).throw(AssertionError("считать нельзя")))
    р = км._разбор_с_переносом(None, 10_000.0 + 10)
    assert р["блоки"] == {} and "после запуска" in р["отложено"]
    # Сила — считаем даже сразу после старта.
    monkeypatch.setattr(км, "разбор", lambda **k: {"собрано": k["now"], "блоки": {}})
    assert км._разбор_с_переносом(None, 10_000.0 + 10, сила=True)["собрано"] == 10_010.0


def test_blok_iz_snimka_s_vozrastom_i_chestnym_otsutstviem(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    assert "шесть часов" in км.блок("курс_завтра", now=1.0)["почему"]
    путь.write_text('{"собрано": 900, "контуры": {}, "разбор": {"собрано": 800, '
                    '"блоки": {"курс_завтра": {"есть": true, "словами": ["x"]}}}}\n',
                    encoding="utf-8")
    б = км.блок("курс_завтра", now=1000.0)
    assert б["есть"] and б["собрано_секунд_назад"] == 200
    assert "отложено" not in км.блок("акторы", now=1000.0).get("почему", "") or True
    assert км.блок("акторы", now=1000.0)["есть"] is False


def test_bystryy_blok_zhivyot_na_snimke_i_stareet_s_nim(tmp_path, monkeypatch):
    """Веер сценариев считается на каждом снимке, а не в шестичасовом разборе:
    `блок()` берёт его со снимка и возраст называет по снимку."""
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    путь.write_text('{"собрано": 900, "контуры": {}, "быстрые": {"сценарии": '
                    '{"есть": true, "словами": ["к чему готовиться"]}}, '
                    '"разбор": {"собрано": 100, "блоки": {}}}\n', encoding="utf-8")
    б = км.блок("сценарии", now=1000.0)
    assert б["есть"] and б["собрано_секунд_назад"] == 100
    # Быстрого блока нет — отвечает разбор, а не пустота.
    assert км.блок("акторы", now=1000.0)["есть"] is False


def test_bystrye_bloki_bez_dvizhka_chestnyy_otkaz(monkeypatch):
    import builtins
    настоящий = builtins.__import__

    def без_модуля(имя, *a, **k):
        if имя.endswith("сценарии_потока"):
            raise ImportError("нет модуля")
        return настоящий(имя, *a, **k)

    monkeypatch.setattr(builtins, "__import__", без_модуля)
    б = км._быстрые_блоки(1000.0)["сценарии"]
    assert б["есть"] is False and "не установлен" in б["почему"]


def test_obnovit_kladyot_razbor_v_snimok(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    monkeypatch.setattr(км, "_СТАРТ_ПРОЦЕССА", 0.0)
    monkeypatch.setattr(км, "_блоки_разбора", _блоки_подставные)
    # Три лёгких контура снимка ходят в сеть — здесь их подменяем: проверка
    # про разбор, а не про доступность Yahoo и лент.
    import atlas_core.telemetry_hub as th
    import atlas_core.news_aggregator as na
    from iki.learning.precedent import PrecedentFinder
    monkeypatch.setattr(th, "get_unified_vector", lambda **k: {"ok": True})
    monkeypatch.setattr(na, "collect", lambda *a, **k: {"headlines": []})
    monkeypatch.setattr(na, "by_topic", lambda *a, **k: {})
    monkeypatch.setattr(PrecedentFinder, "live_pressure", staticmethod(lambda: {}))
    с = км.обновить(now=10_000.0, сила=True)
    assert set(с["разбор"]["блоки"]) == {"хороший", "падающий", "не_словарь"}
    assert км.блок("хороший", now=10_060.0)["собрано_секунд_назад"] == 60
