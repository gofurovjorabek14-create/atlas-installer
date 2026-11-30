# -*- coding: utf-8 -*-
"""Закрытый каталог сил, из которых собирается агент любой природы.

Главная мысль пакета живёт здесь. Агент перестаёт быть «средним жителем Бухары»
не потому, что кто-то написал класс «гравитация», а потому, что состояние агента
выражено в НЕЙТРАЛЬНЫХ полях, а его природа — это набор сил, действующих на эти
поля. Тело, фирма, вирус и точечная масса отличаются не устройством движка, а
тем, какие силы к ним приложены и с какими коэффициентами.

Поля состояния (словарь на семь чисел, больше не нужно):

``level``       величина, за которой следим: координата, объём выдачи, доля рынка
``flow``        скорость её изменения: скорость тела, темп выдачи, поток
``mass``        вес/инерция/размер: масса, капитал, численность
``stock``       запас, который тратится: топливо, ликвидность, лимит, здоровье
``activation``  включённость от 0 до 1: принял решение, заражён, пробит порог
``price``       цена или интенсивность внешнего поля
``stress``      накопленная нагрузка: доза, долговая нагрузка, усталость

Каждая сила — обычная функция ``(state, world, params) -> дельты``. Она написана
человеком, покрыта тестами и не меняется от запроса к запросу. Модель НЕ пишет
эти функции — она их **выбирает и настраивает**: какие приложить к этому агенту
и с какими коэффициентами. Это и есть граница, ради которой каталог закрыт:
неверный выбор модели даёт неправильную симуляцию, которую видно по расхождению
с фактом, а не произвольный код внутри платформы.

Каждый параметр имеет границы. Модель регулярно называет «коэффициент 10000» —
такой прогон не «неточен», он висит, и клиент видит сломанный продукт. Значение
вне границ не отвергается, а поджимается к ним, и это записывается в
предупреждения плана: молчаливая правка — худший вид правки.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Tuple

#: поля состояния агента. Список закрыт: на нём держится то, что одна и та же
#: симуляция считает и падение тела, и падение выдачи микрокредитов.
STATE_FIELDS: Tuple[str, ...] = (
    "level", "flow", "mass", "stock", "activation", "price", "stress")

#: поля обстановки, которые видит каждая сила. Считаются движком на каждом шаге
#: по всей популяции — агент не может их подделать.
WORLD_FIELDS: Tuple[str, ...] = (
    "center", "mean_level", "adoption", "shock", "price", "step", "n")

#: человеческие подписи к полям — уходят в запрос модели и в отчёт
FIELD_MEANING: Dict[str, str] = {
    "level": "величина, за которой следим (координата, объём, доля)",
    "flow": "скорость её изменения (скорость, темп, поток)",
    "mass": "вес и инерция (масса, капитал, численность)",
    "stock": "запас, который тратится (топливо, ликвидность, лимит)",
    "activation": "включённость от 0 до 1 (принял, заражён, пробит порог)",
    "price": "цена или интенсивность внешнего поля",
    "stress": "накопленная нагрузка (доза, долговая нагрузка, усталость)",
}


@dataclass(frozen=True)
class ParamSpec:
    """Параметр силы с границами. Границы — не вкусовщина, а защита прогона."""

    name: str
    default: float
    low: float
    high: float
    doc: str = ""

    def clamp(self, value: Any) -> Tuple[float, bool]:
        """Вернуть (значение, поджато ли). Поджатие попадёт в предупреждения."""
        try:
            x = float(value)
        except (TypeError, ValueError):
            return self.default, True
        if not math.isfinite(x):
            return self.default, True
        if x < self.low:
            return self.low, True
        if x > self.high:
            return self.high, True
        return x, False


@dataclass(frozen=True)
class Primitive:
    """Сила: чистая функция от состояния и обстановки к дельтам состояния."""

    name: str
    fn: Callable[[Dict[str, float], Dict[str, float], Dict[str, float]],
                 Dict[str, float]]
    params: Tuple[ParamSpec, ...] = ()
    writes: Tuple[str, ...] = ()
    domain: str = "общее"
    doc: str = ""

    def defaults(self) -> Dict[str, float]:
        return {p.name: p.default for p in self.params}

    def describe(self) -> str:
        args = ", ".join(f"{p.name}[{p.low}..{p.high}]" for p in self.params)
        return f"{self.name}({args}) — {self.doc} [{self.domain}]"


CATALOG: Dict[str, Primitive] = {}


def register(p: Primitive) -> Primitive:
    CATALOG[p.name] = p
    return p


def _safe(x: float, cap: float = 1e9) -> float:
    """Обрезать дельту. Сила, выдавшая бесконечность, не должна уносить прогон:
    в симуляции это не «ошибка вычисления», а зависший процесс у клиента."""
    if not math.isfinite(x):
        return 0.0
    return cap if x > cap else (-cap if x < -cap else x)


# ==========================================================================
# Физика
# ==========================================================================
def _attract(s, w, p) -> Dict[str, float]:
    r = w["center"] - s["level"]
    dist = abs(r) + p["softening"]
    pull = p["strength"] * max(s["mass"], 1e-9) / (dist * dist)
    return {"flow": _safe(math.copysign(pull, r if r != 0 else 1.0))}


register(Primitive(
    name="attract_inverse_square", fn=_attract,
    params=(ParamSpec("strength", 1.0, 0.0, 1e6, "сила притяжения"),
            ParamSpec("softening", 1.0, 1e-3, 1e6,
                      "смягчение вблизи центра: без него на нуле бесконечность")),
    writes=("flow",), domain="физика",
    doc="тянет к центру обстановки обратно квадрату расстояния (тяготение, "
        "гравитация спроса, стягивание к лидеру)"))


def _decay(s, w, p) -> Dict[str, float]:
    k = math.log(2.0) / max(p["half_life"], 1e-6)
    return {"stock": _safe(-k * s["stock"]),
            "stress": _safe(-k * p["also_stress"] * s["stress"])}


register(Primitive(
    name="decay_exponential", fn=_decay,
    params=(ParamSpec("half_life", 10.0, 0.1, 1e5, "за сколько шагов вдвое"),
            ParamSpec("also_stress", 0.0, 0.0, 1.0,
                      "гасить ли заодно накопленную нагрузку")),
    writes=("stock", "stress"), domain="физика",
    doc="экспоненциальный распад запаса (радиоактивность, амортизация, "
        "выгорание лимита, забывание)"))


def _diffuse(s, w, p) -> Dict[str, float]:
    return {"level": _safe(p["rate"] * (w["mean_level"] - s["level"]))}


register(Primitive(
    name="diffuse_to_mean", fn=_diffuse,
    params=(ParamSpec("rate", 0.1, 0.0, 1.0, "доля разрыва за шаг"),),
    writes=("level",), domain="физика",
    doc="выравнивание со средним по популяции (диффузия, теплопередача, "
        "выравнивание цен между филиалами)"))


def _inertia(s, w, p) -> Dict[str, float]:
    return {"level": _safe(s["flow"]),
            "flow": _safe(-p["damping"] * s["flow"])}


register(Primitive(
    name="inertia", fn=_inertia,
    params=(ParamSpec("damping", 0.1, 0.0, 1.0, "трение: сколько скорости "
                                                "теряется за шаг"),),
    writes=("level", "flow"), domain="физика",
    doc="скорость переносится в величину и гасится трением (движение по "
        "инерции, инерция спроса)"))


def _noise_force(s, w, p) -> Dict[str, float]:
    return {"level": _safe(p["sigma"] * s.get("_noise", 0.0))}


register(Primitive(
    name="random_walk", fn=_noise_force,
    params=(ParamSpec("sigma", 0.1, 0.0, 1e4, "размах случайного толчка"),),
    writes=("level",), domain="физика",
    doc="случайный толчок, одинаковый при одном и том же зерне (шум "
        "измерения, броуновское движение, рыночный шум)"))


# ==========================================================================
# Рост, пороги, нагрузка
# ==========================================================================
def _logistic(s, w, p) -> Dict[str, float]:
    cap = max(p["capacity"], 1e-9)
    return {"level": _safe(p["rate"] * s["level"] * (1.0 - s["level"] / cap))}


register(Primitive(
    name="logistic_growth", fn=_logistic,
    params=(ParamSpec("rate", 0.2, -2.0, 2.0, "темп; отрицательный — спад"),
            ParamSpec("capacity", 100.0, 1e-6, 1e12, "потолок насыщения")),
    writes=("level",), domain="общее",
    doc="рост с насыщением (ёмкость рынка, эпидемия, освоение территории)"))


def _revert(s, w, p) -> Dict[str, float]:
    return {"level": _safe(p["rate"] * (p["anchor"] - s["level"]))}


register(Primitive(
    name="mean_reversion", fn=_revert,
    params=(ParamSpec("rate", 0.1, 0.0, 1.0, "скорость возврата"),
            ParamSpec("anchor", 0.0, -1e12, 1e12, "к чему возвращается")),
    writes=("level",), domain="рынок",
    doc="возврат к равновесию (ставка к нейтральной, запас к норме, "
        "цена к себестоимости)"))


def _threshold(s, w, p) -> Dict[str, float]:
    if s["stress"] >= p["threshold"] and s["activation"] < 1.0:
        return {"activation": _safe(p["jump"])}
    return {}


register(Primitive(
    name="threshold_cascade", fn=_threshold,
    params=(ParamSpec("threshold", 1.0, -1e9, 1e9, "порог срабатывания"),
            ParamSpec("jump", 1.0, 0.0, 1.0, "насколько включается разом")),
    writes=("activation",), domain="общее",
    doc="скачок при переходе порога (дефолт, пробой материала, лавина, "
        "срыв поставки)"))


def _absorb(s, w, p) -> Dict[str, float]:
    return {"stress": _safe(p["share"] * w["shock"]
                            - p["relief"] * s["stress"])}


register(Primitive(
    name="shock_absorb", fn=_absorb,
    params=(ParamSpec("share", 0.5, 0.0, 10.0, "какая доля удара доходит"),
            ParamSpec("relief", 0.1, 0.0, 1.0, "сколько нагрузки уходит за шаг")),
    writes=("stress",), domain="общее",
    doc="внешний удар копится нагрузкой и понемногу рассасывается (санкции, "
        "доза облучения, просрочка по портфелю)"))


# ==========================================================================
# Рынок
# ==========================================================================
def _price_response(s, w, p) -> Dict[str, float]:
    ref = max(abs(p["reference"]), 1e-9)
    return {"flow": _safe(-p["elasticity"] * (w["price"] - p["reference"]) / ref
                          * max(s["level"], 0.0))}


register(Primitive(
    name="price_response", fn=_price_response,
    params=(ParamSpec("elasticity", 1.0, -10.0, 10.0,
                      "эластичность: 1 = рост цены на 10% срезает спрос на 10%"),
            ParamSpec("reference", 1.0, 1e-6, 1e12, "привычный уровень цены")),
    writes=("flow",), domain="рынок",
    doc="реакция объёма на цену (спрос, отток вкладчиков, спрос на кредит)"))


def _capacity(s, w, p) -> Dict[str, float]:
    room = max(s["stock"], 0.0) * p["per_unit"]
    if s["flow"] > room:
        return {"flow": _safe(room - s["flow"])}
    return {}


register(Primitive(
    name="capacity_limit", fn=_capacity,
    params=(ParamSpec("per_unit", 1.0, 0.0, 1e6,
                      "сколько потока даёт единица запаса"),),
    writes=("flow",), domain="рынок",
    doc="поток обрезается запасом (ликвидность, мощность цеха, пропускная "
        "способность канала)"))


def _drain(s, w, p) -> Dict[str, float]:
    return {"stock": _safe(-p["cost"] * max(s["activation"], 0.0)
                           - p["fixed"])}


register(Primitive(
    name="budget_drain", fn=_drain,
    params=(ParamSpec("cost", 1.0, 0.0, 1e9, "расход за единицу включённости"),
            ParamSpec("fixed", 0.0, 0.0, 1e9, "постоянный расход за шаг")),
    writes=("stock",), domain="рынок",
    doc="действие тратит запас (себестоимость, топливо, резерв под риск)"))


# ==========================================================================
# Социум
# ==========================================================================
def _imitate(s, w, p) -> Dict[str, float]:
    return {"activation": _safe(p["weight"] * (w["adoption"] - s["activation"]))}


register(Primitive(
    name="imitate_neighbours", fn=_imitate,
    params=(ParamSpec("weight", 0.2, 0.0, 1.0, "сила подражания"),),
    writes=("activation",), domain="социум",
    doc="подтягивание к поведению большинства (мода, паника вкладчиков, "
        "стадное поведение на рынке)"))


def _resist(s, w, p) -> Dict[str, float]:
    return {"activation": _safe(-p["rate"] * s["activation"]
                                * (1.0 - p["loyalty"]))}


register(Primitive(
    name="attrition", fn=_resist,
    params=(ParamSpec("rate", 0.1, 0.0, 1.0, "скорость остывания"),
            ParamSpec("loyalty", 0.0, 0.0, 1.0, "какая доля не уходит никогда")),
    writes=("activation",), domain="социум",
    doc="включённость остывает сама (отток клиентов, забывание рекламы, "
        "спад интереса)"))


def _couple(s, w, p) -> Dict[str, float]:
    return {"flow": _safe(p["gain"] * (w["shock"] - p["neutral"]))}


register(Primitive(
    name="couple_to_shock", fn=_couple,
    params=(ParamSpec("gain", 1.0, -1e4, 1e4, "коэффициент передачи"),
            ParamSpec("neutral", 0.0, -1e9, 1e9, "уровень, считающийся спокойным")),
    writes=("flow",), domain="общее",
    doc="прямая связь внешнего ряда со скоростью (курс, погода, ставка ЦБ, "
        "внешнее поле)"))


# ==========================================================================
# Мост к выученным формулам
# ==========================================================================
#: имя силы, которая считает выученную формулу. Отдельная, потому что
#: содержимое у неё не параметр, а ссылка в базу знаний: подставить сюда текст
#: «от модели» нельзя — только то, что уже выиграло отбор.
LEARNED = "learned"


def learned_names() -> Tuple[str, ...]:
    """Переменные, доступные выученной формуле: состояние плюс обстановка."""
    return STATE_FIELDS + WORLD_FIELDS


def catalog_prompt(domains: Tuple[str, ...] = ()) -> str:
    """Каталог в виде, который уходит модели. Ничего, кроме имён и границ."""
    lines: List[str] = []
    for p in CATALOG.values():
        if domains and p.domain not in domains:
            continue
        lines.append("- " + p.describe())
    return "\n".join(lines)


def names() -> Tuple[str, ...]:
    return tuple(sorted(CATALOG))


__all__ = ["STATE_FIELDS", "WORLD_FIELDS", "FIELD_MEANING", "ParamSpec",
           "Primitive", "CATALOG", "register", "catalog_prompt", "names",
           "LEARNED", "learned_names"]
