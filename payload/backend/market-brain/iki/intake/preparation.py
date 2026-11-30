"""Полный цикл подготовки — интейк-Алгоритмы 1–10.

Поток (продолжение цепочки приёма):

  А1–А7 (цепочка приёма: понимание запроса, база данных А4, машинный массив)
    → А8 (принципы разделения характеристик, индивидуально под пользователя)
    → А9 (создание агентов: тариф пользователя, MVP — 200 000; плюс несколько
          десятков сценариев на базе данных А4)
    → А10 (проверка реалистичности: агенты — против принципов А8, сценарии —
           вопросом к базе А4 «существуют ли такие прогнозы?»).

Всё детерминировано и без LLM.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..analyst.offline import parse_decision
from ..models import AgentProfile
from .a4_search import MaterialBase
from .a8_principles import build_principles
from .a9_generate import agents_count_for, build_scenarios, create_agents
from .a10_realism import check_realism
from .chain import IntakeChain
from .models import (DistributionPrinciples, IntakeResult, RealismReport,
                     ScenarioDraft)


@dataclass
class PreparationResult:
    """Итог Алгоритмов 1–10: данные, принципы, агенты, сценарии, вердикт."""

    intake: IntakeResult
    principles: DistributionPrinciples
    agents: List[AgentProfile]
    scenarios: List[ScenarioDraft]
    realism: RealismReport
    log: List[str] = field(default_factory=list)

    @property
    def approved_scenarios(self) -> List[ScenarioDraft]:
        return [d for d in self.scenarios if d.approved]

    def to_dict(self) -> Dict[str, Any]:
        """Сводка без выгрузки всех агентов (200k профилей — не для JSON)."""
        return {
            "intake": self.intake.to_dict(),
            "principles": self.principles.to_dict(),
            "agents_count": len(self.agents),
            "agents_sample": [a.to_dict() for a in self.agents[:5]],
            "scenarios": [d.to_dict() for d in self.scenarios],
            "realism": self.realism.to_dict(),
            "log": list(self.log),
        }


def run_preparation(geo: str, decision_text: str,
                    user_inputs: Optional[Dict[str, Any]] = None,
                    tier: Optional[str] = None,
                    n_agents: Optional[int] = None,
                    seed: int = 0,
                    provider=None,
                    product_ref: str = "") -> PreparationResult:
    """Прогнать Алгоритмы 1–10 и вернуть готовый набор для чёрных ящиков."""
    user_inputs = user_inputs or {}
    log: List[str] = []

    # -- А1–А7: цепочка приёма + база данных Алгоритма 4 (с нуля из сети) --
    intake = IntakeChain(provider=provider).run(geo, decision_text, user_inputs,
                                                product_ref=product_ref)
    log.extend(intake.log)
    base = MaterialBase(facts=intake.facts, materials=intake.materials)

    # -- А8: принципы разделения характеристик ---------------------------
    principles = build_principles(intake.machine_input, intake.task)
    log.append(f"А8: {len(principles.rules)} принципов; индекс доходов "
               f"{principles.income_index}, сдвиг риска "
               f"{principles.risk_shift:+}, оптимизм "
               f"{principles.business_scale}")

    # -- А9: создание агентов (тариф; MVP — 200 000) и сценариев ---------
    n = n_agents or agents_count_for(tier)
    agents = create_agents(principles, n, seed)
    log.append(f"А9: создано агентов {len(agents)} "
               f"({'тариф ' + tier if tier else 'MVP-объём'})")

    base_scenario = parse_decision(decision_text, intake.task.product_ref,
                                   user_inputs)
    scenarios = build_scenarios(intake.task, intake.machine_input, base,
                                base_scenario)
    log.append(f"А9: сценариев для чёрного ящика — {len(scenarios)}")

    # -- А10: проверка реалистичности -------------------------------------
    realism = check_realism(agents, principles, scenarios, base)
    log.append(f"А10: агенты {'ок' if realism.agents_ok else 'с замечаниями'}; "
               f"сценарии: одобрено {realism.approved_scenarios}, "
               f"отклонено {realism.rejected_scenarios}")

    return PreparationResult(
        intake=intake, principles=principles, agents=agents,
        scenarios=scenarios, realism=realism, log=log,
    )
