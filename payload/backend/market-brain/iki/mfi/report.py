# -*- coding: utf-8 -*-
"""Документ для кредитного комитета: .docx и книга .xlsx.

JSON читает интегратор, решения принимает человек — и он читает документ.
Поэтому разбор портфеля (:mod:`iki.mfi.pipeline`) обязан заканчиваться не
только структурой данных, но и двумя файлами: Word отвечает на вопрос «что
решать», Excel — «покажи цифры, я пересчитаю сам». Оба требования встречались
в разобранных вакансиях аналитика; без выгрузки в Excel отчёт переписывают
руками, и к committee он приходит уже искажённым.

Собирается существующими сборщиками платформы (``reports/docx_writer.py``,
``reports/xlsx_writer.py``) — те же, что делают отчёты ядра, поэтому документы
единообразны и не требуют второго набора зависимостей.

ГЛАВНОЕ ПРАВИЛО ДОКУМЕНТА: то, чего не посчитали, написано словами, а не
опущено. Отчёт, где отсутствующий блок просто не показан, читается как
«проблем нет» — самый дорогой способ ввести правление в заблуждение.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .pipeline import PortfolioReport

#: сколько строк таблицы показывать в документе — дальше нечитаемо
MAX_TABLE_ROWS = 15


def _pct(x: Optional[float], digits: int = 1) -> str:
    return "—" if x is None else ("%." + str(digits) + "f%%") % (100.0 * x)


def _num(x: Optional[float], digits: int = 2) -> str:
    return "—" if x is None else ("%." + str(digits) + "f") % x


def write_docx(rep: PortfolioReport, path: str, *, client: str = "",
               period: str = "") -> str:
    """Собрать документ по разбору портфеля."""
    from ..reports.docx_writer import DocxBuilder

    b = DocxBuilder()
    b.heading("Разбор кредитного портфеля", 1)
    if client:
        b.paragraph("Организация: %s" % client)
    if period:
        b.paragraph("Период: %s" % period)

    # --- если контур остановился, документ об этом и есть -----------------
    if not rep.ok:
        b.heading("Разбор не выполнен", 2)
        b.paragraph("Остановлено на шаге «%s»." % rep.stopped_at, bold=True)
        b.paragraph(rep.reason)
        b.paragraph("Ниже — что удалось прочитать до остановки. Выводов по "
                    "портфелю в этом документе нет: делать их на неполных "
                    "данных значило бы выдать догадку за расчёт.")
        _join_block(b, rep)
        return b.save(path)

    # --- 1. что прочитали --------------------------------------------------
    b.heading("Что прочитано", 2)
    _join_block(b, rep)

    cov = rep.coverage or {}
    share = cov.get("readable_share")
    b.paragraph("Поведенческие признаки платежей читаются у %s договоров."
                % _pct(share))
    if cov.get("note"):
        b.paragraph(cov["note"], italic=True)
        b.paragraph("Это ограничение выгрузки, а не свойство портфеля: часть "
                    "признаков просто не из чего посчитать.", italic=True)

    # --- 2. качество портфеля ---------------------------------------------
    b.heading("Качество портфеля", 2)
    v = rep.vintages or {}
    if v.get("cohorts"):
        b.paragraph("Когорт выдачи в разборе: %d." % len(v["cohorts"]))
        rows = _vintage_rows(v)
        if rows:
            b.table(["Возраст, мес.", "Договоров", "Доля плохих"], rows)
        b.paragraph("Когорты сравниваются в одинаковом ВОЗРАСТЕ, а не в "
                    "одинаковую дату: средняя просрочка по всему портфелю "
                    "выглядит тем лучше, чем быстрее растёт выдача.",
                    italic=True)
    for w in (v.get("warnings") or [])[:4]:
        b.bullet(w)

    # --- 3. скоринг --------------------------------------------------------
    b.heading("Скоринговая карта", 2)
    sc = rep.scoring or {}
    b.paragraph("Обучено на %d договорах, признаков в модели: %d."
                % (sc.get("n_train", 0), len(sc.get("features", []))))
    g, e = sc.get("gini_holdout"), sc.get("ece_holdout")
    b.paragraph("На отложенной по времени части: Gini %s, ошибка калибровки %s."
                % (_num(g, 3), _num(e, 3)))
    b.paragraph("Отложенная часть — БУДУЩЕЕ относительно обучающей. Случайное "
                "разбиение завысило бы качество: в обучение попадали бы "
                "договоры того же месяца, что и в проверку.", italic=True)
    iv = sc.get("iv") or {}
    if iv:
        rows = [[k, _num(val, 4)] for k, val in
                sorted(iv.items(), key=lambda kv: -kv[1])[:MAX_TABLE_ROWS]]
        b.table(["Признак", "Информационная ценность"], rows)
        b.paragraph("Признаки, не превзошедшие собственную шумовую планку "
                    "(проверка перестановкой меток), в модель не вошли.",
                    italic=True)

    # --- 4. кластерный риск ------------------------------------------------
    b.heading("Кластерный риск", 2)
    cl = rep.cluster or {}
    if "sigma2" in cl:
        b.paragraph("Доля риска, объяснённая принадлежностью к сообществу "
                    "заёмщиков: %s (σ² = %s)."
                    % (_pct(cl.get("icc")), _num(cl.get("sigma2"), 3)))
        b.paragraph("Поштучный скоринг эту часть риска не видит принципиально: "
                    "сорок займов сотрудникам одного работодателя — это одно "
                    "решение, а не сорок независимых.", italic=True)
        limits = cl.get("limits") or []
        breached = [l for l in limits if l.get("breach")]
        if breached:
            b.paragraph("Превышен лимит концентрации в %d сообществах:"
                        % len(breached), bold=True)
            b.table(["Сообщество", "Участников", "Экспозиция", "Лимит"],
                    [[str(l["community"]), str(l["size"]),
                      _num(l["current_exposure"], 0), _num(l["limit"], 0)]
                     for l in breached[:MAX_TABLE_ROWS]])
        if not cl.get("converged", True):
            b.paragraph("Оценка не сошлась — лимиты концентрации по ней не "
                        "выводятся.", bold=True)
    else:
        b.paragraph(cl.get("note", "не считался"))

    # --- 5. ликвидность ----------------------------------------------------
    b.heading("Ликвидность", 2)
    lq = rep.liquidity or {}
    if lq.get("n_points"):
        fg = lq.get("first_gap")
        if fg:
            b.paragraph("Разрыв кассы: точка «%s», период %d."
                        % (fg["branch"], fg["period"]), bold=True)
            b.paragraph("Нижний сценарий (5-й процентиль) уходит под защитный "
                        "буфер. Компания в целом может быть ликвидна, а эта "
                        "точка — нет; деньги между точками не перемещаются "
                        "мгновенно.")
        else:
            b.paragraph("Разрывов кассы на горизонте прогноза не обнаружено.")
        if rep.stress:
            b.table(["Сценарий", "Первый разрыв", "Точка", "Переживёт"],
                    [[s["scenario"],
                      "—" if s["first_gap_period"] is None
                      else "период %d" % s["first_gap_period"],
                      s["first_gap_branch"] or "—",
                      "да" if s["survives"] else "НЕТ"]
                     for s in rep.stress])
    else:
        b.paragraph(lq.get("note", "не прогнозировалась"))

    # --- 6. что НЕ посчитано ----------------------------------------------
    b.heading("Что не посчитано", 2)
    missing = _missing_blocks(rep)
    if missing:
        b.paragraph("Перечисленное ниже отсутствует в разборе. Это не значит, "
                    "что там нет проблем — значит, что данных для проверки не "
                    "было.")
        for m in missing:
            b.bullet(m)
    else:
        b.paragraph("Все блоки разбора выполнены.")

    if rep.warnings:
        b.heading("Оговорки", 2)
        for w in rep.warnings[:10]:
            b.bullet(w)

    if rep.forecast_id:
        b.heading("Проверяемость", 2)
        b.paragraph("Прогноз записан в журнал под идентификатором %s и будет "
                    "автоматически сверен с фактом. Точность этого разбора "
                    "можно будет проверить, а не принять на слово."
                    % rep.forecast_id)
    return b.save(path)


def _join_block(b: Any, rep: PortfolioReport) -> None:
    j = rep.join or {}
    b.paragraph("Договоров: %d. Платежей: %d. Платежи нашлись у %s договоров."
                % (j.get("n_loans", 0), j.get("n_payments", 0),
                   _pct(j.get("match_rate"))))
    if j.get("orphan_payments"):
        b.bullet("Платежей без договора: %d — журнал выдач неполон."
                 % j["orphan_payments"])
    if j.get("truncated"):
        b.bullet("Чтение упёрлось в предел: разбор идёт по ЧАСТИ данных.")


def _vintage_rows(v: Dict[str, Any]) -> List[List[str]]:
    by_age: Dict[int, List[Dict[str, Any]]] = {}
    for p in (v.get("points") or []):
        by_age.setdefault(int(p["age_months"]), []).append(p)
    rows: List[List[str]] = []
    for age in sorted(by_age)[:MAX_TABLE_ROWS]:
        pts = by_age[age]
        n = sum(p["n_loans"] for p in pts)
        bad = sum(p["n_bad"] for p in pts)
        rows.append([str(age), str(n), _pct(bad / n if n else None)])
    return rows


def _missing_blocks(rep: PortfolioReport) -> List[str]:
    out: List[str] = []
    if "sigma2" not in (rep.cluster or {}):
        out.append("Кластерный риск: граф связей заёмщиков не передан. "
                   "Концентрация на работодателях и поручительствах не "
                   "проверялась.")
    if not (rep.liquidity or {}).get("n_points"):
        out.append("Прогноз кассы: остатки по точкам не переданы.")
    if not rep.calibration:
        out.append("Калибровка коэффициентов на истории клиента не "
                   "выполнялась — модель работает на отраслевых приорах.")
    cov = (rep.coverage or {}).get("per_feature") or {}
    weak = [k for k, v in cov.items() if v < 0.2]
    if weak:
        out.append("Признаки, читаемые менее чем у пятой части портфеля: %s. "
                   "Проверять выгрузку, а не модель." % ", ".join(sorted(weak)))
    return out


def write_xlsx(rep: PortfolioReport, path: str) -> str:
    """Книга с теми же цифрами: комитет пересчитает сам."""
    from ..reports.xlsx_writer import XlsxBook, _Cell, _head, _num as _xnum, \
        _pct as _xpct

    book = XlsxBook()

    j = rep.join or {}
    book.add("Сводка", [
        _head("Показатель", "Значение"),
        [_Cell("Договоров"), _Cell(float(j.get("n_loans", 0)))],
        [_Cell("Платежей"), _Cell(float(j.get("n_payments", 0)))],
        [_Cell("Совпало по договору"), _xpct(j.get("match_rate"))],
        [_Cell("Платежей без договора"),
         _Cell(float(j.get("orphan_payments", 0)))],
        [_Cell("Признаки читаются у"),
         _xpct((rep.coverage or {}).get("readable_share"))],
        [_Cell("Gini на отложенной части"),
         _xnum((rep.scoring or {}).get("gini_holdout"))],
        [_Cell("Ошибка калибровки"),
         _xnum((rep.scoring or {}).get("ece_holdout"))],
        [_Cell("Кластерная доля риска (ICC)"),
         _xpct((rep.cluster or {}).get("icc"))],
    ])

    rows = [_head("Возраст, мес.", "Договоров", "Плохих", "Доля")]
    for p in ((rep.vintages or {}).get("points") or [])[:200]:
        rows.append([_Cell(float(p["age_months"])), _Cell(float(p["n_loans"])),
                     _Cell(float(p["n_bad"])), _xpct(p["bad_rate"])])
    if len(rows) > 1:
        book.add("Винтажи", rows)

    iv = (rep.scoring or {}).get("iv") or {}
    if iv:
        book.add("Признаки", [_head("Признак", "IV")] +
                 [[_Cell(k), _xnum(v)] for k, v in
                  sorted(iv.items(), key=lambda kv: -kv[1])])

    limits = (rep.cluster or {}).get("limits") or []
    if limits:
        book.add("Концентрация", [
            _head("Сообщество", "Участников", "Экспозиция", "Лимит",
                  "Превышен")] +
            [[_Cell(str(l["community"])), _Cell(float(l["size"])),
              _xnum(l["current_exposure"]), _xnum(l["limit"]),
              _Cell("да" if l["breach"] else "нет")] for l in limits])

    if rep.stress:
        book.add("Стресс-сценарии", [
            _head("Сценарий", "Первый разрыв", "Точка", "Худший остаток",
                  "Переживёт")] +
            [[_Cell(s["scenario"]),
              _Cell("" if s["first_gap_period"] is None
                    else float(s["first_gap_period"])),
              _Cell(s["first_gap_branch"] or ""),
              _xnum(s["worst_balance"]),
              _Cell("да" if s["survives"] else "нет")] for s in rep.stress])

    notes = _missing_blocks(rep) + list(rep.warnings)
    if notes:
        book.add("Оговорки", [_head("Что не посчитано или требует внимания")] +
                 [[_Cell(n)] for n in notes])
    return book.save(path)


def write_both(rep: PortfolioReport, directory: str, *, stem: str = "portfolio",
               client: str = "", period: str = "") -> Dict[str, str]:
    """Собрать оба файла рядом. Возвращает пути."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    return {"docx": write_docx(rep, str(d / (stem + ".docx")), client=client,
                               period=period),
            "xlsx": write_xlsx(rep, str(d / (stem + ".xlsx")))}


__all__ = ["write_docx", "write_xlsx", "write_both", "MAX_TABLE_ROWS"]
