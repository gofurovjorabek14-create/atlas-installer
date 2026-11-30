# -*- coding: utf-8 -*-
"""Валидатор исторической реальности — внешний наблюдатель.

Единственная обязанность: сказать, что произошло НА САМОМ ДЕЛЕ, по проверенным
историческим данным. Ничего больше он не делает и делать не должен.

==========================================================================
ПОЧЕМУ ЭТО ОТДЕЛЬНЫЙ МОДУЛЬ, А НЕ МЕТОД ДВИЖКА
==========================================================================

Система, проверяющая саму себя, деградирует предсказуемо и незаметно. Работают
четыре механизма сразу:

* **подтверждающее смещение** — из неоднозначного исхода выбирается трактовка
  в свою пользу («в целом направление угадали»);
* **самоподкрепляющийся цикл рассуждений** — уверенность растёт от собственных
  же прошлых выводов, а не от новых фактов;
* **накопление систематической ошибки** — сдвиг не с чем сверить, и он
  въедается в модель как норма;
* **рост ложной уверенности** — внутренние метрики улучшаются, внешняя
  точность падает.

Через сотню циклов такая система блестит по своим показателям и не работает.
Поэтому здесь установлено жёсткое разделение:

    ДВИЖОК ПРОГНОЗА  →  что, по его мнению, будет
    ВАЛИДАТОР        →  что было на самом деле
    ДВИЖОК ОБУЧЕНИЯ  →  сводит одно с другим и делает выводы

Валидатор **не получает прогноз**. Ни в одном методе этого модуля нет
параметра с предсказанием, и это не стилистика: получив прогноз, валидатор смог
бы (пусть непреднамеренно, через порог или округление) подстроить ответ под
него. Он получает только ВОПРОС — «какое значение имел показатель X на дату Y»
— и отвечает на него одинаково, кто бы ни спрашивал.

Проверяется тестом ``tests/test_learning_separation.py``: модуль не имеет права
импортировать движок прогноза, а его функции — принимать прогноз.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .archive import HistoricalArchive, HistoricalEvent, to_date, to_ts

#: насколько относительное изменение должно превысить шум, чтобы считаться
#: движением. Ниже — «не изменилось», и это отдельный ответ, а не промах.
NOISE_BAND = 0.02


@dataclass
class RealityCheck:
    """Установленный факт. Обратите внимание: здесь НЕТ поля с прогнозом.

    Валидатор не знает и не может узнать, что было предсказано, — сравнением
    занимается движок обучения, у которого на руках обе стороны.
    """

    question_id: str
    metric: str
    scope: str = ""                 # разрез (регион/отрасль), "" = целиком
    asked_at: float = 0.0           # момент, на который делался прогноз
    checkpoint_at: float = 0.0      # момент проверки
    baseline_value: Optional[float] = None
    actual_value: Optional[float] = None
    relative_change: Optional[float] = None
    direction: int = 0              # +1 | -1 | 0 (в пределах шума)
    resolved: bool = False          # удалось ли вообще установить факт
    reason: str = ""                # почему не удалось, если не удалось
    #: чем подтверждается. Факт без провенанса — не факт.
    evidence: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class HistoricalRealityValidator:
    """Независимый наблюдатель над проверенным архивом.

    Работает ТОЛЬКО с архивом. Не импортирует ни движок прогноза, ни движок
    обучения, ни хранилище прогнозов — у него нет способа узнать, какой ответ
    был бы «удобным».
    """

    def __init__(self, archive: Optional[HistoricalArchive] = None):
        self.archive = archive if archive is not None else HistoricalArchive()

    # -- показатель -------------------------------------------------------
    def value_at(self, metric: str, moment: Any, scope: str = ""
                 ) -> Optional[HistoricalEvent]:
        """Последнее ИЗВЕСТНОЕ на момент значение показателя в его разрезе.

        Именно известное: пересмотренная статистика публикуется задним числом,
        и «факт», подставленный ретроспективно, сделал бы проверку нечестной в
        обратную сторону — модель отвечала бы за данные, которых не было.

        ``scope`` обязателен по смыслу, даже когда пуст: ряд без разреза и ряд
        по стране — разные ряды. Сверять начало у одного, а конец у другого
        значит проверять несуществующий исход.
        """
        return self.archive.latest_metric_at(metric, moment, scope)

    def check_metric(self, *, question_id: str, metric: str,
                     asked_at: Any, checkpoint_at: Any,
                     scope: str = "") -> RealityCheck:
        """Что стало с показателем между моментом прогноза и точкой проверки."""
        t0 = to_ts(asked_at) if isinstance(asked_at, str) else float(asked_at)
        t1 = (to_ts(checkpoint_at) if isinstance(checkpoint_at, str)
              else float(checkpoint_at))
        out = RealityCheck(question_id=question_id, metric=metric, scope=scope,
                           asked_at=t0, checkpoint_at=t1)
        if t1 <= t0:
            out.reason = "точка проверки не позже момента прогноза"
            return out

        where = f" ({scope})" if scope else ""
        base = self.value_at(metric, t0, scope)
        fact = self.value_at(metric, t1, scope)
        if base is None or base.value is None:
            out.reason = (f"на {to_date(t0)} значение «{metric}»{where} "
                          f"в архиве неизвестно")
            return out
        if fact is None or fact.value is None:
            out.reason = (f"на {to_date(t1)} значение «{metric}»{where} "
                          f"в архиве неизвестно")
            return out
        if fact.event_id == base.event_id:
            out.reason = ("между этими датами показатель не публиковался — "
                          "проверять нечего, это пробел архива, а не исход")
            return out

        out.baseline_value = base.value
        out.actual_value = fact.value
        if abs(base.value) > 1e-12:
            delta = (fact.value - base.value) / abs(base.value)
        else:
            delta = fact.value - base.value
        out.relative_change = round(delta, 6)
        out.direction = 0 if abs(delta) < NOISE_BAND else (1 if delta > 0 else -1)
        out.resolved = True
        out.evidence = [base.source_ref, fact.source_ref]
        return out

    # -- событие ----------------------------------------------------------
    def check_event(self, *, question_id: str, category: str,
                    asked_at: Any, checkpoint_at: Any,
                    geos: Optional[Sequence[str]] = None,
                    min_severity: float = 0.0) -> RealityCheck:
        """Случилось ли событие заданного рода в окне до точки проверки.

        Ответ ``direction``: +1 — случилось, 0 — не случилось. «Не случилось»
        здесь ЗНАЧИМЫЙ ответ, а не отсутствие данных: архив за этот период
        должен быть непуст, иначе факт объявляется неустановленным (см.
        ``reason``). Иначе пробел в архиве читался бы как «спокойный период»,
        и модель училась бы на тишине, которой не было.
        """
        t0 = to_ts(asked_at) if isinstance(asked_at, str) else float(asked_at)
        t1 = (to_ts(checkpoint_at) if isinstance(checkpoint_at, str)
              else float(checkpoint_at))
        out = RealityCheck(question_id=question_id, metric=f"event:{category}",
                           scope=",".join(geos or []), asked_at=t0, checkpoint_at=t1)
        if t1 <= t0:
            out.reason = "точка проверки не позже момента прогноза"
            return out

        view = self.archive.view_at(t1)
        window = view.since(t0, t1)
        if not window:
            out.reason = (f"архив за {to_date(t0)}…{to_date(t1)} пуст — "
                          f"установить факт нельзя")
            return out

        wanted = set(g.lower() for g in (geos or []))
        hits = [e for e in window
                if e.category == category and e.severity >= min_severity
                and (not wanted or wanted & set(g.lower() for g in e.geos))]
        out.resolved = True
        out.direction = 1 if hits else 0
        out.actual_value = float(len(hits))
        out.evidence = [e.source_ref for e in hits[:5]] or [
            f"проверено записей: {len(window)}"]
        return out

    # -- сводка -----------------------------------------------------------
    def coverage_warning(self, start: Any, end: Any) -> str:
        """Честное предупреждение о пробелах: на каком периоде архив тонкий.

        Без него «модель ничего не заметила» и «в архиве ничего нет» выглядят
        одинаково, а это противоположные ситуации.
        """
        t0 = to_ts(start) if isinstance(start, str) else float(start)
        t1 = to_ts(end) if isinstance(end, str) else float(end)
        n = len(self.archive.view_at(t1).since(t0, t1))
        if n == 0:
            return f"архив за {to_date(t0)}…{to_date(t1)} ПУСТ — обучать не на чем"
        if n < 10:
            return (f"архив за {to_date(t0)}…{to_date(t1)} тонкий ({n} записей) — "
                    f"выводы этого отрезка слабо обоснованы")
        return ""


__all__ = ["HistoricalRealityValidator", "RealityCheck", "NOISE_BAND"]
