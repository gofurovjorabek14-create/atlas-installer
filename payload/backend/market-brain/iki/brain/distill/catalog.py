"""Каталог книжного корпуса «Мозг для Iki (1-7)» — детерминированный, из
инвентаризации архива. Позволяет наполнить RAG-корпус без распаковки 140 МБ:
имена/дисциплины/типы/размеры известны, тяжёлый текст догружается по ``path``
только на шаге дистилляции.

Дисциплины (Часть 5 брифинга): 1 Логика, 2 Философия науки, 3 Причинность,
4 Вероятность, 5 Теория сложных систем, 6 Статистика, 7 Системное мышление.
"""

from __future__ import annotations

from typing import Any, Dict, List

#: (дисциплина, заголовок, тип, размер_МБ)
BOOK_CATALOG: List[Dict[str, Any]] = [
    # 1 Логика
    {"discipline": 1, "title": "Principia Mathematica, Vol. 1 (Whitehead & Russell)", "doc_type": "epub", "size_mb": 1.5},
    {"discipline": 1, "title": "Principia Mathematica, Vol. 2 (Whitehead & Russell)", "doc_type": "epub", "size_mb": 0.9},
    {"discipline": 1, "title": "Principia Mathematica, Vol. 3 (Whitehead & Russell)", "doc_type": "epub", "size_mb": 0.6},
    {"discipline": 1, "title": "Введение в математическую логику (Чёрч)", "doc_type": "pdf", "size_mb": 19.8},
    {"discipline": 1, "title": "Основы теоретической логики (Гильберт, Аккерман)", "doc_type": "pdf", "size_mb": 8.4},
    {"discipline": 1, "title": "Basic Concepts (guide)", "doc_type": "pdf", "size_mb": 1.0},
    {"discipline": 1, "title": "Введение в метаматематику (Клини)", "doc_type": "djvu", "size_mb": 7.1},
    {"discipline": 1, "title": "Логика предикатов", "doc_type": "pdf", "size_mb": 0.1},
    {"discipline": 1, "title": "A Mathematical Introduction to Logic (Enderton)", "doc_type": "pdf", "size_mb": 1.9},
    {"discipline": 1, "title": "Элементы математической логики (Новиков)", "doc_type": "djvu", "size_mb": 6.3},
    {"discipline": 1, "title": "Органон (Аристотель)", "doc_type": "txt", "size_mb": 0.1},
    # 2 Философия науки
    {"discipline": 2, "title": "The Logic of Scientific Discovery (Popper)", "doc_type": "pdf", "size_mb": 3.4},
    {"discipline": 2, "title": "Conjectures and Refutations (Popper)", "doc_type": "epub", "size_mb": 2.2},
    {"discipline": 2, "title": "Against Method (Feyerabend)", "doc_type": "epub", "size_mb": 1.4},
    {"discipline": 2, "title": "The Structure of Scientific Revolutions (Kuhn)", "doc_type": "epub", "size_mb": 0.5},
    # 3 Причинность
    {"discipline": 3, "title": "Causality: Models, Reasoning, and Inference (Pearl)", "doc_type": "pdf", "size_mb": 8.0},
    {"discipline": 3, "title": "The Book of Why (Pearl & Mackenzie)", "doc_type": "pdf", "size_mb": 31.9},
    {"discipline": 3, "title": "Elements of Causal Inference (Peters, Janzing, Schölkopf)", "doc_type": "pdf", "size_mb": 9.7},
    # 4 Вероятность
    {"discipline": 4, "title": "Bayesian Data Analysis (Gelman et al.)", "doc_type": "djvu", "size_mb": 10.9},
    {"discipline": 4, "title": "Theory of Probability (Gnedenko)", "doc_type": "pdf", "size_mb": 17.1},
    {"discipline": 4, "title": "Probability Theory", "doc_type": "pdf", "size_mb": 0.5},
    # 5 Теория сложных систем
    {"discipline": 5, "title": "Complex Adaptive Systems (Miller & Page)", "doc_type": "pdf", "size_mb": 1.4},
    {"discipline": 5, "title": "Thinking in Systems (Meadows)", "doc_type": "pdf", "size_mb": 2.6},
    # 6 Статистика
    {"discipline": 6, "title": "Statistical Dynamics (Balescu)", "doc_type": "djvu", "size_mb": 7.7},
    {"discipline": 6, "title": "The Art of Statistics (Spiegelhalter)", "doc_type": "epub", "size_mb": 5.3},
    # 7 Системное мышление
    {"discipline": 7, "title": "The Fifth Discipline (Senge)", "doc_type": "epub", "size_mb": 2.1},
    {"discipline": 7, "title": "The Dynamics of Business Behavior (Ben Barrah)", "doc_type": "pdf", "size_mb": 2.8},
]

#: имена папок дисциплин в архиве (CP866 → русские) — для сопоставления путей
DISCIPLINE_FOLDERS = {
    1: "Логика", 2: "Философия науки", 3: "Причинность", 4: "Вероятность",
    5: "Теория сложных систем", 6: "Статистика", 7: "Системное мышление",
}


def catalog_for_disciplines(disciplines: List[int]) -> List[Dict[str, Any]]:
    return [b for b in BOOK_CATALOG if b["discipline"] in set(disciplines)]


__all__ = ["BOOK_CATALOG", "DISCIPLINE_FOLDERS", "catalog_for_disciplines"]
