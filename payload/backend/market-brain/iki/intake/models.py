"""Модели данных цепочки приёма (Модуль 1 ТЗ, интейк-Алгоритмы 1–7).

Цепочка приёма разбирает запрос пользователя, вычисляет недостающие данные,
находит их в официальных источниках, проверяет достоверность и достаточность и
приводит всё к машинному виду. Нумерация алгоритмов здесь — внутренняя нумерация
Модуля 1 (заказчик называет всю цепочку «Алгоритм 1»); она не совпадает с
Алгоритмами 1–6 ядра цикла из ТЗ 6.1.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


#: Шесть категорий внешнего информационного контура (ТЗ 3.2).
EXTERNAL_CATEGORIES = (
    "legislation",     # законодательство
    "gov_programs",    # государственные программы
    "central_bank",    # данные Центрального банка
    "international",   # международная среда (мировые новости по тематике)
    "analytics",       # аналитические центры (прогнозы, исследования)
    "demography",      # демографическая статистика (данные для агентов)
)

CATEGORY_LABELS = {
    "legislation": "Законодательство",
    "gov_programs": "Государственные программы",
    "central_bank": "Данные Центрального банка",
    "international": "Международная среда",
    "analytics": "Аналитические центры",
    "demography": "Демографическая статистика",
}


# ==========================================================================
# Алгоритм 1 — разбор запроса пользователя
# ==========================================================================
@dataclass
class ParsedQuery:
    """Результат разбора запроса: предложения → слова → машинное намерение."""

    raw_text: str
    sentences: List[str] = field(default_factory=list)
    words: List[List[str]] = field(default_factory=list)  # слова по предложениям
    keywords: List[str] = field(default_factory=list)  # нормализованные значимые слова
    intent: str = "assess"  # raise|lower|launch|close|expand|reduce_costs|hire|
    #                         fire|invest|borrow|marketing|partner|export|
    #                         import|switch|assess (словарь — iki/nlu.py)
    intent_secondary: List[str] = field(default_factory=list)  # прочие намерения
    direction: float = 0.0  # −1 снижение, +1 повышение, 0 не про цену
    magnitude_pct: float = 0.0  # величина изменения, доля (0.10 = 10%)
    magnitude_kind: str = "none"  # relative|multiplier|target_level|points|none
    negated: bool = False  # действие с отрицанием («не поднимать»)
    is_question: bool = False  # вопросная форма («стоит ли…»)
    confidence: float = 0.0  # уверенность разбора 0..1
    clarifications: List[str] = field(default_factory=list)  # что уточнить
    amounts: List[float] = field(default_factory=list)  # абсолютные суммы из текста
    object_hint: str = ""  # объект действия: price|rate|salary|staff|budget|…
    product_hint: str = ""  # ключ продукта из engine/products, если распознан
    geo_hint: str = ""  # код страны, если упомянута в тексте
    region_hint: str = ""  # регион/город, если упомянут («в Навои», «в Ташкенте»)
    topic_terms: List[str] = field(default_factory=list)  # тематика для поиска новостей

    @property
    def machine_query(self) -> Dict[str, Any]:
        """Запрос «на языке программы» — вход для остальных алгоритмов."""
        return {
            "intent": self.intent,
            "intent_secondary": list(self.intent_secondary),
            "direction": self.direction,
            "magnitude_pct": self.magnitude_pct,
            "magnitude_kind": self.magnitude_kind,
            "negated": self.negated,
            "is_question": self.is_question,
            "confidence": self.confidence,
            "object": self.object_hint,
            "product_ref": self.product_hint,
            "geo": self.geo_hint,
            "amounts": list(self.amounts),
            "keywords": list(self.keywords),
            "topic_terms": list(self.topic_terms),
            "clarifications": list(self.clarifications),
        }

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["machine_query"] = self.machine_query
        return d


# ==========================================================================
# Алгоритм 2 — аудит данных: что есть и чего не хватает
# ==========================================================================
@dataclass(frozen=True)
class DataRequirement:
    """Одна единица данных, необходимая для цикла анализа."""

    key: str  # например "central_bank.inflation_rate"
    category: str  # одна из EXTERNAL_CATEGORIES либо "user_report"
    description: str
    required: bool = True  # без неё вердикт достаточности отрицательный
    numeric: bool = False  # ожидается число (иначе текст)
    search_terms: tuple = ()  # термины для поисковых провайдеров


@dataclass
class GapReport:
    """Итог аудита: имеющиеся данные и вычисленные пробелы."""

    present: Dict[str, Any] = field(default_factory=dict)  # ключ → значение
    missing_user: List[str] = field(default_factory=list)  # поля отчёта (ТЗ 3.1)
    missing_external: List[DataRequirement] = field(default_factory=list)  # ТЗ 3.2
    population_ready: bool = False  # есть ли популяция агентов для географии
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "present": dict(self.present),
            "missing_user": list(self.missing_user),
            "missing_external": [asdict(r) for r in self.missing_external],
            "population_ready": self.population_ready,
            "notes": list(self.notes),
        }


# ==========================================================================
# Алгоритм 3 — сведение: чего хочет пользователь / что есть / чего не хватает
# ==========================================================================
@dataclass
class IntakeTask:
    """Единая постановка задачи для поисково-проверочного контура (А4–А6)."""

    goal: str  # человекочитаемая формулировка цели пользователя
    machine_goal: Dict[str, Any]  # она же на языке программы
    geo: str
    product_ref: str
    have: Dict[str, Any] = field(default_factory=dict)
    need: List[DataRequirement] = field(default_factory=list)
    missing_user: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal": self.goal,
            "machine_goal": dict(self.machine_goal),
            "geo": self.geo,
            "product_ref": self.product_ref,
            "have": dict(self.have),
            "need": [asdict(r) for r in self.need],
            "missing_user": list(self.missing_user),
            "notes": list(self.notes),
        }


# ==========================================================================
# Алгоритм 4 — найденный факт с источником
# ==========================================================================
@dataclass
class SourcedFact:
    """Единица данных, найденная во внешнем источнике."""

    key: str  # ключ требования, которое факт закрывает
    category: str
    description: str
    value: Any  # число либо текст
    unit: str = ""  # "%", "UZS/USD", "" для текста
    source: str = ""  # ключ источника из реестра (sources.py)
    source_name: str = ""
    url: str = ""
    published: str = ""  # ISO-дата публикации/актуальности
    official: bool = False  # домен из реестра официальных источников
    verified: Optional[bool] = None  # None — ещё не проверялся (Алгоритм 5)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==========================================================================
# Алгоритм 5 — вердикт проверки достоверности
# ==========================================================================
@dataclass
class VerificationReport:
    """Разделение фактов на прошедшие и отбракованные + бан источников."""

    verified: List[SourcedFact] = field(default_factory=list)
    rejected: List[SourcedFact] = field(default_factory=list)
    banned_sources: List[str] = field(default_factory=list)  # ключи источников
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verified": [f.to_dict() for f in self.verified],
            "rejected": [f.to_dict() for f in self.rejected],
            "banned_sources": list(self.banned_sources),
            "notes": list(self.notes),
        }


# ==========================================================================
# Алгоритм 6 — вердикт достаточности
# ==========================================================================
@dataclass
class SufficiencyVerdict:
    sufficient: bool
    coverage: Dict[str, int] = field(default_factory=dict)  # категория → фактов
    still_missing: List[str] = field(default_factory=list)  # ключи без фактов
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==========================================================================
# Алгоритм 7 — машинный вид данных
# ==========================================================================
@dataclass
class MachineInput:
    """Массив цифровых и текстовых данных, понятный программе.

    Числа приведены к базовым единицам (проценты → доли), тексты собраны по
    стабильным ключам; provenance хранит источник и дату каждого значения.
    """

    geo: str
    numeric: Dict[str, float] = field(default_factory=dict)
    text: Dict[str, str] = field(default_factory=dict)
    provenance: Dict[str, Dict[str, str]] = field(default_factory=dict)
    gaps_flagged: List[str] = field(default_factory=list)  # пробелы отчёта (3.1)

    @property
    def numeric_array(self) -> List[List[Any]]:
        return [[k, v] for k, v in sorted(self.numeric.items())]

    @property
    def text_array(self) -> List[List[str]]:
        return [[k, v] for k, v in sorted(self.text.items())]

    def to_external_contour(self) -> Dict[str, Any]:
        """Формат внешнего контура, который ждут пайплайн и Алгоритм 5 ядра (qc).

        Ключи совместимы с ``Analyst.collect_external_contour``:
        source / geo / categories / gaps_flagged, плюс машинные массивы.
        """
        categories: Dict[str, Any] = {}
        for cat in EXTERNAL_CATEGORIES:
            texts = [v for k, v in sorted(self.text.items())
                     if k.startswith(cat + ".")]
            numbers = {k.split(".", 1)[1]: v
                       for k, v in sorted(self.numeric.items())
                       if k.startswith(cat + ".")}
            if numbers and texts:
                categories[cat] = {"values": numbers, "items": texts}
            elif numbers:
                categories[cat] = {"values": numbers}
            elif texts:
                categories[cat] = texts
        return {
            "source": "intake-chain",
            "geo": self.geo,
            "categories": categories,
            "gaps_flagged": list(self.gaps_flagged),
            "machine": {
                "numeric": self.numeric_array,
                "text": self.text_array,
            },
            "provenance": {k: dict(v) for k, v in self.provenance.items()},
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "geo": self.geo,
            "numeric": dict(self.numeric),
            "text": dict(self.text),
            "numeric_array": self.numeric_array,
            "text_array": self.text_array,
            "provenance": {k: dict(v) for k, v in self.provenance.items()},
            "gaps_flagged": list(self.gaps_flagged),
        }


# ==========================================================================
# Материал базы данных Алгоритма 4 (найденный под запрос документ)
# ==========================================================================
@dataclass
class MaterialRecord:
    """Один найденный под запрос материал: новость, аналитический отчёт,
    книга, датасет, правовой акт.

    Тяжёлое содержимое на устройстве пользователя не хранится — только
    метаданные и ссылка; контент складывается в хранилище «главного сервера»
    (``MaterialStore``, data/library) при загрузке.
    """

    id: str  # стабильный идентификатор ("int.imf#3")
    source: str  # ключ источника из реестра
    source_name: str
    title: str
    url: str
    doc_type: str  # news | report | forecast | book | dataset | legal_act
    published: str  # ISO-дата
    size_mb: float = 0.0  # оценка объёма (тяжёлые материалы — на сервер)
    topics: List[str] = field(default_factory=list)  # чем зацепился за запрос
    summary: str = ""
    stored: bool = False  # контент сохранён в хранилище сервера
    storage_path: str = ""

    def category_hint(self, category: str) -> bool:
        """Похож ли материал на категорию данных — для фолбэков «около темы»
        (закрытие требования сводкой из смежных материалов)."""
        t = self.title.lower()
        if category == "legislation":
            return self.doc_type == "legal_act" or "закон" in t or "налог" in t
        if category == "analytics":
            return self.doc_type in ("forecast", "report")
        if category == "demography":
            return self.doc_type == "dataset" or "демограф" in t or "населен" in t
        if category == "central_bank":
            return any(w in t for w in ("ставк", "инфляц", "курс", "банк"))
        if category == "gov_programs":
            return "программ" in t or "субсид" in t or "поддержк" in t
        return True  # international и прочее — любой свежий материал

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==========================================================================
# Итог всей цепочки приёма
# ==========================================================================
@dataclass
class IntakeResult:
    query: ParsedQuery
    task: IntakeTask
    facts: List[SourcedFact]  # все проверенные факты
    rejected: List[SourcedFact]  # отбракованные (для аудита)
    banned_sources: List[str]
    search_rounds: int
    sufficiency: SufficiencyVerdict
    machine_input: MachineInput
    log: List[str] = field(default_factory=list)
    # база данных Алгоритма 4 под этот запрос: 100–150+ найденных материалов
    # (новости, отчёты, книги, датасеты); контент — в хранилище сервера
    materials: List[MaterialRecord] = field(default_factory=list)
    library_path: str = ""  # куда сложен индекс/контент базы (data/library)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "query": self.query.to_dict(),
            "task": self.task.to_dict(),
            "facts": [f.to_dict() for f in self.facts],
            "rejected": [f.to_dict() for f in self.rejected],
            "banned_sources": list(self.banned_sources),
            "search_rounds": self.search_rounds,
            "sufficiency": self.sufficiency.to_dict(),
            "machine_input": self.machine_input.to_dict(),
            "log": list(self.log),
            "materials": [m.to_dict() for m in self.materials],
            "library_path": self.library_path,
        }


# ==========================================================================
# Алгоритм 8 — принципы разделения характеристик между агентами
# ==========================================================================
@dataclass
class CharacteristicRule:
    """Принцип разделения одной характеристики между агентами."""

    trait: str  # region | age | income | profession | religion | family |
    #             entrepreneurship | risk_aversion
    principle: str  # человекочитаемое описание принципа
    distribution: Any  # целевые доли/параметры (dict либо list)
    based_on: List[str] = field(default_factory=list)  # ключи данных А7/А4

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DistributionPrinciples:
    """Индивидуальный (под пользователя) набор принципов для Алгоритма 9."""

    geo: str
    rules: List[CharacteristicRule] = field(default_factory=list)
    income_index: float = 1.0  # индексация номинальных доходов (инфляция)
    risk_shift: float = 0.0  # сдвиг риск-аверсии (ставка ЦБ)
    business_scale: float = 1.0  # масштаб предпринимательства (прогноз ВВП)
    notes: List[str] = field(default_factory=list)

    def rule(self, trait: str) -> Optional[CharacteristicRule]:
        for r in self.rules:
            if r.trait == trait:
                return r
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "geo": self.geo,
            "rules": [r.to_dict() for r in self.rules],
            "income_index": self.income_index,
            "risk_shift": self.risk_shift,
            "business_scale": self.business_scale,
            "notes": list(self.notes),
        }


# ==========================================================================
# Алгоритм 9 — черновик сценария для чёрного ящика
# ==========================================================================
@dataclass
class ScenarioDraft:
    """Сценарий, созданный Алгоритмом 9 на базе данных Алгоритма 4.

    ``based_on`` — ссылки на материалы/факты базы А4, на которых построен
    сценарий; по ним Алгоритм 10 спрашивает базу, не выдуман ли сценарий.
    """

    scenario: Any  # iki.models.Scenario
    based_on: List[str] = field(default_factory=list)
    rationale: str = ""
    approved: Optional[bool] = None  # вердикт Алгоритма 10
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scenario": self.scenario.to_dict(),
            "based_on": list(self.based_on),
            "rationale": self.rationale,
            "approved": self.approved,
            "notes": list(self.notes),
        }


# ==========================================================================
# Алгоритм 10 — отчёт проверки реалистичности
# ==========================================================================
@dataclass
class RealismReport:
    agents_ok: bool
    agent_checks: List[str] = field(default_factory=list)
    approved_scenarios: int = 0
    rejected_scenarios: int = 0
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
