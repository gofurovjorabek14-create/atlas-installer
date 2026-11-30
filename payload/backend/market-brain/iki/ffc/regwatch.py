# -*- coding: utf-8 -*-
"""Предиктивное опережение регуляторных требований ЦБ РУз.

Форы даёт не модель, а конвейер: проекты нормативных актов публикуются для
общественного обсуждения ДО принятия. Стадия ``discussed`` — это уже известная
норма, до которой ещё несколько недель. Модель нужна для второго вопроса:
насколько вероятно ужесточение там, где проект ещё не опубликован.

Модель — дискретная hazard-регрессия на месячных наблюдениях с четырьмя
признаками. Не пятью: эпизодов ужесточения в истории десятки, а не тысячи, и
пятый признак начинает подгонять шум. L2 обязательна.

Стресс-прогон нормы по портфелю переиспользует существующий канал ядра
``Scenario.theta_afford_override`` — механика ужесточения порога доступности
в движке уже есть, здесь считается её вход и последствия.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .. import config

#: стадии жизненного цикла нормы
STAGES = ("discussed", "adopted", "in_force")

#: виды норм, которые умеет прогонять стресс-тест
RULE_KINDS = ("dsti_cap", "risk_weight", "reserve_rate", "apr_cap", "ltv_cap")

#: минимум эпизодов для обучения hazard-модели
MIN_EPISODES = 12


@dataclass(frozen=True)
class RegRule:
    """Норма, описанная декларативно. Новая норма — запись, а не код."""

    kind: str
    value: float
    applies_to: Dict[str, Any] = field(default_factory=dict)
    stage: str = "discussed"
    source_url: str = ""
    first_seen: float = 0.0
    effective_from: Optional[float] = None

    def __post_init__(self) -> None:
        if self.kind not in RULE_KINDS:
            raise ValueError("неизвестный вид нормы: %s" % self.kind)
        if self.stage not in STAGES:
            raise ValueError("неизвестная стадия: %s" % self.stage)

    @property
    def lead_days(self) -> float:
        """Сколько дней форы даёт стадия обсуждения относительно вступления."""
        if self.effective_from is None or not self.first_seen:
            return 0.0
        return max(0.0, (self.effective_from - self.first_seen) / 86400.0)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["lead_days"] = round(self.lead_days, 1)
        return d


@dataclass(frozen=True)
class RegFeatures:
    """Четыре признака месяца. Больше — подгонка."""

    portfolio_growth: float     # темп роста портфеля сектора, доля
    overdue_share: float        # доля просрочки в секторе
    inflation: float            # годовая инфляция, доля
    rhetoric_intensity: float   # частота регуляторных тем в публичной риторике

    def vector(self) -> List[float]:
        return [1.0, self.portfolio_growth, self.overdue_share,
                self.inflation, self.rhetoric_intensity]


@dataclass
class HazardModel:
    """P(ужесточение в окне) как логистическая функция четырёх признаков."""

    theta: List[float] = field(default_factory=lambda: [0.0] * 5)
    trained: bool = False
    n_episodes: int = 0
    window_days: int = 90

    def fit(self, X: Sequence[RegFeatures], y: Sequence[int], *,
            lr: float = 0.25, iters: int = 600, l2: float = 0.5) -> bool:
        """Обучить. ``False`` — эпизодов не хватило, модель осталась необученной.

        Необученная модель не выдаёт вероятность (см. ``predict``): выдать её
        значило бы предъявить руководству число, за которым нет ничего.
        """
        self.n_episodes = len(y)
        if self.n_episodes < MIN_EPISODES:
            self.trained = False
            return False
        rows = [f.vector() for f in X]
        k = len(rows[0])
        th = [0.0] * k
        for _ in range(iters):
            g = [0.0] * k
            for xi, yi in zip(rows, y):
                z = sum(th[j] * xi[j] for j in range(k))
                p = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
                err = p - yi
                for j in range(k):
                    g[j] += err * xi[j]
            n = max(1, len(y))
            for j in range(k):
                reg = 0.0 if j == 0 else l2 * th[j]     # свободный член не штрафуем
                th[j] -= lr * (g[j] / n + reg)
        self.theta = th
        self.trained = True
        return True

    def predict(self, f: RegFeatures) -> Optional[float]:
        if not self.trained:
            return None
        z = sum(self.theta[j] * f.vector()[j] for j in range(len(self.theta)))
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))

    def predict_with_interval(self, f: RegFeatures, *, n_boot: int = 0,
                              spread: float = 0.25
                              ) -> Optional[Tuple[float, float, float]]:
        """Точка и грубый интервал. Интервал ШИРОК намеренно: эпизодов мало.

        Узкий интервал на выборке в полтора десятка событий — самообман, и он
        опаснее отсутствия интервала, потому что выглядит как точность.
        """
        p = self.predict(f)
        if p is None:
            return None
        lo = max(0.0, p - spread * math.sqrt(p * (1.0 - p) + 0.01))
        hi = min(1.0, p + spread * math.sqrt(p * (1.0 - p) + 0.01))
        return p, lo, hi

    def to_dict(self) -> Dict[str, Any]:
        return {"theta": [round(t, 5) for t in self.theta],
                "trained": self.trained, "n_episodes": self.n_episodes,
                "window_days": self.window_days}


# ==========================================================================
# Стресс-прогон нормы по портфелю
# ==========================================================================
@dataclass(frozen=True)
class StressResult:
    """Что норма сделает с портфелем, если вступит в силу."""

    rule: RegRule
    n_loans: int
    n_cut: int
    share_cut: float
    volume_cut: float
    income_lost: float
    theta_override: Optional[float]
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"rule": self.rule.to_dict(), "n_loans": self.n_loans,
                "n_cut": self.n_cut, "share_cut": round(self.share_cut, 4),
                "volume_cut": round(self.volume_cut, 2),
                "income_lost": round(self.income_lost, 2),
                "theta_override": self.theta_override, "note": self.note}


def stress_portfolio(rule: RegRule, loans: Sequence[Dict[str, Any]]
                     ) -> StressResult:
    """Прогнать норму по портфелю (или потоку заявок).

    Каждая запись: ``{"dsti":.., "amount":.., "rate":.., "ltv":.., "segment":..}``.
    Возвращает, сколько выдач отсекается и сколько дохода теряется, плюс
    готовое значение ``theta_override`` для существующего канала движка.
    """
    if not loans:
        return StressResult(rule, 0, 0, 0.0, 0.0, 0.0, None,
                            "портфель пуст: прогон не выполнялся")

    seg = rule.applies_to.get("segment")
    subject = [x for x in loans if not seg or x.get("segment") == seg]
    if not subject:
        return StressResult(rule, len(loans), 0, 0.0, 0.0, 0.0, None,
                            "под норму не попала ни одна запись")

    cut: List[Dict[str, Any]] = []
    theta: Optional[float] = None
    if rule.kind == "dsti_cap":
        theta = float(rule.value)
        cut = [x for x in subject if float(x.get("dsti", 0.0)) > rule.value]
    elif rule.kind == "apr_cap":
        cut = [x for x in subject if float(x.get("rate", 0.0)) > rule.value]
    elif rule.kind == "ltv_cap":
        cut = [x for x in subject if float(x.get("ltv", 0.0)) > rule.value]
    elif rule.kind in ("risk_weight", "reserve_rate"):
        # эти нормы не отсекают выдачи, а связывают капитал: «отсечение»
        # считается по доле портфеля, требующей дополнительного покрытия
        vol = sum(float(x.get("amount", 0.0)) for x in subject)
        return StressResult(rule, len(loans), 0, 0.0, vol * float(rule.value),
                            0.0, None,
                            "норма связывает капитал, а не отсекает выдачи")

    vol_cut = sum(float(x.get("amount", 0.0)) for x in cut)
    income = sum(float(x.get("amount", 0.0)) * float(x.get("rate", 0.0))
                 for x in cut)
    return StressResult(rule, len(loans), len(cut),
                        len(cut) / float(len(subject)), vol_cut, income, theta)


# ==========================================================================
# Журнал норм
# ==========================================================================
class RegStore:
    """Append-only журнал замеченных норм. Дедупликация по (вид, значение, стадия)."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else config.ffc_dir()

    def _path(self) -> Path:
        return self.root / "regrules.ndjson"

    def append(self, rule: RegRule) -> bool:
        key = (rule.kind, rule.value, rule.stage)
        for r in self.all_raw():
            if (r.get("kind"), r.get("value"), r.get("stage")) == key:
                return False
        self._path().parent.mkdir(parents=True, exist_ok=True)
        with self._path().open("a", encoding="utf-8") as f:
            f.write(json.dumps(rule.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return True

    def all_raw(self) -> List[Dict[str, Any]]:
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

    def pending(self) -> List[RegRule]:
        """Нормы на стадии обсуждения — то, к чему готовиться прямо сейчас."""
        out = []
        for r in self.all_raw():
            if r.get("stage") != "discussed":
                continue
            out.append(RegRule(kind=str(r["kind"]), value=float(r["value"]),
                               applies_to=dict(r.get("applies_to") or {}),
                               stage="discussed",
                               source_url=str(r.get("source_url", "")),
                               first_seen=float(r.get("first_seen", 0.0)),
                               effective_from=r.get("effective_from")))
        return out


__all__ = ["RegRule", "RegFeatures", "HazardModel", "StressResult",
           "stress_portfolio", "RegStore", "STAGES", "RULE_KINDS",
           "MIN_EPISODES"]
