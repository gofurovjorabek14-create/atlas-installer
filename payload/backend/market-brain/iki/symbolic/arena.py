# -*- coding: utf-8 -*-
"""Песочница и естественный отбор формул.

Модель предлагает много и уверенно; правду устанавливает здесь — счётом, а не
убедительностью текста. Формула проходит четыре сита подряд, и провал на любом
означает выбывание, а не оговорку в отчёте:

1. **Считается ли она вообще** — на каждой строке, а не на удобных. Формула,
   которая на части данных даёт «не число», в работе будет молча портить ответ:
   пропуски не видны глазом, а среднее по остальным выглядит нормально.
2. **Устойчива ли она.** Сдвиг входа на процент не должен менять выход в разы,
   а выход за границами обучающего диапазона обязан оставаться конечным.
   Формула-обрыв отбраковывается намеренно: на данных, которых она не видела,
   обрыв окажется не там, где был.
3. **Лучше ли она отсутствия формулы** — на ОТЛОЖЕННОЙ части, которой при
   подгонке не было. Выигрыш меньше порога — это шум, а не знание.
4. **Не сложнее ли она нужного.** При равной точности побеждает короткая:
   длинная запомнила выборку, а не зависимость.

Отложенная часть берётся ХВОСТОМ, а не вперемешку. У данных клиента есть время,
и перемешанная проверка подсматривает будущее: формула, обученная на августе и
проверенная на июле, покажет отличный результат и провалится в работе.

Проигравшие не выбрасываются молча: :meth:`Arena.report` собирает по ним
короткий отчёт с ПРИЧИНОЙ, и этот отчёт уходит обратно модели. Маленькая модель
почти никогда не угадывает с первого раза и почти всегда чинится со второго —
если сказать ей, что именно сломалось.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .grammar import FormulaError, SafeFormula, Unstable, shape_of

#: какую долю данных откладывать на проверку
HOLDOUT = 0.3

#: минимальное число строк, при котором отбор вообще осмыслен. Меньше — и
#: «выигрыш» будет случайностью, а не зависимостью.
MIN_ROWS = 12

#: во сколько раз выход формулы может превышать масштаб цели, прежде чем это
#: перестанет быть моделью и станет взрывом
BLOWUP = 50.0

#: во сколько масштабов цели выход может дёрнуться от сдвига входа на 1%
#: диапазона. Предел ловит РАЗРЫВ — особую точку внутри диапазона, где формула
#: считается, но рядом улетает в небо. Резкий, но ограниченный переход
#: (логистика, порог) при этом проходит: если в данных действительно ступенька,
#: модель со ступенькой — правильная модель, и отбраковывать её было бы ошибкой.
#: Ступеньку не там, где надо, отсекает отложенная часть, а не это сито.
JUMP_LIMIT = 5.0

#: на сколько выходим за границы обучающего диапазона при проверке
EXTRAPOLATE = 0.2

#: сколько ошибки надо снять, чтобы это считалось знанием, а не шумом
MIN_GAIN = 0.05


# ==========================================================================
# Данные
# ==========================================================================
@dataclass
class Dataset:
    """Числовая выборка: строки, цель и допустимые переменные."""

    rows: List[Dict[str, float]] = field(default_factory=list)
    target: str = "y"
    variables: Tuple[str, ...] = ()
    name: str = ""

    def __len__(self) -> int:
        return len(self.rows)

    @classmethod
    def from_rows(cls, rows: Iterable[Mapping[str, Any]], target: str,
                  variables: Sequence[str], name: str = "") -> "Dataset":
        """Собрать выборку, отбросив строки, где чего-то нет или не число."""
        keep: List[Dict[str, float]] = []
        for r in rows:
            row: Dict[str, float] = {}
            ok = True
            for k in list(variables) + [target]:
                try:
                    v = float(r[k])            # type: ignore[index]
                except (KeyError, TypeError, ValueError):
                    ok = False
                    break
                if not math.isfinite(v):
                    ok = False
                    break
                row[k] = v
            if ok:
                keep.append(row)
        return cls(rows=keep, target=target, variables=tuple(variables),
                   name=name)

    def split(self, holdout: float = HOLDOUT) -> Tuple["Dataset", "Dataset"]:
        """Обучающая часть и отложенная — хвостом, не вперемешку."""
        n = len(self.rows)
        cut = max(1, n - max(1, int(round(n * holdout))))
        head = Dataset(self.rows[:cut], self.target, self.variables, self.name)
        tail = Dataset(self.rows[cut:], self.target, self.variables, self.name)
        return head, tail

    def column(self, name: str) -> List[float]:
        return [r[name] for r in self.rows if name in r]

    def stats(self) -> Dict[str, Dict[str, float]]:
        """Обезличенная сводка: диапазоны и средние, без единой строки данных.

        Ровно это уходит модели. Значения — нет: чтобы предложить формулу,
        нужен масштаб величин, а не их содержимое.
        """
        out: Dict[str, Dict[str, float]] = {}
        for name in list(self.variables) + [self.target]:
            col = self.column(name)
            if not col:
                continue
            mean = sum(col) / len(col)
            out[name] = {"min": round(min(col), 4), "max": round(max(col), 4),
                         "mean": round(mean, 4), "n": len(col)}
        return out

    def scale(self) -> float:
        col = self.column(self.target)
        if not col:
            return 1.0
        top = max(abs(x) for x in col)
        return top if top > 0 else 1.0


# ==========================================================================
# Вердикт
# ==========================================================================
@dataclass
class Verdict:
    """Что стало с формулой и почему. Причина — текст для модели."""

    formula: Optional[SafeFormula] = None
    source: str = ""
    ok: bool = False
    reason: str = ""
    rmse: float = float("inf")
    baseline: float = float("inf")
    gain: float = 0.0
    coverage: float = 0.0
    complexity: int = 0
    checks: Dict[str, bool] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"source": self.source, "ok": self.ok, "reason": self.reason,
                "rmse": None if math.isinf(self.rmse) else round(self.rmse, 6),
                "baseline": None if math.isinf(self.baseline) else round(self.baseline, 6),
                "gain": round(self.gain, 4), "coverage": round(self.coverage, 3),
                "complexity": self.complexity, "checks": dict(self.checks)}


def _rmse(pred: Sequence[float], real: Sequence[float]) -> float:
    if not pred or len(pred) != len(real):
        return float("inf")
    total = sum((p - y) ** 2 for p, y in zip(pred, real))
    return math.sqrt(total / len(pred))


# ==========================================================================
# Арена
# ==========================================================================
class Arena:
    """Прогон формулы через симуляцию и проверки. Ничего не запоминает сама —
    сохранением занимается база знаний, и только для победивших."""

    def __init__(self, dataset: Dataset, *, holdout: float = HOLDOUT,
                 incumbent: Optional[SafeFormula] = None,
                 min_gain: float = MIN_GAIN):
        self.data = dataset
        self.train, self.test = dataset.split(holdout)
        self.incumbent = incumbent
        self._incumbent_shape = shape_of(incumbent.source) if incumbent else ""
        self.min_gain = float(min_gain)
        self._baseline_value = self._mean(self.train)
        self._baseline_rmse = self._const_rmse()

    # ------------------------------------------------------------ опорная
    @staticmethod
    def _mean(d: Dataset) -> float:
        col = d.column(d.target)
        return sum(col) / len(col) if col else 0.0

    def _const_rmse(self) -> float:
        """Ошибка «никакой формулы»: всегда предсказываем среднее обучающей
        части. Побить это — минимальное требование к любой гипотезе."""
        real = self.test.column(self.test.target)
        if not real:
            return float("inf")
        return _rmse([self._baseline_value] * len(real), real)

    def baseline(self, f: Optional[SafeFormula] = None) -> float:
        """С чем сравнивается формула.

        Для НОВОЙ формы опора — действующий закон: чтобы заменить работающее,
        надо быть лучше работающего. Для той же самой формы опора — «никакой
        формулы»: вопрос к ней другой, «работает ли этот закон на новых
        данных», а не «улучшает ли он сам себя».

        Разница не косметическая. Пока действующий закон сравнивали с ним же,
        он никогда не показывал улучшения, засчитывался проигравшим и после
        второго повтора уходил в отставку — то есть повторный прогон
        ВЫБРАСЫВАЛ правильный закон. В журнале это выглядело как обычная работа
        отбора.
        """
        if self.incumbent is None:
            return self._baseline_rmse
        if f is not None and shape_of(f.source) == self._incumbent_shape:
            return self._baseline_rmse
        got = self._predict(self.incumbent, self.test)
        if got is None:
            return self._baseline_rmse
        return min(self._baseline_rmse,
                   _rmse(got, self.test.column(self.test.target)))

    # ------------------------------------------------------------ счёт
    def _predict(self, f: SafeFormula, d: Dataset) -> Optional[List[float]]:
        out: List[float] = []
        for row in d.rows:
            try:
                out.append(f.evaluate(row))
            except (Unstable, FormulaError):
                return None
        return out

    # ------------------------------------------------------------ сита
    def _check_continuous(self, f: SafeFormula) -> bool:
        """Внутри диапазона не должно быть особой точки.

        Формула вида ``1/(x - 5.03)`` на данных, где есть x около пяти, честно
        считается на каждой строке и выглядит отличной: особая точка попала
        между строками. На чуть других данных она попадёт В строку, и ответ
        улетит в небо. Проверяется именно это — не резкость, а разрыв.
        """
        stats = self.data.stats()
        rows = self.data.rows
        if not rows:
            return False
        probe = rows[::max(1, len(rows) // 12)][:12]
        scale = self.data.scale()
        for row in probe:
            try:
                base = f.evaluate(row)
            except (Unstable, FormulaError):
                return False
            for v in f.variables:
                s = stats.get(v)
                if not s:
                    continue
                step = (s["max"] - s["min"]) * 0.01 or abs(s["mean"]) * 0.01 or 1e-6
                moved = dict(row)
                moved[v] = row.get(v, 0.0) + step
                try:
                    other = f.evaluate(moved)
                except (Unstable, FormulaError):
                    return False
                if abs(other) > BLOWUP * scale or \
                        abs(other - base) > JUMP_LIMIT * scale:
                    return False
        return True

    def _check_extrapolates(self, f: SafeFormula) -> bool:
        """За границами обучающего диапазона формула обязана остаться конечной."""
        stats = self.data.stats()
        corners: List[Dict[str, float]] = []
        base = {v: stats.get(v, {}).get("mean", 0.0) for v in f.variables}
        for v in f.variables:
            s = stats.get(v)
            if not s:
                continue
            span = (s["max"] - s["min"]) or abs(s["mean"]) or 1.0
            for edge in (s["min"] - span * EXTRAPOLATE,
                         s["max"] + span * EXTRAPOLATE):
                row = dict(base)
                row[v] = edge
                corners.append(row)
        scale = self.data.scale()
        for row in corners:
            try:
                got = f.evaluate(row)
            except (Unstable, FormulaError):
                return False
            if abs(got) > BLOWUP * scale:
                return False
        return True

    # ------------------------------------------------------------ вердикт
    def judge(self, f: SafeFormula) -> Verdict:
        """Пропустить формулу через все сита и вынести вердикт."""
        v = Verdict(formula=f, source=f.source, complexity=f.complexity())
        if len(self.data) < MIN_ROWS:
            v.reason = (f"данных мало: {len(self.data)} строк при минимуме "
                        f"{MIN_ROWS} — отбор был бы случайностью")
            return v

        train_pred = self._predict(f, self.train)
        test_pred = self._predict(f, self.test)
        v.checks["считается"] = train_pred is not None and test_pred is not None
        if not v.checks["считается"]:
            v.reason = ("не считается на части строк (деление на ноль, логарифм "
                        "неположительного или переполнение)")
            return v
        v.coverage = 1.0

        scale = self.data.scale()
        v.checks["без взрыва"] = all(abs(p) <= BLOWUP * scale
                                     for p in (train_pred or []) + (test_pred or []))
        if not v.checks["без взрыва"]:
            v.reason = (f"выход уходит за пределы масштаба цели более чем "
                        f"в {BLOWUP:.0f} раз")
            return v

        v.checks["без разрывов"] = self._check_continuous(f)
        if not v.checks["без разрывов"]:
            v.reason = ("внутри диапазона есть особая точка: сдвиг входа на 1% "
                        "уносит выход в небо")
            return v

        v.checks["за диапазоном"] = self._check_extrapolates(f)
        if not v.checks["за диапазоном"]:
            v.reason = "разваливается сразу за границами обучающего диапазона"
            return v

        real = self.test.column(self.test.target)
        v.rmse = _rmse(test_pred or [], real)
        v.baseline = self.baseline(f)
        if not math.isfinite(v.rmse):
            v.reason = "ошибка на отложенной части не считается"
            return v
        v.gain = 0.0 if not math.isfinite(v.baseline) or v.baseline <= 0 else \
            (v.baseline - v.rmse) / v.baseline
        v.checks["лучше опоры"] = v.gain >= self.min_gain
        if not v.checks["лучше опоры"]:
            v.reason = (f"на отложенной части не лучше опоры: снято "
                        f"{v.gain * 100:.1f}% ошибки при пороге "
                        f"{self.min_gain * 100:.0f}%")
            return v

        v.ok = True
        v.reason = (f"снято {v.gain * 100:.1f}% ошибки на данных, которых "
                    f"формула не видела")
        return v

    def select(self, formulas: Iterable[SafeFormula]) -> List[Verdict]:
        """Судить всех и отсортировать: победители вперёд, при равном
        выигрыше — короткая формула."""
        seen: set = set()
        out: List[Verdict] = []
        for f in formulas:
            if f.id in seen:
                continue
            seen.add(f.id)
            out.append(self.judge(f))
        out.sort(key=lambda v: (not v.ok, -round(v.gain, 4), v.complexity))
        return out

    # ------------------------------------------------------------ отчёт
    @staticmethod
    def report(verdicts: Sequence[Verdict], limit: int = 6) -> str:
        """Отчёт для модели: что предложила и почему не прошло.

        Это и есть петля коррекции. Без причины модель повторит ту же ошибку
        другими словами; с причиной — чинит со второй попытки.
        """
        if not verdicts:
            return "проверять было нечего: ни одна формула не разобралась"
        lines: List[str] = []
        for v in list(verdicts)[:limit]:
            mark = "принята" if v.ok else "отклонена"
            lines.append(f"- {v.source} → {mark}: {v.reason}")
        return "\n".join(lines)


__all__ = ["Dataset", "Verdict", "Arena", "HOLDOUT", "MIN_ROWS", "MIN_GAIN",
           "BLOWUP", "JUMP_LIMIT"]
