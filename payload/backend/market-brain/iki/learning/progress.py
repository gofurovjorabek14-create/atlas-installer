# -*- coding: utf-8 -*-
"""Где сейчас идёт проживание истории: какой год платформа проживает прямо
сейчас.

Зачем отдельный модуль. Прогон 2000→2026 идёт в фоне и занимает минуты. Без
признака наружу он выглядит одинаково в двух совершенно разных случаях: «идёт
работа» и «сломалось и молчит». Отличить их по итоговому отчёту нельзя — отчёт
появляется только в конце.

Что это НЕ делает. Не влияет на обучение ни одним битом: прогресс только
наблюдает. Ни один вывод симуляции не зависит от того, читает кто-то состояние
или нет, — иначе наблюдение меняло бы результат, и «эпоха» из индикатора
превратилась бы в скрытый параметр модели.

Состояние пишется в файл, а не держится в памяти: перезапуск сервера не должен
показывать «обучение не начиналось», когда оно давно прожито.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .. import config

#: имя файла состояния рядом с архивом
STATE_NAME = "progress.json"

#: фазы. Отдельная фаза для «не начиналось» нужна, чтобы её нельзя было спутать
#: с нулевым прогрессом уже идущего прогона.
IDLE = "idle"
RUNNING = "running"
DONE = "done"
FAILED = "failed"


def state_path(root: Optional[Path] = None) -> Path:
    return (Path(root) if root else config.history_dir()) / STATE_NAME


def _epoch_label(year: int) -> str:
    """Человеческое имя эпохи по году.

    Границы взяты по перелому мировой экономики, а не по круглым датам: модель
    внутри отрезка видит разный мир, и подпись должна отражать именно это.
    """
    if year < 2004:
        return "начало 2000-х: после доткомов"
    if year < 2008:
        return "докризисный подъём"
    if year < 2010:
        return "мировой финансовый кризис"
    if year < 2014:
        return "посткризисное восстановление"
    if year < 2020:
        return "низкие ставки и торговые войны"
    if year < 2022:
        return "пандемия и разрыв цепочек"
    if year < 2024:
        return "инфляционный всплеск и рост ставок"
    return "новая нормальность"


class ProgressTracker:
    """Отметки о ходе проживания истории. Пишет в файл, читает кто угодно.

    Запись на диск идёт не на каждом шаге, а при смене прожитого ГОДА: шагов в
    прогоне сотни, годов — двадцать шесть, и лишние сотни записей на диск
    ничего не добавляют к тому, что видит человек.
    """

    def __init__(self, root: Optional[Path] = None,
                 clock: Callable[[], float] = time.time):
        self._path = state_path(root)
        self._clock = clock
        self._state: Dict[str, Any] = {"phase": IDLE}
        self._last_year = ""

    # -- запись ------------------------------------------------------------
    def _flush(self) -> None:
        """Записать состояние целиком и атомарно.

        Через временный файл с переименованием: читатель — живой веб-запрос, и
        поймать его на половине записи означало бы показать пользователю
        обрывок JSON вместо состояния.
        """
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(self._path.parent),
                                       prefix=".progress-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._state, f, ensure_ascii=False)
            os.replace(tmp, self._path)
        except OSError:
            pass                    # индикатор не имеет права ронять обучение

    def begin(self, segments: List[tuple], *, start: str, end: str) -> None:
        self._state = {
            "phase": RUNNING,
            "started_at": self._clock(),
            "finished_at": None,
            "archive_start": start,
            "archive_end": end,
            "segments_total": len(segments),
            "segments": [{"start": s, "end": e, "done": False}
                         for s, e in segments],
            "segment_index": 0,
            "current_date": start,
            "percent": 0,
            "forecasts": 0,
            "resolved": 0,
            "epoch": _epoch_label(int(start[:4])),
        }
        self._last_year = ""
        self._flush()

    def enter_segment(self, index: int, start: str, end: str) -> None:
        if self._state.get("phase") != RUNNING:
            return
        self._state["segment_index"] = int(index)
        self._state["current_date"] = start
        self._state["epoch"] = _epoch_label(int(start[:4]))
        self._recount()
        self._flush()

    def at_moment(self, date: str) -> None:
        """Отметить прожитый момент. Пишет на диск только при смене года."""
        if self._state.get("phase") != RUNNING:
            return
        self._state["current_date"] = date
        year = date[:4]
        if year == self._last_year:
            return
        self._last_year = year
        try:
            self._state["epoch"] = _epoch_label(int(year))
        except ValueError:
            pass
        self._recount()
        self._flush()

    def finish_segment(self, index: int, *, forecasts: int, resolved: int
                       ) -> None:
        if self._state.get("phase") != RUNNING:
            return
        segs = self._state.get("segments") or []
        if 0 <= index < len(segs):
            segs[index]["done"] = True
            segs[index]["forecasts"] = int(forecasts)
            segs[index]["resolved"] = int(resolved)
        self._state["forecasts"] = self._state.get("forecasts", 0) + int(forecasts)
        self._state["resolved"] = self._state.get("resolved", 0) + int(resolved)
        self._recount()
        self._flush()

    def finish(self, note: str = "") -> None:
        self._state["phase"] = DONE
        self._state["finished_at"] = self._clock()
        self._state["percent"] = 100
        self._state["current_date"] = self._state.get("archive_end", "")
        if note:
            self._state["note"] = note
        self._flush()

    def fail(self, reason: str) -> None:
        """Пометить срыв. Отдельная фаза, а не тихий откат в «не начиналось»:
        молчащий сбой выглядел бы как «ещё не запускалось» и ждал бы вечно."""
        self._state["phase"] = FAILED
        self._state["finished_at"] = self._clock()
        self._state["note"] = reason
        self._flush()

    # -- расчёт ------------------------------------------------------------
    def _recount(self) -> None:
        """Доля пройденного по КАЛЕНДАРЮ, а не по числу отрезков.

        По отрезкам получалась бы ступенька: пять лет работы показывали бы один
        и тот же процент, а потом прыжок. Человек, глядя на такое, решает, что
        зависло.
        """
        start = self._state.get("archive_start") or ""
        end = self._state.get("archive_end") or ""
        now = self._state.get("current_date") or start
        try:
            t0, t1, t = _ts(start), _ts(end), _ts(now)
        except ValueError:
            return
        if t1 <= t0:
            return
        self._state["percent"] = max(0, min(100, round((t - t0) / (t1 - t0) * 100)))

    def snapshot(self) -> Dict[str, Any]:
        return dict(self._state)


def _ts(date_str: str) -> float:
    from .archive import to_ts
    return to_ts(date_str)


def read(root: Optional[Path] = None) -> Dict[str, Any]:
    """Прочитать состояние. Нет файла — честное «не начиналось»."""
    path = state_path(root)
    if not path.exists():
        return {"phase": IDLE, "note": "проживание истории ещё не начиналось"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"phase": IDLE, "note": "состояние обучения нечитаемо"}
    return data if isinstance(data, dict) else {"phase": IDLE}


def describe(state: Dict[str, Any]) -> str:
    """Одна строка для человека — то, что видно в кабинете."""
    phase = state.get("phase", IDLE)
    if phase == IDLE:
        return "проживание истории ещё не начиналось"
    if phase == FAILED:
        return f"проживание истории прервано: {state.get('note', 'причина неизвестна')}"
    date = str(state.get("current_date") or "")
    year = date[:4]
    epoch = state.get("epoch") or ""
    i = int(state.get("segment_index", 0)) + 1
    total = int(state.get("segments_total", 0) or 0)
    if phase == DONE:
        return (f"история прожита полностью: {state.get('archive_start', '')} → "
                f"{state.get('archive_end', '')}, отрезков {total}")
    return (f"проживает {year} год — {epoch}; отрезок {i} из {total}, "
            f"пройдено {state.get('percent', 0)}%")


__all__ = ["ProgressTracker", "read", "describe", "state_path",
           "IDLE", "RUNNING", "DONE", "FAILED", "STATE_NAME"]
