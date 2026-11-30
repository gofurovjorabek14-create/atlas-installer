# -*- coding: utf-8 -*-
"""Мост между планом и тем, что в платформе уже написано.

Отдельный файл, потому что у него отдельная задача: :mod:`iki.planner` знает,
ЧТО можно посчитать, а этот модуль знает, ЧЕМ именно это считается сегодня.
Меню операций живёт дольше, чем имена функций под ним; если смешать их в одном
файле, переименование внутри :mod:`iki.derive` будет молча ломать план.

Без этого моста контур планирования был бы возможностью, которая существует и
не вызывается ниоткуда, — ровно тем дефектом, который в этой платформе уже
ловили: каталог из 2700 доменов считался, был заведён в граф и не участвовал в
ответе, потому что вызывался только из отдельной HTTP-ручки.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from .proposer import propose
from .runner import RunReport, method_text, run


def facts_from(rows: Optional[List[Dict[str, Any]]], question: str) -> Dict[str, Any]:
    """Что есть в наличии — из самой выгрузки, а не со слов.

    Args:
        rows: строки клиента или ``None``, если отчётность не подключена.
        question: вопрос клиента.

    Returns:
        Признаки для :mod:`iki.planner.catalog`.
    """
    facts: Dict[str, Any] = {
        "question": bool(str(question or "").strip()),
        "rows": bool(rows),
        "n_rows": len(rows or []),
        "catalog": False,
        "archive": False,
    }
    try:
        from ..atlas.scenario import _catalog_candidates
        facts["catalog"] = bool(_catalog_candidates())
    except Exception:                                   # noqa: BLE001
        pass
    try:
        # Наличие архива — это НЕ импортируемость модуля: модуль есть всегда,
        # а событий в нём может не быть ни одного. Первая версия проверяла
        # импорт и объявляла архив отсутствующим по опечатке в имени класса —
        # то есть отвечала на другой вопрос и была права по случайности.
        from ..learning.archive import HistoricalArchive
        facts["archive"] = len(HistoricalArchive()) > 0
    except Exception:                                   # noqa: BLE001
        pass

    if not rows:
        return facts
    try:
        from ..derive import read_shape
        shape = read_shape(rows)
    except Exception:                                   # noqa: BLE001
        return facts
    facts.update({
        "shape": shape,
        "dates": bool(shape.date_field),
        "outcome": bool(shape.adverse_field),
        "money": bool(shape.exposure_field),
        "dimensions": bool(shape.dimensions),
        "n_dimensions": len(shape.dimensions),
    })
    return facts


def runners_for(rows: Optional[List[Dict[str, Any]]], question: str,
                facts: Dict[str, Any], geo: str = "UZ") -> Dict[str, Callable]:
    """Исполнители шагов. Каждый — уже существующий код платформы.

    Ленивые замыкания: шаг, который в план не попал, не считается вовсе.
    Именно ради этого план и нужен — иначе платформа считала бы всё всегда.
    """
    shape = facts.get("shape")
    out: Dict[str, Callable] = {}

    if rows:
        from .. import derive

        out["shape"] = lambda: (shape.to_dict() if shape else None)
        out["findings"] = lambda: [f.to_dict() for f in
                                   derive.find_findings(rows, shape)[1]]
        out["dynamics"] = lambda: (lambda d: d.to_dict() if d else None)(
            derive.find_dynamics(rows, shape))
        out["speed"] = lambda: [s.to_dict() for s in derive.find_speed(rows, shape)]
        out["entities"] = lambda: (lambda e: e.to_dict() if e else None)(
            derive.find_entities(rows, shape))

        def _explain() -> List[Dict[str, Any]]:
            sh, found = derive.find_findings(rows, shape)
            said = []
            for f in found:
                borrowed, why = derive.explain_away(rows, f, sh)
                if borrowed:
                    said.append({"разрез": f.dimension, "объясняется": why})
            return said

        out["explain_away"] = _explain

    def _domain() -> Any:
        from ..atlas.scenario import describe_query_domain
        d = describe_query_domain(question)
        return d if d.get("known") else None

    out["domain"] = _domain

    def _macro() -> Any:
        from .. import brief
        from ..learning.precedent import PrecedentFinder
        return brief.describe_pressure(PrecedentFinder.live_pressure())

    out["macro"] = _macro

    def _precedent() -> Any:
        import time as _t

        from ..learning import precedent as prec
        from ..learning.archive import to_date
        finder = prec.PrecedentFinder()
        live = prec.PrecedentFinder.live_pressure()
        return [p.to_dict() for p in
                finder.find(to_date(_t.time()), limit=3, pressure=live or None)]

    out["precedent"] = _precedent

    def _levers() -> Any:
        from ..reasoning import _rank_levers
        return _rank_levers(None, geo=geo)

    out["levers"] = _levers

    def _mechanisms() -> Any:
        from ..brain.stores import MechanismStore
        mechs = MechanismStore().load_active()
        promoted = [m for m in mechs
                    if getattr(m, "confidence", "") == "promoted"]
        if not mechs:
            return None
        return {"всего": len(mechs), "подтверждённых": len(promoted)}

    out["mechanisms"] = _mechanisms

    def _impact() -> Any:
        # Корни для сдвига берутся из темы самого вопроса, а не подставляются
        # наугад: причинная оценка без указания, ЧТО сдвигать, отвечает на
        # незаданный вопрос — и движок справедливо отказывается её считать.
        from ..offline_decompose import detect_topics, topic_roots
        roots = topic_roots(detect_topics(question))
        if not roots:
            return None
        from ..orchestrator import impact_scenarios
        return impact_scenarios(question, geo, policy_roots=roots)

    out["impact"] = _impact

    if rows:
        def _hypotheses() -> Any:
            from ..internal_contour import _ask_model
            got = _ask_model(rows, shape)
            return got.get("confirmed") or None

        out["hypotheses"] = _hypotheses

        def _formula() -> Any:
            # Символьный контур ищет форму зависимости; числа подбирает
            # движок. Это тот же принцип, что у плана, только уровнем ниже.
            from ..symbolic import Dataset, evolve
            cols = [c for c in (shape.columns if shape else [])
                    if c not in (shape.adverse_field, "")]
            if not shape or not shape.exposure_field or len(cols) < 2:
                return None
            res = evolve(Dataset.from_rows(rows, target=shape.exposure_field))
            return res.to_dict() if hasattr(res, "to_dict") else None

        out["formula"] = _formula

    return out


def analyse(question: str, rows: Optional[List[Dict[str, Any]]] = None,
            *, geo: str = "UZ", session: Any = None) -> RunReport:
    """Спланировать разбор и выполнить его. Полный проход контура.

    Args:
        question: вопрос клиента.
        rows: его данные, если подключены.
        geo: география для рыночного прогона.
        session: сессия модели или ``None`` — тогда план соберёт движок.

    Returns:
        Протокол: план, что посчиталось, что оказалось пустым, что сорвалось.
    """
    facts = facts_from(rows, question)
    plan = propose(question, facts, session=session)
    return run(plan, runners_for(rows, question, facts, geo=geo))


__all__ = ["facts_from", "runners_for", "analyse", "method_text"]
