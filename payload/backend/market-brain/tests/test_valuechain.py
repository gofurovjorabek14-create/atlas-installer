# -*- coding: utf-8 -*-
"""Причинный граф цепочки стоимости: перенос издержек и эластичность.

Задача контура — не найти связь, а ОТЛИЧИТЬ перенос издержек от совпадения.
Поэтому проверок на отказ здесь больше, чем на находку: связь между двумя
растущими рядами найдётся всегда, и ценность даёт только то, что отсекается.

Четыре отсекателя проверяются по одному: направление цепочки, знак срока,
поправка на перебор сдвигов и объяснение прямой связи цепочкой через
посредника.
"""

from __future__ import annotations

import math
import random

import pytest

from iki import valuechain as vc
from iki.valuechain import elasticity, graph, passthrough, proposer, stages


def _chain(n=48, lag=3, coef=0.5, noise=0.0, seed=5):
    """Ряд сырья и ряд изделия, где перенос ПОДЛОЖЕН: срок lag, доля coef."""
    random.seed(seed)
    raw = [100.0]
    for i in range(1, n + lag + 2):
        raw.append(raw[-1] * (1.0 + math.sin(i / 3.0) * 0.05))
    cause = raw[:n]
    effect = [100.0]
    for i in range(1, n):
        j = i - lag
        drive = ((cause[j] - cause[j - 1]) / cause[j - 1]) if j >= 1 else 0.0
        bump = random.gauss(0, noise) if noise else 0.0
        effect.append(effect[-1] * (1.0 + coef * drive + bump))
    return cause, effect


# ─────────────────────────────── переделы и направление
def test_the_chain_flows_one_way_only():
    assert stages.is_downstream(stages.EXTRACTION, stages.RETAIL)
    assert not stages.is_downstream(stages.RETAIL, stages.EXTRACTION)


def test_a_link_inside_one_stage_is_not_a_transfer():
    """Внутри передела это либо один показатель под двумя именами, либо
    общий драйвер. Ни то, ни другое на цену изделия перекладывать нельзя."""
    assert not stages.is_downstream(stages.PROCESSING, stages.PROCESSING)


def test_distance_and_path_follow_the_order():
    assert stages.distance(stages.EXTRACTION, stages.MANUFACTURING) == 3
    assert stages.distance(stages.RETAIL, stages.EXTRACTION) is None
    assert stages.path(stages.LOGISTICS, stages.MANUFACTURING) == [
        stages.LOGISTICS, stages.PROCESSING, stages.MANUFACTURING]


# ─────────────────────────────── отсекатель 1: против течения
def test_an_upstream_link_is_refused_before_any_statistics():
    """Цена станка не поднимает стоимость руды, какой бы ни была корреляция.

    Отвергается ДО измерения: это знание предметной области, которого у чисел
    нет, и никакая сила связи его не отменяет.
    """
    cause, effect = _chain()
    p = passthrough.measure_edge(effect, cause, cause="полка", effect="руда",
                                 cause_stage=stages.RETAIL,
                                 effect_stage=stages.EXTRACTION)
    assert p.verdict == "против течения"
    assert p.lag_steps is None and p.coefficient is None


# ─────────────────────────────── отсекатель 2: знак срока
def test_an_effect_moving_first_is_not_a_transfer():
    """Издержки идут вперёд во времени.

    Если «следствие» шевельнулось раньше, это общий драйвер или обратная
    причинность — но не перенос.
    """
    cause, effect = _chain(lag=3)
    # меняем местами роли, сохраняя допустимое направление переделов
    p = passthrough.measure_edge(effect, cause, cause="прокат", effect="станок",
                                 cause_stage=stages.PROCESSING,
                                 effect_stage=stages.MANUFACTURING)
    assert p.verdict != "измерено"


# ─────────────────────────────── измерение срока и доли
def test_a_planted_transfer_is_measured_with_its_lag_and_share():
    """Подложенный перенос обязан находиться с верным сроком и долей."""
    cause, effect = _chain(lag=3, coef=0.5)
    p = passthrough.measure_edge(cause, effect, cause="руда", effect="прокат",
                                 cause_stage=stages.EXTRACTION,
                                 effect_stage=stages.PROCESSING)
    assert p.verdict == "измерено", p.note
    assert p.lag_steps == 3
    assert p.coefficient == pytest.approx(0.5, abs=0.12)
    assert p.usable


