# -*- coding: utf-8 -*-
"""Детерминированный прогон мира, собранного под вопрос.

Один и тот же план даёт один и тот же результат — всегда, на любой машине. Это
не педантизм: без этого невозможно ни сравнить два хода, ни доказать, что
изменение в ответе вызвано изменением условий, а не перезапуском. Поэтому
случайность здесь не случайна: толчок агента вычисляется из зерна, номера особи
и номера шага, а разброс по популяции — это ровный веер, а не жребий.

Обновление одновременное. Все силы считают дельты по ОДНОМУ снимку состояния, и
только потом дельты применяются. Иначе результат зависел бы от порядка правил в
списке — то есть от того, в каком порядке модель их перечислила.

Три предохранителя внутри шага:

* поля держатся в осмысленных границах (включённость 0..1, запас не меньше нуля);
* разлёт ловится: величина за пределами разумного останавливает прогон с
  пометкой, а не превращается в бесконечность через сорок шагов;
* объём работы ограничен заранее — план, который считался бы минуту, ужимается
  до размера, который считается за секунды, и это записывается в правки.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List

from .catalog import CATALOG, LEARNED, STATE_FIELDS, WORLD_FIELDS
from .spec import (EFFORT_HIGH, EFFORT_LOW, MorphPlan, OBJECTIVES,
                   ResolvedRule)

#: потолок работы: сколько всего вычислений сил разрешено прогону. Считается
#: как особи × шаги × правила. Прогон идёт, пока человек ждёт ответа, и
#: «точнее» ценой минуты тишины — это не точнее.
MAX_WORK = 300_000

#: абсолютный потолок величины
BLOWUP = 1e12

#: во сколько раз величина может превысить НАЧАЛЬНЫЙ масштаб, прежде чем прогон
#: считается разлетевшимся. Абсолютного потолка мало: мир, стартовавший с
#: десятки и добравшийся до двух миллиардов, в него не упирается — и такой
#: прогон объявлялся «устойчивым ростом на 1 990 009 950%». Формально верно,
#: по сути — вывод за пределами режима, для которого мир собирали.
RUNAWAY = 1e6

#: сколько точек ряда отдавать в сводку. Модели нужна форма кривой, а не сто
#: сорок чисел: каждое лишнее число — это токен, а токен на процессоре — время.
SUMMARY_POINTS = 12


def _noise(seed: int, aid: int, step: int) -> float:
    """Толчок в [-1, 1], одинаковый при одних и тех же (зерно, особь, шаг)."""
    h = (seed * 1000003) ^ (aid * 2654435761) ^ (step * 40503)
    h = (h * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
    h ^= (h >> 33)
    return (h % 2_000_001) / 1_000_000.0 - 1.0


@dataclass
class Trace:
    """Сырые данные прогона. Именно они, а не пересказ, идут дальше по контуру."""

    readout: str = "level"
    steps: int = 0
    series: Dict[str, List[float]] = field(default_factory=dict)
    total: List[float] = field(default_factory=list)
    world: Dict[str, List[float]] = field(default_factory=dict)
    final: List[Dict[str, Any]] = field(default_factory=list)
    events: List[str] = field(default_factory=list)
    stable: bool = True
    note: str = ""

    # --------------------------------------------------------------- ряды
    def rows(self) -> List[Dict[str, float]]:
        """Прогон в виде таблицы: шаг, обстановка, показатель.

        Отсюда символьный контур берёт выборку, когда ищет формулу, способную
        описать то, что насчитала симуляция.
        """
        out: List[Dict[str, float]] = []
        for i in range(len(self.total)):
            row: Dict[str, float] = {"step": float(i), "readout": self.total[i]}
            for k, v in self.world.items():
                if i < len(v):
                    row[k] = v[i]
            out.append(row)
        return out

    def direction(self) -> str:
        if len(self.total) < 2:
            return "нет данных"
        a, b = self.total[0], self.total[-1]
        if abs(b - a) <= abs(a) * 0.02:
            return "почти без изменений"
        return "рост" if b > a else "спад"

    def change(self) -> float:
        if len(self.total) < 2 or self.total[0] == 0:
            return 0.0
        return (self.total[-1] - self.total[0]) / abs(self.total[0])

    # -------------------------------------------------------------- сводка
    def summary(self) -> Dict[str, Any]:
        """Компактный слепок для модели и для отчёта."""
        def thin(xs: List[float]) -> List[float]:
            if len(xs) <= SUMMARY_POINTS:
                return [round(x, 4) for x in xs]
            step = len(xs) / float(SUMMARY_POINTS)
            return [round(xs[min(len(xs) - 1, int(i * step))], 4)
                    for i in range(SUMMARY_POINTS)]

        return {
            "показатель": self.readout,
            "шагов": self.steps,
            "устойчиво": self.stable,
            "направление": self.direction(),
            "изменение": round(self.change(), 4),
            "ряд": thin(self.total),
            "по видам": {k: thin(v) for k, v in self.series.items()},
            "итог по видам": self.final,
            "события": list(self.events),
        }

    def to_dict(self) -> Dict[str, Any]:
        d = self.summary()
        d["примечание"] = self.note
        return d


class World:
    """Мир, собранный по плану. Ничего не знает про модель и вопрос."""

    def __init__(self, plan: MorphPlan, *, store: Any = None):
        self.plan = plan
        self.store = store
        self._fit_to_budget()
        self.rules: Dict[int, List[ResolvedRule]] = {}
        for i, spec in enumerate(plan.agents):
            self.rules[i] = self._resolve(spec, i)

    # ------------------------------------------------------------ подготовка
    def _fit_to_budget(self) -> None:
        """Ужать план до объёма, который считается за секунды."""
        p = self.plan
        rules = sum(len(a.rules) * a.count for a in p.agents) or 1
        work = rules * max(1, p.world.steps)
        if work <= MAX_WORK:
            return
        k = MAX_WORK / float(work)
        for a in p.agents:
            a.count = max(1, int(a.count * k))
        p.warnings.append(
            f"план требовал {work:,} вычислений — популяция сжата до "
            f"{sum(a.count for a in p.agents)} особей, чтобы прогон уложился "
            f"в секунды".replace(",", " "))

    def _resolve(self, spec: Any, index: int) -> List[ResolvedRule]:
        out: List[ResolvedRule] = []
        for r in spec.rules:
            if r.primitive == LEARNED:
                formula = None
                if self.store is not None:
                    try:
                        formula = self.store.compiled(r.formula_gap)
                    except Exception:
                        formula = None
                if formula is None:
                    self.plan.warnings.append(
                        f"агент «{spec.label}»: выученной формулы для пробела "
                        f"'{r.formula_gap}' в базе знаний нет — сила снята")
                    continue
                out.append(ResolvedRule(name=LEARNED, weight=r.weight,
                                        formula=formula, writes=r.writes))
                continue
            prim = CATALOG.get(r.primitive)
            if prim is None:
                continue
            out.append(ResolvedRule(name=r.primitive, weight=r.weight,
                                    params=dict(r.params), primitive=prim))
        return out

    def _spawn(self, spec: Any, offset: int) -> List[Dict[str, float]]:
        """Развернуть вид в особей. Разброс — ровный веер, а не жребий."""
        out: List[Dict[str, float]] = []
        n = max(1, spec.count)
        for i in range(n):
            share = 0.0 if n == 1 else (2.0 * i / (n - 1) - 1.0)
            s = {f: float(spec.state.get(f, 0.0)) for f in STATE_FIELDS}
            for f, width in spec.spread.items():
                s[f] = s.get(f, 0.0) + width * share
            s["activation"] = min(1.0, max(0.0, s["activation"]))
            s["stock"] = max(0.0, s["stock"])
            s["_id"] = float(offset + i)
            s["_effort"] = 1.0
            s["_dir"] = 1.0
            s["_obj"] = 0.0
            out.append(s)
        return out

    # ------------------------------------------------------------ прогон
    def run(self) -> Trace:
        plan = self.plan
        trace = Trace(readout=plan.readout, steps=plan.world.steps)
        if not plan.agents:
            trace.stable = False
            trace.note = "в плане нет ни одного вида агентов — считать нечего"
            return trace

        pops: List[List[Dict[str, float]]] = []
        offset = 0
        for spec in plan.agents:
            pops.append(self._spawn(spec, offset))
            offset += len(pops[-1])
            trace.series[spec.label] = []
        for f in ("shock", "price", "adoption", "mean_level"):
            trace.world[f] = []

        # потолок считается от НАЧАЛЬНОГО масштаба мира, а не от числа в коде
        start_scale = max(
            [abs(a[f]) for pop in pops for a in pop for f in STATE_FIELDS]
            + [abs(plan.world.center), 1.0])
        ceiling = min(BLOWUP, RUNAWAY * start_scale)

        seed = plan.world.seed
        crossed = False
        for step in range(plan.world.steps):
            everyone = [a for pop in pops for a in pop]
            n = len(everyone) or 1
            world = {
                "center": plan.world.center,
                "price": plan.world.price,
                "shock": plan.world.shock_at(step),
                "step": float(step),
                "n": float(n),
                "mean_level": sum(a["level"] for a in everyone) / n,
                "adoption": sum(a["activation"] for a in everyone) / n,
            }
            for f in ("shock", "price", "adoption", "mean_level"):
                trace.world[f].append(round(world[f], 6))

            for ki, spec in enumerate(plan.agents):
                rules = self.rules[ki]
                goal = OBJECTIVES.get(spec.objective, OBJECTIVES["none"])
                for a in pops[ki]:
                    a["_noise"] = _noise(seed, int(a["_id"]), step)
                    deltas: Dict[str, float] = {}
                    for rule in rules:
                        got = self._apply(rule, a, world)
                        for kk, dv in got.items():
                            deltas[kk] = deltas.get(kk, 0.0) + dv * rule.weight
                    eff = a["_effort"]
                    for kk, dv in deltas.items():
                        if kk in STATE_FIELDS:
                            a[kk] = a[kk] + dv * eff
                    a["activation"] = min(1.0, max(0.0, a["activation"]))
                    a["stock"] = max(0.0, a["stock"])
                    if not self._sane(a, ceiling):
                        trace.stable = False
                    self._steer(a, goal, spec.objective)

                if pops[ki]:
                    mean = sum(x[plan.readout] for x in pops[ki]) / len(pops[ki])
                else:
                    mean = 0.0
                trace.series[spec.label].append(round(mean, 6))

            trace.total.append(round(
                sum(a[plan.readout] for a in everyone) / n, 6))

            if not crossed and world["adoption"] >= 0.5:
                crossed = True
                trace.events.append(f"на шаге {step} включённость перевалила "
                                    f"за половину популяции")
            if not trace.stable:
                trace.events.append(f"на шаге {step} прогон разлетелся — "
                                    f"дальше считать нечего")
                trace.steps = step + 1
                trace.note = (f"силы в этом сочетании неустойчивы: величина "
                              f"вышла за {ceiling:.3g} — это уже за пределами "
                              f"режима, для которого мир собирали")
                break

        self._finalise(trace, pops)
        return trace

    # ------------------------------------------------------------ шаг
    @staticmethod
    def _apply(rule: ResolvedRule, a: Dict[str, float],
               world: Dict[str, float]) -> Dict[str, float]:
        if rule.formula is not None:
            env = {f: a.get(f, 0.0) for f in STATE_FIELDS}
            env.update({f: world.get(f, 0.0) for f in WORLD_FIELDS})
            try:
                return {rule.writes: rule.formula.eval_env(env)}
            except Exception:
                # выученная формула не сошлась на этом состоянии — её вклад на
                # этом шаге нулевой; разлёт ловится отдельно
                return {}
        if rule.primitive is None:
            return {}
        try:
            return rule.primitive.fn(a, world, rule.params) or {}
        except (ArithmeticError, ValueError, KeyError):
            # Сила не сошлась на этом состоянии — её вклад на этом шаге нулевой.
            # Ронять весь прогон из-за одного деления на ноль незачем: разлёт
            # ловится отдельно и честно помечается.
            return {}

    @staticmethod
    def _sane(a: Dict[str, float], ceiling: float) -> bool:
        for f in STATE_FIELDS:
            v = a[f]
            if not math.isfinite(v) or abs(v) > ceiling:
                return False
        return True

    @staticmethod
    def _steer(a: Dict[str, float], goal: Any, objective: str) -> None:
        """Подкрутить усилие агента по его цели.

        Стало лучше — идём в ту же сторону, стало хуже — разворачиваемся.
        Коридор узкий намеренно: цель подкручивает поведение, а не отменяет
        физику. Агент без цели («none») не двигается вовсе — это и есть разница
        между корпорацией и падающим телом при одних и тех же силах.
        """
        if objective == "none":
            return
        value = goal(a)
        if not math.isfinite(value):
            return
        if value < a["_obj"]:
            a["_dir"] = -a["_dir"]
        a["_obj"] = value
        a["_effort"] = min(EFFORT_HIGH,
                           max(EFFORT_LOW, a["_effort"] + 0.05 * a["_dir"]))

    # ------------------------------------------------------------ итог
    def _finalise(self, trace: Trace,
                  pops: List[List[Dict[str, float]]]) -> None:
        for spec, pop in zip(self.plan.agents, pops):
            if not pop:
                continue
            n = len(pop)
            trace.final.append({
                "вид": spec.label,
                "особей": n,
                "цель": spec.objective,
                "силы": [r.primitive for r in spec.rules],
                **{f: round(sum(a[f] for a in pop) / n, 4)
                   for f in ("level", "flow", "stock", "activation", "stress")},
            })
        if trace.stable and trace.total:
            trace.note = (f"прогон устойчив: {trace.direction()}, изменение "
                          f"{trace.change() * 100:+.1f}%")


def simulate(plan: MorphPlan, *, store: Any = None) -> Trace:
    """Короткий вход: план → сырые данные прогона."""
    return World(plan, store=store).run()


__all__ = ["World", "Trace", "simulate", "MAX_WORK", "BLOWUP", "RUNAWAY",
           "SUMMARY_POINTS"]
