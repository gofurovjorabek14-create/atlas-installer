# -*- coding: utf-8 -*-
"""Иерархическая география и разрезы по людям. Закрывает блокеры Б3 и Б4.

**Б3.** ``derive.MAX_CARDINALITY = 40`` отбрасывает колонку с бо́льшим числом
значений как идентификатор. Для общего случая это верно: номер договора резать
незачем. Но районов и махаллей в стране — сотни, и ключевое географическое
измерение МФО молча выпадает из разбора именно потому, что оно подробное.

Решение — не поднять порог (тогда номера договоров станут «измерением»), а
ввести ИЕРАРХИЮ: значения сворачиваются до уровня, где кардинальность
приемлема, а редкий хвост собирается в «прочие». Тогда на уровне области
разрез есть всегда, а на уровне махалли — только там, где хватает наблюдений.

**Б4.** ``derive._PEOPLE_WORDS`` глушит разрезы по сотрудникам и отделам —
правильно по замыслу: назначать виноватого статистикой хуже, чем не находить
ничего. Но у МФО именно там живут слабый андеррайтинг и мошенничество. Здесь
такие разрезы не превращаются в действие, а идут отдельным списком
``review_flags`` — и обязательно с поправкой на состав портфеля: офицера
сравнивают не со средним по компании, а с ОЖИДАЕМЫМ при его наборе заявок.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: уровни географии от крупного к мелкому
GEO_LEVELS = ("region", "district", "mahalla")

#: максимум значений на уровне, выше которого уровень не используется
MAX_LEVEL_CARDINALITY = 40

#: минимум наблюдений в значении, ниже которого оно уходит в «прочие»
MIN_VALUE_COUNT = 8

#: ярлык для собранного хвоста
OTHER = "прочие"

#: минимум решений сотрудника, ниже которого его вообще не сравнивают
MIN_OFFICER_DECISIONS = 30


def split_geo(value: str) -> Tuple[str, str, str]:
    """Разобрать географическую строку на уровни.

    Принимаются записи вида «Ферганская обл. / Кувинский р-н / Янгиобод» и
    «Ferghana, Quva, Yangiobod». Нераспознанное значение целиком считается
    верхним уровнем — это честнее, чем разложить его наугад.
    """
    s = str(value or "").strip()
    if not s:
        return "", "", ""
    parts = [p.strip() for p in re.split(r"[/|,>]", s) if p.strip()]
    if len(parts) >= 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return parts[0], "", ""


@dataclass(frozen=True)
class LevelChoice:
    """Выбранный уровень иерархии и что на нём получилось."""

    level: str
    cardinality: int
    coverage: float              # доля строк вне «прочих»
    values: Dict[str, int]
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"level": self.level, "cardinality": self.cardinality,
                "coverage": round(self.coverage, 4),
                "values": dict(sorted(self.values.items())), "note": self.note}


def choose_level(rows: Sequence[Dict[str, Any]], field_name: str,
                 *, max_cardinality: int = MAX_LEVEL_CARDINALITY,
                 min_count: int = MIN_VALUE_COUNT) -> Optional[LevelChoice]:
    """Выбрать самый подробный уровень, который ещё поддаётся разбору.

    Идём от мелкого к крупному: махалля даёт больше всего смысла, но чаще
    всего не набирает наблюдений. Возвращается ``None``, только если разрез не
    получается ни на одном уровне, — и тогда это отсутствие разреза, а не
    выброшенная колонка.
    """
    if not rows:
        return None
    for level in reversed(GEO_LEVELS):
        idx = GEO_LEVELS.index(level)
        counts: Dict[str, int] = {}
        for r in rows:
            v = split_geo(r.get(field_name, ""))[idx]
            if v:
                counts[v] = counts.get(v, 0) + 1
        if not counts:
            continue
        kept = {k: c for k, c in counts.items() if c >= min_count}
        tail = sum(c for k, c in counts.items() if c < min_count)
        if tail:
            kept[OTHER] = kept.get(OTHER, 0) + tail
        if len(kept) <= max_cardinality and len(kept) >= 2:
            total = sum(counts.values()) or 1
            note = ("хвост из %d редких значений собран в «%s»"
                    % (sum(1 for c in counts.values() if c < min_count), OTHER)
                    ) if tail else ""
            return LevelChoice(level=level, cardinality=len(kept),
                               coverage=(total - tail) / total, values=kept,
                               note=note)
    return None


def add_geo_columns(rows: Sequence[Dict[str, Any]], field_name: str
                    ) -> List[Dict[str, Any]]:
    """Развернуть географию в три колонки, пригодные для ``derive``.

    Исходная колонка не удаляется: разбор по форме значений может использовать
    её по-своему, и молча забирать у него данные этот модуль не вправе.
    """
    out: List[Dict[str, Any]] = []
    for r in rows:
        reg, dist, mah = split_geo(r.get(field_name, ""))
        row = dict(r)
        row["geo_region"] = reg
        row["geo_district"] = dist
        row["geo_mahalla"] = mah
        out.append(row)
    return out


# ==========================================================================
# Б4 — разрезы по людям: наблюдение, а не приговор
# ==========================================================================
@dataclass(frozen=True)
class ReviewFlag:
    """Повод посмотреть на сотрудника или подразделение вручную.

    Именно ``review``: показатель сотрудника складывается и из того, какие
    заявки ему достались. Поэтому сравнение идёт с ОЖИДАЕМЫМ уровнем при его
    составе портфеля, а вывод остаётся поводом проверить, а не выводом.
    """

    subject: str
    subject_kind: str            # officer | branch | department
    n: int
    observed_rate: float
    expected_rate: float
    lift: float
    z_score: float
    severity: str                # watch | review
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"subject": self.subject, "subject_kind": self.subject_kind,
                "n": self.n, "observed_rate": round(self.observed_rate, 4),
                "expected_rate": round(self.expected_rate, 4),
                "lift": round(self.lift, 3), "z_score": round(self.z_score, 2),
                "severity": self.severity, "note": self.note}


def expected_rate_by_mix(rows: Sequence[Dict[str, Any]], subject_field: str,
                         subject: str, outcome_field: str,
                         mix_fields: Sequence[str]) -> Tuple[float, int]:
    """Ожидаемая доля исхода при ЕГО составе заявок (прямая стандартизация).

    Берутся доли исхода по стратам всего портфеля и взвешиваются структурой
    портфеля конкретного сотрудника. Разница между наблюдаемым и ожидаемым —
    то, что не объясняется составом; только она и подлежит разговору.
    """
    subject_rows = [r for r in rows if str(r.get(subject_field, "")) == subject]
    if not subject_rows:
        return 0.0, 0

    def stratum(r: Dict[str, Any]) -> Tuple:
        return tuple(str(r.get(f, "")) for f in mix_fields)

    base: Dict[Tuple, Tuple[int, int]] = {}
    for r in rows:
        s = stratum(r)
        bad, n = base.get(s, (0, 0))
        base[s] = (bad + (1 if r.get(outcome_field) else 0), n + 1)

    total = len(subject_rows)
    exp = 0.0
    for r in subject_rows:
        bad, n = base.get(stratum(r), (0, 0))
        exp += (bad / n) if n else 0.0
    return exp / max(1, total), total


def review_flags(rows: Sequence[Dict[str, Any]], subject_field: str,
                 outcome_field: str, *, subject_kind: str = "officer",
                 mix_fields: Sequence[str] = ("product",),
                 min_n: int = MIN_OFFICER_DECISIONS,
                 z_watch: float = 2.0, z_review: float = 3.0
                 ) -> List[ReviewFlag]:
    """Сформировать поводы для проверки — БЕЗ превращения их в действие.

    Возвращается только то, что не объясняется составом портфеля и при этом
    статистически отличимо от случайности. Сотрудник с числом решений ниже
    ``min_n`` не оценивается вовсе: на двадцати решениях любая доля — шум.
    """
    subjects = sorted({str(r.get(subject_field, "")) for r in rows
                       if r.get(subject_field)})
    out: List[ReviewFlag] = []
    for s in subjects:
        srows = [r for r in rows if str(r.get(subject_field, "")) == s]
        n = len(srows)
        if n < min_n:
            continue
        observed = sum(1 for r in srows if r.get(outcome_field)) / n
        expected, _ = expected_rate_by_mix(rows, subject_field, s,
                                           outcome_field, mix_fields)
        if expected <= 0.0 or expected >= 1.0:
            continue
        se = math.sqrt(expected * (1.0 - expected) / n)
        z = (observed - expected) / se if se > 0 else 0.0
        if z < z_watch:
            continue
        out.append(ReviewFlag(
            subject=s, subject_kind=subject_kind, n=n, observed_rate=observed,
            expected_rate=expected, lift=observed / expected, z_score=z,
            severity=("review" if z >= z_review else "watch"),
            note=("отклонение не объясняется составом заявок; это повод "
                  "посмотреть, а не вывод о человеке")))
    out.sort(key=lambda f: (-f.z_score, f.subject))
    return out


__all__ = ["GEO_LEVELS", "OTHER", "split_geo", "LevelChoice", "choose_level",
           "add_geo_columns", "ReviewFlag", "review_flags",
           "expected_rate_by_mix", "MAX_LEVEL_CARDINALITY", "MIN_VALUE_COUNT",
           "MIN_OFFICER_DECISIONS"]