def test_a_negative_coefficient_is_flagged_not_published():
    """Подорожание сырья, снижающее цену изделия, — признак, что ряды не те."""
    cause, effect = _chain(lag=2, coef=-0.6)
    p = passthrough.measure_edge(cause, effect, cause="руда", effect="прокат",
                                 cause_stage=stages.EXTRACTION,
                                 effect_stage=stages.PROCESSING)
    assert p.verdict in ("подозрительно", "не подтвердилось")
    assert not p.usable


def test_noise_does_not_become_a_transfer():
    """Отсекатель 3: поправка на перебор сдвигов уже внутри измерения."""
    random.seed(11)
    cause = [100.0 + random.gauss(0, 5) for _ in range(48)]
    effect = [100.0 + random.gauss(0, 5) for _ in range(48)]
    p = passthrough.measure_edge(cause, effect, cause="руда", effect="прокат",
                                 cause_stage=stages.EXTRACTION,
                                 effect_stage=stages.PROCESSING)
    assert not p.usable


def test_too_few_points_produce_no_coefficient():
    cause, effect = _chain(n=10, lag=2)
    p = passthrough.measure_edge(cause, effect, cause="руда", effect="прокат",
                                 cause_stage=stages.EXTRACTION,
                                 effect_stage=stages.PROCESSING)
    assert p.coefficient is None


# ─────────────────────────────── отсекатель 4: объяснение через посредника
def test_a_direct_link_matching_the_chain_is_named_as_such():
    """Прямая связь, совпадающая с цепочкой через посредника, — тот же перенос.

    Оставить оба ребра значит удвоить эффект при каскаде.
    """
    a = passthrough.Passthrough(cause="руда", effect="прокат", lag_steps=2,
                                coefficient=0.5, verdict="измерено")
    b = passthrough.Passthrough(cause="прокат", effect="станок", lag_steps=3,
                                coefficient=0.4, verdict="измерено")
    direct = passthrough.Passthrough(cause="руда", effect="станок",
                                     lag_steps=5, coefficient=0.2,
                                     verdict="измерено")
    said = passthrough.explained_by_path(direct, [a, b])
    assert said and "тот же перенос" in said


def test_a_direct_link_carrying_its_own_is_kept():
    a = passthrough.Passthrough(cause="руда", effect="прокат", lag_steps=2,
                                coefficient=0.5, verdict="измерено")
    b = passthrough.Passthrough(cause="прокат", effect="станок", lag_steps=3,
                                coefficient=0.4, verdict="измерено")
    direct = passthrough.Passthrough(cause="руда", effect="станок",
                                     lag_steps=1, coefficient=0.9,
                                     verdict="измерено")
    assert passthrough.explained_by_path(direct, [a, b]) is None


# ─────────────────────────────── граф и каскад
def _graph():
    g = graph.ValueChain()
    g.add_node("руда", stages.EXTRACTION)
    g.add_node("прокат", stages.PROCESSING)
    g.add_node("станок", stages.MANUFACTURING)
    g.add_node("полка", stages.RETAIL)
    for c, e, lag, coef in (("руда", "прокат", 2, 0.5),
                            ("прокат", "станок", 3, 0.4),
                            ("станок", "полка", 1, 0.8)):
        g.add_edge(passthrough.Passthrough(cause=c, effect=e, lag_steps=lag,
                                           coefficient=coef,
                                           verdict="измерено"))
    return g


def test_only_measured_edges_enter_the_graph():
    """Ребро, не подтверждённое на данных, дало бы точное число про мир,
    которого нет."""
    g = _graph()
    bad = passthrough.Passthrough(cause="руда", effect="полка",
                                  verdict="не подтвердилось")
    assert g.add_edge(bad) is False
    assert len(g.edges) == 3 and len(g.rejected) == 1


