# -*- coding: utf-8 -*-
"""Перенос: что работает в смежной отрасли и ещё не заведено у нас.

==========================================================================
ОТКУДА БЕРЁТСЯ АЛГОРИТМ, А НЕ ДОГАДКА
==========================================================================

Каталог Атласа устроен как ОТРАСЛЬ × ФУНКЦИЯ: десять отраслей, у каждой одни
и те же сквозные функции (продажи, удержание, HR, закупки, риск, цифра…), и в
каждой клетке свои домены. Это и даёт вычислимый вопрос вместо рассуждений:

    функция «удержание клиентов» в телекоме содержит домен X;
    у нас, в образовании, в той же функции такого домена нет —
    значит это кандидат на перенос.

Никакой мистики: сравниваются множества доменов в одной функции у разных
отраслей. То, что есть у соседа и отсутствует у нас, — кандидат.

==========================================================================
ПОЧЕМУ КАНДИДАТ, А НЕ НАХОДКА
==========================================================================

«Есть у них, нет у нас» — не вывод, а вопрос. Пропасть между отраслями бывает
структурной: механизм соседа держится на условиях, которых у нас нет. Поэтому
у каждого кандидата выписываются УСЛОВИЯ — причинные факторы домена из графа,
— и переносится не идея, а идея вместе со списком того, на чём она стоит.

Если условия не выполняются, перенос отменяется, и это результат: знать, что
модель не сработает, дешевле, чем узнать это же деньгами.

==========================================================================
ПРО ГЕОГРАФИЮ
==========================================================================

Тот же алгоритм работает по географии, если у доменов есть географическая
разметка. В нынешнем каталоге её нет: он построен как отрасль × функция без
привязки к стране. Поэтому географический перенос считается ТОЛЬКО когда
переданы гео-размеченные наборы; иначе контур говорит, что данных для него
нет, а не выдаёт отраслевой перенос за географический.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple


@dataclass
class Candidate:
    """Модель соседа, которой у нас нет, и условия, на которых она стоит."""

    domain: str
    from_group: str
    to_group: str
    function: str
    #: причинные факторы домена — то, на чём модель держится
    conditions: List[str] = field(default_factory=list)
    metric: str = ""
    #: какие условия проверены и не выполняются
    unmet: List[str] = field(default_factory=list)
    #: ``кандидат`` | ``условия не выполняются`` | ``условия не проверены``
    verdict: str = "условия не проверены"
    note: str = ""

    @property
    def transferable(self) -> bool:
        return self.verdict == "кандидат"

    def to_dict(self) -> Dict[str, Any]:
        return {"домен": self.domain, "откуда": self.from_group,
                "куда": self.to_group, "функция": self.function,
                "показатель": self.metric,
                "условия": list(self.conditions),
                "не выполняются": list(self.unmet),
                "вывод": self.verdict, "примечание": self.note}


def _by_group_function(candidates: Iterable[Any]
                       ) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Каталог → {(отрасль, функция): {имя домена: кандидат}}."""
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for c in candidates:
        sg = getattr(c, "supergroup_key", "") or ""
        fn = getattr(c, "function_key", "") or ""
        name = getattr(c, "domain_name", "") or ""
        if not (sg and fn and name):
            continue
        out.setdefault((sg, fn), {})[name] = c
    return out


def find(target_group: str, *, catalog: Optional[Sequence[Any]] = None,
         limit: int = 25) -> List[Candidate]:
    """Найти домены смежных отраслей, отсутствующие в нашей.

    Args:
        target_group: наша отрасль (ключ надгруппы каталога).
        catalog: кандидаты каталога; по умолчанию берутся из графа/файлов.
        limit: сколько кандидатов вернуть.

    Returns:
        Кандидаты на перенос. Пусто — законный ответ: значит в тех же функциях
        у соседей нет ничего, чего нет у нас.
    """
    if catalog is None:
        try:
            from ..atlas.scenario import _catalog_candidates
            catalog = _catalog_candidates()
        except Exception:                               # noqa: BLE001
            catalog = []
    grid = _by_group_function(catalog)
    if not grid:
        return []

    ours: Dict[str, Set[str]] = {}
    for (sg, fn), domains in grid.items():
        if sg == target_group:
            ours[fn] = set(domains)

    out: List[Candidate] = []
    for (sg, fn), domains in grid.items():
        if sg == target_group or fn not in ours:
            continue
        for name, cand in domains.items():
            if name in ours[fn]:
                continue
            conditions = [str(t) for t in
                          (getattr(cand, "root_texts", None) or []) if str(t).strip()]
            out.append(Candidate(
                domain=name, from_group=sg, to_group=target_group,
                function=fn, conditions=conditions,
                metric=getattr(cand, "metric", "") or "",
                note="есть у соседа в той же функции, у нас отсутствует"))
    # чем больше условий выписано, тем полезнее кандидат: по нему есть что
    # проверять. Кандидат без условий — это название без содержания.
    out.sort(key=lambda c: -len(c.conditions))
    return out[:limit]


def check(candidate: Candidate, holds: Dict[str, bool]) -> Candidate:
    """Проверить условия переноса по тому, что известно о нашей зоне.

    Args:
        candidate: кандидат с выписанными условиями.
        holds: условие → выполняется ли. Условие, которого нет в словаре,
            считается НЕПРОВЕРЕННЫМ, а не выполненным: молчание не согласие.

    Returns:
        Тот же кандидат с проставленным выводом.
    """
    if not candidate.conditions:
        candidate.verdict = "условия не проверены"
        candidate.note = ("условия домена не выписаны — переносить нечего, "
                          "кроме названия")
        return candidate
    unknown = [c for c in candidate.conditions if c not in holds]
    unmet = [c for c in candidate.conditions if holds.get(c) is False]
    candidate.unmet = unmet
    if unmet:
        candidate.verdict = "условия не выполняются"
        candidate.note = (f"модель держится на том, чего у нас нет: "
                          f"{'; '.join(unmet[:2])}")
        return candidate
    if unknown:
        candidate.verdict = "условия не проверены"
        candidate.note = (f"не проверено {len(unknown)} условий из "
                          f"{len(candidate.conditions)} — молчание не согласие")
        return candidate
    candidate.verdict = "кандидат"
    candidate.note = "все выписанные условия выполняются"
    return candidate


def geographic(target_geo: str, *, by_geo: Optional[Dict[str, Set[str]]] = None
               ) -> Tuple[List[str], str]:
    """Перенос по географии: что есть в других зонах и нет в целевой.

    Args:
        target_geo: наша зона.
        by_geo: зона → множество моделей/доменов, известных там.

    Returns:
        Пара «кандидаты, пояснение». Пустой список с пояснением — законный
        исход: у нынешнего каталога географической разметки нет, и выдавать
        отраслевой перенос за географический нельзя.
    """
    if not by_geo:
        return [], ("географической разметки нет: каталог построен как "
                    "отрасль × функция без привязки к стране. Передайте "
                    "гео-размеченные наборы — тот же алгоритм посчитает и по "
                    "географии")
    ours = by_geo.get(target_geo, set())
    others: Set[str] = set()
    for geo, items in by_geo.items():
        if geo != target_geo:
            others |= set(items)
    got = sorted(others - ours)
    return got, (f"найдено {len(got)} моделей, известных в других зонах и "
                 f"отсутствующих в «{target_geo}»")


__all__ = ["Candidate", "find", "check", "geographic"]
