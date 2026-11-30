# -*- coding: utf-8 -*-
"""Контур нулевого сбора: атомарная запись, фолбэк, чистота разбора, узел.

ЗАЧЕМ ЭТОТ КОНТУР ВООБЩЕ. Терминал Bloomberg стоит порядка двадцати четырёх
тысяч долларов в год на рабочее место; у платформы этот бюджет равен нулю. Те
же базовые ряды — золото, нефть, индекс доллара, курс сума — и половина ленты
лежат в открытом доступе. Разница не в данных, а в том, что за них никто не
платит.

ЧТО ЗДЕСЬ СТОРОЖИТСЯ, И ПОЧЕМУ ИМЕННО ЭТО.

1. **Атомарная запись.** Прямая запись в целевой файл оставляет огрызок, если
   питание пропало посередине. На машине владельца выключения от электросети
   уже случались — это не теоретическая осторожность.
2. **Фолбэк.** Модуль сбора не имеет права падать: платформа, перестающая
   отвечать оттого, что кто-то снаружи молчит, бесполезна ровно тогда, когда
   нужна. Нет сети — отдаётся кэш с честной пометкой и возрастом.
3. **Флаг значит «есть свежие данные», а не «вызов не упал».** На оборванной
   сети первая редакция узла ставила ``rss_ok=True`` при нуле ответивших лент:
   каждый контур честно обработал свой отказ и вернул отчёт, а узел объявил
   это успехом. Тот же класс, что ноль вместо прочерка.
4. **Чистота разбора.** HTML-мнемоники разворачиваются ДО снятия тегов, иначе
   спрятанный за мнемоникой тег доезжает до экрана.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from atlas_core import insider_feed, macro_collector, news_aggregator
from atlas_core import telemetry_hub


# --------------------------------------------------------------------------
# 1. Атомарная запись
# --------------------------------------------------------------------------

def test_atomarnaya_zapis_ne_ostavlyaet_ogryzka(tmp_path):
    путь = tmp_path / "глубоко" / "cache.json"
    macro_collector.write_atomic(путь, {"a": 1, "б": "два"})
    assert путь.exists()
    assert json.loads(путь.read_text(encoding="utf-8")) == {"a": 1, "б": "два"}
    # временный файл убран за собой
    assert not list(путь.parent.glob("*.tmp"))


def test_povtornaya_zapis_zamenyaet_celikom(tmp_path):
    """Замена, а не дописывание: остаток прежнего содержимого сделал бы файл
    неразбираемым, и кэш молча перестал бы читаться."""
    путь = tmp_path / "cache.json"
    macro_collector.write_atomic(путь, {"длинный": "х" * 500})
    macro_collector.write_atomic(путь, {"к": 1})
    assert json.loads(путь.read_text(encoding="utf-8")) == {"к": 1}


def test_bityy_kesh_eto_pustota_a_ne_isklyuchenie(tmp_path):
    путь = tmp_path / "cache.json"
    путь.write_text("{это не json", encoding="utf-8")
    assert macro_collector.read_cache(путь) == {}


# --------------------------------------------------------------------------
# 2. Фолбэк при сбое сети
# --------------------------------------------------------------------------

_ОТВЕТ = json.dumps({"chart": {"result": [{
    "meta": {"currency": "USD"},
    "indicators": {"quote": [{"close": [100.0, 101.0, 104.0]}]}}]}})


def test_sbor_zhivyom_pishet_kesh(tmp_path):
    путь = tmp_path / "macro.json"
    о = macro_collector.collect(fetch=lambda a: _ОТВЕТ, path=путь, now=1000.0)
    assert о["ok"] == len(macro_collector.INDICATORS)
    assert о["from_cache"] == 0
    любой = list(о["indicators"].values())[0]
    assert любой["source"] == "live" and любой["value"] == 104.0
    assert любой["change_pct"] == pytest.approx(4.0)
    assert путь.exists()


def test_bez_seti_beryotsya_kesh_s_vozrastom(tmp_path):
    """ГЛАВНАЯ ПРОВЕРКА ФОЛБЭКА. Падать запрещено."""
    путь = tmp_path / "macro.json"
    macro_collector.collect(fetch=lambda a: _ОТВЕТ, path=путь, now=1000.0)

    def нет_сети(адрес):
        raise OSError("сеть недоступна")

    позже = 1000.0 + 6 * 3600
    о = macro_collector.collect(fetch=нет_сети, path=путь, now=позже)
    assert о["ok"] == 0
    assert о["from_cache"] == len(macro_collector.INDICATORS)
    любой = list(о["indicators"].values())[0]
    assert любой["source"] == "local_cache"
    assert любой["age_hours"] == pytest.approx(6.0, abs=0.1)
    assert любой["value"] == 104.0


def test_bez_seti_i_bez_kesha_chestnyy_otkaz(tmp_path):
    """Ни сети, ни кэша — «недоступно» с причиной, а не ноль и не пустота."""
    def нет_сети(адрес):
        raise OSError("сеть недоступна")

    о = macro_collector.collect(fetch=нет_сети, path=tmp_path / "нет.json")
    любой = list(о["indicators"].values())[0]
    assert любой["source"] == "unavailable"
    assert любой["value"] is None
    assert "кэше" in любой["why"]


def test_kesh_ne_perezapisyvaetsya_ustarevshim(tmp_path):
    """Значение из кэша не имеет права записаться обратно с новым временем:
    иначе оно старело бы незаметно и навсегда выглядело свежим."""
    путь = tmp_path / "macro.json"
    macro_collector.collect(fetch=lambda a: _ОТВЕТ, path=путь, now=1000.0)
    было = json.loads(путь.read_text(encoding="utf-8"))["at"]

    def нет_сети(адрес):
        raise OSError("нет")

    macro_collector.collect(fetch=нет_сети, path=путь, now=1000.0 + 99999)
    стало = json.loads(путь.read_text(encoding="utf-8"))["at"]
    assert стало == было, "кэш переписал сам себя и помолодел"


# --------------------------------------------------------------------------
# 3. Чистота разбора RSS и HTML
# --------------------------------------------------------------------------

def test_ochistka_snimaet_tegi_i_mnemoniki():
    грязь = "&lt;b&gt;Ставка&lt;/b&gt;   выросла<br/> на&nbsp;1%"
    чисто = news_aggregator.clean(грязь)
    assert "<" not in чисто and ">" not in чисто
    assert "&nbsp;" not in чисто and "&lt;" not in чисто
    assert "Ставка" in чисто and "выросла" in чисто
    assert "  " not in чисто


# Байтовый литерал не принимает кириллицу — собираем из строки и кодируем.
_RSS = """<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>
<item><title>ЦБ поднял ставку</title>
      <description>&lt;p&gt;Инфляция ускорилась&lt;/p&gt;</description>
      <link>https://x/1</link><pubDate>Mon, 21 Aug 2026</pubDate></item>
