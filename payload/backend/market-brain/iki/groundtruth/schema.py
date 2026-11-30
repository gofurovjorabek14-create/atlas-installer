# -*- coding: utf-8 -*-
"""Наблюдение о конкуренте: законность вынесена в систему типов.

Граница между конкурентной разведкой и правонарушением здесь не инструкция, а
конструктор. Наблюдение без прослеживаемого источника не создаётся; метод сбора
— перечисление, а не строка, поэтому недопустимый способ непредставим; субъект
наблюдения — всегда организация, и это проверяется отдельным тестом.

Все ряды хранятся В Z-СКОРАХ относительно собственной истории субъекта.
Конкуренты разного размера: «шесть отделений» несопоставимо между фирмами,
«на две сигмы меньше отделений, чем у него же обычно» — сопоставимо.
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import time
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .. import config


class Method(str, Enum):
    """Разрешённые способы получения наблюдения. Другого списка нет."""

    PUBLIC_PAGE = "public_page"            # публичная страница, оферта, тариф
    PUBLIC_REGISTRY = "public_registry"    # реестр регулятора, лицензии
    PUBLIC_CHANNEL = "public_channel"      # открытый канал/соцсеть без авторизации
    MAPS = "maps"                          # картографические сервисы
    OWN_CRM = "own_crm"                    # собственные данные клиента
    OWN_SUPPLIER_REL = "own_supplier_rel"  # СВОИ метрики отношений с контрагентом
    MYSTERY_SHOP = "mystery_shop"          # обращение как обычный клиент


#: методы, для которых внешняя ссылка обязательна. Собственные данные клиента
#: ссылки не имеют по природе — у них другой след (биндинг и согласие).
_NEEDS_URL = frozenset({Method.PUBLIC_PAGE, Method.PUBLIC_REGISTRY,
                        Method.PUBLIC_CHANNEL, Method.MAPS, Method.MYSTERY_SHOP})

#: каналы наблюдения. Расширяется, но каждый новый канал обязан быть
#: получаемым одним из методов выше.
CHANNELS = ("ad_frequency", "promo_share", "rate_aggression", "hiring",
            "branch_count", "inflow_to_us", "reviews_rate", "supplier_lead_time")


class IllegalObservation(ValueError):
    """Наблюдение, которое платформа отказывается хранить."""


@dataclass(frozen=True, slots=True)
class Observation:
    """Одно наблюдение об ОРГАНИЗАЦИИ. Физлицо здесь непредставимо."""

    subject_id: str
    channel: str
    method: Method
    observed_at: float
    value: float                  # сырое значение канала
    source_url: str = ""
    note: str = ""
    obs_id: str = ""

    def __post_init__(self) -> None:
        if self.channel not in CHANNELS:
            raise IllegalObservation("неизвестный канал наблюдения: %s" % self.channel)
        if not isinstance(self.method, Method):
            raise IllegalObservation("метод сбора вне разрешённого перечня")
        if self.method in _NEEDS_URL and not self.source_url.strip():
            raise IllegalObservation(
                "наблюдение без прослеживаемого источника не хранится")
        if not self.obs_id:
            object.__setattr__(self, "obs_id", self.compute_id())

    def compute_id(self) -> str:
        raw = "|".join([self.subject_id, self.channel, self.method.value,
                        "%.6f" % self.observed_at, "%.6f" % self.value,
                        self.source_url])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["method"] = self.method.value
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Observation":
        return cls(subject_id=str(d["subject_id"]), channel=str(d["channel"]),
                   method=Method(str(d["method"])),
                   observed_at=float(d["observed_at"]), value=float(d["value"]),
                   source_url=str(d.get("source_url", "")),
                   note=str(d.get("note", "")), obs_id=str(d.get("obs_id", "")))


@dataclass(frozen=True)
class Series:
    """Ряд одного канала одного субъекта, нормализованный в z-скоры."""

    subject_id: str
    channel: str
    times: List[float]
    raw: List[float]
    z: List[float]
    mean: float
    sd: float

    @property
    def n(self) -> int:
        return len(self.z)

    def last_z(self) -> Optional[float]:
        return self.z[-1] if self.z else None


#: минимум точек, ниже которого z-скор не считается: на трёх наблюдениях
#: выборочное СКО — это шум, и любой «сигнал» получится из него сам собой.
MIN_POINTS_FOR_Z = 6


def to_series(obs: Sequence[Observation], subject_id: str,
              channel: str) -> Optional[Series]:
    """Собрать ряд и нормализовать. ``None`` — наблюдений не хватило.

    Отказ вернуть ряд — часть контракта: он честнее, чем z-скор по трём точкам,
    который выглядит как измерение и измерением не является.
    """
    rows = sorted([o for o in obs
                   if o.subject_id == subject_id and o.channel == channel],
                  key=lambda o: o.observed_at)
    if len(rows) < MIN_POINTS_FOR_Z:
        return None
    raw = [o.value for o in rows]
    mean = statistics.fmean(raw)
    sd = statistics.pstdev(raw)
    if sd < 1e-9:
        return None                     # ряд-константа: движения в нём нет
    return Series(subject_id=subject_id, channel=channel,
                  times=[o.observed_at for o in rows], raw=raw,
                  z=[(v - mean) / sd for v in raw], mean=mean, sd=sd)


class ObservationStore:
    """Append-only NDJSON-журнал наблюдений. Дедупликация по ``obs_id``."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.groundtruth_dir()

    def _path(self) -> Path:
        return self.root / "observations.ndjson"

    def append(self, obs: Observation) -> bool:
        """Записать. ``False`` — такое наблюдение уже есть (идемпотентность)."""
        if any(r.get("obs_id") == obs.obs_id for r in self._read()):
            return False
        self._path().parent.mkdir(parents=True, exist_ok=True)
        with self._path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(obs.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True

    def _read(self) -> List[Dict[str, Any]]:
        p = self._path()
        if not p.exists():
            return []
        out = []
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return out

    def all(self) -> List[Observation]:
        return [Observation.from_dict(r) for r in self._read()]

    def subjects(self) -> List[str]:
        return sorted({r.get("subject_id", "") for r in self._read()
                       if r.get("subject_id")})

    def series(self, subject_id: str, channel: str) -> Optional[Series]:
        return to_series(self.all(), subject_id, channel)


__all__ = ["Method", "CHANNELS", "Observation", "Series", "ObservationStore",
           "IllegalObservation", "to_series", "MIN_POINTS_FOR_Z"]
