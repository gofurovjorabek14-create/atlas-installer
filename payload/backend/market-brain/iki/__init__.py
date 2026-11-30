"""Iki — многодоменный движок анализа и принятия решений, не только финансовый.

Вопрос любой сложности разбирается оркестратором (:mod:`iki.orchestrator`):
декомпозиция на аспекты → маршрутизация каждого в подходящую возможность →
прогон сценариев → синтез с явной честной уверенностью. Возможности, на которые
маршрутизирует оркестратор:

* экономика/рынок — агентная модель (:mod:`iki.agents`): не только люди, а
  фирмы/домохозяйства/фонды/организации; детерминированный движок принятия
  решения на одного агента — :mod:`iki.engine`;
* финансовая разведка — граф транзакций, детекция AML-типологий (:mod:`iki.finint`);
* правопорядок/госбезопасность — линк-анализ связей (:mod:`iki.linkgraph`),
  госзакупки/коррупция (:mod:`iki.integrity`), единый мандатный контур
  (:mod:`iki.metatron`), разведка по открытым источникам (:mod:`iki.osint`);
* здравоохранение — прогноз спроса и распределение ресурсов на агрегатах
  регионов (:mod:`iki.response`);
* промышленность/логистика — предиктивное обслуживание, устойчивость цепочек
  поставок (:mod:`iki.industry`);
* безопасная маршрутизация/эвакуация гражданских (:mod:`iki.routing`);
* причинный анализ — атрибуция вкладов + causal discovery (:mod:`iki.causal`);
* общая кинетическая онтология — объекты/связи/действия любого домена
  (:mod:`iki.ontology`);
* суверенный контур — точка подключения будущих закрытых гос-данных, любого
  домена (:mod:`iki.sovereign`).

Инвариант честности: каждый под-результат помечен, КАК он получен (реальный
расчёт / стилизованная симуляция / рассуждение / данные) и с какой уверенностью
— стилизованное никогда не выдаётся за факт о будущем, особенно государству.

Публичный API:

    from iki.orchestrator import orchestrate       # универсальный вход "любой вопрос"
    from iki import Pipeline, run_analysis         # экономический движок отдельно
    from iki.engine.engine import decide_agent
    from iki.population.library import PopulationLibrary

См. README.md и ARCHITECTURE.md.
"""

from .models import (
    AgentProfile, Scenario, ProductSpec, Decision, Aggregate, Hypothesis,
    Report, QCVerdict, RunContext,
)
from .pipeline import Pipeline, run_analysis

__version__ = "0.1.0"

__all__ = [
    "AgentProfile", "Scenario", "ProductSpec", "Decision", "Aggregate",
    "Hypothesis", "Report", "QCVerdict", "RunContext",
    "Pipeline", "run_analysis", "__version__",
]