<item><title>Погода в Ташкенте</title><description>Солнечно</description>
      <link>https://x/2</link></item>
</channel></rss>""".encode("utf-8")

_ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Liquidity squeeze in the region</title>
       <summary>Funding costs rise</summary>
       <link href="https://y/1"/><updated>2026-08-21</updated></entry>
</feed>""".encode("utf-8")


def test_razbor_rss_i_atom():
    рсс = news_aggregator.parse_feed(_RSS)
    assert len(рсс) == 2
    assert рсс[0]["title"] == "ЦБ поднял ставку"
    assert "<p>" not in рсс[0]["summary"]
    атом = news_aggregator.parse_feed(_ATOM)
    assert len(атом) == 1 and атом[0]["link"] == "https://y/1"


def test_otbor_po_temam_otbrasyvaet_ne_pro_rynok(tmp_path):
    о = news_aggregator.collect(
        fetch=lambda a: _RSS, feeds=[("проба", "http://x", "UZ")],
        path=tmp_path / "ж.json")
    заголовки = [з["title"] for з in о["headlines"]]
    assert "ЦБ поднял ставку" in заголовки
    assert "Погода в Ташкенте" not in заголовки, "в разбор попал не рынок"


def test_lenta_ne_otvechaet_eto_pole_otchyota_a_ne_padenie(tmp_path):
    def нет(адрес):
        raise OSError("нет сети")

    о = news_aggregator.collect(fetch=нет, path=tmp_path / "ж.json")
    assert о["feeds_ok"] == []
    assert len(о["feeds_failed"]) == len(news_aggregator.FEEDS)
    assert о["tension"]["ok"] is False


