# -*- coding: utf-8 -*-
"""Текст формулы от модели → исполняемая функция Python. Безопасно.

Здесь единственное место во всей платформе, где сгенерированный моделью текст
превращается в исполняемый код, и поэтому здесь же — самая жёсткая граница.

Правило простое: **разбирается, а не исполняется.** Текст никогда не попадает в
``eval`` как текст. Он разбирается в дерево (:mod:`ast`), дерево проверяется
по белому списку — узел за узлом, имя за именем, — и только проверенное дерево
компилируется в функцию. Всё, чего в списке нет, — обращение к атрибуту, индекс,
лямбда, присваивание, любое имя вне объявленных переменных и разрешённых
функций, — не «фильтруется», а отвергает формулу целиком.

Почему именно так, а не «запретить опасные слова». Чёрный список проверяет
фантазию автора запрета; белый — проверяет код. Строка вида
``(0).__class__.__base__.__subclasses__()`` не содержит ни одного «опасного
слова», и любой фильтр по подстрокам её пропустит. Разбор в дерево — не
пропустит: ``Attribute`` нет в списке узлов, и на этом всё кончается.

Три предохранителя сверх белого списка:

* **степень ограничена литералом** в пределах ±4. ``x ** 1e9`` не «медленно» —
  это зависший процесс у клиента, и увидит он его как сломанный продукт;
* **размер ограничен** числом узлов и глубиной: формула, которую невозможно
  прочитать глазами, всё равно не пройдёт отбор — она переобучится;
* **счёт защищён**: деление на ноль, логарифм отрицательного, переполнение и
  любой не-конечный результат — не исключение наружу, а вердикт
  :class:`Unstable`. Арене нужен именно вердикт: неустойчивая формула должна
  проиграть отбор, а не уронить прогон.

Совместимость с SymPy сохранена намеренно: синтаксис — обычный Python, поэтому
уже проверенную формулу можно отдать в ``sympy`` для упрощения и производной
(:meth:`SafeFormula.to_sympy`). Зависимости при этом нет: нет sympy — вернётся
``None``, и всё продолжает работать. В закрытом контуре ставить нечего.
"""

from __future__ import annotations

import ast
import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple


class FormulaError(ValueError):
    """Формула не принята: синтаксис, запрещённая конструкция, чужое имя."""


class Unstable(ArithmeticError):
    """Формула посчиталась, но результат негоден: не число, ноль в знаменателе,
    переполнение. Не поломка — вердикт отбора."""


# ==========================================================================
# Белый список
# ==========================================================================
#: узлы, из которых разрешено строить выражение. Всё остальное — отказ.
_ALLOWED_NODES: Tuple[type, ...] = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.Load,
    ast.Call, ast.IfExp, ast.Compare, ast.BoolOp,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod,
    ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or,
    ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq,
)


def _sign(x: float) -> float:
    return 0.0 if x == 0 else (1.0 if x > 0 else -1.0)


def _clip(x: float, lo: float, hi: float) -> float:
    if lo > hi:
        lo, hi = hi, lo
    return lo if x < lo else (hi if x > hi else x)


def _relu(x: float) -> float:
    return x if x > 0 else 0.0


def _logistic(x: float) -> float:
    # без переполнения: exp(710) уже не влезает в float
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x)) if x < 700 else 1.0
    return math.exp(x) / (1.0 + math.exp(x)) if x > -700 else 0.0


#: функции, которые формуле разрешено звать. Список закрыт: назвала модель
#: что-то другое — формула не принимается целиком, а не «чистится».
_FUNCS: Dict[str, Any] = {
    "exp": math.exp, "log": math.log, "log1p": math.log1p,
    "log10": math.log10, "sqrt": math.sqrt, "abs": abs,
    "min": min, "max": max, "pow": math.pow,
    "tanh": math.tanh, "sin": math.sin, "cos": math.cos, "atan": math.atan,
    "erf": math.erf, "floor": math.floor, "ceil": math.ceil,
    "sign": _sign, "clip": _clip, "relu": _relu, "logistic": _logistic,
}

#: сколько аргументов допустимо у каждой функции (min, max)
_ARITY: Dict[str, Tuple[int, int]] = {
    "min": (2, 4), "max": (2, 4), "clip": (3, 3), "pow": (2, 2),
    "log": (1, 2),
}

#: математические постоянные, которыми можно пользоваться как именами
_CONSTS: Dict[str, float] = {"pi": math.pi, "e": math.e}

#: глобальное окружение счёта: разрешённые функции и постоянные, и НИЧЕГО
#: больше. Пустой ``__builtins__`` — не украшение: без него в выражении стали бы
#: доступны ``open``, ``__import__`` и весь остальной питон.
_ENV_GLOBALS: Dict[str, Any] = {"__builtins__": {}}
_ENV_GLOBALS.update(_FUNCS)
_ENV_GLOBALS.update(_CONSTS)

#: потолок степени. Не вкусовщина: ``x ** 1e9`` — это зависший процесс.
MAX_POW = 4.0

