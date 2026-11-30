# -*- coding: utf-8 -*-
"""Модель планирует МЕТОД, движок считает. И не наоборот.

Контур поднимает участие модели на уровень выше: раньше она предлагала
догадки и формы формул ВНУТРИ заранее написанной цепочки, теперь предлагает
саму цепочку — какие шаги выполнить, в каком порядке, каких данных не хватает.

Ровно поэтому здесь столько проверок на отказ. Языковая модель уверенно
называет несуществующее; план, собранный из её слов без преград, — это способ
выдать за разбор случайный набор шагов. Преграды те же, что у формулы в
:mod:`iki.symbolic.grammar`, и проверяются они здесь по одной.

Отдельно проверяется, что контур УМЕЕТ БЕЗ МОДЕЛИ. Это не запасной путь, а
мера полезности: если план модели не лучше собранного по правилам, значит на
этом вопросе она не нужна. Контур, который не может обойтись без модели, не
может и сказать, что она даёт.
"""

from __future__ import annotations

import pytest

from iki import planner
from iki.planner.catalog import BY_KEY, CATALOG

RICH = {"rows": True, "n_rows": 400, "dates": True, "outcome": True,
        "money": True, "dimensions": True, "n_dimensions": 3,
        "question": True, "catalog": True, "archive": True}

POOR = {"rows": True, "n_rows": 50, "dimensions": True, "question": True,
        "catalog": True}


# ─────────────────────────────── меню закрыто
def test_a_step_the_platform_cannot_do_rejects_the_whole_plan():
    """«Регрессия с учётом сезонности» звучит солидно и не существует.

    Исполнить из такого плана половину — значит выдать за разбор случайный
    огрызок, и отличить его от полноценного будет нечем.
    """
    with pytest.raises(planner.PlanError) as e:
        planner.parse({"шаги": [{"шаг": "findings"},
                                {"шаг": "регрессия с сезонностью"}]},
                      RICH, author="модель")
    assert "в платформе нет" in str(e.value)


def test_every_step_in_the_menu_is_fully_declared():
    for kind in CATALOG:
        assert kind.key and kind.about and kind.gives and kind.short
        for dep in kind.after:
            assert dep in BY_KEY, f"{kind.key} ссылается на несуществующий {dep}"


def test_every_step_in_the_menu_has_a_real_executor():
    """Шаг из меню без исполнителя — это меню, которое врёт модели.

    Модель спланирует такой шаг, он всегда сорвётся, и разбор будет тем беднее,
    чем аккуратнее модель следовала меню. Первая версия этой проверки смотрела
    только на ссылки между шагами и пропустила два шага без исполнителя вовсе.
    """
    from iki.planner.bridge import runners_for

    rows = [{"разрез": "A" if i % 2 else "B", "сумма": 1000.0 + i,
             "просрочено": 500.0 if i % 4 == 0 else 0.0,
             "дата": f"2026-{(i % 12) + 1:02d}-01"} for i in range(40)]
    facts = {"shape": None, "rows": True}
    try:
        from iki.derive import read_shape
        facts["shape"] = read_shape(rows)
    except Exception:                                   # noqa: BLE001
        pass
    have = set(runners_for(rows, "вопрос", facts))
    missing = [k.key for k in CATALOG if k.key not in have]
    assert not missing, f"в меню есть, а исполнителя нет: {', '.join(missing)}"


def test_the_menu_shown_to_the_model_cannot_carry_client_data():
    """Модели уходит описание операций, а не выгрузка.

    Проверяется не поиском подозрительных слов — такой поиск ловит обычное
    «разрезов» и пропускает настоящую утечку. Проверяется свойство: меню
    строится ИЗ КАТАЛОГА и не принимает никаких аргументов, поэтому данным
    клиента в него попасть неоткуда.
    """
    import inspect

    assert not inspect.signature(planner.menu_for_model).parameters
    menu = planner.menu_for_model()
    assert menu and all("шаг" in m and "что делает" in m for m in menu)
    assert {m["шаг"] for m in menu} == set(BY_KEY)


def test_what_the_model_learns_about_the_data_is_only_counts():
    """Про сами данные модель узнаёт числа и «да/нет», и ничего больше.

    Ни одного значения из выгрузки, ни одного имени колонки: чтобы выбрать
    порядок шагов, знать, кого как зовут, не требуется.
    """
    from iki.planner.proposer import _facts_for_model

    facts = dict(RICH)
    facts["column_names"] = ["Иванов", "оклад"]
    facts["sample_row"] = {"Сотрудник": "Иванов"}
    told = _facts_for_model(facts)
    assert told, "сводка не должна быть пустой"
    for key, value in told.items():
        assert isinstance(value, (int, bool)), (
            f"«{key}» уходит модели как {type(value).__name__} — сводка обязана "
            f"состоять только из чисел и признаков")


# ─────────────────────────────── выполнимость
def test_a_step_impossible_on_this_data_rejects_the_plan():
    """Динамика без дат отработала бы вхолостую и вернула пустоту.

    Пустота от невыполнимого шага неотличима от «ничего не нашлось» — а это
    разные вещи, и путать их нельзя.
    """
    with pytest.raises(planner.PlanError) as e:
        planner.parse({"шаги": [{"шаг": "dynamics"}]}, POOR, author="модель")
    assert "выполнить нечем" in str(e.value)


def test_the_same_step_twice_is_refused():
    with pytest.raises(planner.PlanError):
        planner.parse({"шаги": [{"шаг": "findings"}, {"шаг": "findings"}]},
                      RICH, author="модель")