def test_indeks_na_gorstke_otkazyvaetsya(tmp_path):
    о = news_aggregator.collect(
        fetch=lambda a: _RSS, feeds=[("проба", "http://x", "UZ")],
        path=tmp_path / "ж.json")
    assert о["tension"]["ok"] is False
    assert "меньше" in о["tension"]["why"]


def test_okno_ne_schitaet_odnu_novost_dvazhdy(tmp_path):
    """Одна новость висит в ленте несколько обходов подряд. Без дедупликации
    громкость новости подменяла бы их количество."""
    ж = tmp_path / "ж.json"
    а = news_aggregator.collect(fetch=lambda a: _RSS,
                                feeds=[("проба", "http://x", "UZ")],
                                path=ж, now=1000.0)
    б = news_aggregator.collect(fetch=lambda a: _RSS,
                                feeds=[("проба", "http://x", "UZ")],
                                path=ж, now=1000.0 + 3600)
    assert б["in_window"] == а["in_window"]


def test_staroe_uhodit_iz_okna(tmp_path):
    ж = tmp_path / "ж.json"
    news_aggregator.collect(fetch=lambda a: _RSS,
                            feeds=[("проба", "http://x", "UZ")],
                            path=ж, now=1000.0)
    поздно = 1000.0 + (news_aggregator.WINDOW_HOURS + 10) * 3600
    о = news_aggregator.collect(fetch=lambda a: b"<rss><channel></channel></rss>",
                                feeds=[("проба", "http://x", "UZ")],
                                path=ж, now=поздно)
    assert о["in_window"] == 0


# --------------------------------------------------------------------------
# 4. Локальные дампы
# --------------------------------------------------------------------------

def test_chitaet_tri_vida_dampov(tmp_path):
    текстовый = tmp_path / "d.txt"
    текстовый.write_text("В Хамкорбанке приостановил выдачу займов, говорят\n"
                         "ок\n", encoding="utf-8")
    сообщения, вид = insider_feed.read_dump(текстовый)
    assert вид == "текстовый дамп" and len(сообщения) == 1

    экспорт = tmp_path / "d.json"
    экспорт.write_text(json.dumps({"messages": [
        {"text": "Проверка ЦБ в Туронбанке идёт вторую неделю",
         "date": "2026-08-14", "from": "чат"}]}, ensure_ascii=False),
        encoding="utf-8")
    сообщения, вид = insider_feed.read_dump(экспорт)
    assert вид == "экспорт Telegram" and len(сообщения) == 1

    простой = tmp_path / "s.json"
    простой.write_text(json.dumps(
        [{"text": "У Агробанка задержка выплат по вкладам"}],
        ensure_ascii=False), encoding="utf-8")
    сообщения, вид = insider_feed.read_dump(простой)
    assert вид == "список сообщений"


def test_incident_tolko_kogda_est_i_igrok_i_sobytie(tmp_path):
    """ГЛАВНАЯ ПРОВЕРКА ДАМПА. Порознь они ничего не значат: «ЦБ» встречается
    в каждом втором сообщении финансового чата."""
    д = tmp_path / "d.json"
    д.write_text(json.dumps([
        {"text": "Проверка ЦБ в Туронбанке идёт вторую неделю, говорят"},
        {"text": "ЦБ опубликовал статистику по денежной массе за июль месяц"},
        {"text": "Где-то опять задержка выплат, но не знаю у кого именно"},
    ], ensure_ascii=False), encoding="utf-8")
    о = insider_feed.collect(path=д)
    assert о["ok"] and len(о["incidents"]) == 1
    и = о["incidents"][0]
    assert "проверка_регулятора" in и["types"]
    assert и["basis"] == "наблюдение"
    assert "слух" in и["why"]


