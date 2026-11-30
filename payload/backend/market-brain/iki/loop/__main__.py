# -*- coding: utf-8 -*-
"""Прогнать вопрос через контур из командной строки.

    python -m iki.loop "выдача падает, что делать?"
    python -m iki.loop --json "выдача падает?"      # весь прогон целиком
    python -m iki.loop --no-model "..."             # заведомо без модели

Нужно ровно для одного: увидеть своими глазами, что и кем сделано на каждом
шаге. Отчёт, в котором не видно, где считал движок, а где говорила модель,
приходится принимать на веру целиком.
"""

from __future__ import annotations

import json
import sys
from typing import List, Optional


def _run(argv: List[str]) -> int:
    as_json = "--json" in argv
    no_model = "--no-model" in argv
    rest = [a for a in argv if not a.startswith("--")]
    if not rest:
        print(__doc__)
        return 2
    question = " ".join(rest)

    from .. import config
    if not config.morph_default():
        # Флаг сообщает не «можно ли считать», а «включён ли контур в продукте».
        # Пока он выключен, прогон работает отдельно и ничего не меняет в
        # ответе, который видит клиент, — и об этом надо сказать вслух, иначе
        # легко решить, что платформа уже отвечает так.
        print("[IKI_MORPH выключен: контур работает отдельно и в ответ "
              "клиенту пока не входит]\n")

    session = None
    if not no_model:
        from ..llm.session import Budget, LocalSession
        session = LocalSession(budget=Budget(max_calls=8, max_seconds=120))
        if not session.available:
            print(f"[модель не найдена: {session.why_absent()} — "
                  f"контур идёт на своих силах]\n")

    from .circuit import Circuit
    result = Circuit(session=session).run(question)

    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=1))
        return 0

    trace = result.trace
    print(f"Вопрос: {question}\n")
    print(f"Цель, как её понял разбор: {result.intent.goal} "
          f"(разобрал: {result.intent.by})")
    if result.plan is not None:
        print(f"Мир собрал: {result.plan.by}; видов агентов: "
              f"{len(result.plan.agents)}, особей: {result.plan.population()}")
        for a in result.plan.agents:
            print(f"  — {a.label}: {', '.join(r.primitive for r in a.rules)}"
                  f" | цель: {a.objective}")
        for w in result.plan.warnings:
            print(f"  ! {w}")
    if trace is not None:
        print(f"\nПрогон: {trace.direction()}, изменение "
              f"{trace.change() * 100:+.1f}%, устойчиво: {trace.stable}")
        for e in trace.events:
            print(f"  · {e}")
    if result.law.get("найдено"):
        print(f"\nЗакон прогона: {result.law['формула']}")
        print(f"  снято ошибки: {result.law['снято ошибки']}, "
              f"уровень: {result.law['уровень']}")
    if result.reading.text:
        print(f"\nПрочтение ({result.reading.by}):\n{result.reading.text}")
    print(f"\nОценка: {result.score.note}")
    print("\nШаги:")
    for s in result.stages:
        print(f"  {s.name:<16} {s.by:<8} {s.seconds:>6.2f} с  {s.note}")
    if result.spent:
        print(f"\nЗатраты модели: {result.spent.get('calls', 0)} обращений, "
              f"{result.spent.get('seconds', 0)} с")
    print(f"\n{result.note}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    return _run(list(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