def test_an_empty_or_overlong_plan_is_refused():
    with pytest.raises(planner.PlanError):
        planner.parse({"шаги": []}, RICH, author="модель")
    too_many = [{"шаг": k} for k in list(BY_KEY)[: planner.MAX_STEPS + 1]]
    with pytest.raises(planner.PlanError):
        planner.parse({"шаги": too_many}, RICH, author="модель")


# ─────────────────────────────── порядок — часть плана
def test_a_refining_step_before_the_thing_it_refines_is_refused():
    """Проверка находки, поставленная до находки, уточнять будет нечего.

    Требование к ПОРЯДКУ отделено от требования к ДАННЫМ намеренно: пока они
    были одним полем, «проверить находку» отвергалось на любых данных, потому
    что находка не лежит в выгрузке — она появляется на предыдущем шаге.
    """
    with pytest.raises(planner.PlanError) as e:
        planner.parse({"шаги": [{"шаг": "explain_away"}, {"шаг": "findings"}]},
                      RICH, author="модель")
    assert "раньше" in str(e.value)


def test_the_right_order_passes():
    plan = planner.parse(
        {"шаги": [{"шаг": "findings"}, {"шаг": "explain_away"}]},
        RICH, author="модель")
    assert plan.keys() == ["findings", "explain_away"]


# ─────────────────────────────── план без модели
def test_the_engine_can_plan_on_its_own():
    """Это не запасной путь, а мера полезности модели."""
    plan = planner.baseline(RICH)
    assert plan.author == "движок"
    planner.validate(plan, RICH)


def test_the_engine_plan_fits_the_data_it_actually_has():
    """На бедной выгрузке в план не попадает то, чего посчитать нечем."""
    plan = planner.baseline(POOR)
    planner.validate(plan, POOR)
    assert "dynamics" not in plan.keys()
    assert "findings" not in plan.keys()


def test_the_engine_plan_never_breaks_its_own_ordering_rule():
    """Обрезка по бюджету могла оставить уточнение без предмета уточнения."""
    for budget in range(1, planner.MAX_STEPS + 1):
        plan = planner.baseline(RICH, budget=budget)
        planner.validate(plan, RICH)


def test_a_rejected_model_plan_falls_back_and_says_why(monkeypatch):
    """Отвергнутый план — не сбой, а запись о том, что модель предложила.

    Молчаливый откат означал бы, что польза модели не измеряется никогда.
    """
    from iki.planner import proposer

    class _Answer:
        ok = True
        data = {"шаги": [{"шаг": "предсказать будущее"}]}

    class _Session:
        available = True

        def ask_json(self, *a, **k):
            return _Answer()

    monkeypatch.setenv("IKI_HYPOTHESES", "1")
    plan = proposer.propose("как дела", RICH, session=_Session())
    assert plan.author == "движок"
    assert "отвергнут" in plan.note


def test_without_the_flag_the_model_is_not_asked_at_all(monkeypatch):
    from iki.planner import proposer

    class _Session:
        available = True

        def ask_json(self, *a, **k):
            raise AssertionError("модель не должна спрашиваться при выключенном флаге")

    monkeypatch.delenv("IKI_HYPOTHESES", raising=False)
    plan = proposer.propose("как дела", RICH, session=_Session())
    assert plan.author == "движок"


# ─────────────────────────────── исполнение считает движок
def test_execution_records_what_actually_happened():
    """Пусто, сделано и сорвался — три разных исхода, и путать их нельзя."""
    plan = planner.parse(
        {"шаги": [{"шаг": "shape"}, {"шаг": "findings"}, {"шаг": "domain"}]},
        RICH, author="модель")

    def boom():
        raise RuntimeError("архив не открылся")

    rep = planner.run(plan, {"shape": lambda: {"есть": 1},
                             "findings": lambda: [],
                             "domain": boom})
    got = {r.key: r.status for r in rep.results}
    assert got == {"shape": "сделано", "findings": "пусто", "domain": "сорвался"}
    assert list(rep.produced) == ["shape"], "в ответ идёт только посчитанное"


def test_a_failed_step_does_not_take_the_analysis_down():
    """Разбор, пропадающий целиком из-за одного шага, хуже неполного разбора."""
    plan = planner.baseline(RICH, budget=3)
    runners = {k: (lambda: (_ for _ in ()).throw(RuntimeError("нет")))
               for k in plan.keys()}
    runners[plan.keys()[-1]] = lambda: {"итог": "есть"}
    rep = planner.run(plan, runners)
    assert len(rep.results) == len(plan.steps)
    assert rep.produced


def test_a_step_without_an_executor_is_visible_not_silent():
    """Назначенный и не выполненный шаг обязан быть виден."""
    plan = planner.parse({"шаги": [{"шаг": "macro"}]}, RICH, author="модель")
    rep = planner.run(plan, {})
    assert rep.results[0].status == "сорвался"
    assert "исполнителя" in rep.results[0].note


def test_the_runner_never_touches_the_model():
    """Что бы ни было спланировано, считает детерминированный код."""
    import ast
    import inspect

    from iki.planner import runner
    tree = ast.parse(inspect.getsource(runner))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
        elif isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
    assert "llm" not in imported and "hypotheses" not in imported
    assert not any("session" in n.lower() or "llama" in n.lower() for n in names)


# ─────────────────────────────── метод виден человеку
def test_the_method_is_told_to_the_reader():
    """Разбор, про который неизвестно, из чего он собран, приходится
    принимать на веру целиком."""
    plan = planner.parse(
        {"шаги": [{"шаг": "shape"}, {"шаг": "findings"}],
         "не хватает данных": ["помесячная выручка по отделам"]},
        RICH, author="модель")
    rep = planner.run(plan, {"shape": lambda: {"есть": 1}, "findings": lambda: []})
    text = planner.method_text(rep)
    assert "модель" in text
    assert "не нашлось" in text
    assert "помесячная выручка по отделам" in text
