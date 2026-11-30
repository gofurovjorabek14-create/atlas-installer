# -*- coding: utf-8 -*-
"""Отчёт по решению не печатает одни и те же числа дважды подряд.

ДЕФЕКТ. Раздел «6. Сегментный анализ» открывался так:

    Доля принятия по регионам:
    | Tashkent |  | 80,0% |  | Samarkand |  | 41,3% | …
    Рисунок 5. Региональная неоднородность спроса.
    Регионы:
    | Сегмент | Агентов | Доля «да» | Уверенность | Ключевой фактор |
    | регион: Tashkent | 65 | 80% | 53% | уровень дохода | …

Те же восемь регионов, те же доли, две таблицы подряд. На машине С
библиотекой рисования повтор оправдан: сверху картинка (глаз видит форму),
снизу таблица (даёт числа). На машине БЕЗ неё диаграмма честно вырождается в
таблицу — и остаются две таблицы, причём у верхней пустой безымянный столбец
вместо столбика и нет ни числа агентов, ни ключевого фактора. Подпись
«Рисунок 5» при этом стоит под тем, что рисунком не является.

Сама замена картинки таблицей верна. Лишней её делает СОСЕДСТВО, а про
соседство знает только вызывающий — поэтому решение принимает он, а признак
«рисуется ли картинка» один на всю платформу
(`DocxBuilder.диаграммы_картинками`).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile

from iki.models import Aggregate, QCVerdict, Report, SegmentStat
from iki.reports.docx_writer import DocxBuilder, write_report_docx

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

РЕГИОНЫ = ("Tashkent", "Samarkand", "Fergana")


def _отчёт() -> Report:
    сегменты = [
        SegmentStat(name=f"регион: {имя}", n=65 - 10 * i,
                    yes_rate=0.8 - 0.2 * i, avg_confidence=0.53,
                    dominant_factor="уровень дохода")
        for i, имя in enumerate(РЕГИОНЫ)]
    агрегат = Aggregate(n=400, yes_rate=0.3, avg_confidence=0.53,
                        dominant_factors={"уровень дохода": 400},
                        segments={"region": сегменты}, label="После ЧЯ№1")
    return Report(
        id="t1", created_at=1788114099.0, expires_at=1788214099.0,
        geo="UZ", tier="premium", decision_text="Поднять цену",
        product_ref="goods_normal", recommendation="Не принимать",
        summary="итог",
        verdict=QCVerdict(passed=True, completeness_ok=True,
                          force_majeure_ok=True, deviation_class="probable",
                          deviation=0.0, notes=[]),
        iterations=1, sample_size=400, aggregates=[агрегат], hypotheses=[],
        external_contour={})


def _текст(путь) -> str:
    with zipfile.ZipFile(путь) as z:
        корень = ET.fromstring(z.read("word/document.xml"))
    return " ".join(у.text or "" for у in корень.iter(W + "t"))


def test_region_ne_pechataetsya_dvazhdy(tmp_path, monkeypatch):
    """Без библиотеки рисования остаётся ОДНА таблица — та, что богаче."""
    monkeypatch.setattr(DocxBuilder, "диаграммы_картинками",
                        staticmethod(lambda: False))

    текст = _текст(write_report_docx(_отчёт(), str(tmp_path / "р.docx")))

    for имя in РЕГИОНЫ:
        assert текст.count(имя) == 1, (
            "регион «%s» напечатан дважды: диаграмма выродилась в таблицу и "
            "встала рядом с настоящей таблицей тех же чисел" % имя)


def test_podpis_k_risunku_ne_ostayotsya_bez_risunka(tmp_path, monkeypatch):
    """«Рисунок 5» под таблицей — обещание того, чего в документе нет."""
    monkeypatch.setattr(DocxBuilder, "диаграммы_картинками",
                        staticmethod(lambda: False))

    текст = _текст(write_report_docx(_отчёт(), str(tmp_path / "р.docx")))

    assert "Региональная неоднородность спроса" not in текст
    assert "Доля принятия по регионам" not in текст


def test_bogataya_tablica_ostayotsya_vsegda(tmp_path, monkeypatch):
    """Числа не пропадают: уходит только повтор, а не содержание."""
    monkeypatch.setattr(DocxBuilder, "диаграммы_картинками",
                        staticmethod(lambda: False))

    текст = _текст(write_report_docx(_отчёт(), str(tmp_path / "р.docx")))

    assert "Ключевой фактор" in текст
    for имя in РЕГИОНЫ:
        assert f"регион: {имя}" in текст
