# -*- coding: utf-8 -*-
"""Раздел «Мир сейчас» в отчёте руководству: есть всегда, врёт никогда.

Две проверки с известным ответом: без снимка раздел говорит «не собрана» с
причиной (а не молчит и не печатает пустой заголовок); со снимком — называет
возраст и живые контуры, и внешние факторы делит на допущенные и остальные.
"""

import sys
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from iki import картина_мира as км
from iki.reports.board_report import написать, собрать

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

_СОБРАТЬ_ОТЧЁТ_КУДА = None


def _собрать_отчёт(tmp_path=None):
    """Документ собирается ТЕМ ЖЕ путём, что у клиента, и читается из
    `word/document.xml` — так, как его прочитает Word, а не так, как его
    видит сборщик."""
    данные = собрать(записи=[], факторы={}, прогноз={}, отчётность={},
                     связи={}, прочность={}, стена={}, сам=False,
                     организация="Клиент")
    путь = написать(данные, str((tmp_path or Path(".")) / "мир.docx"))
    with zipfile.ZipFile(путь) as z:
        корень = ET.fromstring(z.read("word/document.xml"))
    return " ".join(у.text or "" for у in корень.iter(_W + "t"))


def test_bez_snimka_razdel_govorit_prichinu(tmp_path, monkeypatch):
    monkeypatch.setattr(км, "_файл", lambda: str(tmp_path / "нет.ndjson"))
    monkeypatch.setattr(км, "внешние_факторы_для_прогноза",
                        lambda *a, **k: {"есть": False, "почему": "сети нет"})
    т = _собрать_отчёт(tmp_path)
    assert "Мир сейчас" in т
    assert "не собрана" in т or "не отработала" in т


def test_so_snimkom_nazvan_vozrast_i_kontury(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text(
        '{"собрано": %f, "контуры": {"давление": {"ok": true},'
        ' "ленты": {"ok": true, "тем": {"ставка": 13, "кредит": 1},'
        ' "накал": {"ok": false, "why": "заголовков мало"}}}}\n' % (момент - 300),
        encoding="utf-8")
    monkeypatch.setattr(км, "внешние_факторы_для_прогноза",
                        lambda *a, **k: {"есть": True, "проверено_пар": 18,
                                         "допущено": [], "кандидаты": [],
                                         "словами": ["ни один внешний ряд не "
                                                     "опережает ряды клиента"]})
    т = _собрать_отчёт(tmp_path)
    assert "Мир сейчас" in т
    assert "5 мин назад" in т
    assert "давление" in т and "ленты" in т
    assert "ставка — 13" in т
    assert "Накал не оценён" in т
    assert "проверено 18 пар" in т and "допущено 0" in т
    # Фоновый разбор ещё не шёл — документ говорит, когда он будет, а не
    # молчит на месте кроссов и регуляторов.
    assert "Кроссы ЦБ на завтра: ещё не считался" in т
    assert "Регуляторы: ближайшие даты: ещё не считался" in т


def test_bloki_razbora_iz_snimka_v_dokumente(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text(
        '{"собрано": %f, "контуры": {}, "разбор": {"собрано": %f, "блоки": {'
        '"курс_завтра": {"есть": true, "словами": ["евро завтра — 13708,1 сум"]},'
        '"акторы": {"есть": true, "словами": ["ЦБ РУз решает ставку; ближайшие даты на календаре: 16 сентября"]},'
        '"геополитика": {"есть": false, "почему": "реестр не подключён"}}}}\n'
        % (момент - 60, момент - 120), encoding="utf-8")
    monkeypatch.setattr(км, "внешние_факторы_для_прогноза",
                        lambda *a, **k: {"есть": False, "почему": "сети нет"})
    т = _собрать_отчёт(tmp_path)
    assert "евро завтра — 13708,1 сум" in т
    assert "16 сентября" in т
    assert "ваш остаток: реестр не подключён" in т
    # Быстрого блока сценариев в снимке нет — сказано, когда будет.
    assert "К чему готовиться (сценарии из потока новостей): ещё не считался" in т


def test_veer_scenariev_v_dokumente(tmp_path, monkeypatch):
    путь = tmp_path / "картина.ndjson"
    monkeypatch.setattr(км, "_файл", lambda: str(путь))
    момент = time.time()
    путь.write_text(
        '{"собрано": %f, "контуры": {}, "быстрые": {"сценарии": {"есть": true, '
        '"сводка": "событий 12, сценариев 340, схлопнуто до 41, существенных 5", '
        '"готовиться": [{"словами": "если курс упадёт как в 2017-м через три месяца — не вернётся 1,2 млрд"}], '
        '"оговорка": "сценарий — не прогноз"}}, "разбор": {"собрано": %f, "блоки": {}}}\n'
        % (момент - 60, момент - 120), encoding="utf-8")
    monkeypatch.setattr(км, "внешние_факторы_для_прогноза",
                        lambda *a, **k: {"есть": False, "почему": "сети нет"})
    т = _собрать_отчёт(tmp_path)
    assert "событий 12, сценариев 340" in т
    assert "если курс упадёт как в 2017-м" in т
    assert "сценарий — не прогноз" in т
