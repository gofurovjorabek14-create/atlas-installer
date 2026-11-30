# -*- coding: utf-8 -*-
"""Модель предлагает форму зависимости. Только форму.

Что уходит модели: имя цели, имена переменных латиницей, их диапазоны и
средние. Что НЕ уходит: ни одной строки данных. Чтобы предложить «здесь
насыщение, а здесь отношение двух величин», содержимое таблицы не нужно —
нужен масштаб величин. Это то же правило, что для внешних сервисов, просто
применённое внутрь: даже локальной модели незачем видеть, кого как зовут.

Что возвращает модель: выражения в синтаксисе Python со свободными
коэффициентами ``c0``…``c4``. Числа она подставлять не обязана и не должна —
их подберёт движок (:mod:`iki.symbolic.fitting`). Разделение ответственности
здесь принципиальное: **форма — от модели, числа — от данных**.

Отдельно важен запасной путь. :func:`standard_forms` строит тот же набор
гипотез без всякой модели — из стандартных форм над теми же переменными. Он
существует не «на случай отказа»: это и есть измерение полезности модели. Если
её предложения не выигрывают у стандартного набора, значит на этом пробеле она
не нужна, и контур честно работает без неё.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence, Tuple

from .grammar import FormulaError, allowed_functions, compile_formula, normalise

#: сколько форм просить у модели за один заход
ASK_FOR = 6

#: сколько стандартных форм строить без модели
MAX_STANDARD = 18


@dataclass
class Gap:
    """Логический пробел: что платформа не умеет считать и из чего могла бы.

    ``name`` — устойчивый ключ пробела; по нему формула ищется в базе знаний,
    поэтому он не должен зависеть от формулировки вопроса клиента.
    """

    name: str
    target: str
    variables: Tuple[str, ...] = ()
    stats: Dict[str, Dict[str, float]] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "target": self.target,
                "variables": list(self.variables), "note": self.note}


@dataclass
class ProposalSet:
    """Что предложила модель и что из этого даже не разобралось."""

    texts: List[str] = field(default_factory=list)
    rejected: List[Tuple[str, str]] = field(default_factory=list)
    note: str = ""
    by: str = "стандартные формы"

    def to_dict(self) -> Dict[str, Any]:
        return {"texts": list(self.texts), "note": self.note, "by": self.by,
                "rejected": [{"text": t, "why": w} for t, w in self.rejected]}


_SYSTEM = (
    "Ты предлагаешь ФОРМУ математической зависимости между величинами. "
    "Ты не считаешь и не подбираешь числа — числа подберёт движок.\n"
    "Верни JSON: {\"formulas\":[\"выражение\", ...]}\n"
    "Правила выражения, нарушение любого = отказ:\n"
    "- это ОДНО выражение на Python, без присваивания и без текста вокруг;\n"
    "- переменные — только из списка, который дан в запросе;\n"
    "- свободные коэффициенты обозначай c0, c1, c2, c3, c4 — не подставляй "
    "конкретные числа вместо них;\n"
    "- разрешённые функции: {funcs};\n"
    "- степень — только число не больше 4 по модулю;\n"
    "- никаких точек, скобок индекса, условий с and/or длиннее одного.\n"
    "Предлагай РАЗНЫЕ формы: линейную, с насыщением, с логарифмом, с "
    "отношением величин, с порогом. Одинаковые по смыслу формы не повторяй."
).replace("{funcs}", ", ".join(allowed_functions()))


def describe(gap: Gap) -> str:
    """Запрос к модели: имена и масштабы. Без единого значения из таблицы."""
    lines = [f"Надо выразить величину «{gap.target}» через другие величины.",
             f"Смысл пробела: {gap.note or 'зависимость неизвестна'}", "",
             "Доступные переменные и их диапазоны:"]
    for v in gap.variables:
        s = gap.stats.get(v) or {}
        if s:
            lines.append(f"- {v}: от {s.get('min')} до {s.get('max')}, "
                         f"в среднем {s.get('mean')}")
        else:
            lines.append(f"- {v}")
    t = gap.stats.get(gap.target) or {}
    if t:
        lines.append(f"Цель {gap.target}: от {t.get('min')} до {t.get('max')}, "
                     f"в среднем {t.get('mean')}.")
    return "\n".join(lines)


def propose(session: Any, gap: Gap, *, n: int = ASK_FOR, feedback: str = "",
            tried: Sequence[str] = ()) -> ProposalSet:
    """Спросить у модели формы. Нет модели — вернётся пустой набор, не ошибка."""
    p = ProposalSet(by="локальная языковая модель")
    if session is None or not getattr(session, "available", False):
        p.by = "стандартные формы"
        p.note = "модель недоступна — формы берутся из стандартного набора"
        return p

    body = [describe(gap), "", f"Предложи {n} разных форм."]
    if tried:
        body += ["", "Уже пробовали и не подошло — не повторяй:"]
        body += [f"- {t}" for t in list(tried)[:8]]
    if feedback:
        body += ["", "Отчёт по прошлой попытке (почему отклонили):", feedback]
    got = session.ask_json("symbolic:propose", _SYSTEM, "\n".join(body),
                           max_tokens=420, temperature=0.8)
    if not got.ok:
        p.note = got.note or "модель не ответила"
        return p

    raw = got.data.get("formulas")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        p.note = "в ответе модели нет списка формул"
        return p

    for item in raw[:n * 2]:
        text = normalise(str(item))
        if not text:
            continue
        try:                       # разбор с коэффициентами: числа будут позже
            compile_formula(text, list(gap.variables) +
                            [f"c{i}" for i in range(5)])
        except FormulaError as e:
            p.rejected.append((text, str(e)))
            continue
        if text not in p.texts:
            p.texts.append(text)
    if not p.texts:
        p.note = "ни одна предложенная формула не разобралась"
    return p


def standard_forms(gap: Gap, limit: int = MAX_STANDARD) -> List[str]:
    """Тот же набор гипотез без модели.

    Это опора отбора: предложение модели обязано выиграть не у пустоты, а у
    стандартной формы. Иначе «модель нашла зависимость» означало бы всего лишь
    «модель написала то, что и так проверяется перебором».
    """
    v = list(gap.variables)
    if not v:
        return []
    out: List[str] = []
    for x in v[:4]:
        out += [
            f"c0 + c1*{x}",
            f"c0 + c1*log(1 + abs({x}))",
            f"c0 + c1*sqrt(abs({x}))",
            f"c0 + c1*{x} + c2*{x}**2",
            f"c0 + c1*logistic(c2*({x} - c3))",
            f"c0 + c1*exp(-abs({x})/max(1e-6, c2))",
        ]
    for i, x in enumerate(v[:3]):
        for y in v[i + 1:4]:
            out += [f"c0 + c1*{x} + c2*{y}",
                    f"c0 + c1*{x}*{y}",
                    f"c0 + c1*{x}/(c2 + abs({y}))"]
    seen: List[str] = []
    for f in out:
        if f not in seen:
            seen.append(f)
    return seen[:limit]


__all__ = ["Gap", "ProposalSet", "propose", "standard_forms", "describe",
           "ASK_FOR", "MAX_STANDARD"]
