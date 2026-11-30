"""Опрос внутри Чёрного ящика №1 — алгоритм-опросник с социальным влиянием.

Как устроен опрос:

1. **Вопрос.** Опросник формулирует один вопрос для всей выборки из сценария
   («Примете ли вы условия: …?») — правило одного вопроса, ТЗ 5.1.
2. **Первичные ответы.** Каждый агент отвечает «да/нет» через детерминированный
   движок (без LLM) — это его личное мнение до разговоров с окружением.
3. **Волны влияния.** Агенты связаны социальным графом (работа, окружение,
   соцсети — ``social.py``). В каждой волне агент «узнаёт» ответы своих
   связей: перевес мнений окружения добавляет к его индексу полезности
   социальное слагаемое, взвешенное личной внушаемостью (молодость и
   осторожность повышают конформность). Кто-то передумывает — как в жизни.
4. **Причина у каждого.** После финальной волны опросник «спрашивает» каждого
   агента, почему он ответил так: причина — крупнейшее слагаемое его решения;
   у передумавших — «влияние окружения» с фиксацией исходного ответа.
5. **Видимый процесс.** Весь ход опроса протоколируется: вопрос, статистика
   сети, динамика «да» по волнам, кто и почему передумал, распределение
   причин, поимённые записи по выборке агентов (``SurveyResult.protocol``).

Детерминировано и без LLM; волны считаются векторно при наличии numpy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..models import AgentProfile, Decision, ProductSpec, Scenario
from .engine import decide_many, sigmoid
from .social import SocialGraph, build_graph

#: слагаемое влияния окружения в терминах индекса полезности V.
#: Откалибровано к типичному |V| ≈ 0.1–0.5 и норме конформности Аша
#: (под давлением единогласного окружения уступает ~треть колеблющихся):
#: максимум влияния (0.22 × внушаемость ≤0.8 × затухание ≤1) ≈ 0.18.
SOCIAL_WEIGHT = 0.22
#: волн влияния по умолчанию (0 — чистый опрос без социальной динамики)
INFLUENCE_ROUNDS = 2
#: порог убеждённости: агентов с |V| выше этого окружение не переубеждает,
#: ниже — влияние линейно затухает с ростом |V| (двигаются колеблющиеся,
#: а не убеждённые — иначе меньшинство нереалистично схлопывается в ноль)
CONVICTION_CAP = 1.2


@dataclass
class SurveyWave:
    """Одна волна влияния — видимая динамика опроса."""

    round: int
    yes_rate: float
    flipped: int           # сколько агентов передумало в эту волну
    flipped_to_yes: int
    flipped_to_no: int


@dataclass
class SurveyRecord:
    """Поимённая запись протокола: вопрос → ответ → причина."""

    agent_index: int
    profile: Dict[str, Any]
    answer: str            # «да» | «нет»
    reason: str            # ответ агента на вопрос «почему?»
    confidence: float
    changed_mind: bool     # передумал под влиянием окружения
    initial_answer: str    # ответ до волн влияния


@dataclass
class SurveyResult:
    """Итог опроса ЧЯ№1: решения + видимый протокол процесса."""

    question: str
    decisions: List[Decision]          # финальные решения (вход Алгоритма 2)
    waves: List[SurveyWave] = field(default_factory=list)
    network_stats: Dict[str, Any] = field(default_factory=dict)
    reason_counts: Dict[str, int] = field(default_factory=dict)
    flipped_total: int = 0
    records_sample: List[SurveyRecord] = field(default_factory=list)

    @property
    def yes_rate(self) -> float:
        if not self.decisions:
            return 0.0
        return sum(d.decision for d in self.decisions) / len(self.decisions)

    def protocol(self) -> Dict[str, Any]:
        """Машиночитаемый протокол опроса (для трассы/отчёта/визуализации)."""
        return {
            "question": self.question,
            "network": dict(self.network_stats),
            "waves": [vars(w) for w in self.waves],
            "yes_rate": round(self.yes_rate, 4),
            "flipped_total": self.flipped_total,
            "reasons": dict(self.reason_counts),
            "sample": [vars(r) for r in self.records_sample],
        }


def _susceptibility(agent: AgentProfile) -> float:
    """Внушаемость агента: молодость и осторожность повышают конформность,
    зрелый возраст — понижает."""
    s = 0.25 + 0.35 * agent.risk_aversion
    if agent.age < 30:
        s += 0.15
    elif agent.age >= 55:
        s -= 0.05
    return min(max(s, 0.1), 0.8)


def _waves(graph: SocialGraph, dec: List[int], V0: List[float],
           susc: List[float], rounds: int,
           waves_out: List[SurveyWave]) -> Tuple[List[int], List[float]]:
    """Волны влияния: возвращает (финальные ответы, социальные слагаемые).

    Каждая волна — синхронное обновление: все агенты одновременно смотрят
    на ответы связей прошлой волны (модель Джакоби, детерминирована).
    """
    n = len(dec)
    try:
        import numpy as np
    except ImportError:
        np = None

    if np is not None:  # векторный путь
        src = np.asarray(graph.src, dtype=np.int64)
        dst = np.asarray(graph.dst, dtype=np.int64)
        w = np.asarray(graph.weight)
        den = np.zeros(n)
        np.add.at(den, src, w)
        dec_a = np.asarray(dec, dtype=np.int64)
        V0_a = np.asarray(V0)
        susc_a = np.asarray(susc)
        # затухание по убеждённости: сильное собственное мнение не двигается
        atten = np.clip(1.0 - np.abs(V0_a) / CONVICTION_CAP, 0.0, 1.0)
        social_a = np.zeros(n)
        for r in range(1, rounds + 1):
            num = np.zeros(n)
            np.add.at(num, src, w * dec_a[dst])
            p_yes = np.divide(num, den, out=np.full(n, 0.5), where=den > 0)
            social_a = np.where(den > 0,
                                SOCIAL_WEIGHT * susc_a * atten
                                * (2.0 * p_yes - 1.0),
                                0.0)
            new_dec = (V0_a + social_a >= 0).astype(np.int64)
            changed = new_dec != dec_a
            waves_out.append(SurveyWave(
                round=r,
                yes_rate=round(float(new_dec.mean()), 4),
                flipped=int(changed.sum()),
                flipped_to_yes=int((changed & (new_dec == 1)).sum()),
                flipped_to_no=int((changed & (new_dec == 0)).sum()),
            ))
            dec_a = new_dec
        return dec_a.tolist(), social_a.tolist()

    # чистый Python (эталон/резерв)
    social = [0.0] * n
    den = [0.0] * n
    atten = [min(max(1.0 - abs(v) / CONVICTION_CAP, 0.0), 1.0) for v in V0]
    for e in range(len(graph.src)):
        den[graph.src[e]] += graph.weight[e]
    for r in range(1, rounds + 1):
        num = [0.0] * n
        for e in range(len(graph.src)):
            num[graph.src[e]] += graph.weight[e] * dec[graph.dst[e]]
        new_dec = list(dec)
        flips = to_yes = to_no = 0
        for i in range(n):
            if den[i] <= 0:
                social[i] = 0.0
                continue
            p_yes = num[i] / den[i]
            social[i] = (SOCIAL_WEIGHT * susc[i] * atten[i]
                         * (2.0 * p_yes - 1.0))
            nd = 1 if V0[i] + social[i] >= 0 else 0
            if nd != dec[i]:
                flips += 1
                to_yes += nd == 1
                to_no += nd == 0
            new_dec[i] = nd
        waves_out.append(SurveyWave(
            round=r, yes_rate=round(sum(new_dec) / n, 4),
            flipped=flips, flipped_to_yes=to_yes, flipped_to_no=to_no))
        dec = new_dec
    return dec, social


def run_survey(agents: Sequence[AgentProfile], scenario: Scenario,
               product: ProductSpec,
               income_ref_map: Optional[Dict[str, float]] = None,
               seed: int = 0,
               rounds: int = INFLUENCE_ROUNDS,
               graph: Optional[SocialGraph] = None,
               sample_size: int = 12) -> SurveyResult:
    """Провести опрос: вопрос → личные ответы → волны влияния → причины."""
    agents = list(agents)
    n = len(agents)
    question = (f"Примете ли вы условия: "
                f"{scenario.description or 'предлагаемое изменение'}?")

    # первичные ответы — личное мнение каждого агента (движок, без LLM)
    base = decide_many(agents, scenario, product, income_ref_map)
    result = SurveyResult(question=question, decisions=list(base))
    if n == 0:
        return result

    dec = [d.decision for d in base]
    V0 = [d.V for d in base]
    result.waves.append(SurveyWave(round=0, yes_rate=round(sum(dec) / n, 4),
                                   flipped=0, flipped_to_yes=0,
                                   flipped_to_no=0))

    social = [0.0] * n
    if rounds > 0:
        if graph is None:
            graph = build_graph(agents, seed)
        result.network_stats = dict(graph.stats)
        susc = [_susceptibility(a) for a in agents]
        dec, social = _waves(graph, dec, V0, susc, rounds, result.waves)

    # финальные решения + причина у каждого агента
    final: List[Decision] = []
    flipped_total = 0
    reason_counts: Dict[str, int] = {}
    for i, d in enumerate(base):
        v_final = V0[i] + social[i]
        if dec[i] != d.decision:
            flipped_total += 1
            contrib = dict(d.contrib)
            contrib["social"] = round(social[i], 4)
            reason = ("влияние окружения (передумал: коллеги/знакомые "
                      "ответили иначе)")
            final.append(Decision(
                decision=dec[i],
                confidence=round(sigmoid(abs(v_final)), 3),
                key_factor=reason, key_term="social",
                V=round(v_final, 4), contrib=contrib,
            ))
        else:
            if social[i]:
                d = Decision(decision=d.decision, confidence=d.confidence,
                             key_factor=d.key_factor, key_term=d.key_term,
                             V=round(v_final, 4),
                             contrib={**d.contrib,
                                      "social": round(social[i], 4)})
            reason = d.key_factor
            final.append(d)
        reason_counts[reason] = reason_counts.get(reason, 0) + 1

    result.decisions = final
    result.flipped_total = flipped_total
    result.reason_counts = dict(sorted(reason_counts.items(),
                                       key=lambda kv: -kv[1]))

    # поимённая выборка протокола: и передумавшие, и устоявшие
    changed_idx = [i for i in range(n)
                   if final[i].key_term == "social"][:sample_size // 2]
    stable_idx = [i for i in range(n) if final[i].key_term != "social"]
    picked = changed_idx + stable_idx[:sample_size - len(changed_idx)]
    for i in picked[:sample_size]:
        a, d = agents[i], final[i]
        result.records_sample.append(SurveyRecord(
            agent_index=i,
            profile={"age": a.age, "region": a.region,
                     "profession": a.profession, "income": a.income,
                     "religion": a.religion, "children": a.children},
            answer="да" if d.decision else "нет",
            reason=d.key_factor,
            confidence=d.confidence,
            changed_mind=(d.key_term == "social"),
            initial_answer="да" if base[i].decision else "нет",
        ))
    return result