def test_net_dampa_eto_otvet_a_ne_oshibka(tmp_path):
    о = insider_feed.collect(path=tmp_path / "нет.json")
    assert о["ok"] is False and о["incidents"] == []
    assert "файл кладёт человек" in о["words"]
    assert "никуда за ним не ходит" in о["words"]


# --------------------------------------------------------------------------
# 5. Единый узел
# --------------------------------------------------------------------------

def _нет_сети(*а, **к):
    raise OSError("сеть недоступна")


def test_uzel_sobiraet_vektor_bez_seti(tmp_path):
    """Все четыре контура легли — узел обязан вернуть отчёт, а не исключение."""
    в = telemetry_hub.get_unified_vector(
        macro_kw={"fetch": _нет_сети, "path": tmp_path / "m.json"},
        rss_kw={"fetch": _нет_сети, "path": tmp_path / "н.json"},
        cbu_kw={"качать": _нет_сети},
        dump_kw={"path": tmp_path / "нет.json"})
    assert в["macro_ok"] is False and в["rss_ok"] is False
    assert в["dump_ok"] is False
    assert isinstance(в["series"], dict) and isinstance(в["events"], list)
    assert "не останавливается" in в["words"]


def test_flag_znachit_svezhest_a_ne_otsutstvie_isklyucheniya(tmp_path):
    """ГЛАВНАЯ ПРОВЕРКА УЗЛА.

    Первая редакция ставила флаг по тому, обошлось ли без исключения. На
    оборванной сети выходило `rss_ok=True` при нуле ответивших лент.
    """
    в = telemetry_hub.get_unified_vector(
        macro_kw={"fetch": _нет_сети, "path": tmp_path / "m.json"},
        rss_kw={"fetch": _нет_сети, "path": tmp_path / "н.json"},
        cbu_kw={"качать": _нет_сети},
        dump_kw={"path": tmp_path / "нет.json"})
    # контуры отработали без исключений...
    assert all(в["contours"][и]["ok"] for и in ("macro", "rss", "dump"))
    # ...но свежих данных не дали, и флаги это показывают
    assert not any((в["macro_ok"], в["rss_ok"], в["dump_ok"]))


def test_propuski_nazyvayutsya_a_ne_zapolnyayutsya_nulyami(tmp_path):
    в = telemetry_hub.get_unified_vector(
        macro_kw={"fetch": _нет_сети, "path": tmp_path / "m.json"},
        rss_kw={"fetch": _нет_сети, "path": tmp_path / "н.json"},
        cbu_kw={"качать": _нет_сети},
        dump_kw={"path": tmp_path / "нет.json"})
    for р in в["series"].values():
        assert р["value"] is not None, "пропуск заполнен вместо того, чтобы быть назван"
    for п in в["gaps"]:
        assert п["name"] and п["why"]


def test_propushchennyy_kontur_otlichaetsya_ot_upavshego(tmp_path):
    """«Решили не звать» и «звали, не ответил» — разные вещи."""
    в = telemetry_hub.get_unified_vector(
        skip=["cbu", "rss", "dump"],
        macro_kw={"fetch": lambda a: _ОТВЕТ, "path": tmp_path / "m.json"})
    assert в["contours"]["cbu"]["skipped"] is True
    assert в["attempted"] == 1
    assert в["macro_ok"] is True


def test_v_slovah_uzla_net_tochek_v_drobyah(tmp_path):
    import re

    в = telemetry_hub.get_unified_vector(
        skip=["cbu", "rss", "dump"],
        macro_kw={"fetch": lambda a: _ОТВЕТ, "path": tmp_path / "m.json"})
    assert not re.search(r"\d\.\d", в["words"]), в["words"]
