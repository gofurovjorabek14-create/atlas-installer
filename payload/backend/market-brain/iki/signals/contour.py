# -*- coding: utf-8 -*-
"""Контур раннего предупреждения: собрать, свести, измерить, доложить.

Здесь сходятся все три части задачи: разнородные ряды приводятся к одной
шкале «как было известно», против опорного показателя меряется настоящее
опережение каждого, и наружу выдаётся то, что подтвердилось.

==========================================================================
ПОЧЕМУ ОТЧЁТ НАЧИНАЕТСЯ С ТОГО, ЧЕГО НЕТ
==========================================================================

Контур, докладывающий только о найденном, выглядит тем убедительнее, чем
меньше у него данных: три источника из одиннадцати молчат, зато два
«подтвердились». Поэтому в отчёте сначала идёт состав — сколько рядов
собрано, сколько источников не ответило и почему, — и только потом выводы.

Это не осторожность ради вида. Раннее предупреждение, построенное на двух
рядах из одиннадцати, и такое же на десяти из одиннадцати — разные вещи, и
различить их читатель должен до того, как поверит выводу.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import connectors, internal, sources
from .lead import LeadResult, rank
from .timeline import Series, align, monthly_grid


@dataclass
class EarlyWarning:
    """Что контур увидел раньше официальной статистики."""

    reference: str
    collected: List[str] = field(default_factory=list)
    missing: List[Dict[str, str]] = field(default_factory=list)
    leaders: List[LeadResult] = field(default_factory=list)
    others: List[LeadResult] = field(default_factory=list)
    grid_nodes: int = 0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "опорный показатель": self.reference,
            "узлов шкалы": self.grid_nodes,
            "рядов собрано": len(self.collected),
            "собраны": self.collected,
            "источников молчит": len(self.missing),
            "молчат": self.missing,
            "опережают подтверждённо": [r.to_dict() for r in self.leaders],
            "проверены и не подтвердились": [r.to_dict() for r in self.others],
            "примечание": self.note,
        }

    def text(self) -> str:
        """Отчёт словами. Сначала состав, потом выводы."""
        parts = [f"Собрано рядов: {len(self.collected)}. "
                 f"Источников молчит: {len(self.missing)}. "
                 f"Узлов общей шкалы: {self.grid_nodes}."]
        if not self.leaders:
            parts.append("Ни один ряд не подтвердил опережения над «"
                         + self.reference + "». Это не значит, что сигналов "
                         "нет: значит, на имеющихся данных они не измерены.")
        else:
            for r in self.leaders:
                parts.append(f"«{r.candidate}» опережает на {r.lead_steps} "
                             f"шаг(ов), связь {r.correlation:+.2f} по "
                             f"{r.n_observations} наблюдениям.")
        if self.missing:
            parts.append("Не отвечают: "
                         + ", ".join(m["источник"] for m in self.missing) + ".")
        if self.note:
            parts.append(self.note)
        return " ".join(parts)


def collect(*, fetch_fn: Optional[Callable[[str], str]] = None,
            store: Any = None,
            topics: Sequence[str] = (),
            eurostat: Sequence[str] = ("производство", "цены_производителей"),
            ecb: Sequence[str] = ("курс_usd",),
            since: str = "", until: str = "") -> Tuple[List[Series],
                                                       List[Dict[str, str]]]:
    """Собрать все доступные ряды. Возвращает (ряды, кто не ответил).

    Внутренние ряды берутся всегда — они не требуют сети. Внешние идут только
    при переданном ``fetch_fn``: без него контур честно докладывает, что сети
    не было, а не делает вид, что источники пусты.
    """
    got: List[Series] = []
    missing: List[Dict[str, str]] = []

    for s in internal.from_ingest_ledger(store):
        got.append(s)
    if not got:
        missing.append({"источник": "свои данные",
                        "почему": "леджер приёма пуст — подключите отчётность"})

    if fetch_fn is None:
        missing.append({"источник": "внешние ряды",
                        "почему": "сеть не запрашивалась: контур вызван без "
                                  "транспорта"})
        return got, missing

    for key in eurostat:
        try:
            s = connectors.eurostat_series(key, fetch_fn=fetch_fn)
        except Exception as e:                          # noqa: BLE001
            missing.append({"источник": f"eurostat:{key}",
                            "почему": f"{type(e).__name__}: {e}"})
            continue
        (got if s.points else missing).append(
            s if s.points else {"источник": f"eurostat:{key}",
                                "почему": "источник не вернул значений"})

    for key in ecb:
        try:
            s = connectors.ecb_series(key, fetch_fn=fetch_fn)
        except Exception as e:                          # noqa: BLE001
            missing.append({"источник": f"ecb:{key}",
                            "почему": f"{type(e).__name__}: {e}"})
            continue
        (got if s.points else missing).append(
            s if s.points else {"источник": f"ecb:{key}",
                                "почему": "источник не вернул значений"})

    for topic in topics:
        s = connectors.wikipedia_interest(topic, since, until, fetch_fn=fetch_fn)
        if s.points:
            got.append(s)
        else:
            missing.append({"источник": f"внимание:{topic}",
                            "почему": "источник не вернул значений"})
    return got, missing


def analyse(series: Sequence[Series], reference_metric: str, *,
            moment: Optional[float] = None,
            max_shift: int = 6) -> EarlyWarning:
    """Свести ряды на общую шкалу и измерить опережение каждого.

    Args:
        series: собранные ряды, включая опорный.
        reference_metric: имя ряда, который считаем официальным и медленным.
        moment: «сейчас». По умолчанию — самый поздний известный момент среди
            всех рядов. Позже него смотреть запрещено.
        max_shift: до скольких шагов проверять сдвиг.

    Returns:
        :class:`EarlyWarning`. Пустой список опережающих — законный исход.
    """
    by_metric = {s.metric: s for s in series}
    ref = by_metric.get(reference_metric)
    out = EarlyWarning(reference=reference_metric,
                       collected=[s.metric for s in series])
    if ref is None or not ref.points:
        out.note = ("опорный ряд отсутствует или пуст — сравнивать не с чем; "
                    "это не сбой, а состояние данных")
        return out

    known = [p.known_at for s in series for p in s.points]
    if not known:
        out.note = "ни в одном ряду нет наблюдений"
        return out
    now = moment if moment is not None else max(known)
    start = min(p.known_at for p in ref.points)
    grid = monthly_grid(start, now)
    out.grid_nodes = len(grid)
    if len(grid) < 4:
        out.note = ("шкала короче четырёх узлов — на таком отрезке опережение "
                    "измерить нельзя")
        return out

    table = align(list(series), moment=now, grid=grid)
    ref_row = table.get(reference_metric) or []
    candidates = {k: v for k, v in table.items() if k != reference_metric}
    if not candidates:
        out.note = "кроме опорного рядов нет"
        return out

    results = rank(candidates, ref_row, reference_name=reference_metric,
                   max_shift=max_shift)
    out.leaders = [r for r in results if r.leads]
    out.others = [r for r in results if not r.leads]
    return out


def run(reference_metric: str, *,
        fetch_fn: Optional[Callable[[str], str]] = None,
        store: Any = None, topics: Sequence[str] = (),
        since: str = "", until: str = "") -> EarlyWarning:
    """Полный проход контура: собрать → свести → измерить → доложить."""
    series, missing = collect(fetch_fn=fetch_fn, store=store, topics=topics,
                              since=since, until=until)
    got = analyse(series, reference_metric)
    got.missing = missing
    return got


def readiness() -> Dict[str, Any]:
    """Что контур может прямо сейчас и чего ему не хватает.

    Отдельная функция, потому что этот вопрос задают до всякого прогона: без
    неё «опережающих не найдено» невозможно отличить от «источников нет».
    """
    rep = sources.report()
    rep["внутренние ряды"] = [s.metric for s in internal.from_ingest_ledger()]
    rep["коннекторы написаны"] = sorted(
        list(connectors.EUROSTAT_SETS) + list(connectors.ECB_SERIES)
        + ["внимание (Викимедиа)", "обсуждение (HN)", "погода (Open-Meteo)"])
    return rep


__all__ = ["EarlyWarning", "collect", "analyse", "run", "readiness"]
