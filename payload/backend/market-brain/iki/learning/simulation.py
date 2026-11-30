# -*- coding: utf-8 -*-
"""Проживание истории: 1 января 2000 → 1 сентября 2026, отрезками по пять лет.

Атлас стартует так, будто сегодня 1 января 2000 года. В каждый смоделированный
момент он видит ТОЛЬКО то, что было известно на тот момент, делает прогнозы,
записывает контрольные точки — и лишь когда точка наступает, узнаёт, что
произошло. Дальше: ошибка, разбор причин, обновление связей, следующий шаг.

Три свойства, без которых это была бы имитация обучения:

* **Опыт переносится.** Следующий отрезок начинается НЕ с чистого листа: граф
  механизмов, накопленный за 2000–2004, идёт в 2005-й. Иначе двадцать шесть
  лет превратились бы в пять независимых пятилеток по отдельности.
* **Будущее недоступно.** Обеспечено не дисциплиной, а типом: движок прогноза
  получает :class:`~iki.learning.archive.PointInTimeView`, полного архива у
  него нет. Запрос за горизонт — исключение, а не пустой ответ.
* **Проверяет не он.** Факт устанавливает независимый валидатор, который о
  прогнозе не знает. Движок обучения сводит их — и только он видит обе стороны.

Что получается на выходе. К 1 сентября 2026 года: накопленная база знаний,
причинные связи, проверенные исходами, статистика попаданий по каналам и
горизонтам, и — что важнее — перечень СОБСТВЕННЫХ систематических ошибок,
разложенный по осям. Последнее нельзя получить, ожидая реального времени: за
двадцать шесть лет ожидания продукт не доживёт до вывода.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from .archive import (ARCHIVE_END, ARCHIVE_START, HistoricalArchive,
                      SEGMENT_YEARS, segments, to_date, to_ts)
from .engine import Forecast, PredictionEngine
from .knowledge import Knowledge
from .learner import LearningEngine, Verdict
from .validator import HistoricalRealityValidator

#: как часто внутри отрезка модель делает прогнозы. 30 дней — компромисс:
#: чаще даёт зависимые, почти одинаковые наблюдения (соседние дни видят один
#: и тот же мир), реже — слишком мало точек на пятилетку.
STEP_DAYS = 30

#: горизонты проверки. Четыре разных намеренно: связь может быть верной на
#: одном и неверной на другом, и без разделения ошибка «не тот горизонт»
#: слилась бы с ошибкой «не та связь» — а чинить их надо по-разному.
#:
#: Год в списке появился вместе с настоящими рядами: годовая статистика
#: (ВВП, инфляция, промышленность) публикуется раз в год, и на горизонте в
#: квартал начало и конец попадают в ОДНУ публикацию — проверять нечего.
#: Без годового горизонта загруженные ряды остались бы мёртвым грузом.
HORIZONS = (30, 90, 180, 365)

#: показатели, по которым делаются прогнозы, когда архив молчит о своём
#: содержимом. Настоящий список берётся ИЗ АРХИВА (``available_series``): если
#: ряда нет, прогноз по нему невозможен, и притворяться, что он есть, нельзя.
DEFAULT_METRICS = ("gdp_growth", "inflation_rate", "policy_rate",
                   "industrial_output", "oil_price", "fx_index")

#: сколько точек ряда достаточно, чтобы по нему вообще прогнозировать
MIN_SERIES_POINTS = 3

#: предел числа рядов на прогон. Ограничение не по вкусу, а по честности: ряды
#: разных стран в один момент получают ОДИН И ТОТ ЖЕ прогноз (давление мира
#: общее), поэтому каждая добавленная страна даёт почти зависимое наблюдение.
#: Считать их независимыми подтверждениями — значит раздувать опору и получать
#: ложную уверенность ровно тем способом, против которого построен весь модуль.
MAX_SERIES = 12


@dataclass
class SegmentResult:
    """Итог одного пятилетнего отрезка — со всеми пробелами напоказ."""

    start: str
    end: str
    forecasts: int = 0
    resolved: int = 0
    no_data: int = 0
    accuracy: Dict[str, Any] = field(default_factory=dict)
    knowledge: List[Dict[str, Any]] = field(default_factory=list)
    warning: str = ""
    mechanisms_before: int = 0
    mechanisms_after: int = 0
    #: ряды, по которым отрезок вообще прогнозировал. Показывается наружу:
    #: пустой список объясняет нулевую статистику лучше любого текста.
    series: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SimulationResult:
    """Итог всего проживания 2000→2026."""

    segments: List[Dict[str, Any]] = field(default_factory=list)
    total_forecasts: int = 0
    total_resolved: int = 0
    knowledge: List[Dict[str, Any]] = field(default_factory=list)
    accuracy_first: Dict[str, Any] = field(default_factory=dict)
    accuracy_last: Dict[str, Any] = field(default_factory=dict)
    note: str = ""
    #: ряды, по которым шёл прогон — чем именно платформа училась
    series: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class HistoricalSimulation:
    """Прогон истории отрезками с переносом накопленного опыта.

    Три части передаются СНАРУЖИ и остаются раздельными весь прогон: движок
    прогноза, валидатор и движок обучения. Симуляция их только вызывает по
    очереди и никогда не даёт одному доступ к внутренностям другого.
    """

    def __init__(self, archive: Optional[HistoricalArchive] = None, *,
                 metrics: Optional[Sequence[str]] = None,
                 horizons: Sequence[int] = HORIZONS,
                 step_days: int = STEP_DAYS,
                 industry: str = "",
                 on_segment: Optional[Callable[[SegmentResult], None]] = None,
                 on_moment: Optional[Callable[[str], None]] = None,
                 on_segment_start: Optional[Callable[[int, str, str], None]] = None,
                 on_segment_done: Optional[Callable[[int, SegmentResult], None]] = None):
        self.archive = archive if archive is not None else HistoricalArchive()
        self.validator = HistoricalRealityValidator(self.archive)
        self.learner = LearningEngine()
        self.metrics = list(metrics) if metrics is not None else None
        self.horizons = list(horizons)
        self.step_days = int(step_days)
        self.industry = industry
        self._on_segment = on_segment
        self._on_moment = on_moment
        self._on_segment_start = on_segment_start
        self._on_segment_done = on_segment_done

    # -- какие ряды вообще прогнозировать ----------------------------------
    def series(self) -> List[tuple]:
        """Ряды ``(показатель, разрез)``, по которым сегодня есть чем судить.

        Спрашивается У АРХИВА, а не берётся из константы. Смысл в том, что
        загрузка настоящих данных должна САМА расширять обучение: клиент долил
        ряды — платформа начала их проверять, ничего не перенастраивая. И
        обратная сторона того же правила: ряда нет — прогноз по нему не
        выпускается вовсе, вместо тысяч «факт не установлен», которые выглядят
        как работа и работой не являются.
        """
        if self.metrics is not None:
            # явный список показателей — совместимость со старым вызовом:
            # разрез берётся тот, в котором ряд реально лежит в архиве
            have = {m: s for m, s in self.archive.available_series(1)}
            return [(m, have.get(m, "")) for m in self.metrics]
        return _select_series(self.archive.available_series(MIN_SERIES_POINTS))

    # -- один отрезок ------------------------------------------------------
    def run_segment(self, start: str, end: str,
                    mechanisms: Sequence[Any]) -> SegmentResult:
        """Прожить один отрезок. ``mechanisms`` — опыт, принесённый из прошлого."""
        res = SegmentResult(start=start, end=end,
                            mechanisms_before=len(mechanisms))
        res.warning = self.validator.coverage_warning(start, end)

        engine = PredictionEngine(mechanisms)
        series = self.series()
        res.series = [f"{m}@{s}" if s else m for m, s in series]
        t0, t1 = to_ts(start), to_ts(end)
        step = self.step_days * 86400.0

        pending: List[Forecast] = []
        verdicts: List[Verdict] = []

        moment = t0
        while moment < t1:
            view = self.archive.view_at(moment)
            if self._on_moment:
                self._on_moment(to_date(moment))
            # мир на этот день ОДИН, каким бы рядом ни интересовались, — и
            # давление, и вклад графа считаются один раз на момент, а не на
            # каждую пару «ряд × горизонт»
            pressure = engine.read_world(view)
            bias = engine.causal_bias(pressure) if pressure else 0.0
            if pressure:
                for metric, scope in series:
                    for horizon in self.horizons:
                        # прогноз не выпускается, если точка проверки уходит за
                        # конец отрезка: судить о нём было бы нечем, а числиться
                        # «выпущенным» он бы стал — статистика поехала бы
                        if moment + horizon * 86400.0 > t1:
                            continue
                        fc = engine.forecast(view, metric=metric, scope=scope,
                                             horizon_days=horizon,
                                             pressure=pressure, bias=bias)
                        if fc is not None:
                            pending.append(fc)
            moment += step

        res.forecasts = len(pending)
        for fc in pending:
            # ФАКТ УСТАНАВЛИВАЕТ ВАЛИДАТОР. Прогноз ему не передаётся: он
            # получает только вопрос «что стало с показателем между датами».
            reality = self.validator.check_metric(
                question_id=fc.forecast_id, metric=fc.metric,
                asked_at=fc.asked_at, checkpoint_at=fc.checkpoint_at,
                scope=fc.scope)
            verdicts.append(self.learner.judge(fc, reality))

        res.resolved = sum(1 for v in verdicts if v.is_evidence)
        res.no_data = len(verdicts) - res.resolved
        res.accuracy = self.learner.accuracy(verdicts)
        knowledge = self.learner.extract(verdicts, industry=self.industry,
                                         source="historical")
        res.knowledge = [k.to_dict() for k in knowledge]
        return res

    # -- весь период -------------------------------------------------------
    def run(self, *, start: str = ARCHIVE_START, end: str = ARCHIVE_END,
            mechanisms: Optional[Sequence[Any]] = None,
            years: int = SEGMENT_YEARS) -> SimulationResult:
        """Прожить весь период отрезками, перенося опыт из отрезка в отрезок."""
        out = SimulationResult()
        carried: List[Any] = list(mechanisms or [])
        all_knowledge: Dict[str, Knowledge] = {}
        plan = segments(start, end, years)
        out.series = [f"{m}@{s}" if s else m for m, s in self.series()]

        for index, (seg_start, seg_end) in enumerate(plan):
            if self._on_segment_start:
                self._on_segment_start(index, seg_start, seg_end)
            seg = self.run_segment(seg_start, seg_end, carried)
            # накопленное знание отрезка превращается в механизмы и уходит В
            # СЛЕДУЮЩИЙ отрезок — это и есть «не начинать с нуля»
            carried = list(carried) + self._to_mechanisms(seg.knowledge)
            seg.mechanisms_after = len(carried)
            out.segments.append(seg.to_dict())
            out.total_forecasts += seg.forecasts
            out.total_resolved += seg.resolved
            for kd in seg.knowledge:
                k = Knowledge.from_dict(kd)
                prev = all_knowledge.get(k.knowledge_id)
                all_knowledge[k.knowledge_id] = (
                    _accumulate(prev, k) if prev else k)
            if self._on_segment:
                self._on_segment(seg)
            if self._on_segment_done:
                self._on_segment_done(index, seg)

        out.knowledge = [k.to_dict() for k in all_knowledge.values()]
        if out.segments:
            out.accuracy_first = out.segments[0].get("accuracy", {})
            out.accuracy_last = out.segments[-1].get("accuracy", {})
        out.note = _summarise(out)
        return out

    # -- знание → механизмы ------------------------------------------------
    @staticmethod
    def _to_mechanisms(knowledge: Iterable[Dict[str, Any]]) -> List[Any]:
        """Превратить выученное в рёбра причинного графа — КАНДИДАТАМИ.

        Уровень ``candidate`` здесь не осторожность ради приличия: он держит
        инвариант всей платформы. Симуляция — это опыт на исторических данных,
        а не подтверждение реальными исходами клиента; до ``reference`` такое
        знание поднимают предохранители, до ``promoted`` — только настоящие
        исходы. Иначе появился бы обходной путь, по которому «двадцать шесть
        лет опыта» въезжали бы в выдачу без единой реальной проверки.
        """
        try:
            from ..brain.schema import CANDIDATE, Mechanism, Provenance
        except Exception:
            return []
        out: List[Any] = []
        for kd in knowledge:
            if kd.get("kind") != "causal" or not kd.get("direction"):
                continue
            subject = str(kd.get("subject", ""))
            if "->" not in subject:
                continue
            cause, effect = subject.split("->", 1)
            out.append(Mechanism(
                cause_key=cause.strip(), effect_key=effect.strip(),
                discipline=9, mtype="economic",
                sign=int(kd["direction"]), form="linear",
                magnitude=float(kd.get("magnitude") or 0.0),
                magnitude_sd=float(kd.get("magnitude_sd") or 0.0),
                confidence=CANDIDATE,
                provenance=Provenance(
                    origin="historical_simulation",
                    source_ref="iki/learning/simulation.py",
                    extractor="historical_simulation", verified_by="none",
                    note=(f"выведено на исторических данных: подтверждений "
                          f"{kd.get('support')}, доля попаданий "
                          f"{kd.get('hit_rate')}"))))
        return out


def _select_series(available: Sequence[tuple], limit: int = MAX_SERIES
                   ) -> List[tuple]:
    """Отобрать ряды: сперва РАЗНЫЕ показатели, потом разрезы внутри них.

    Порядок не косметика. Инфляция и цена нефти проверяют разные утверждения о
    мире; инфляция Германии и инфляция Индии в один и тот же день проверяют
    почти одно и то же, потому что прогноз на этот день у них общий. Поэтому
    сначала берётся по одному разрезу от каждого показателя, и лишь если место
    осталось — вторые разрезы. Так предел ``limit`` тратится на новую
    информацию, а не на её копии.
    """
    by_metric: Dict[str, List[tuple]] = {}
    for metric, scope in available:
        by_metric.setdefault(metric, []).append((metric, scope))
    for items in by_metric.values():
        # разрез без страны идёт первым: мировой ряд — самый широкий
        items.sort(key=lambda ms: (ms[1] != "", ms[1] != "мир", ms[1]))
    out: List[tuple] = []
    depth = 0
    while len(out) < limit:
        added = False
        for metric in sorted(by_metric):
            items = by_metric[metric]
            if depth < len(items) and len(out) < limit:
                out.append(items[depth])
                added = True
        if not added:
            break
        depth += 1
    return out


def _accumulate(prev: Knowledge, new: Knowledge) -> Knowledge:
    """Сложить знание одного и того же утверждения с разных отрезков.

    Это НЕ федеративное слияние (там складывается опыт разных установок) — здесь
    одна установка накапливает опыт разных лет, поэтому ``instances`` не растёт:
    подтверждение из 2003 и из 2018 — это одна система, а не две независимые.
    """
    total = max(1, prev.support + new.support)
    out = Knowledge.from_dict(prev.to_dict())
    out.magnitude = round(
        (prev.magnitude * prev.support + new.magnitude * new.support) / total, 6)
    out.magnitude_sd = round(max(prev.magnitude_sd, new.magnitude_sd), 6)
    out.hit_rate = round(
        (prev.hit_rate * prev.support + new.hit_rate * new.support) / total, 6)
    out.support = prev.support + new.support
    return out


def _summarise(res: SimulationResult) -> str:
    if not res.segments:
        return "отрезков не пройдено: период пуст"
    if not res.series:
        return ("прогнозов не выпущено: в архиве нет ни одного числового ряда "
                "достаточной длины — проверять было бы нечем. Загрузите "
                "настоящие ряды (python -m iki.learning.sources.worldbank)")
    if res.total_resolved == 0:
        return ("прогнозы выпущены, но НИ ОДИН факт не установлен — ряды есть, "
                "но между датами прогноза и проверки показатель не публиковался; "
                "обучаться не на чем")
    first = res.accuracy_first.get("direction_rate")
    last = res.accuracy_last.get("direction_rate")
    if first is None or last is None:
        return (f"пройдено отрезков: {len(res.segments)}, "
                f"установлено фактов: {res.total_resolved}")
    return (f"пройдено отрезков: {len(res.segments)}; прогнозов "
            f"{res.total_forecasts}, из них проверено {res.total_resolved}; "
            f"доля верного направления: {first:.0%} → {last:.0%}")


__all__ = ["HistoricalSimulation", "SegmentResult", "SimulationResult",
           "STEP_DAYS", "HORIZONS", "DEFAULT_METRICS"]