def test_rejected_edges_are_kept_as_knowledge():
    """«Проверили и не нашли» — это знание; потеряв его, проверим снова."""
    g = _graph()
    g.add_edge(passthrough.Passthrough(cause="руда", effect="полка",
                                       verdict="не подтвердилось"))
    assert g.to_dict()["рёбер отвергнуто"] == 1


def test_the_cascade_multiplies_shares_and_adds_lags():
    """Доли перемножаются, сроки складываются — иначе это не цепочка."""
    g = _graph()
    got = {i.node: i for i in g.cascade("руда", 0.20)}
    assert got["прокат"].change == pytest.approx(0.10, abs=1e-9)
    assert got["прокат"].lag_steps == 2
    assert got["станок"].change == pytest.approx(0.04, abs=1e-9)
    assert got["станок"].lag_steps == 5
    assert got["полка"].change == pytest.approx(0.032, abs=1e-9)
    assert got["полка"].lag_steps == 6


def test_a_faded_contribution_stops_and_is_not_reported_as_zero():
    """Доли процента, накопленные через десяток рёбер, — шум, не расчёт."""
    g = _graph()
    got = [i.node for i in g.cascade("руда", 0.01)]
    assert "полка" not in got


def test_the_cascade_does_not_go_upstream():
    g = _graph()
    assert g.cascade("полка", 0.5) == []


def test_the_cascade_reports_the_path_it_took():
    g = _graph()
    got = {i.node: i for i in g.cascade("руда", 0.20)}
    assert got["полка"].path == ["руда", "прокат", "станок", "полка"]


def test_the_explanation_names_share_lag_and_path():
    g = _graph()
    said = g.explain("руда", 0.20)
    assert "полка" in said and "шаг" in said and "→" in said


def test_a_shock_that_reaches_nobody_says_so():
    g = graph.ValueChain()
    g.add_node("руда", stages.EXTRACTION)
    assert "ни до кого не доходит" in g.explain("руда", 0.5)


def test_an_unknown_stage_is_refused():
    g = graph.ValueChain()
    with pytest.raises(KeyError):
        g.add_node("нечто", "передел-которого-нет")


# ─────────────────────────────── эластичность
def _demand(price, e=-1.2, base=1000.0):
    d = [base]
    for i in range(1, len(price)):
        dp = (price[i] - price[i - 1]) / price[i - 1]
        d.append(d[-1] * (1.0 + e * dp))
    return d


def test_own_elasticity_is_measured():
    price = [100.0 * (1.0 + 0.03 * math.sin(i / 2.0)) for i in range(40)]
    demand = _demand(price, e=-1.2)
    got = elasticity.own_elasticity(price, demand, product="курс")
    assert got.usable
    assert got.value == pytest.approx(-1.2, abs=0.2)


def test_a_positive_elasticity_is_flagged():
    """Спрос, растущий вместе с ценой, — чаще признак не тех рядов."""
    price = [100.0 + i for i in range(40)]
    demand = [1000.0 + 5 * i for i in range(40)]
    got = elasticity.own_elasticity(price, demand)
    assert got.verdict == "подозрительно"
    assert not got.usable


def test_too_few_points_give_no_elasticity():
    got = elasticity.own_elasticity([100.0, 101.0], [10.0, 9.0])
    assert got.value is None and not got.usable


def test_a_break_point_is_found_where_the_fall_accelerates():
    """Эластичность одинакова у ровного падения и у обрыва.

    Решения по ним противоположные, поэтому порог ищется отдельно.
    """
    price = [100.0]
    demand = [1000.0]
    for step in [0.02] * 8 + [0.05] * 8:
        price.append(price[-1] * (1.0 + step))
        # до +4% уходят единицы, дальше — резко
        e = -0.3 if step <= 0.02 else -4.0
        demand.append(demand[-1] * (1.0 + e * step))
    got = elasticity.own_elasticity(price, demand, product="курс")
    assert got.usable
    assert got.threshold is not None
    assert got.break_ratio >= elasticity.BREAK_RATIO
    assert "обрыв" in got.note


def test_no_threshold_is_an_honest_answer():
    """Ровное падение порога не имеет, и выдумывать его нельзя."""
    price = [100.0]
    demand = [1000.0]
    for _ in range(20):
        price.append(price[-1] * 1.02)
        demand.append(demand[-1] * (1.0 - 1.2 * 0.02))
    got = elasticity.own_elasticity(price, demand)
    assert got.threshold is None


