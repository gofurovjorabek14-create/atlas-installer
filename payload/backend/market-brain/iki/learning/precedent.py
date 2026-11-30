# -*- coding: utf-8 -*-
"""Поиск исторических прецедентов: «на что похоже происходящее сейчас».

==========================================================================
ЗАЧЕМ ЭТО И ПОЧЕМУ ЭТОГО НЕ ХВАТАЛО
==========================================================================

Архив 2000–2026 до сих пор использовался ровно один раз за жизнь установки —
чтобы прожить историю и извлечь причинные связи. После этого платформа его не
открывала никогда.

Из-за этого Атлас умел сказать «ставка вырастет — спрос упадёт» и не умел
сказать главного: **«сегодняшняя обстановка ближе всего к марту 2009 и августу
2015; вот что происходило после них»**. Первое — общее место, его знает любой
экономист. Второе не делает никто, потому что для этого нужен архив, который
уже есть, и вектор давления, который уже считается.

==========================================================================
КАК ЭТО РАБОТАЕТ
==========================================================================

Движок прогноза (:mod:`iki.learning.engine`) умеет свернуть повестку любого
момента в **вектор давления по каналам** — стоимость денег, доступность
предложения, потребительский спрос, курс, логистика. Один и тот же расчёт
работает и для сегодняшнего дня, и для любой даты в прошлом.

Дальше — сравнение направлений. Берётся косинусная близость: она сравнивает
КУДА направлено давление, а не насколько оно сильное. Это важно и выбрано
осознанно — 2008 год и осень 2022 отличаются масштабом, но по направлению
(деньги дорожают, спрос сжимается, поставки рвутся) они похожи, и урок одного
применим к другому. Сравнение по длине вектора отбросило бы это сходство.

==========================================================================
ЧЕСТНЫЕ ГРАНИЦЫ, КОТОРЫЕ ЗАЛОЖЕНЫ В КОД
==========================================================================

* **Прецедент — не прогноз.** Возвращается то, что БЫЛО после похожего
  момента, а не то, что будет. Формулировка «тогда через полгода произошло X»
  и формулировка «через полгода произойдёт X» отличаются на всю ответственность.
* **Похожесть измерена и показана.** У каждого прецедента стоит число близости.
  Слабое сходство отдаётся как слабое, а не подаётся наравне с сильным.
* **Исход берётся из рядов архива**, а не сочиняется: если ряда за тот период
  нет, честно возвращается «неизвестно». Пустой исход — тоже ответ.
* **Соседние месяцы схлопываются.** Март и апрель 2009 — один и тот же
  прецедент, а не два; иначе выдача забивается вариациями одного события и
  создаёт ложное впечатление, что похожих случаев много.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .archive import (ARCHIVE_START, HistoricalArchive, PointInTimeView,
                      to_date, to_ts)
from .engine import PredictionEngine

#: шаг, с которым просматривается история. Месяц: повестка меняется неделями,
#: а более частый шаг даёт почти одинаковые соседние точки и удорожает поиск,
#: ничего не добавляя.
STEP_DAYS = 30

#: на сколько прецеденты должны отстоять друг от друга, чтобы считаться
#: разными. Меньше полугода — это, как правило, одно и то же событие,
#: увиденное с разных сторон.
MIN_SEPARATION_DAYS = 180

#: ниже этого сходства прецедент не показывается вовсе. Не потому, что он
#: «неправильный», а потому, что слабое совпадение направления — это шум, и
#: выдавать его наравне с сильным значит вводить в заблуждение.
MIN_SIMILARITY = 0.55

#: горизонты, на которых смотрится исход прецедента
OUTCOME_HORIZONS = (90, 180, 365)


@dataclass
class Outcome:
    """Что стало с показателем через заданный срок после прецедента."""

    metric: str
    scope: str = ""
    horizon_days: int = 0
    before: Optional[float] = None
    after: Optional[float] = None
    change: Optional[float] = None      # относительное изменение
    direction: int = 0                  # +1 | -1 | 0
    known: bool = False
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Precedent:
    """Один похожий момент истории вместе с тем, чем он кончился."""

    date: str
    similarity: float
    pressure: Dict[str, float] = field(default_factory=dict)
    headlines: List[str] = field(default_factory=list)
    outcomes: List[Dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def cosine(a: Dict[str, float], b: Dict[str, float]) -> float:
    """Близость направлений двух векторов давления, 0..1.

    Сравнивается НАПРАВЛЕНИЕ, а не сила: кризис 2008 года и осень 2022-го
    отличаются масштабом, но давление в них направлено одинаково, и урок
    первого применим ко второму. Сравнение по величине это сходство потеряло
    бы.

    Каналы, которых нет в одном из векторов, считаются нулевыми — отсутствие
    давления по каналу это тоже сведение о моменте.
    """
    keys = set(a) | set(b)
    if not keys:
        return 0.0
    dot = sum(float(a.get(k, 0.0)) * float(b.get(k, 0.0)) for k in keys)
    na = math.sqrt(sum(float(a.get(k, 0.0)) ** 2 for k in keys))
    nb = math.sqrt(sum(float(b.get(k, 0.0)) ** 2 for k in keys))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


class PrecedentFinder:
    """Ищет в архиве моменты, похожие на заданный, и показывает их исход."""

    def __init__(self, archive: Optional[HistoricalArchive] = None, *,
                 step_days: int = STEP_DAYS,
                 context_days: int = 180):
        self.archive = archive if archive is not None else HistoricalArchive()
        self.step_days = int(step_days)
        # механизмы не передаются намеренно: поиск прецедента не должен
        # зависеть от того, чему платформа успела научиться. Похожесть двух
        # моментов — свойство истории, а не состояния модели
        self.engine = PredictionEngine([], context_days=context_days)

    # -- давление на момент ------------------------------------------------
    def pressure_at(self, moment: Any) -> Dict[str, float]:
        """Свёртка повестки на момент в вектор давления по каналам."""
        view: PointInTimeView = self.archive.view_at(moment)
        return self.engine.read_world(view)

    @staticmethod
    def live_pressure(event_store: Any = None,
                      now: Optional[float] = None) -> Dict[str, float]:
        """Давление ПРЯМО СЕЙЧАС — из макро-контура, а не из архива.

        Архив кончается там, где кончаются загруженные в него данные, и
        описать сегодняшний день ему нечем: на запрос «что сейчас» он честно
        отвечает пустотой. Живую повестку знает макро-контур — он опрашивает
        источники ежечасно и сворачивает их в те же самые каналы.

        Приставку ``macro.`` приходится снимать: макро-контур помечает ею свои
        ключи в рут-векторе сценария, а архив пишет каналы голыми. Сравнение в
        разных алфавитах не дало бы ни одного совпадения — и поиск прецедентов
        всегда возвращал бы «не нашлось», выглядя при этом исправным.
        """
        try:
            from ..macro import state as macro_state
            raw = macro_state.current_state(event_store, now=now)
        except Exception:
            return {}
        prefix = "macro."
        return {k[len(prefix):]: v for k, v in raw.items()
                if k.startswith(prefix)}

    # -- исход после момента ----------------------------------------------
    def outcome_after(self, moment: float, metric: str, scope: str,
                      horizon_days: int) -> Outcome:
        """Что стало с рядом через ``horizon_days`` после момента.

        Берётся из архива, а не досчитывается: нет ряда — честно «неизвестно».
        Выдумать здесь значит поставить в отчёт клиенту число, которого не было.
        """
        out = Outcome(metric=metric, scope=scope, horizon_days=horizon_days)
        before = self.archive.latest_metric_at(metric, moment, scope)
        after = self.archive.latest_metric_at(
            metric, moment + horizon_days * 86400.0, scope)
        if before is None or before.value is None:
            out.reason = "на дату прецедента значение неизвестно"
            return out
        if after is None or after.value is None:
            out.reason = "на дату проверки значение неизвестно"
            return out
        if after.event_id == before.event_id:
            out.reason = "между датами показатель не публиковался"
            return out
        out.before, out.after = before.value, after.value
        base = abs(before.value)
        delta = ((after.value - before.value) / base if base > 1e-12
                 else after.value - before.value)
        out.change = round(delta, 4)
        out.direction = 0 if abs(delta) < 0.02 else (1 if delta > 0 else -1)
        out.known = True
        return out

    # -- поиск -------------------------------------------------------------
    def find(self, moment: Any, *, limit: int = 3,
             series: Optional[Sequence[tuple]] = None,
             min_similarity: float = MIN_SIMILARITY,
             horizons: Sequence[int] = OUTCOME_HORIZONS,
             lookback_gap_days: int = 365,
             pressure: Optional[Dict[str, float]] = None) -> List[Precedent]:
        """Найти ``limit`` наиболее похожих моментов ДО заданного.

        ``lookback_gap_days`` отсекает недавнее прошлое: месяц назад повестка
        похожа на сегодняшнюю просто потому, что это те же события. Прецедент
        должен быть отделён от настоящего, иначе система «находит» саму себя.

        ``pressure`` задаётся снаружи, когда обстановку описывает не архив, а
        живой макро-контур (см. :meth:`live_pressure`). Для дат в прошлом
        параметр не нужен — там архив и есть источник истины.
        """
        now_ts = to_ts(moment) if isinstance(moment, str) else float(moment)
        target = pressure if pressure else self.pressure_at(now_ts)
        if not target:
            return []

        series = list(series) if series is not None else \
            self.archive.available_series(3)[:4]

        horizon_cap = max(horizons) * 86400.0
        scan_end = now_ts - lookback_gap_days * 86400.0
        step = self.step_days * 86400.0

        scored: List[tuple] = []
        t = to_ts(ARCHIVE_START)
        while t < scan_end:
            # момент годится, только если после него в архиве осталось
            # достаточно времени, чтобы увидеть исход
            if t + horizon_cap <= now_ts:
                p = self.pressure_at(t)
                if p:
                    sim = cosine(target, p)
                    if sim >= min_similarity:
                        scored.append((sim, t, p))
            t += step

        scored.sort(key=lambda x: (-x[0], x[1]))

        picked: List[Precedent] = []
        for sim, ts, pressure in scored:
            if len(picked) >= limit:
                break
            # соседние месяцы — один и тот же прецедент; иначе выдача забьётся
            # вариациями одного события и создаст видимость множества случаев
            if any(abs(ts - to_ts(p.date)) < MIN_SEPARATION_DAYS * 86400.0
                   for p in picked):
                continue
            picked.append(self._describe(ts, sim, pressure, series, horizons))
        return picked

    def _describe(self, ts: float, similarity: float,
                  pressure: Dict[str, float], series: Sequence[tuple],
                  horizons: Sequence[int]) -> Precedent:
        view = self.archive.view_at(ts)
        # В заголовки идут только СОБЫТИЯ — записи с направленным воздействием.
        # Публикации статистики («инфляция за 2016 год: 5,0») тоже лежат в
        # архиве и тоже имеют заголовок, но на вопрос «что тогда происходило»
        # они не отвечают: это отчёт о прошлом, а не событие момента.
        recent = [e for e in view.recent(90) if e.headline and e.impact]
        recent.sort(key=lambda e: (-e.severity, -e.known_at))
        outcomes: List[Dict[str, Any]] = []
        for metric, scope in series:
            for h in horizons:
                outcomes.append(
                    self.outcome_after(ts, metric, scope, h).to_dict())
        known = sum(1 for o in outcomes if o["known"])
        return Precedent(
            date=to_date(ts), similarity=round(similarity, 4),
            pressure=dict(pressure),
            headlines=[e.headline for e in recent[:4]],
            outcomes=outcomes,
            note=("исход установлен по рядам архива"
                  if known else
                  "исход неизвестен: за этот период рядов в архиве нет"))


def describe(precedents: Sequence[Precedent]) -> str:
    """Одна строка для человека. Пусто — тоже ответ, и он проговаривается."""
    if not precedents:
        return ("похожих моментов в архиве не нашлось — либо обстановка "
                "нетипична, либо архив за сопоставимые периоды пуст")
    parts = [f"{p.date} (близость {p.similarity:.0%})" for p in precedents]
    return "ближайшие прецеденты: " + ", ".join(parts)


__all__ = ["PrecedentFinder", "Precedent", "Outcome", "cosine", "describe",
           "STEP_DAYS", "MIN_SEPARATION_DAYS", "MIN_SIMILARITY",
           "OUTCOME_HORIZONS"]
