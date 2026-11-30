# -*- coding: utf-8 -*-
"""Проверка предложенных гипотез — движком платформы, а не моделью.

Здесь проходит граница, ради которой всё и затевалось. Модель сказала «а
сравни-ка повторных заёмщиков с разовыми». Считает это НЕ она: замысел
переводится в вызов уже существующей, проверенной операции из
:mod:`iki.derive`, со всеми её предохранителями — доверительными интервалами,
отсевом подмены причины, минимальным размером группы.

Отсюда два следствия, которые стоит держать в голове.

Во-первых, ошибка модели ничего не стоит: предложила бессмысленное — проверка
вернёт «не подтвердилось», и до отчёта это не доедет. Именно поэтому здесь
достаточно маленькой модели: ей надо быть любопытной, а не правой.

Во-вторых, ничего из сгенерированного не исполняется как код. Модель выбирает
из закрытого списка операций и называет колонку; всё остальное делает код,
написанный заранее.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from . import Hypothesis


@dataclass
class Checked:
    """Гипотеза после проверки: подтвердилась или нет, и что именно нашли."""
    hypothesis: Hypothesis
    confirmed: bool = False
    text: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"hypothesis": self.hypothesis.to_dict(),
                "confirmed": self.confirmed, "text": self.text,
                "detail": dict(self.detail)}


def check(rows: List[Dict[str, Any]], h: Hypothesis,
          shape: Optional[Any] = None) -> Checked:
    """Проверить одну гипотезу существующими операциями разбора."""
    from .. import derive

    sh = shape or derive.read_shape(rows)
    res = Checked(hypothesis=h)

    if h.kind == "entity":
        ef = derive.find_entities(rows, sh)
        if ef is None:
            res.text = "в данных не нашлось колонки, по которой видно клиента"
            return res
        res.detail = ef.to_dict()
        # Подтверждением считаем только РАЗЛИЧИЕ, устоявшее против случайности,
        # а не сам факт, что повторные существуют.
        res.confirmed = ef.repeat_is_worse is not None
        res.text = ef.text
        return res

    if h.kind == "concentration":
        ef = derive.find_entities(rows, sh)
        if ef is None or not ef.top_share:
            res.text = "посчитать сосредоточенность не по чему"
            return res
        res.detail = {"top_share": ef.top_share}
        res.confirmed = ef.top_share >= 0.30
        res.text = (f"На десятую часть крупнейших приходится "
                    f"{ef.top_share * 100:.0f}% всех денег.")
        return res

    if h.kind == "trend":
        dyn = derive.find_dynamics(rows, sh)
        if dyn is None:
            res.text = "ряда во времени не набралось"
            return res
        res.detail = dyn.to_dict()
        res.confirmed = dyn.falling and dyn.trustworthy
        res.text = dyn.text
        return res

    if h.kind == "segment":
        if not h.group_by or h.group_by not in sh.dimensions:
            res.text = (f"по «{h.group_by}» разложить нельзя: это не признак, "
                        f"по которому имеет смысл группировать")
            return res
        _sh, findings = derive.find_findings(rows, sh)
        hit = [f for f in findings if f.dimension == h.group_by]
        if not hit:
            res.text = (f"по «{h.group_by}» различий, которые нельзя объяснить "
                        f"случайностью, не нашлось")
            return res
        f = hit[0]
        res.detail = f.to_dict()
        res.confirmed = not f.explained_away
        res.text = f.text
        return res

    res.text = f"такую проверку платформа не умеет: «{h.kind}»"
    return res


def check_all(rows: List[Dict[str, Any]], hypotheses: Sequence[Hypothesis],
              shape: Optional[Any] = None) -> List[Checked]:
    """Проверить все гипотезы. Порядок сохраняется, подтверждённые — первыми."""
    from .. import derive
    sh = shape or derive.read_shape(rows)
    out = [check(rows, h, sh) for h in hypotheses]
    out.sort(key=lambda c: (not c.confirmed))
    return out


__all__ = ["Checked", "check", "check_all"]
