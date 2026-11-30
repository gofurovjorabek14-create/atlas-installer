# -*- coding: utf-8 -*-
"""Символьный контур: модель предлагает формулы, движок их отбирает.

Пробел в логике — обычное состояние любой модели мира: две величины связаны, а
чем именно — не записано нигде. До сих пор такой пробел закрывал человек, и
потолок платформы был равен числу зависимостей, которые её авторы успели
выписать руками. Здесь потолок снимается: форму зависимости предлагает языковая
модель, а правду устанавливает счёт.

Порядок, который нельзя переставить:

1. :mod:`~iki.symbolic.proposer` — модель видит ИМЕНА величин и их диапазоны,
   но ни одной строки данных, и возвращает форму со свободными коэффициентами;
2. :mod:`~iki.symbolic.grammar` — текст разбирается в дерево и проверяется по
   белому списку; проверенное дерево компилируется в функцию Python;
3. :mod:`~iki.symbolic.fitting` — числа подбираются движком на ОБУЧАЮЩЕЙ части;
4. :mod:`~iki.symbolic.arena` — формула судится на отложенной части, которой не
   видела, плюс проверки на устойчивость и поведение за диапазоном;
5. :mod:`~iki.symbolic.knowledge` — выжившее ложится в журнал с лестницей
   уверенности; промоцию даёт только повторный выигрыш на других выборках;
6. :mod:`~iki.symbolic.search` — всё это кругами, с возвратом ПРИЧИНЫ поражения
   обратно модели.

Инвариант, ради которого пакет вообще можно впустить в платформу: **ничего из
сгенерированного не исполняется как код**. Исполняется только выражение,
собранное из разрешённых узлов, — и только оно.

Второй инвариант: **без модели всё работает**. Круг стандартных форм идёт
всегда и первым; модель обязана его побить, иначе её вклад равен нулю и это
видно в журнале прогона.
"""

from .arena import Arena, Dataset, Verdict
from .fitting import fit_constants
from .grammar import (FormulaError, SafeFormula, Unstable, allowed_functions,
                      compile_formula)
from .knowledge import FormulaStore, LearnedFormula
from .proposer import Gap, ProposalSet, propose, standard_forms
from .search import SearchResult, evolve

__all__ = [
    "SafeFormula", "compile_formula", "allowed_functions",
    "FormulaError", "Unstable",
    "Dataset", "Arena", "Verdict", "fit_constants",
    "Gap", "ProposalSet", "propose", "standard_forms",
    "FormulaStore", "LearnedFormula",
    "evolve", "SearchResult",
]
