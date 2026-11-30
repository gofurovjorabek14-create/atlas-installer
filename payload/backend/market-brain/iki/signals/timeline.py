# -*- coding: utf-8 -*-
"""Единая временная шкала для разнородных рядов. Без забегания вперёд.

==========================================================================
ЗАЧЕМ ДВЕ МЕТКИ ВРЕМЕНИ, А НЕ ОДНА
==========================================================================

У любого наблюдения их всегда две, и путать их нельзя:

* ``occurred_at`` — к какому моменту относится значение (период отчёта);
* ``known_at`` — когда это значение стало известно.

Расстояние между ними и есть запаздывание официальной статистики: ВВП за
четвёртый квартал относится к декабрю, а публикуется в феврале-марте. Ряд
фрахтовых ставок относится к неделе и публикуется в ту же неделю. Именно эта
разница делает один сигнал опережающим, а другой — запоздалым, и она обязана
храниться, а не сглаживаться при загрузке.

==========================================================================
ГЛАВНАЯ ОШИБКА, КОТОРУЮ ЗДЕСЬ НЕЛЬЗЯ ДОПУСТИТЬ
==========================================================================

Если выстроить ряды по ``occurred_at`` и на этом учить прогноз, модель
получит значение, которого в тот день ещё не существовало. Метрики станут
блестящими, а на живых данных прогноз развалится — потому что в бою будущего
нет, а на обучении оно было.

Ошибка эта тихая: она не даёт ни исключения, ни подозрительного числа. Она
даёт улучшение. Поэтому здесь нет функции, которая строит ряд по
``occurred_at``: единственный вход в шкалу — :func:`as_known_at`, и он
физически не может отдать то, что на запрошенный момент известно не было.

==========================================================================
ПЕРЕСМОТРЫ
==========================================================================

Официальная статистика правится задним числом: то же значение за тот же
период публикуется заново с другой цифрой. Наивная шкала берёт последнюю —
то есть ту, которой в прошлом не было. Здесь у периода может быть несколько
наблюдений с разными ``known_at``, и на момент T берётся то, которое к T уже
вышло. Пересмотры не выбрасываются: по ним видно, насколько источник
устойчив (:func:`revisions`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


class LookAhead(ValueError):
    """Попытка взять значение, которого на запрошенный момент не было."""


@dataclass(frozen=True)
class Observation:
    """Одно наблюдение показателя с обеими метками времени."""

    metric: str
    occurred_at: float
    known_at: float
    value: float
    unit: str = ""
    #: откуда. Пусто недопустимо: непроверяемое наблюдение хуже отсутствующего,
    #: потому что на нём будут учиться
    source_ref: str = ""

    def __post_init__(self) -> None:
        if not self.source_ref:
            raise ValueError(f"наблюдение {self.metric} без источника")
        if self.known_at < self.occurred_at:
            # Узнать раньше, чем произошло, нельзя. Такая запись — либо
            # перепутанные местами метки, либо подделка; и то и другое даёт
            # опережение, которого в жизни не будет.
            raise ValueError(
                f"{self.metric}: known_at раньше occurred_at — значение "
                f"известно до того, как относится")

    @property
    def lag_days(self) -> float:
        """Запаздывание публикации в днях."""
        return (self.known_at - self.occurred_at) / 86400.0


@dataclass
class Series:
    """Ряд одного показателя. Может содержать пересмотры одного периода."""

    metric: str
    unit: str = ""
    points: List[Observation] = field(default_factory=list)

    def add(self, obs: Observation) -> None:
        if obs.metric != self.metric:
            raise ValueError(f"{obs.metric} не относится к ряду {self.metric}")
        self.points.append(obs)

    @property
    def typical_lag_days(self) -> Optional[float]:
        """Обычное запаздывание публикации — медиана по наблюдениям.

        По нему видно, опережающий это источник или запоздалый, ещё до всякой
        проверки на связь с чем-либо.
        """
        if not self.points:
            return None
        lags = sorted(p.lag_days for p in self.points)
        return lags[len(lags) // 2]


def as_known_at(series: Series, moment: float) -> List[Observation]:
    """Каким ряд выглядел НА ЭТОТ МОМЕНТ. Единственный вход в шкалу.

    Отдаёт по одному наблюдению на период — то, которое к ``moment`` уже было
    опубликовано. Если период успели пересмотреть, берётся последний
    пересмотр, вышедший ДО момента, а не нынешний.

    Args:
        series: ряд со всеми наблюдениями и пересмотрами.
        moment: момент, на который смотрим.

    Returns:
        Наблюдения по возрастанию периода. Пусто — значит к этому моменту про
        ряд не было известно ничего, и это ответ, а не сбой.
    """
    best: Dict[float, Observation] = {}
    for p in series.points:
        if p.known_at > moment:
            continue                      # ещё не опубликовано на этот момент
        prev = best.get(p.occurred_at)
        if prev is None or p.known_at > prev.known_at:
            best[p.occurred_at] = p
    return [best[k] for k in sorted(best)]


def latest_known(series: Series, moment: float) -> Optional[Observation]:
    """Самое свежее, что было известно к моменту. ``None`` — не было ничего."""
    got = as_known_at(series, moment)
    return got[-1] if got else None


def revisions(series: Series) -> List[Dict[str, Any]]:
    """Периоды, значение которых пересматривалось, и насколько.

    Нужны не ради полноты. Источник, который правит свои числа на десятки
    процентов, нельзя использовать как опережающий сигнал: к моменту, когда
    он станет точным, он перестанет быть ранним.
    """
    by_period: Dict[float, List[Observation]] = {}
    for p in series.points:
        by_period.setdefault(p.occurred_at, []).append(p)
    out: List[Dict[str, Any]] = []
    for period, obs in sorted(by_period.items()):
        if len(obs) < 2:
            continue
        obs = sorted(obs, key=lambda o: o.known_at)
        first, last = obs[0], obs[-1]
        base = abs(first.value) if first.value else None
        out.append({
            "период": period,
            "пересмотров": len(obs),
            "первое значение": first.value,
            "последнее значение": last.value,
            "сдвиг": round(last.value - first.value, 6),
            "сдвиг, %": (round((last.value - first.value) / base * 100.0, 2)
                         if base else None),
        })
    return out


def align(series: Sequence[Series], moment: float,
          grid: Sequence[float]) -> Dict[str, List[Optional[float]]]:
    """Свести разные ряды на общую сетку — так, как их видели в каждый её узел.

    Для каждого узла сетки берётся то значение, которое было известно К ЭТОМУ
    УЗЛУ. Не к сегодняшнему дню и не к периоду отчёта — иначе в ранние узлы
    попадут числа из будущего, и вся дальнейшая арифметика окажется про мир,
    которого не было.

    Args:
        series: ряды, которые нужно сопоставить.
        moment: «сейчас». Узлы сетки позже него запрещены — на них у нас нет
            права смотреть даже задним числом.
        grid: узлы общей шкалы по возрастанию.

    Returns:
        По имени показателя — значения в узлах. ``None`` там, где к этому узлу
        известно не было ничего: пропуск виден, а не заполнен догадкой.

    Raises:
        LookAhead: если сетка уходит за ``moment``.
    """
    if grid and max(grid) > moment:
        raise LookAhead(
            "узел сетки лежит позже момента наблюдения — смотреть туда нельзя")
    out: Dict[str, List[Optional[float]]] = {}
    for s in series:
        row: List[Optional[float]] = []
        for node in grid:
            obs = latest_known(s, node)
            row.append(obs.value if obs is not None else None)
        out[s.metric] = row
    return out


def monthly_grid(start: float, end: float) -> List[float]:
    """Узлы по месяцам между двумя моментами включительно."""
    import datetime as _dt

    a = _dt.datetime.utcfromtimestamp(start)
    b = _dt.datetime.utcfromtimestamp(end)
    out: List[float] = []
    y, m = a.year, a.month
    while (y, m) <= (b.year, b.month):
        out.append(_dt.datetime(y, m, 1).timestamp())
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


__all__ = ["Observation", "Series", "LookAhead", "as_known_at", "latest_known",
           "revisions", "align", "monthly_grid"]