def test_a_substitute_is_told_from_a_complement():
    """Заменитель растёт, когда мы дорожаем; дополняющий падает вместе с нами.

    Решения на них противоположные, и путать нельзя.
    """
    price = [100.0 * (1.0 + 0.04 * math.sin(i / 2.0)) for i in range(40)]
    sub = _demand(price, e=+0.8)
    comp = _demand(price, e=-0.9)
    s1 = elasticity.cross_elasticity(price, sub, substitute="аналог")
    s2 = elasticity.cross_elasticity(price, comp, substitute="доп-услуга")
    assert s1.is_substitute
    assert not s2.is_substitute
    assert "укрытием он не будет" in s2.note


def test_the_matrix_ranks_substitutes_and_keeps_the_rest():
    price = [100.0 * (1.0 + 0.04 * math.sin(i / 2.0)) for i in range(40)]
    m = elasticity.matrix(price, _demand(price, -1.1),
                          {"сильный": _demand(price, +1.4),
                           "слабый": _demand(price, +0.4),
                           "дополняющий": _demand(price, -0.7)},
                          product="курс")
    subs = [s["заменитель"] for s in m["заменители"]]
    assert len(m["заменители"]) == 2
    assert m["не заменители"], "дополняющие не выбрасываются"


# ─────────────────────────────── роль модели
def test_the_engine_can_map_links_without_the_model():
    """Мера полезности модели: перебор всех допустимых пар."""
    nodes = {"руда": stages.EXTRACTION, "прокат": stages.PROCESSING,
             "станок": stages.MANUFACTURING}
    pairs = proposer.all_downstream_pairs(nodes)
    assert ("руда", "станок") in pairs
    assert ("станок", "руда") not in pairs


def test_invented_nodes_from_the_model_are_dropped_one_by_one(monkeypatch):
    """Одна выдуманная пара не делает остальные негодными."""
    nodes = {"руда": stages.EXTRACTION, "прокат": stages.PROCESSING}

    class _Answer:
        ok = True
        data = {"связи": [{"причина": "руда", "следствие": "прокат"},
                          {"причина": "палладий", "следствие": "прокат"},
                          {"причина": "прокат", "следствие": "руда"}]}

    class _Session:
        available = True

        def ask_json(self, *a, **k):
            return _Answer()

    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    pairs, note = proposer.propose(nodes, session=_Session())
    assert pairs == [("руда", "прокат")]
    assert "отброшено негодных 2" in note


def test_without_the_flag_the_model_is_not_asked(monkeypatch):
    nodes = {"руда": stages.EXTRACTION, "прокат": stages.PROCESSING}

    class _Session:
        available = True

        def ask_json(self, *a, **k):
            raise AssertionError("модель не должна спрашиваться")

    monkeypatch.delenv("IKI_HYPOTHESES", raising=False)
    pairs, note = proposer.propose(nodes, session=_Session())
    assert pairs and note.startswith("движок")


def test_the_model_never_supplies_numbers(monkeypatch):
    """Ни срок, ни доля от модели в граф не попадают — только пары.

    Проверяется ПОВЕДЕНИЕ, а не текст исходника. Поиск слова «срок» по коду
    ловит объяснение в комментарии и пропускает настоящую утечку — та же
    ошибка, от которой контур защищает в других местах. Модели даётся ответ,
    набитый числами, и проверяется, что наружу вышли одни ключи узлов.
    """
    nodes = {"руда": stages.EXTRACTION, "прокат": stages.PROCESSING}

    class _Answer:
        ok = True
        data = {"связи": [{"причина": "руда", "следствие": "прокат",
                           "срок_недель": 6, "коэффициент": 0.85,
                           "уверенность": 0.99}]}

    class _Session:
        available = True

        def ask_json(self, *a, **k):
            return _Answer()

    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    pairs, _note = proposer.propose(nodes, session=_Session())
    assert pairs == [("руда", "прокат")]
    for item in pairs:
        assert isinstance(item, tuple) and len(item) == 2
        assert all(isinstance(x, str) and x in nodes for x in item)
