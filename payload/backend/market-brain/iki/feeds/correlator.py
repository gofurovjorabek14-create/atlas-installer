# -*- coding: utf-8 -*-
"""Связь свежих сигналов со структурой Атласа: сигнальная матрица и всплески.

ЗАЧЕМ (ТЗ владельца 11.11.2026). Пришедший микро-сигнал (местный указ, слух о протесте,
статрелиз) надо связать с существующими моделями Атласа и обновлять картину в реальном
времени.

ЧЕСТНАЯ ГРАНИЦА (доктрина Атласа: без слепой проверки — не прогноз). Этот модуль НЕ
выдумывает вероятности. Он ведёт сигнальную интенсивность по стране, типу события и дню,
считает всплеск относительно собственной нормы (робастный z) и отдаёт это как ПРИЗНАК для
прогнозного ядра (`iki.геостратегия.событийный_прогноз` и т. п.). Превратить признак в
вероятность вправе только модель, прошедшая слепую проверку, — корреляция её не заменяет.

Только numpy и стандартная библиотека.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import processor as proc

EVENTS = ("экономика", "закон", "настроение", "инцидент")


def _day(ts: float) -> int:
    return int(ts // 86400)


def _name(code: str) -> str:
    try:
        from ..геостратегия import имена
        return имена.имя(code)
    except Exception:                                     # noqa: BLE001
        return code


@dataclass
class Cell:
    count: int = 0
    sentiment_sum: float = 0.0
    sources: set = field(default_factory=set)


class SignalMatrix:
    """Накопитель интенсивности по (страна, тип события, день). Только счётчики и суммы."""

    def __init__(self) -> None:
        self.cells: Dict[Tuple[str, str, int], Cell] = defaultdict(Cell)
        self.days: set = set()
        self.last_ts: float = 0.0

    def add(self, *, entities: Sequence[str], events: Sequence[str], ts: float, sentiment: float = 0.0,
            source: str = "") -> int:
        d = _day(ts)
        self.days.add(d)
        self.last_ts = max(self.last_ts, ts)
        n = 0
        countries = [e for e in entities if len(e) == 3 and e.isupper()]
        for c in countries:
            for ev in events or ("_прочее",):
                cell = self.cells[(c, ev, d)]
                cell.count += 1
                cell.sentiment_sum += sentiment
                cell.sources.add(source)
                n += 1
        return n

    def ingest_signal(self, s: proc.Signal) -> int:
        return self.add(entities=s.entities.flat(), events=s.events, ts=s.ts or 0.0,
                        sentiment=s.sentiment, source=s.source)

    def series(self, country: str, event: str, days: int = 60) -> np.ndarray:
        if not self.days:
            return np.zeros(days)
        end = max(self.days)
        return np.array([self.cells.get((country, event, end - k), Cell()).count
                         for k in range(days - 1, -1, -1)], float)

    def anomaly(self, country: str, event: str, *, recent: int = 3, baseline: int = 45) -> Dict[str, Any]:
        """Всплеск: средняя интенсивность за последние ``recent`` дней против нормы
        предыдущих ``baseline`` дней (медиана и MAD). z > 3 — заметный всплеск."""
        s = self.series(country, event, recent + baseline)
        base, cur = s[:baseline], s[baseline:]
        med = float(np.median(base))
        mad = 1.4826 * float(np.median(np.abs(base - med)))
        scale = max(mad, math.sqrt(med + 1.0))            # пуассоновский пол для редких событий
        z = (float(cur.mean()) - med) / scale if scale > 0 else 0.0
        return {"country": country, "country_name": _name(country), "event": event,
                "recent_mean": round(float(cur.mean()), 3), "baseline_median": round(med, 3),
                "z": round(z, 2), "spike": bool(z > 3.0 and cur.mean() > med)}

    def spikes(self, **kw: Any) -> List[Dict[str, Any]]:
        seen = {(c, ev) for (c, ev, _) in self.cells}
        out = [self.anomaly(c, ev, **kw) for c, ev in seen]
        return sorted((a for a in out if a["spike"]), key=lambda a: -a["z"])

    def features(self, country: str, *, recent: int = 7, baseline: int = 45) -> Dict[str, Any]:
        """Признаки по стране для прогнозного ядра: по каждому типу события — интенсивность,
        тон и z. Это ВХОД для модели, не вероятность."""
        feats: Dict[str, Any] = {"country": country, "country_name": _name(country)}
        for ev in EVENTS:
            s = self.series(country, ev, recent + baseline)
            cur = s[baseline:]
            sent = [self.cells[(country, ev, max(self.days) - k)].sentiment_sum
                    for k in range(recent) if (country, ev, max(self.days) - k) in self.cells]
            cnt = [self.cells[(country, ev, max(self.days) - k)].count
                   for k in range(recent) if (country, ev, max(self.days) - k) in self.cells]
            feats[ev] = {"intensity": round(float(cur.sum()), 2),
                         "tone": round(sum(sent) / sum(cnt), 3) if sum(cnt) else 0.0,
                         "z": self.anomaly(country, ev, recent=recent, baseline=baseline)["z"]}
        return feats

    def countries(self) -> List[str]:
        return sorted({c for (c, _, _) in self.cells})

    def summary(self) -> Dict[str, Any]:
        return {"countries": len(self.countries()), "cells": len(self.cells), "days": len(self.days),
                "spikes": self.spikes()}


class Correlator:
    """Строит сигнальную матрицу из памяти и отдаёт всплески и признаки."""

    def __init__(self) -> None:
        self.matrix = SignalMatrix()

    def ingest_signal(self, s: proc.Signal) -> int:
        return self.matrix.ingest_signal(s)

    def from_memory(self, memory: Any) -> "Correlator":
        """Пересобрать матрицу из записей памяти (поля entities/events/sentiment/ts)."""
        for r in getattr(memory, "records", []):
            self.matrix.add(entities=r.entities, events=r.events, ts=r.ts, sentiment=r.sentiment, source=r.source)
        return self

    def report(self, **kw: Any) -> Dict[str, Any]:
        m = self.matrix
        return {"summary": m.summary(), "features": {c: m.features(c, **kw) for c in m.countries()}}


__all__ = ["EVENTS", "Cell", "SignalMatrix", "Correlator"]