#: потолок размера формулы. Длинная формула не станет лучше — она переобучится
#: и проиграет на отложенной части; отсекать её дешевле сразу.
MAX_NODES = 120
MAX_DEPTH = 12

#: имена переменных: только латиница, цифры и подчёркивание. Кириллические
#: имена колонок сюда не попадают намеренно — модель получает нейтральные
#: обозначения, а не данные клиента.
_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


# ==========================================================================
# Нормализация текста
# ==========================================================================
def normalise(text: str) -> str:
    """Привести ответ модели к выражению Python.

    Модель пишет ``y = 0.3*x^2 + ln(z)`` и оборачивает это в ```-блок, хотя её
    просили не делать этого. Терять из-за оформления рабочую гипотезу глупо.
    """
    s = str(text or "").strip()
    s = s.replace("```python", " ").replace("```", " ").replace("$", " ")
    s = s.replace("\r", " ").replace("\n", " ").strip()
    s = s.rstrip(";. \t")
    # «y = …», «f(x) = …», «формула: …» — берём правую часть
    if ":" in s and "?" not in s.split(":", 1)[0]:
        head, rest = s.split(":", 1)
        if len(head) <= 24 and "(" not in head and "=" not in head:
            s = rest.strip()
    if "=" in s and "==" not in s and "<=" not in s and ">=" not in s and "!=" not in s:
        left, right = s.split("=", 1)
        if len(left.strip()) <= 24:
            s = right.strip()
    s = s.replace("^", "**")
    s = re.sub(r"\bln\s*\(", "log(", s)
    s = re.sub(r"\bexp\s*\(\s*1\s*\)", "e", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


# ==========================================================================
# Проверка дерева
# ==========================================================================
def _depth(node: ast.AST, level: int = 0) -> int:
    kids = list(ast.iter_child_nodes(node))
    if not kids:
        return level
    return max(_depth(k, level + 1) for k in kids)


def _literal_number(node: ast.AST) -> Optional[float]:
    """Число-литерал (в том числе со знаком минус). Иначе ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
            and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        inner = _literal_number(node.operand)
        if inner is None:
            return None
        return -inner if isinstance(node.op, ast.USub) else inner
    return None


def _check(tree: ast.AST, variables: Iterable[str]) -> int:
    """Пройти дерево и отвергнуть всё, чего нет в белом списке. Вернуть размер."""
    allowed_names = set(variables) | set(_CONSTS)
    count = 0
    for node in ast.walk(tree):
        count += 1
        if count > MAX_NODES:
            raise FormulaError(f"формула длиннее допустимого ({MAX_NODES} узлов)")
        if not isinstance(node, _ALLOWED_NODES):
            raise FormulaError(
                f"конструкция '{type(node).__name__}' в формуле запрещена")

        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise FormulaError("в формуле допустимы только числа")

        elif isinstance(node, ast.Name):
            if node.id in _FUNCS:
                continue                     # проверится в узле вызова
            if node.id not in allowed_names:
                raise FormulaError(f"неизвестное имя '{node.id}' в формуле")

        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCS:
                raise FormulaError("вызывать можно только разрешённые функции")
            if node.keywords:
                raise FormulaError("именованные аргументы в формуле запрещены")
            lo, hi = _ARITY.get(node.func.id, (1, 1))
            if not lo <= len(node.args) <= hi:
                raise FormulaError(
                    f"функция '{node.func.id}' принимает от {lo} до {hi} аргументов")

        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            power = _literal_number(node.right)
            if power is None:
                raise FormulaError("степень должна быть числом, а не выражением")
            if abs(power) > MAX_POW:
                raise FormulaError(f"степень больше {MAX_POW} не допускается")

    if _depth(tree) > MAX_DEPTH:
        raise FormulaError(f"формула вложена глубже допустимого ({MAX_DEPTH})")
    return count


# ==========================================================================
# Формула
# ==========================================================================
@dataclass
class SafeFormula:
    """Проверенная формула. Зовётся как обычная функция Python."""

    source: str
    variables: Tuple[str, ...]
    nodes: int = 0
    depth: int = 0
    _code: Any = field(default=None, repr=False, compare=False)

    @property
    def id(self) -> str:
        return "f_" + hashlib.md5(self.source.encode("utf-8")).hexdigest()[:12]

    def complexity(self) -> int:
        """Размер формулы. Отбор при равной точности предпочитает меньшую:
        короткая честнее переносится на данные, которых она не видела."""
        return self.nodes

    def __call__(self, **values: float) -> float:
        missing = [v for v in self.variables if v not in values]
        if missing:
            raise FormulaError(f"нет значений для {', '.join(missing)}")
        env: Dict[str, Any] = {}
        for name in self.variables:
            x = values[name]
            try:
                x = float(x)
            except (TypeError, ValueError):
                raise Unstable(f"значение '{name}' не число")
            if not math.isfinite(x):
                raise Unstable(f"значение '{name}' не конечно")
            env[name] = x
        return self.eval_env(env)

    def eval_env(self, env: Dict[str, Any]) -> float:
        """Быстрый путь: окружение уже собрано и проверено вызывающим.

        Нужен подбору коэффициентов: он зовёт формулу сотни тысяч раз, и
        проверка каждого аргумента на каждом вызове съедала бы больше времени,
        чем сам счёт. Проверка результата остаётся — она и ловит развал.
        """
        try:
            out = eval(self._code, _ENV_GLOBALS, env)   # дерево проверено выше
        except ZeroDivisionError:
            raise Unstable("деление на ноль")
        except (ValueError, OverflowError) as e:
            # логарифм неположительного, корень отрицательного, переполнение
            raise Unstable(str(e) or type(e).__name__)
        except Exception as e:                       # чужого здесь быть не может
            raise Unstable(f"{type(e).__name__}: {e}")
        try:
            out = float(out)
        except (TypeError, ValueError):
            raise Unstable("результат не число")
        if not math.isfinite(out):
            raise Unstable("результат не конечен")
        return out

    def evaluate(self, row: Mapping[str, Any]) -> float:
        """Посчитать по строке данных (лишние ключи игнорируются)."""
        return self(**{v: row[v] for v in self.variables if v in row})

    def to_sympy(self) -> Any:
        """Символьное представление — если sympy есть. Иначе ``None``.

        Нужно для упрощения и производной (проверка монотонности). В закрытом
        контуре sympy может не оказаться, и это не повод ломать отбор: он
        целиком считается численно.
        """
        try:
            from sympy import symbols                    # type: ignore
            from sympy.parsing.sympy_parser import parse_expr  # type: ignore
        except Exception:
            return None
        local = {n: s for n, s in zip(
            self.variables, symbols(" ".join(self.variables) or "unused"))} \
            if self.variables else {}
        try:
            return parse_expr(self.source, local_dict=local, evaluate=True)
        except Exception:
            return None

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "source": self.source,
                "variables": list(self.variables),
                "nodes": self.nodes, "depth": self.depth}


def compile_formula(text: str, variables: Iterable[str]) -> SafeFormula:
    """Разобрать текст модели и вернуть исполняемую формулу.

    Отказ — исключение :class:`FormulaError` с человеческой причиной: этот же
    текст уходит обратно модели как отчёт об ошибке, и по нему она чинит
    гипотезу со второй попытки.
    """
    names = tuple(str(v) for v in variables)
    for n in names:
        if not _NAME_RE.match(n):
            raise FormulaError(f"недопустимое имя переменной '{n}'")
        if n in _FUNCS or n in _CONSTS:
            # иначе переменная перекрыла бы функцию, и одна и та же формула
            # считалась бы по-разному в зависимости от набора переменных
            raise FormulaError(f"имя '{n}' занято функцией или постоянной")
    src = normalise(text)
    if not src:
        raise FormulaError("пустая формула")
    if len(src) > 400:
        raise FormulaError("формула слишком длинная")
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as e:
        raise FormulaError(f"не разбирается как выражение: {e.msg}")
    nodes = _check(tree, names)
    used = tuple(n for n in names
                 if any(isinstance(x, ast.Name) and x.id == n
                        for x in ast.walk(tree)))
    if not used:
        raise FormulaError("формула не использует ни одной переменной")
    code = compile(tree, "<формула>", "eval")
    return SafeFormula(source=src, variables=used, nodes=nodes,
                       depth=_depth(tree), _code=code)


class _Blank(ast.NodeTransformer):
    """Стереть числа, оставив степени: они структурны, а не подобраны."""

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        node.left = self.visit(node.left)          # type: ignore[assignment]
        if not isinstance(node.op, ast.Pow):
            node.right = self.visit(node.right)    # type: ignore[assignment]
        return node

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        return ast.copy_location(ast.Name(id="num", ctx=ast.Load()), node)


def shape_of(source: str) -> str:
    """Форма формулы без подобранных чисел.

    Знание — это ФОРМА зависимости («здесь логарифм»), а не конкретные
    коэффициенты: на другой выборке они всё равно будут другими. Если считать
    формулы разными из-за третьего знака после запятой, ни одна из них никогда
    не наберёт повторных выигрышей — и лестница уверенности замрёт на первой
    ступени, выглядя при этом исправной.
    """
    src = normalise(source)
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError:
        return src
    try:
        blanked = ast.fix_missing_locations(_Blank().visit(tree))
        return ast.unparse(blanked)                # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        # ``ast.unparse`` появился в 3.9; без него форма = сам текст, и тогда
        # повторные выигрыши просто считаются строже. Молча ломаться нельзя.
        return src


def allowed_functions() -> Tuple[str, ...]:
    """Что модели разрешено звать — этот же список уходит ей в запрос."""
    return tuple(sorted(_FUNCS))


__all__ = ["SafeFormula", "compile_formula", "normalise", "allowed_functions",
           "shape_of", "FormulaError", "Unstable", "MAX_POW", "MAX_NODES",
           "MAX_DEPTH"]
