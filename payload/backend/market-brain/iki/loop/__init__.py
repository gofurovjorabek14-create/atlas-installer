# -*- coding: utf-8 -*-
"""Сквозной контур и бутстрап-обучение.

:mod:`~iki.loop.circuit` проводит вопрос через все семь шагов — от разбора
интента до оценки прогноза, — помечая на каждом, кто его сделал: модель или
движок. :mod:`~iki.loop.bootstrap` забирает у прогона всё, что может пережить
модель: заготовку сборки мира, выигравшую формулу и ребро причинного графа.

Смысл связки одной фразой: **модель нужна ровно до тех пор, пока автономия не
дорастёт до единицы**. Метрика :meth:`iki.loop.bootstrap.Trainer.autonomy`
показывает это числом, а не ощущением, — и если она не растёт, значит модель
работает костылём, а не наставником, и это надо чинить, а не праздновать.
"""

from .bootstrap import Applied, Directive, Trainer
from .circuit import Circuit, Intent, Reading, RunResult, Score, Stage, run

__all__ = ["Circuit", "RunResult", "Stage", "Intent", "Reading", "Score",
           "run", "Trainer", "Applied", "Directive"]
