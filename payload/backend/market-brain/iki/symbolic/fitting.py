# -*- coding: utf-8 -*-
"""Форму предлагает модель, числа подбирает движок.

Без этого шага вся затея почти бессмысленна. Языковая модель на 3 миллиарда
параметров неплохо угадывает ФОРМУ зависимости — «здесь насыщение», «здесь
логарифм», «здесь отношение двух величин», — но подобрать коэффициент под
конкретную выборку она не может физически: она не считает, она пишет
правдоподобное число. Формула с правдоподобным числом проваливает отбор, и
хорошая гипотеза выбывает из-за плохой арифметики.

Поэтому модели разрешено писать свободные коэффициенты ``c0``…``c4``, а числа в
них подбираются здесь — детерминированно, на ОБУЧАЮЩЕЙ части и только на ней.
Отложенная часть при подборе не видна: иначе выигрыш на ней перестал бы что-то
значить, а именно им платформа и меряет знание.

Подбор нарочно простой: грубая сетка, затем золотое сечение, по одному
коэффициенту за проход, несколько проходов. Ни случайности, ни внешних
библиотек — тот же вход даёт тот же выход на любой машине закрытого контура.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .grammar import FormulaError, SafeFormula, Unstable, compile_formula, normalise

#: имена свободных коэффициентов, которые разрешено писать модели
_COEFF_RE = re.compile(r"\bc[0-9]\b")
MAX_COEFFS = 5

#: сколько строк брать на подбор. Подбор считает формулу сотни тысяч раз; на
#: полной выгрузке в двести тысяч строк это были бы минуты ожидания клиента, а
#: точность коэффициента от двухсот равномерно взятых строк уже не растёт.
FIT_ROWS = 200

#: во сколько раз коэффициент может превышать масштаб цели. Границы обязаны
#: считаться от данных, а не быть числом в коде: при жёстких ±20 и величинах
#: порядка сотни ВСЕ коэффициенты упираются в границу, становятся равны друг
#: другу — и подбор выдаёт формулу, которая выглядит подобранной, а на деле
#: просто уткнулась в стенку. Такое не видно ни по одной метрике.
BOUND_FACTOR = 4.0

#: минимальные границы: у цели около нуля масштаб не помогает
MIN_BOUND = 20.0

#: подробность поиска
GRID = 17
GOLDEN_STEPS = 18

#: сколько проходов по коэффициентам. Проходов нужно несколько именно потому,
#: что коэффициенты связаны: свободный член и множитель при логарифме тянут
#: друг друга, и один проход останавливается далеко от дна.
SWEEPS = 6

#: насколько далеко разрешено уехать по направлению прошлого прохода. Без
#: этого шага подбор двух связанных коэффициентов ползёт к дну зигзагом и не
#: доползает: каждый следующий проход отыгрывает половину предыдущего.
STRIDE = 8.0

_PHI = (math.sqrt(5.0) - 1.0) / 2.0


def coefficients(text: str) -> Tuple[str, ...]:
    """Какие свободные коэффициенты назвала модель (по порядку появления)."""
    seen: List[str] = []
    for name in _COEFF_RE.findall(str(text or "")):
        if name not in seen:
            seen.append(name)
    return tuple(seen[:MAX_COEFFS])


@dataclass
class FitResult:
    """Что получилось: формула с подставленными числами и её ошибка."""

    formula: Optional[SafeFormula] = None
    values: Dict[str, float] = field(default_factory=dict)
    rmse: float = float("inf")
    note: str = ""

    def ok(self) -> bool:
        return self.formula is not None


def _sample(rows: Sequence[Dict[str, float]], limit: int = FIT_ROWS
            ) -> List[Dict[str, float]]:
    if len(rows) <= limit:
        return list(rows)
    step = len(rows) / float(limit)
    return [rows[int(i * step)] for i in range(limit)]


def _error(f: SafeFormula, envs: Sequence[Dict[str, float]],
           truth: Sequence[float], values: Dict[str, float]) -> float:
    """Ошибка при данных коэффициентах.

    Окружения строк собраны один раз снаружи и переиспользуются: на этом шаге
    вся стоимость подбора, и лишний словарь на каждый вызов удваивал бы её.
    """
    total = 0.0
    for env, y in zip(envs, truth):
        env.update(values)
        try:
            got = f.eval_env(env)
        except (Unstable, FormulaError):
            return float("inf")
        total += (got - y) ** 2
    return math.sqrt(total / len(envs)) if envs else float("inf")


def _minimise(fn, lo: float, hi: float) -> Tuple[float, float]:
    """Грубая сетка, затем золотое сечение вокруг лучшей точки.

    Сетка нужна, потому что зависимость ошибки от коэффициента бывает с двумя
    ямами: чистое золотое сечение уверенно съезжает в ближнюю и объявляет её
    ответом.
    """
    if hi - lo <= 1e-12:
        return lo, fn(lo)
    best_x, best_y = lo, float("inf")
    for i in range(GRID):
        x = lo + (hi - lo) * i / (GRID - 1)
        y = fn(x)
        if y < best_y:
            best_x, best_y = x, y
    span = (hi - lo) / (GRID - 1)
    a, b = best_x - span, best_x + span
    c, d = b - _PHI * (b - a), a + _PHI * (b - a)
    fc, fd = fn(c), fn(d)
    for _ in range(GOLDEN_STEPS):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - _PHI * (b - a)
            fc = fn(c)
        else:
            a, c, fc = c, d, fd
            d = a + _PHI * (b - a)
            fd = fn(d)
        if abs(b - a) < 1e-6:
            break
    x = (a + b) / 2.0
    y = fn(x)
    return (x, y) if y <= best_y else (best_x, best_y)


def _descend(draft: SafeFormula, envs: Sequence[Dict[str, float]],
             truth: Sequence[float], names: Sequence[str], start: float,
             bounds: Tuple[float, float], sweeps: int
             ) -> Tuple[Dict[str, float], float]:
    """Покоординатный спуск с шагом по направлению прохода.

    Шаг по направлению — не украшение. Два связанных коэффициента (свободный
    член и множитель при логарифме) покоординатный спуск сводит зигзагом, и за
    десяток проходов он не доходит до дна; один шаг вдоль общего направления
    закрывает это сразу.
    """
    lo, hi = bounds
    values: Dict[str, float] = {n: float(start) for n in names}
    best = _error(draft, envs, truth, values)
    for _ in range(max(1, sweeps)):
        before = dict(values)
        moved = False
        for name in names:
            def probe(x: float, _n: str = name) -> float:
                trial = dict(values)
                trial[_n] = x
                return _error(draft, envs, truth, trial)
            x, y = _minimise(probe, lo, hi)
            if y < best - 1e-12:
                values[name], best, moved = x, y, True
        if not moved:
            break
        step = {n: values[n] - before[n] for n in names}
        if any(abs(d) > 1e-12 for d in step.values()):
            def along(t: float) -> float:
                return _error(draft, envs, truth,
                              {n: before[n] + t * step[n] for n in names})
            t, y = _minimise(along, 0.0, STRIDE)
            if y < best - 1e-12:
                values = {n: before[n] + t * step[n] for n in names}
                best = y
    return values, best


def bounds_for(truth: Sequence[float]) -> Tuple[float, float]:
    """Границы поиска по масштабу цели, а не по числу из кода."""
    if not truth:
        return -MIN_BOUND, MIN_BOUND
    scale = sum(abs(float(y)) for y in truth) / len(truth)
    b = max(MIN_BOUND, BOUND_FACTOR * scale)
    return -b, b


def fit_constants(text: str, variables: Sequence[str],
                  rows: Sequence[Dict[str, float]], target: str, *,
                  bounds: Optional[Tuple[float, float]] = None,
                  sweeps: int = SWEEPS) -> FitResult:
    """Подобрать ``c0``…``c4`` под обучающие строки и вернуть готовую формулу.

    Коэффициентов в тексте нет — формула возвращается как есть: подбирать
    нечего, и это нормальный случай.
    """
    src = normalise(text)
    names = coefficients(src)
    if not names:
        try:
            return FitResult(formula=compile_formula(src, variables),
                             note="свободных коэффициентов нет")
        except FormulaError as e:
            return FitResult(note=str(e))

    try:
        draft = compile_formula(src, list(variables) + list(names))
    except FormulaError as e:
        return FitResult(note=str(e))

    fit_rows = _sample([r for r in rows], FIT_ROWS)
    if not fit_rows:
        return FitResult(note="подбирать не на чем: обучающая часть пуста")
    data_vars = [v for v in draft.variables if v not in names]
    if any(v not in fit_rows[0] for v in data_vars):
        return FitResult(note="в обучающей части нет нужных величин")
    envs = [{v: float(r[v]) for v in data_vars} for r in fit_rows]
    truth = [float(r[target]) for r in fit_rows]
    bounds = bounds if bounds is not None else bounds_for(truth)

    # Стартов два только там, где их стоит иметь. Для одного-двух
    # коэффициентов спуск приходит в одно и то же дно с любой точки; для трёх и
    # больше — уже нет, и старт «ничего не вкладываем» (нули) регулярно
    # оказывается на порядок ближе к дну, чем старт с единиц.
    starts = (1.0,) if len(names) <= 2 else (0.0, 1.0)
    values: Dict[str, float] = {}
    best = float("inf")
    for start in starts:
        got, err = _descend(draft, envs, truth, names, start, bounds, sweeps)
        if err < best:
            values, best = got, err

    if not math.isfinite(best):
        return FitResult(values=values,
                         note="ни при каких коэффициентах формула не считается")

    # Подставляем числа в текст: в базу знаний должна лечь самодостаточная
    # формула, а не форма плюс отдельный файл с коэффициентами.
    final = src
    for name, x in values.items():
        final = re.sub(r"\b" + name + r"\b", f"({x:.6g})", final)
    try:
        formula = compile_formula(final, variables)
    except FormulaError as e:
        return FitResult(values=values, note=f"после подстановки: {e}")
    return FitResult(formula=formula, values=values, rmse=best,
                     note=("подобрано: " +
                           ", ".join(f"{k}={v:.4g}" for k, v in values.items())))


__all__ = ["fit_constants", "coefficients", "FitResult", "MAX_COEFFS",
           "FIT_ROWS", "bounds_for", "BOUND_FACTOR", "MIN_BOUND"]
