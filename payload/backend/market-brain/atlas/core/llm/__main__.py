# -*- coding: utf-8 -*-
"""Демонстрационный прогон контура на одном симуляционном такте.

    python -m atlas.core.llm

Показывает весь путь: такт движка → цепочки FFC → федеративный пакет →
мониторинг. Работает на ЛЮБОМ узле: есть модель — разбор делает Qwen, нет —
детерминированная ветка, и в выводе честно видно, кто отвечал.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import List

from .engine import make_engine
from .federated_sync import FederatedLogSink
from .orchestrator import SimulationOrchestrator
from .schemas import AgentState, SimulationStep


def _demo_steps() -> List[SimulationStep]:
    """Такт условной симуляции: три агента, у двоих заметные отклонения."""
    return [
        SimulationStep(
            agent=AgentState(agent_id="branch-01", kind="филиал_мфо", step=7,
                             labels={"продукт": "микрозаём", "канал": "офис"}),
            forecast={"выдача": 100.0, "просрочка": 4.0, "остаток": 250.0},
            fact={"выдача": 76.5, "просрочка": 6.1, "остаток": 249.0}),
        SimulationStep(
            agent=AgentState(agent_id="branch-02", kind="филиал_мфо", step=7,
                             labels={"продукт": "микрозаём", "канал": "онлайн"}),
            forecast={"выдача": 80.0, "просрочка": 3.0},
            fact={"выдача": 61.0, "просрочка": 3.1}),
        SimulationStep(   # спокойный агент: отклонения в шуме, модель не зовётся
            agent=AgentState(agent_id="branch-03", kind="филиал_мфо", step=7),
            forecast={"выдача": 50.0}, fact={"выдача": 50.4}),
    ]


async def main() -> int:
    engine = make_engine()
    sink = FederatedLogSink(node_id="демо-узел", salt="демо-соль-установки")
    orch = SimulationOrchestrator(engine=engine, sink=sink)

    print(f"Движок узла: {type(engine).__name__}")

    # ── роль 1: свободный текст → переменные движка ──────────────────────
    report = ("Из отчёта филиала: просрочка по портфелю выросла до 11%, "
              "средний чек 1 200 000 сум, жалоб на оформление стало больше.")
    state, extract = await orch.ingest_text(
        report, agent_id="branch-01", kind="филиал_мфо", step=7,
        hint="микрофинансирование")
    print(f"\n[1] Текст → переменные: {state.metrics or 'ничего не извлечено'}")
    if extract.unresolved:
        print(f"    не подтвердилось: {'; '.join(extract.unresolved[:3])}")
    print(f"    {extract.note}")

    steps = _demo_steps()
    chains = await orch.run_simulation_step(steps)

    print(f"\n[2] Цепочек FFC за такт: {len(chains)}")
    for c in chains:
        print(f"  [{c.agent_kind}] {c.metric}: прогноз {c.forecast:g}, "
              f"факт {c.fact:g} ({c.deviation * 100:+.1f}%)")
        print(f"    механизм: {c.mechanism} | уверенность: {c.confidence:.2f}")
        print(f"    причина: {c.cause}")
        if c.uncertainty_note:
            print(f"    неопределённость: {c.uncertainty_note}")

    # ── роль 4: гипотезы там, где движок увидел тупик ────────────────────
    worst = max(steps, key=lambda s: max((abs(d) for d in s.deviations().values()),
                                         default=0.0))
    heur = await orch.propose_heuristics(worst, context="микрофинансирование")
    print(f"\n[4] Гипотезы поведения: {len(heur.proposals)}")
    for p in heur.proposals:
        print(f"    {p.rule}({', '.join(f'{k}={v:g}' for k, v in p.params.items())})"
              f" — {p.rationale}")
    if not heur.proposals:
        print(f"    {heur.note}")

    # ── роль 5: управленческое резюме ────────────────────────────────────
    brief = await orch.executive_brief(question="Почему просела выдача?")
    print(f"\n[5] Резюме ({brief.authored_by}): {brief.headline}")
    for name, items in (("риски", brief.risks), ("действия", brief.actions),
                        ("следить", brief.watch)):
        if items:
            print(f"    {name}: " + "; ".join(items))
    if brief.uncertainty:
        print(f"    неопределённость: {brief.uncertainty}")

    # ── роль 3: федеративный пакет ───────────────────────────────────────
    try:
        packet = orch.flush_epoch("демо-эпоха")
    except Exception as e:              # PrivacyViolation обязан быть громким
        print(f"\n[3] ФЕДЕРАТИВНЫЙ ПАКЕТ ЗАБЛОКИРОВАН: {e}")
        return 1
    if packet:
        print(f"\n[3] Федеративный пакет ({len(packet)} байт):")
        print(json.dumps(json.loads(packet), ensure_ascii=False, indent=1))
    else:
        print("\n[3] Федеративный пакет: копить было нечего "
              "(механизмы неизвестны — узлу без модели нечего рассказать центру)")

    print("\nМониторинг узла:")
    print(json.dumps(orch.monitoring_snapshot(), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
