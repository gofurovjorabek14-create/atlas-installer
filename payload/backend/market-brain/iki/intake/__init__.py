"""Цепочка приёма и подготовки — интейк-Алгоритмы 1–10 (Модуль 1+ ТЗ).

Заказчик называет цепочку приёма «Алгоритм 1»; внутри она состоит из десяти
алгоритмов:

1. разбор запроса на предложения и слова, перевод в машинное намерение;
2. вычисление недостающих данных (отчётность 3.1, внешний контур 3.2, данные
   для запуска агентов);
3. сведение: чего хочет пользователь / что есть / чего не хватает;
4. самостоятельный поиск: под запрос строится база данных из 300+
   материалов (новости, аналитические отчёты, книги, датасеты) по реестру
   официальных источников; тяжёлый контент — в хранилище «главного сервера»;
5. проверка достоверности (официальность, датирование, правдоподобие) с
   повторным поиском из других источников при браке;
6. проверка достаточности (включая минимум базы материалов);
7. нормализация в массив цифровых и текстовых данных, понятный программе;
8. принципы разделения характеристик между агентами (индивидуально под
   пользователя, из машинного массива А7);
9. создание агентов (тариф пользователя; MVP — 200 000) и минимум 30 сценариев
   для чёрного ящика на базе данных А4;
10. проверка реалистичности: агенты — против принципов А8, сценарии —
    вопросом к базе А4 «существуют ли такие прогнозы?».

Поиск и генерация работают БЕЗ LLM — только детерминированные алгоритмы.
Нумерация внутренняя и не совпадает с Алгоритмами 1–6 ядра цикла (ТЗ 6.1) —
те живут в ``iki/algorithms/``.
"""

from .a4_search import MaterialBase
from .chain import IntakeChain, run_intake
from .models import (EXTERNAL_CATEGORIES, CharacteristicRule, DataRequirement,
                     DistributionPrinciples, GapReport, IntakeResult,
                     IntakeTask, MachineInput, MaterialRecord, ParsedQuery,
                     RealismReport, ScenarioDraft, SourcedFact,
                     SufficiencyVerdict, VerificationReport)
from .preparation import PreparationResult, run_preparation

__all__ = [
    "IntakeChain", "run_intake", "run_preparation",
    "EXTERNAL_CATEGORIES", "CharacteristicRule", "DataRequirement",
    "DistributionPrinciples", "GapReport", "IntakeResult", "IntakeTask",
    "MachineInput", "MaterialBase", "MaterialRecord", "ParsedQuery",
    "PreparationResult", "RealismReport", "ScenarioDraft", "SourcedFact",
    "SufficiencyVerdict", "VerificationReport",
]
