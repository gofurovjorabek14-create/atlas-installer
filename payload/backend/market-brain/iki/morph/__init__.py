# -*- coding: utf-8 -*-
"""Агент перестаёт быть человеком: динамическая сборка сущности под вопрос.

Раньше агент был зашит в код — «средний житель Бухары» с фиксированными
атрибутами и одной формулой поведения. Потолок такой модели равен фантазии тех,
кто её писал: вопрос про физику, про поток заявок или про поведение конкурента
в неё просто не помещался.

Здесь потолок снят одним ходом: состояние агента выражено в семи НЕЙТРАЛЬНЫХ
полях (:mod:`~iki.morph.catalog`), а его природа — это набор сил над этими
полями. Гравитация, распад вещества, диффузия, порог срыва, подражание,
эластичность спроса — всё это уже написано и покрыто тестами. Модель ничего не
изобретает; она **выбирает и настраивает**: какие силы приложить к этой
сущности, с какими коэффициентами и чего сущность добивается.

Что здесь есть:

* :mod:`~iki.morph.catalog` — закрытый каталог сил и словарь полей;
* :mod:`~iki.morph.spec` — план прогона и его проверка, с явным списком правок;
* :mod:`~iki.morph.builder` — сборка плана: заготовка → модель → своя эвристика;
* :mod:`~iki.morph.world` — детерминированный прогон;
* :mod:`~iki.morph.heuristics` — то, чем платформа обходится без модели.

Граница та же, что во всём контуре: модель не пишет код и не считает. Неверный
выбор силы даёт неверную симуляцию, которую видно по расхождению с фактом, —
а не произвольный код внутри платформы.
"""

from .builder import default_plan, morph, plan_from_dict
from .catalog import (CATALOG, FIELD_MEANING, STATE_FIELDS, WORLD_FIELDS,
                      Primitive, catalog_prompt)
from .heuristics import Heuristic, HeuristicStore, keywords
from .spec import (MorphPlan, AgentSpec, RuleRef, WorldSpec, OBJECTIVES,
                   validate_plan)
from .world import Trace, World, simulate

__all__ = [
    "morph", "default_plan", "plan_from_dict",
    "MorphPlan", "AgentSpec", "RuleRef", "WorldSpec", "validate_plan",
    "OBJECTIVES", "CATALOG", "Primitive", "catalog_prompt",
    "STATE_FIELDS", "WORLD_FIELDS", "FIELD_MEANING",
    "World", "Trace", "simulate",
    "HeuristicStore", "Heuristic", "keywords",
]
