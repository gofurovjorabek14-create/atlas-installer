# -*- coding: utf-8 -*-
"""Выведение действия ИЗ ДАННЫХ клиента, а не выбор из готового списка.

Зачем это существует. Раньше платформа держала список заготовленных рычагов
(«снизить ставку», «поднять цену», «ужесточить отбор») и ранжировала его.
Это давало ответ на любой вопрос, но ответ, который клиент и так знал: список
писал человек, и ничего сверх этого списка в нём появиться не могло. Клиенту
такое не нужно — ему нужно то, до чего он сам не дошёл.

Здесь наоборот: действие не выбирается, а РОЖДАЕТСЯ из формы данных.
Модуль не знает слов «кредит», «просрочка», «филиал» и вообще не знает отрасли.
Он ищет три вещи по форме значений, а не по названиям колонок:

* **экспозиция** — чем клиент рискует (числовая величина наибольшего масштаба);
* **неблагоприятный исход** — колонка формы «у большинства ноль, у части много»
  (так выглядят и просрочка, и брак, и возвраты, и отток, и штрафы);
* **измерения** — категориальные признаки, вдоль которых экспозицию можно резать.

Дальше ищется расхождение: разрезы, где неблагоприятное сосредоточено сильно
гуще базы, и разрезы, где его нет при заметном объёме. Отсюда действие пишется
само и всегда конкретно — «перенести объём из вот этого в вот это», с именами
сегментов из данных клиента.

Честность считается обязательной частью вывода, а не украшением:

* доля неблагоприятного берётся с доверительным интервалом (Уилсон), и сегмент
  попадает в вывод, только если его интервал НЕ пересекается с базой — иначе
  девять наблюдений с «55% плохих» выглядели бы открытием, а это шум;
* если поданный срез — остаток открытых позиций (у части строк дата окончания в
  будущем), модуль сам предупреждает об ошибке выжившего: в таком срезе старые
  периоды представлены лишь долгоживущими записями, и любая динамика по ним
  завышена. Эту ловушку нельзя оставлять клиенту.
"""

from __future__ import annotations

import datetime
import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

#: меньше этого числа записей -- не сегмент, а несколько случаев
MIN_SEGMENT = 8

#: больше стольких различных значений -- это идентификатор (номер договора,
#: ПИНФЛ), а не измерение: резать по нему нечего
MAX_CARDINALITY = 40

#: доля непустых значений, ниже которой колонка не считается измерением
MIN_COVERAGE = 0.6

#: доля нулей, выше которой числовая колонка считается «исходом», а не величиной
ADVERSE_ZERO_SHARE = 0.5

#: во сколько раз доля неблагоприятного должна отличаться от базы, чтобы это
#: стоило называть находкой (сверх проверки на пересечение интервалов)
MIN_LIFT = 1.5

#: слова, которыми в учётных выгрузках называют НЕБЛАГОПРИЯТНЫЙ исход.
#: Это словарь ПОНЯТИЙ, а не готовых советов: он отвечает на вопрос «что здесь
#: считается потерей», но ничего не говорит о том, что делать. Без него выбор
#: исхода по одной лишь форме значений неразличим: у «просрочки» и у «суммы
#: залога» форма одинаковая (у большинства ноль, у части много), а смысл
#: противоположный — и разбор по форме уверенно объявлял плохими как раз
#: обеспеченные сделки.
_ADVERSE_WORDS = (
    "просроч", "overdue", "past due", "dpd", "delinq", "arrears",
    "дефолт", "default", "npl", "списан", "write off", "writeoff",
    "потер", "loss", "убыт", "штраф", "пеня", "пени", "penalty", "fine",
    "суд", "court", "litig", "иск", "взыскан", "брак", "defect", "reject",
    "возврат", "return", "refund", "отток", "churn", "жалоб", "complaint",
    "авари", "incident", "сбой", "failure", "безнадеж", "сомнительн",
    "реструктур", "restructur", "qarzdorlik", "kechik",
    # Неблагоприятный исход бывает и не денежным. Пока словарь состоял из
    # одних кредитных слов, у любого неденежного клиента исхода не находилось
    # вовсе: разбор объявлял «нет колонки потерь» и молчал. Именно так учебный
    # центр с колонкой «бросил обучение» получил пустой разбор — а следом
    # ответ из зашитых кредитных рычагов.
    "брос", "отчисл", "dropout", "drop out", "неуспева", "пересдач",
    "уволен", "увольн", "текучест", "attrition", "turnover of staff",
    "прогул", "неявк", "no-show", "noshow", "absence",
    "отказ", "отмен", "cancel", "аннулир", "не завершил", "незаверш",
)

#: слова, которые СОДЕРЖАТ слово-исход, но исходом не являются.
#: Список нужен ровно потому, что поиск идёт по подстроке: «пропускная
#: способность» содержала «пропуск», «отказоустойчивость» содержит «отказ».
#: Приняв такую колонку за потери, разбор объявит неблагополучными как раз
#: самые производительные линии — и цифры при этом будут настоящие, отчего
#: ошибку и не видно. Слово «пропуск» убрано совсем: у него нет формы,
#: которая не задевала бы пропускную способность.
_NOT_ADVERSE_WORDS = (
    "пропускн", "отказоустойч", "безотказ", "возвратн", "отменн",
    "невозвратн",
)

#: слова, которыми называют ЗАЩИТУ. Форма у них та же, что у потери, поэтому
#: их приходится называть прямо: иначе залог читается как убыток.
_PROTECTIVE_WORDS = (
    "залог", "обеспеч", "collateral", "pledge", "гаранти", "guarantee",
    "поручит", "страх", "insur", "депозит", "deposit", "garov",
)

#: признаки, значения которых — ЛЮДИ. Перекос по такому разрезу остаётся
#: поводом разобраться, а не приговором: доля потерь у сотрудника складывается
#: и из того, какие сделки ему достались. Назначать виноватого статистикой —
#: худший вид ошибки, он выглядит как результат.
#: Подразделение — тоже люди, и разрез по нему требует той же осторожности.
#: Пока в списке стояли только личные роли, находка «в отделе Б бросают вдвое
#: чаще» превращалась в действие «перевести выдачу из отдела Б в отдел А» —
#: бессмыслицу, которую нельзя ни выполнить, ни оспорить.
_PEOPLE_WORDS = (
    "сотрудник", "работник", "менеджер", "агент", "оператор", "продавец",
    "кассир", "врач", "инспектор", "куратор", "ответственн", "исполнител",
    "employee", "officer", "manager", "agent", "operator", "seller", "staff",
    "xodim", "menejer",
    "отдел", "департамент", "подразделен", "команда", "смена",
    "преподавател", "учител", "педагог", "тренер", "наставник",
    "бригад", "department", "team", "teacher", "instructor", "shift",
)

#: слова, которые СОДЕРЖАТ признак людей, но людьми не являются. «Группа
#: товаров» и «мастер-класс» — это товар и услуга, и перенос объёма между
#: ними как раз выполним. Приняв их за людей, разбор подменял конкретное
#: действие расплывчатым «разобраться, почему».
#: Сами «группа» и «мастер» из списка убраны: у них слишком много не-людских
#: значений, чтобы отбиваться исключениями поодиночке.
_NOT_PEOPLE_WORDS = (
    "командн", "командиров", "сменност", "сменн",
)

#: слова, по которым видно, что перед нами КРЕДИТНЫЙ портфель. Только у него
#: есть «выдача», «портфель» и «срок кредита» — у остальных этих понятий нет,
#: и печатать их всем подряд значит писать чужой отчёт.
#: Слова подобраны так, чтобы НЕ срабатывать вне кредита: «выдача» бывает и у
#: дипломов, «погашение» — у обязательств, «процентный» — у процента
#: выполнения плана. Ошибиться здесь значит написать школе отчёт про портфель,
#: поэтому здесь только то, что вне кредита не встречается.
_CREDIT_WORDS = (
    "кредит", "credit", "заём", "заем", "займ", "ссуд", "loan", "просроч",
    "портфел", "dpd", "npl", "транш", "аннуитет", "principal", "заёмщик",
    "заемщик", "borrower", "пск", "пдн",
)

#: слова, которыми называют ЭКСПОЗИЦИЮ — то, чем клиент рискует
_EXPOSURE_WORDS = (
    "сумма", "amount", "баланс", "balance", "задолженност", "долг", "debt",
    "principal", "outstanding", "объем", "объём", "volume", "выручк", "revenue",
    "оборот", "turnover", "стоимост", "лимит", "limit", "summa", "qoldiq",
)


#: частицы отрицания перед словом-исходом. Без их учёта колонка «На 12405
#: [Не просрочен]» считается просрочкой — по подстроке «просроч» внутри
#: отрицания, — и платформа объявляет неблагоприятным ровно то, что здорово.
_NEGATIONS = ("не ", "не", "нет ", "без ", "no ", "non", "not ", "yo'q", "yoq")


#: короче этого слова ищутся только с НАЧАЛА слова. Иначе «иск» находится
#: внутри «риск-ованный», «суд» — внутри «по-суда», и целые признаки клиента
#: объявляются потерями по совпадению букв в середине чужого слова.
_SHORT_WORD = 5

_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)


def _negated(low: str, at: int) -> bool:
    """Стоит ли перед словом на позиции ``at`` частица отрицания.

    Частица должна быть ОТДЕЛЬНЫМ словом или приставкой в начале слова.
    Проверка «строка заканчивается на не» без этого условия срабатывает внутри
    чужих слов: «внутрен-не просроченные» читалось бы как отрицание просрочки,
    и настоящая колонка потерь молча выпадала бы из разбора.
    """
    for neg in _NEGATIONS:
        tail = neg.rstrip()
        j = at - len(neg)
        if j < 0 or low[j:at] != neg:
            j = at - len(tail)
            if j < 0 or low[j:at] != tail:
                continue
        if j == 0 or not _LETTER.match(low[j - 1]):
            return True            # частица начинает слово -- это отрицание
    return False


def _has(name: str, words: Tuple[str, ...]) -> bool:
    """Есть ли в имени слово из словаря — с поправкой на отрицание и середину слова."""
    low = str(name or "").lower()
    for w in words:
        start = 0
        while True:
            i = low.find(w, start)
            if i < 0:
                break
            start = i + 1
            if len(w) < _SHORT_WORD and i > 0 and _LETTER.match(low[i - 1]):
                continue           # это середина другого слова, а не наше слово
            if not _negated(low, i):
                return True        # хотя бы одно НЕотрицаемое упоминание
    return False


def _is_adverse_name(name: str) -> bool:
    """Названо ли ЭТО потерями — с учётом слов, которые лишь похожи на них.

    Отдельная функция, а не ``_has(name, _ADVERSE_WORDS)`` в шести местах:
    исключения («пропускная способность», «отказоустойчивость») должны
    действовать ВЕЗДЕ, где решается, что считать неблагоприятным. Оставь одно
    место без них — и там колонка производительности снова станет потерями.
    """
    if _has(name, _NOT_ADVERSE_WORDS):
        return False
    return _has(name, _ADVERSE_WORDS)


def _is_people_name(name: str) -> bool:
    """Названо ли ЭТО людьми — с учётом слов, которые лишь похожи на них."""
    if _has(name, _NOT_PEOPLE_WORDS):
        return False
    return _has(name, _PEOPLE_WORDS)


def _is_outcome_label(values: List[Any]) -> bool:
    """Категориальный признак, ЗНАЧЕНИЯ которого — сами метки исхода.

    «Тип классификации» со значениями «Хороший / Сомнительный / Безнадежный»
    — это оценка того же исхода, что мы измеряем. Резать потери по такому
    признаку значит рассуждать по кругу: связь найдётся всегда и будет
    идеальной, а действие выйдет бессмысленным вроде «перенести объём из
    субстандартных в безнадёжные».
    """
    seen = {str(v).strip() for v in values if str(v).strip()}
    if len(seen) < 2 or len(seen) > MAX_CARDINALITY:
        return False
    return any(_is_adverse_name(v) for v in seen)


def _is_identifier(values: List[Any]) -> bool:
    """Идентификатор ли это, а не измеримая величина.

    ПИНФЛ, номер телефона, номер договора — числа огромного порядка, и по массе
    они забивают любую настоящую сумму. Признак не в величине, а в поведении:
    значения почти не повторяются, целые и все одной длины. Складывать такое
    бессмысленно — а разбор, выбиравший величину по массе, выбирал именно их и
    насчитывал «экспозицию» в квадриллионах.
    """
    nums = [_num(v) for v in values]
    good = [x for x in nums if x is not None]
    if len(good) < 4:
        return False
    if any(x != int(x) for x in good):
        return False                       # есть дробная часть — это величина
    uniq = len(set(good)) / len(good)
    widths = {len(str(abs(int(x)))) for x in good}
    if uniq >= 0.9 and len(widths) == 1 and max(widths) >= 6:
        return True                        # почти все разные, одной длины, длинные
    return uniq >= 0.98 and max(widths) >= 9


_NUM_RE = re.compile(r"^-?[\d\s ]+([.,]\d+)?$")


def _num(raw: Any) -> Optional[float]:
    """Число из ячейки, терпимо к пробелам-разделителям и запятой."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    s = str(raw or "").strip()
    if not s or not _NUM_RE.match(s):
        return None
    try:
        return float(s.replace(" ", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None


def _date(raw: Any) -> Optional[datetime.date]:
    s = str(raw or "").strip()[:10]
    if len(s) != 10:
        return None
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        return None


def _wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Доверительный интервал доли по Уилсону.

    Обычная доля ``k/n`` на малых сегментах врёт уверенно: пять плохих из
    девяти дают «56%», и это выглядит как открытие, хотя истинная доля может
    быть и 27%, и 81%. Интервал не даёт выдать такой шум за находку.
    """
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    d = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(max(0.0, p * (1 - p) / n + z * z / (4 * n * n))) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Segment:
    """Один разрез данных клиента и что в нём происходит."""
    dimension: str
    value: str
    n: int = 0
    bad: int = 0
    exposure: float = 0.0
    adverse: float = 0.0

    @property
    def bad_rate(self) -> float:
        return self.bad / self.n if self.n else 0.0

    @property
    def bounds(self) -> Tuple[float, float]:
        return _wilson(self.bad, self.n)

    def to_dict(self) -> Dict[str, Any]:
        lo, hi = self.bounds
        return {"dimension": self.dimension, "value": self.value, "n": self.n,
                "bad": self.bad, "bad_rate": round(self.bad_rate, 4),
                "ci_low": round(lo, 4), "ci_high": round(hi, 4),
                "exposure": round(self.exposure, 2),
                "adverse": round(self.adverse, 2)}


@dataclass
class Finding:
    """Расхождение, найденное в данных. Основание будущего действия."""
    dimension: str
    heavy: List[Segment] = field(default_factory=list)
    healthy: List[Segment] = field(default_factory=list)
    base_rate: float = 0.0
    lift: float = 0.0
    exposure_at_risk: float = 0.0
    text: str = ""
    #: не пусто -- находка объясняется другим признаком, действовать по ней нельзя
    explained_away: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"dimension": self.dimension, "text": self.text,
                "explained_away": self.explained_away,
                "base_rate": round(self.base_rate, 4), "lift": round(self.lift, 2),
                "exposure_at_risk": round(self.exposure_at_risk, 2),
                "heavy": [s.to_dict() for s in self.heavy],
                "healthy": [s.to_dict() for s in self.healthy]}


@dataclass
class DerivedAction:
    """Действие, выведенное из данных. Формулировка содержит имена сегментов."""
    text: str
    dimension: str = ""
    move_from: List[str] = field(default_factory=list)
    move_to: List[str] = field(default_factory=list)
    exposure: float = 0.0
    rationale: str = ""
    #: разрез назван по людям — вывод остаётся поводом разобраться
    about_people: bool = False
    #: как действие ложится на параметры симуляции рынка
    levers: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {"text": self.text, "dimension": self.dimension,
                "move_from": list(self.move_from), "move_to": list(self.move_to),
                "exposure": round(self.exposure, 2), "rationale": self.rationale,
                "about_people": self.about_people, "levers": dict(self.levers)}


@dataclass
class Dynamics:
    """Как менялся объём во времени — и можно ли этому верить.

    У среза открытых позиций смещение работает в одну сторону: старые сделки
    из него выбывают по мере погашения, поэтому ранние периоды выглядят
    МЕНЬШЕ, чем были. Отсюда следует несимметричный вывод, который и есть
    самое ценное в этом расчёте:

    * увидели падение — оно настоящее и вдобавок ЗАНИЖЕНО, потому что смещение
      играло против того, чтобы его заметить;
    * увидели рост — сказать нельзя ничего: ровно так же выглядит смещение.

    Без этого различения обе картины читались бы одинаково уверенно, и одна из
    двух была бы враньём.
    """
    early_n: int = 0
    late_n: int = 0
    early_sum: float = 0.0
    late_sum: float = 0.0
    split: str = ""
    open_snapshot: bool = False
    #: язык описания — из :attr:`Shape.vocabulary`. «Выдача» и «кредиты» есть
    #: только у кредитного портфеля; всем остальным это чужие слова.
    vocabulary: str = "general"
    #: помесячный ряд (месяц, сделок, сумма) — чтобы в отчёте показать не одну
    #: цифру «упало на 21%», а когда именно начался спад и был ли он ровным
    months: List[Tuple[str, int, float]] = field(default_factory=list)

    @property
    def change_n(self) -> float:
        return (self.late_n - self.early_n) / self.early_n if self.early_n else 0.0

    @property
    def change_sum(self) -> float:
        return ((self.late_sum - self.early_sum) / self.early_sum
                if self.early_sum else 0.0)

    @property
    def falling(self) -> bool:
        return self.change_n < 0 or self.change_sum < 0

    @property
    def trustworthy(self) -> bool:
        """Можно ли опереться на этот вывод, зная смещение среза."""
        return (not self.open_snapshot) or self.falling

    @property
    def text(self) -> str:
        if not self.early_n or not self.late_n:
            return "периодов для сравнения не набралось"
        n, s = self.change_n * 100, self.change_sum * 100
        credit = self.vocabulary == "credit"
        what = "выдача" if credit else "объём"
        way = ("упала" if credit else "упал") if self.falling else \
              ("выросла" if credit else "вырос")
        live = "действующие кредиты" if credit else "незакрытые сделки"
        closed = "погашенные" if credit else "завершённые"
        head = (f"С {self.split} {what} {way}: сделок на {abs(n):.0f}%, "
                f"денег на {abs(s):.0f}% по сравнению с предыдущим периодом.")
        if not self.open_snapshot:
            return head
        if self.falling:
            return (head + f" Падение реальное и, скорее всего, глубже: в "
                    f"выгрузке только {live}, {closed} в неё не попали. Из-за "
                    f"этого прошлые месяцы выглядят слабее, чем были на самом "
                    f"деле.")
        return (head + f" Но опираться на этот рост нельзя: в выгрузке только "
                f"{live}. Старые уже {closed} и в файл не попали, поэтому "
                f"прошлое кажется меньше, чем было, — рост может быть бумажным. "
                f"Нужна выгрузка вместе с закрытыми сделками.")

    def to_dict(self) -> Dict[str, Any]:
        return {"early_n": self.early_n, "late_n": self.late_n,
                "early_sum": round(self.early_sum, 2),
                "late_sum": round(self.late_sum, 2),
                "change_n": round(self.change_n, 4),
                "change_sum": round(self.change_sum, 4),
                "split": self.split, "falling": self.falling,
                "trustworthy": self.trustworthy, "text": self.text,
                "months": [[m, n, round(s, 2)] for m, n, s in self.months]}


@dataclass
class Speed:
    """Через сколько месяцев изменение в выдаче станет видно в портфеле.

    Считается по фактическим срокам сделок разреза: портфель обновляется не
    быстрее, чем оборачивается. Это прямой ответ на «чтобы эффект был виден
    сразу же» — и обычно ответ неприятный: в длинных продуктах не бывает
    «сразу», сколько бы усилий туда ни вложили.
    """
    dimension: str = ""
    value: str = ""
    months: float = 0.0
    n: int = 0
    exposure: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {"dimension": self.dimension, "value": self.value,
                "months": round(self.months, 1), "n": self.n,
                "exposure": round(self.exposure, 2)}


@dataclass
class EntityFacts:
    """Факты не о строках, а о том, КТО за ними стоит.

    Слепое пятно, которое это закрывает. Разбор по разрезам смотрит на каждую
    строку как на отдельную запись и потому не видит ничего, что живёт в
    ОТНОШЕНИЯХ между строками: один и тот же человек, взявший дважды; тот, кто
    был и перестал приходить; десять клиентов, на которых висит половина
    денег. Колонка с именем или номером человека для разреза не годится — в
    ней сотни разных значений, — и разбор её честно отбрасывает. Но повторность
    не разрез ПО личности, а факт, ВЫВЕДЕННЫЙ из неё: сгруппировать и
    посчитать. Такой операции у платформы не было.
    """
    field: str = ""
    n_entities: int = 0
    n_records: int = 0
    repeat_entities: int = 0
    repeat_records: int = 0
    repeat_bad_rate: float = 0.0
    once_bad_rate: float = 0.0
    repeat_ticket: float = 0.0
    once_ticket: float = 0.0
    top_share: float = 0.0          # доля денег на 10% крупнейших
    open_snapshot: bool = False
    #: язык описания — из :attr:`Shape.vocabulary`
    vocabulary: str = "general"

    @property
    def repeat_share(self) -> float:
        return self.repeat_entities / self.n_entities if self.n_entities else 0.0

    @property
    def repeat_is_worse(self) -> Optional[bool]:
        """Хуже ли повторные. ``None`` — разница слишком мала, чтобы говорить."""
        if not self.repeat_records or self.repeat_records < MIN_SEGMENT:
            return None
        lo_r, hi_r = _wilson(round(self.repeat_bad_rate * self.repeat_records),
                             self.repeat_records)
        once_n = self.n_records - self.repeat_records
        if once_n < MIN_SEGMENT:
            return None
        lo_o, hi_o = _wilson(round(self.once_bad_rate * once_n), once_n)
        if lo_r > hi_o:
            return True
        if lo_o > hi_r:
            return False
        return None

    @property
    def text(self) -> str:
        if not self.n_entities:
            return ""
        parts = [f"В выгрузке {_plural(self.n_records, 'сделка', 'сделки', 'сделок')}"
                 f" и {_plural(self.n_entities, 'клиент', 'клиента', 'клиентов')}."]
        credit = self.vocabulary == "credit"
        take = "берут" if credit else "обращаются"
        loss = "списаний" if credit else "неблагополучных случаев"
        second = ("почему второй заём хуже первого" if credit else
                  "почему второе обращение выходит хуже первого")
        grow = "выдачу" if credit else "продажи"
        if self.repeat_entities:
            parts.append(f"Повторно {take} {_pct(self.repeat_share)} из них — "
                         f"это {_plural(self.repeat_records, 'сделка', 'сделки', 'сделок')}.")
            worse = self.repeat_is_worse
            if worse is True:
                parts.append(f"И это плохая новость: у повторных {loss} "
                             f"{_pct(self.repeat_bad_rate)} против "
                             f"{_pct(self.once_bad_rate)} у разовых. Наращивать "
                             f"{grow} «своим» — не выход, сначала надо понять, "
                             f"{second}.")
            elif worse is False:
                parts.append(f"И это ваш самый дешёвый канал: у повторных "
                             f"{loss} {_pct(self.repeat_bad_rate)} против "
                             f"{_pct(self.once_bad_rate)} у разовых, а "
                             f"привлекать их заново не нужно.")
            else:
                parts.append("Разница в качестве между повторными и разовыми "
                             "в пределах случайности — по этим данным сказать "
                             "нельзя.")
        else:
            parts.append("Повторных обращений в выгрузке нет: каждый клиент "
                         "встречается один раз.")
        if self.top_share > 0:
            parts.append(f"На десятую часть самых крупных клиентов приходится "
                         f"{_pct(self.top_share)} всех выданных денег.")
        return " ".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return {"field": self.field, "n_entities": self.n_entities,
                "n_records": self.n_records,
                "repeat_entities": self.repeat_entities,
                "repeat_records": self.repeat_records,
                "repeat_share": round(self.repeat_share, 4),
                "repeat_bad_rate": round(self.repeat_bad_rate, 4),
                "once_bad_rate": round(self.once_bad_rate, 4),
                "repeat_ticket": round(self.repeat_ticket, 2),
                "once_ticket": round(self.once_ticket, 2),
                "repeat_is_worse": self.repeat_is_worse,
                "top_share": round(self.top_share, 4),
                "text": self.text}


@dataclass
class Shape:
    """Что модуль понял про поданную таблицу."""
    rows: int = 0
    exposure_field: str = ""
    adverse_field: str = ""
    #: исход записан НЕ числом, а меткой («бросил обучение», «уволен»).
    #: Числовой колонки потерь у неденежных данных нет вовсе, и пока исход
    #: искался только среди чисел, у таких клиентов разбора не выходило.
    adverse_is_label: bool = False
    #: какие именно значения метки считаются неблагоприятными. Показывается
    #: вместе с выводом: ошибиться здесь — перевернуть его целиком.
    adverse_bad_values: List[str] = field(default_factory=list)
    dimensions: List[str] = field(default_factory=list)
    date_field: str = ""
    end_date_field: str = ""
    open_snapshot: bool = False
    caveats: List[str] = field(default_factory=list)
    #: чем ещё МОГ оказаться неблагоприятный исход -- выбор показывается, а не
    #: делается втихую: ошибиться здесь значит перевернуть все выводы
    adverse_candidates: List[str] = field(default_factory=list)
    #: колонки, отброшенные как номера/имена
    identifiers: List[str] = field(default_factory=list)
    #: признаки, не взятые в измерения, чтобы не рассуждать по кругу
    excluded_dimensions: List[str] = field(default_factory=list)
    #: сколько итоговых строк отчёта исключено из расчёта
    total_rows_dropped: int = 0
    #: каким языком описывать находки: ``credit`` или ``general``.
    #:
    #: Решение названо ОДИН раз и здесь, потому что раньше его принимал каждый
    #: кусок текста по отдельности — и все одинаково: «портфель», «выдача»,
    #: «срок кредита», «списания». Клиенту не из банка это читалось как чужой
    #: отчёт, и вслед за словами он переставал верить цифрам, которые как раз
    #: были верны.
    vocabulary: str = "general"

    #: ВСЕ имена колонок. Нужны отдельно от разрезов и идентификаторов: есть
    #: колонки, не попадающие ни туда, ни туда — например «Клиент», где
    #: значений слишком много для разреза и слишком мало уникальных для
    #: номера. Именно в такой колонке живёт самое ценное (повторные
    #: обращения), и без общего списка её не видно ни модели, ни проверке.
    columns: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"rows": self.rows, "exposure_field": self.exposure_field,
                "adverse_field": self.adverse_field,
                "vocabulary": self.vocabulary,
                "adverse_is_label": self.adverse_is_label,
                "adverse_bad_values": list(self.adverse_bad_values),
                "adverse_candidates": list(self.adverse_candidates),
                "dimensions": list(self.dimensions),
                "identifiers": list(self.identifiers),
                "columns": list(self.columns),
                "excluded_dimensions": list(self.excluded_dimensions),
                "date_field": self.date_field,
                "open_snapshot": self.open_snapshot,
                "caveats": list(self.caveats)}


# ----------------------------------------------------------------- разбор формы
def drop_total_rows(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]],
                                                         List[Dict[str, Any]]]:
    """Убрать итоговые строки отчёта. Возвращает (данные, что убрали).

    Учётные выгрузки почти всегда заканчиваются строкой «Итого». Для разбора
    это не запись, а сумма всех остальных, и принятая за обычную запись она
    УДВАИВАЕТ каждую денежную величину: портфель, средний чек, объём под
    риском. Ничего при этом не падает и не выглядит подозрительно — цифры
    просто вдвое больше настоящих.

    Признак берётся не по слову «Итого» (его может не быть, а язык выгрузки
    любой), а по поведению: значение в числовой колонке примерно равно сумме
    всех прочих строк, а описательные поля у такой строки пусты.
    """
    if len(rows) < 4:
        return list(rows), []
    cols = _columns(rows)
    # Колонки, ПО КОТОРЫМ имеет смысл сверять сумму: числовые и не сплошь
    # нулевые. Отдельно от них — вопрос «описательное ли это поле»: колонка из
    # одних нулей всё равно числовая, и её «0.00» в итоговой строке не делает
    # строку осмысленной записью. Смешение этих двух понятий и не давало
    # распознать итог: девять нулевых колонок засчитывались как заполненные.
    measures = [name for name, vals in cols.items()
                if len([x for x in (_num(v) for v in vals) if x is not None])
                >= len(rows) * MIN_COVERAGE
                and any(x for x in (_num(v) for v in vals) if x is not None)]
    if not measures:
        return list(rows), []

    kept, dropped = [], []
    for i, r in enumerate(rows):
        looks_total = False
        for name in measures:
            here = _num(r.get(name)) or 0.0
            if here <= 0:
                continue
            others = sum(_num(rows[j].get(name)) or 0.0
                         for j in range(len(rows)) if j != i)
            # значение строки ≈ сумма всех остальных: это агрегат, а не запись
            if others > 0 and abs(here - others) <= others * 0.02:
                looks_total = True
                break
        if looks_total:
            # вторая подпись итоговой строки: у неё нет описания — ни имени, ни
            # даты, ни продукта. Описательным считаем то, что НЕ число.
            described = sum(1 for v in r.values()
                            if str(v or "").strip() and _num(v) is None)
            if described <= 1:
                dropped.append(r)
                continue
        kept.append(r)
    return (kept, dropped) if dropped else (list(rows), [])


def _columns(rows: List[Dict[str, Any]]) -> Dict[str, List[Any]]:
    cols: Dict[str, List[Any]] = {}
    for r in rows:
        for k, v in r.items():
            cols.setdefault(str(k), []).append(v)
    return cols


def read_shape(rows: List[Dict[str, Any]]) -> Shape:
    """Понять форму таблицы, не зная ни отрасли, ни названий полей."""
    rows, totals = drop_total_rows(rows)
    sh = Shape(rows=len(rows))
    if totals:
        sh.total_rows_dropped = len(totals)
        sh.caveats.append(
            f"В выгрузке найдена итоговая строка отчёта ({len(totals)} шт) — "
            f"она исключена из расчёта. Принятая за обычную запись, такая "
            f"строка удваивает все суммы: и портфель, и средний чек.")
    if not rows:
        return sh
    cols = _columns(rows)
    sh.columns = list(cols)
    n = len(rows)

    numeric: Dict[str, Dict[str, float]] = {}
    dated: Dict[str, List[datetime.date]] = {}
    for name, vals in cols.items():
        nums = [_num(v) for v in vals]
        good = [x for x in nums if x is not None]
        dts = [d for d in (_date(v) for v in vals) if d is not None]
        if len(dts) >= n * MIN_COVERAGE:
            dated[name] = dts
            continue                       # дата -- это не числовая величина
        if len(good) >= n * MIN_COVERAGE and good:
            if _is_identifier(vals):
                sh.identifiers.append(name)
                continue                   # номер -- не величина, складывать нечего
            zeros = sum(1 for x in good if x == 0.0)
            numeric[name] = {"zero_share": zeros / len(good),
                             "total": sum(abs(x) for x in good),
                             "nonzero": len(good) - zeros}

    # экспозиция: сперва та, что названа величиной по смыслу, и лишь при
    # отсутствии таких -- наибольшая по массе
    body = {k: v for k, v in numeric.items()
            if v["zero_share"] < ADVERSE_ZERO_SHARE
            and not _is_adverse_name(k)}
    named = {k: v for k, v in body.items() if _has(k, _EXPOSURE_WORDS)}
    pool = named or body
    if pool:
        sh.exposure_field = max(pool, key=lambda k: pool[k]["total"])

    # исход: по форме отбираются КАНДИДАТЫ, а выбор среди них -- по смыслу.
    # Защита (залог, страховка, гарантия) отбрасывается сразу: форма у неё та
    # же, что у потери, и по форме её не отличить.
    cand = {k: v for k, v in numeric.items()
            if v["zero_share"] >= ADVERSE_ZERO_SHARE and v["nonzero"] >= 3
            and v["total"] > 0 and k != sh.exposure_field
            and not _has(k, _PROTECTIVE_WORDS)
            # Колонка, чьё имя прямо говорит, что она НЕ потери («пропускная
            # способность», «отказоустойчивость»), не может быть выбрана
            # потерями даже по форме. Форма у неё та же — у большинства ноль,
            # у части много, — и без этой строки разбор объявлял худшими как
            # раз самые производительные маршруты, приложив честную оговорку,
            # которую никто не читает.
            and not _has(k, _NOT_ADVERSE_WORDS)}
    by_name = {k: v for k, v in cand.items() if _is_adverse_name(k)}
    if by_name:
        sh.adverse_field = max(by_name, key=lambda k: by_name[k]["total"])
    sh.adverse_candidates = sorted(cand, key=lambda k: -cand[k]["total"])

    # измерения: категориальные, немного значений, хорошее покрытие.
    # Признак-исход в измерения не берётся: резать потери по метке этих же
    # потерь -- рассуждение по кругу, оно всегда «находит» идеальную связь.
    for name, vals in cols.items():
        if name in numeric or name in dated or name in sh.identifiers:
            continue
        if _is_adverse_name(name) or _is_outcome_label(vals):
            sh.excluded_dimensions.append(name)
            continue
        filled = [str(v).strip() for v in vals if str(v).strip()]
        if len(filled) < n * MIN_COVERAGE:
            continue
        uniq = set(filled)
        if len(uniq) >= len(filled) * 0.9:
            sh.identifiers.append(name)    # почти все значения разные -- это имя/номер
            continue
        if 2 <= len(uniq) <= MAX_CARDINALITY:
            sh.dimensions.append(name)

    if dated:
        # дата начала -- самая ранняя по медиане; дата окончания -- самая поздняя
        order = sorted(dated, key=lambda k: sorted(dated[k])[len(dated[k]) // 2])
        sh.date_field = order[0]
        if len(order) > 1:
            sh.end_date_field = order[-1]
            today = datetime.date.today()
            future = sum(1 for d in dated[order[-1]] if d > today)
            if future >= len(dated[order[-1]]) * 0.5:
                sh.open_snapshot = True
                sh.caveats.append(
                    "В выгрузке только действующие сделки — закрытые в неё не "
                    "попали. Из-за этого прошлые месяцы выглядят слабее, чем "
                    "были: часть тогдашних сделок уже погашена и из файла ушла. "
                    "Отсюда простое правило чтения: если видно ПАДЕНИЕ — оно "
                    "настоящее и на деле глубже; если виден РОСТ — он может "
                    "быть бумажным, проверять по нему нельзя. Чтобы снять эту "
                    "оговорку, нужна выгрузка вместе с закрытыми сделками.")
    # Исход МЕТКОЙ — последняя попытка, когда числовой колонки потерь нет.
    # У неденежных данных её обычно и не бывает: исход записан словом —
    # «бросил обучение», «уволен», «отказ». Пока исход искался только среди
    # чисел, у такого клиента разбора не выходило вовсе, и платформа честно
    # говорила «считать не по чему» — а отвечала при этом кредитным рычагом.
    if not sh.adverse_field:
        label_field, bad_values = _label_outcome(cols, n)
        if label_field:
            sh.adverse_field = label_field
            sh.adverse_is_label = True
            sh.adverse_bad_values = bad_values
            if label_field in sh.dimensions:
                sh.dimensions.remove(label_field)   # резать исход по нему же — круг
            if label_field not in sh.excluded_dimensions:
                sh.excluded_dimensions.append(label_field)
            sh.caveats.append(
                f"Колонки потерь в деньгах нет, поэтому за неблагоприятный исход "
                f"принята метка «{label_field}» со значениями "
                f"{_join(bad_values, limit=4)}. Проверьте этот выбор: если он "
                f"неверен, неверны и все выводы ниже.")

    # Догадка ПО ФОРМЕ — самая последняя, после всего названного.
    #
    # Порядок здесь и есть содержание правила: сначала колонка, НАЗВАННАЯ
    # потерями, потом колонка, чьи ЗНАЧЕНИЯ названы исходом, и только потом
    # догадка «у большинства ноль, у части много». Раньше догадка стояла
    # второй и обгоняла метку: у выгрузки со «Статусом студента» и любой
    # разреженной числовой колонкой исходом становилась числовая — то есть
    # догадка побеждала прямое указание.
    if not sh.adverse_field and cand:
        sh.adverse_field = max(cand, key=lambda k: cand[k]["total"])
        sh.caveats.append(
            f"Ни одна колонка не названа потерями прямо, поэтому за них принята "
            f"«{sh.adverse_field}» — по тому, как в ней распределены значения. "
            f"Это предположение: проверьте его, прежде чем опираться на выводы.")

    if not sh.adverse_field:
        sh.caveats.append("В выгрузке нет ни колонки потерь, ни колонки с "
                          "исходом — ни просрочки и списаний, ни метки вроде "
                          "«отказ» или «ушёл». Считать долю неблагополучных "
                          "случаев не по чему.")

    # Каким языком описывать находки — решается ОДИН раз и по именам колонок
    # самого клиента. «Портфель» и «выдача» есть у кредитного портфеля и
    # больше ни у кого; печатать их всем подряд — писать чужой отчёт.
    if any(_has(name, _CREDIT_WORDS) for name in sh.columns):
        sh.vocabulary = "credit"
    return sh


def _label_outcome(cols: Dict[str, List[Any]],
                   n: int) -> Tuple[str, List[str]]:
    """Найти категориальную колонку-исход и её неблагоприятные значения.

    Годится только колонка, в которой ЕСТЬ ОБА исхода: сплошь «бросил» —
    это не признак, а константа, по ней ничего не различить.

    Args:
        cols: колонки таблицы значениями.
        n: сколько строк в таблице.

    Returns:
        Пара «имя колонки, список плохих значений». Пустая пара, если
        подходящей колонки нет — без догадок.
    """
    best: Tuple[str, List[str]] = ("", [])
    best_bad = 0
    for name, vals in cols.items():
        filled = [str(v).strip() for v in vals if str(v).strip()]
        if len(filled) < n * MIN_COVERAGE:
            continue
        uniq = {v for v in filled}
        if not (2 <= len(uniq) <= MAX_CARDINALITY):
            continue
        bad_values = sorted(v for v in uniq if _is_adverse_name(v))
        if not bad_values or len(bad_values) == len(uniq):
            continue                     # нет второго исхода — различать нечего
        bad_rows = sum(1 for v in filled if v in set(bad_values))
        if bad_rows < 3 or bad_rows > len(filled) * 0.95:
            continue
        if bad_rows > best_bad:
            best, best_bad = (name, bad_values), bad_rows
    return best


def is_adverse(row: Dict[str, Any], shape: Shape) -> bool:
    """Неблагоприятен ли исход в этой строке — числом или меткой.

    Одна проверка на весь модуль. Раньше условие ``_num(...) > 0`` было
    выписано в шести местах, и метка-исход не могла появиться, не разойдясь
    с одним из них.
    """
    if not shape.adverse_field:
        return False
    raw = row.get(shape.adverse_field)
    if shape.adverse_is_label:
        return str(raw or "").strip() in set(shape.adverse_bad_values)
    return (_num(raw) or 0.0) > 0


def adverse_weight(row: Dict[str, Any], shape: Shape) -> float:
    """Насколько тяжёл неблагоприятный исход строки.

    У метки веса нет: «бросил» — это один случай, а не сумма. Считать её за
    единицу честнее, чем придумывать ей деньги.
    """
    if not shape.adverse_field:
        return 0.0
    if shape.adverse_is_label:
        return 1.0 if is_adverse(row, shape) else 0.0
    return _num(row.get(shape.adverse_field)) or 0.0


def exposure_of(row: Dict[str, Any], shape: Shape) -> float:
    """Чем рискует клиент в этой строке.

    Когда денежной колонки нет — рискует одним случаем. Прежде отсутствие
    суммы обрывало разбор целиком (``find_findings`` выходил пустым), хотя
    доли по разрезам считаются и без денег: «у этих бросают вдвое чаще» —
    вывод, для которого сумма не нужна.
    """
    if not shape.exposure_field:
        return 1.0
    return _num(row.get(shape.exposure_field)) or 0.0


# --------------------------------------------------------------- поиск находок
def параметры_находок(явные: Optional[Dict[str, Any]] = None) -> Dict[str, float]:
    """Пороги находок: явные (проверка кандидата агентом самоулучшения), иначе
    принятый пакет ``рекомендации``, иначе константы модуля — поведение прежнее.

    ЗАЧЕМ (06.10.2026): агенты самоулучшения подбирают эти пороги по доле
    рекомендаций «перенести объём», которые оправдались на ИСТОРИИ
    (``iki/самоулучшение/задача_рекомендаций.py``). Код не меняется — меняется
    версионный пакет с откатом одним вызовом."""
    п = явные
    if п is None:
        try:
            from .самоулучшение import пакеты
            п = пакеты.текущий("рекомендации")
        except Exception:                                # noqa: BLE001
            п = None
    п = п or {}
    return {"MIN_LIFT": float(п.get("MIN_LIFT", MIN_LIFT)),
            "MIN_SEGMENT": int(п.get("MIN_SEGMENT", MIN_SEGMENT)),
            "WILSON_Z": float(п.get("WILSON_Z", 1.96))}


def segments_of(rows: List[Dict[str, Any]], dim: str, shape: Shape, *,
                min_segment: Optional[int] = None) -> List[Segment]:
    """Разрезать данные по измерению и посчитать, что в каждом разрезе."""
    min_segment = MIN_SEGMENT if min_segment is None else min_segment
    out: Dict[str, Segment] = {}
    for r in rows:
        key = str(r.get(dim) or "").strip()
        if not key:
            continue
        s = out.setdefault(key, Segment(dimension=dim, value=key))
        s.n += 1
        s.exposure += exposure_of(r, shape)
        if is_adverse(r, shape):
            s.bad += 1
            s.adverse += adverse_weight(r, shape)
    return [s for s in out.values() if s.n >= min_segment]


def find_findings(rows: List[Dict[str, Any]],
                  shape: Optional[Shape] = None, *,
                  параметры: Optional[Dict[str, Any]] = None) -> Tuple[Shape, List[Finding]]:
    """Найти расхождения, которые нельзя объяснить случайностью.

    ``параметры`` — пороги MIN_LIFT / MIN_SEGMENT / WILSON_Z; по умолчанию —
    принятый пакет агентов самоулучшения или константы модуля."""
    п_ = параметры_находок(параметры)
    min_lift, min_seg, z = п_["MIN_LIFT"], п_["MIN_SEGMENT"], п_["WILSON_Z"]
    # Итоговая строка отчёта выбрасывается ДО любого счёта: иначе она попадёт
    # и в доли по разрезам, и в объёмы, удвоив деньги.
    rows, _ = drop_total_rows(rows)
    sh = shape or read_shape(rows)
    out: List[Finding] = []
    # Требования к колонке суммы больше нет: без денег доли по разрезам
    # считаются точно так же — «у этих бросают вдвое чаще» не нуждается в
    # сумме. Прежнее условие обрывало разбор всякий раз, когда клиент подавал
    # данные не про деньги.
    if not rows or not sh.adverse_field:
        return sh, out

    total_n = len(rows)
    total_bad = sum(1 for r in rows if is_adverse(r, sh))
    base = total_bad / total_n if total_n else 0.0
    if base <= 0:
        return sh, out

    def _bounds(s: Segment) -> Tuple[float, float]:
        return _wilson(s.bad, s.n, z)

    for dim in sh.dimensions:
        segs = segments_of(rows, dim, sh, min_segment=min_seg)
        if len(segs) < 2:
            continue
        # Сегмент сравнивается с ОСТАЛЬНЫМИ, а не с целым, куда он сам входит.
        #
        # Это не уточнение, а условие того, что разбор вообще работает на
        # грубых разрезах. Пока сравнивали с общей базой, сама база тянулась
        # вверх подозреваемым сегментом — и тем сильнее, чем он крупнее. На
        # разрезе из двух значений (отдел А / отдел Б, поровну) сегмент почти
        # не мог оказаться в полтора раза выше базы, в которой он же и сидит
        # половиной веса, — и находка не появлялась НИКОГДА.
        #
        # Ровно так пропал вопрос про подразделения: у преподавателей 29%
        # против 12% у продаж — вдвое хуже, — но против общей базы 20% это
        # лишь 1.4×, ниже порога, и разбор молчал.
        dim_n = sum(s.n for s in segs)
        dim_bad = sum(s.bad for s in segs)

        def _rest(s: Segment) -> float:
            n = dim_n - s.n
            return (dim_bad - s.bad) / n if n else 0.0

        def _usable(s: Segment) -> bool:
            """Известна ли доля точнее, чем сам эффект, который она заявляет.

            Пять плохих из девяти — это «где-то от 27% до 81%». Разница с
            остальными при этом 46 пунктов, а разброс оценки — 54: платформа
            не знает долю даже с той точностью, о которой берётся судить.
            Действовать по такому числу нельзя, и показывать его как находку —
            тоже.

            Раньше такие сегменты отсеивались случайно: база сравнения была
            общей, здоровый сегмент не проходил порог, и находка не рождалась
            вовсе. Стоило починить базу — и «крошка» тут же стала выводом.
            Правило должно быть названо, а не получаться побочно.
            """
            lo, hi = _bounds(s)
            return (hi - lo) <= (s.bad_rate - _rest(s))

        # «тяжёлые» — нижняя граница интервала выше, чем у остальных: даже при
        # осторожной оценке в этом разрезе плохого больше, чем вне него.
        # Порог кратности не применяется, когда у остальных плохого НЕТ ВОВСЕ:
        # делить на ноль нечего, а случай этот — самый очевидный из возможных,
        # и отбрасывать его вместе с делением было бы ровно наоборот.
        heavy = [s for s in segs
                 if _bounds(s)[0] > _rest(s) and _usable(s)
                 and (_rest(s) <= 0 or s.bad_rate >= _rest(s) * min_lift)]
        # «здоровые» — верхняя граница ниже, чем у остальных
        healthy = [s for s in segs if _rest(s) > 0 and _bounds(s)[1] < _rest(s)]
        if not heavy or not healthy:
            continue
        heavy.sort(key=lambda s: -s.exposure)
        healthy.sort(key=lambda s: -s.exposure)
        at_risk = sum(s.exposure for s in heavy)
        worst = max(heavy, key=lambda s: s.bad_rate)
        # база находки — доля у ОСТАЛЬНЫХ по этому разрезу: с ней и сравнивали,
        # её и надо назвать в тексте, иначе цифры в выводе не сойдутся
        worst_base = _rest(worst)
        # У остальных плохого нет вовсе — кратность бесконечна. Ноль тут был бы
        # прямой ложью: «в 0.0 раза чаще» читается как «реже», а это самый
        # сильный из возможных перекосов.
        f = Finding(dimension=dim, heavy=heavy, healthy=healthy,
                    base_rate=worst_base,
                    lift=(worst.bad_rate / worst_base if worst_base > 0
                          else float("inf")),
                    exposure_at_risk=at_risk)
        share = at_risk / max(1e-9, sum(s.exposure for s in segs))
        f.text = _finding_text(sh, dim, heavy, healthy, worst_base, f.lift,
                               worst.bad_rate, share)
        out.append(f)
    out.sort(key=lambda f: -f.exposure_at_risk)
    return sh, out


def _finding_text(sh: Shape, dim: str, heavy: List[Segment],
                  healthy: List[Segment], base: float, lift: float,
                  worst_rate: float, share: float) -> str:
    """Находка словами — денежными или нет, смотря по тому, что за исход.

    Одна и та же арифметика описывается по-разному. «Списания по сделкам
    портфеля» — верно для кредитов и бессмысленно для учебного центра, где
    исход записан меткой «бросил обучение», а денег в выгрузке может не быть
    вовсе. Читатель, встретив чужие слова, перестаёт верить и цифрам.
    """
    heavy_names = _join([s.value for s in heavy])
    healthy_names = _join([s.value for s in healthy[:3]])
    best_healthy = _pct(max(s.bad_rate for s in healthy))
    # «в 0.0 раза чаще» читалось бы как «реже» — а это случай, когда у
    # остальных плохого нет вообще, то есть самый сильный перекос из всех
    times = (f"в {lift:.1f} раза чаще" if base > 0 else
             "а у остальных таких случаев нет вовсе")
    if sh.vocabulary == "credit":
        return (
            f"Потери сидят не по всему портфелю, а в конкретном месте. "
            f"Если разложить по «{dim}»: у {heavy_names} "
            f"списания идут по {_pct(worst_rate)} сделок против "
            f"{_pct(base)} у остальных — это {times}, "
            f"и на эту часть приходится {_pct(share)} всех выданных денег. "
            f"Для сравнения: у {healthy_names} "
            f"списаний не больше {best_healthy} при сопоставимом объёме.")

    # _join уже берёт значения в кавычки — вторые вокруг него дают ««…»»
    outcome = _join(sh.adverse_bad_values, limit=2)
    tail = (f" На эту часть приходится {_pct(share)} всего объёма по «{dim}»."
            if sh.exposure_field else
            f" На эту часть приходится {_pct(share)} всех записей по «{dim}».")
    return (
        f"Неблагополучные случаи распределены неравномерно. Если разложить по "
        f"«{dim}»: у {heavy_names} исход {outcome} встречается в "
        f"{_pct(worst_rate)} случаев против {_pct(base)} у остальных — это "
        f"{times}.{tail} Для сравнения: у {healthy_names} — не "
        f"больше {best_healthy} при сопоставимом объёме.")


def _terms(rows: List[Dict[str, Any]], shape: Shape) -> Dict[int, float]:
    """Срок сделки в днях по индексу строки — если в данных есть обе даты."""
    out: Dict[int, float] = {}
    if not (shape.date_field and shape.end_date_field):
        return out
    for i, r in enumerate(rows):
        a, b = _date(r.get(shape.date_field)), _date(r.get(shape.end_date_field))
        if a and b and b > a:
            out[i] = (b - a).days
    return out


def find_dynamics(rows: List[Dict[str, Any]], shape: Shape) -> Optional[Dynamics]:
    """Растёт объём или падает — по оси времени самих данных."""
    if not shape.date_field:
        return None
    dated = [(d, r) for r in rows
             if (d := _date(r.get(shape.date_field))) is not None]
    if len(dated) < MIN_SEGMENT * 4:
        return None
    dated.sort(key=lambda x: x[0])
    # Делим по РАВНЫМ отрезкам времени, а не пополам по числу сделок: деление
    # по счёту само задаёт одинаковые половины и прячет любое изменение темпа —
    # то есть отвечает «ничего не изменилось» на любых данных.
    span_days = (dated[-1][0] - dated[0][0]).days or 1
    edge = dated[0][0] + datetime.timedelta(days=span_days // 2)
    early = [(d, r) for d, r in dated if d <= edge]
    late = [(d, r) for d, r in dated if d > edge]
    dyn = Dynamics(split=edge.isoformat(), open_snapshot=shape.open_snapshot,
                   vocabulary=shape.vocabulary)
    dyn.early_n, dyn.late_n = len(early), len(late)
    dyn.early_sum = sum(exposure_of(r, shape) for _d, r in early)
    dyn.late_sum = sum(exposure_of(r, shape) for _d, r in late)

    by_month: Dict[str, List[float]] = {}
    for d, r in dated:
        key = d.strftime("%Y-%m")
        cell = by_month.setdefault(key, [0.0, 0.0])
        cell[0] += 1
        cell[1] += exposure_of(r, shape)
    dyn.months = [(m, int(v[0]), v[1]) for m, v in sorted(by_month.items())]
    return dyn


def overall_speed(rows: List[Dict[str, Any]], shape: Shape) -> Optional[Speed]:
    """Оборот портфеля ЦЕЛИКОМ — когда резать не по чему.

    У небольшой организации бывает один продукт и одно отделение: измерений
    нет, и разбор по разрезам не даёт ничего. Это не повод молчать про объём —
    срок оборота считается и без разрезов, а именно он отвечает на «когда
    будет видно».
    """
    terms = _terms(rows, shape)
    if len(terms) < MIN_SEGMENT:
        return None
    days = sorted(terms.values())
    return Speed(dimension="",
                 value=("весь портфель" if shape.vocabulary == "credit"
                        else "весь объём"),
                 months=days[len(days) // 2] / 30.44, n=len(days),
                 exposure=sum(exposure_of(r, shape) for r in rows))


def find_speed(rows: List[Dict[str, Any]], shape: Shape) -> List[Speed]:
    """Насколько быстро обновляется каждый разрез — в месяцах."""
    terms = _terms(rows, shape)
    if not terms:
        return []
    out: List[Speed] = []
    for dim in shape.dimensions:
        groups: Dict[str, List[Tuple[float, float]]] = {}
        for i, r in enumerate(rows):
            if i not in terms:
                continue
            key = str(r.get(dim) or "").strip()
            if key:
                groups.setdefault(key, []).append(
                    (terms[i], exposure_of(r, shape)))
        for val, items in groups.items():
            if len(items) < MIN_SEGMENT:
                continue
            days = sorted(t for t, _e in items)
            median = days[len(days) // 2]
            out.append(Speed(dimension=dim, value=val, months=median / 30.44,
                             n=len(items), exposure=sum(e for _t, e in items)))
    out.sort(key=lambda s: s.months)
    return out


#: колонка-личность: различных значений много (это не категория), но
#: повторы есть (иначе это номер строки, а не человек)
_ENTITY_MIN_DISTINCT = 0.30
_ENTITY_MAX_DISTINCT = 0.98
_ENTITY_MIN_REPEATS = 3


def find_entity_field(rows: List[Dict[str, Any]], shape: Shape) -> str:
    """Найти колонку, в которой записан КТО: клиент, заёмщик, контрагент.

    Не путать с разрезом. У разреза мало значений и много строк на каждое; у
    личности наоборот — значений почти столько же, сколько строк. Именно
    поэтому такая колонка отбрасывается при поиске разрезов и именно поэтому
    её надо подобрать отдельно.
    """
    n = len(rows)
    if n < MIN_SEGMENT * 2:
        return ""
    skip = {shape.exposure_field, shape.adverse_field,
            shape.date_field, shape.end_date_field}
    best, best_distinct = "", 0.0
    for name, raw in _columns(rows).items():
        if name in skip or not name:
            continue
        # Дата — не личность, хотя ведёт себя похоже: значений много и они
        # повторяются. Без этой проверки за «кто» принималась дата договора.
        if sum(1 for v in raw if _date(v) is not None) >= n * 0.5:
            continue
        filled = [v for v in (str(x or "").strip() for x in raw) if v]
        if len(filled) < n * MIN_COVERAGE:
            continue
        seen: Dict[str, int] = {}
        for v in filled:
            seen[v] = seen.get(v, 0) + 1
        distinct = len(seen) / len(filled)
        repeats = sum(1 for c in seen.values() if c > 1)
        if not (_ENTITY_MIN_DISTINCT <= distinct <= _ENTITY_MAX_DISTINCT):
            continue
        if repeats < _ENTITY_MIN_REPEATS:
            continue
        # Выбираем САМУЮ «личную» колонку — с наибольшей долей различных
        # значений. Прежний выбор по числу повторов был прямо противоположным
        # и вытаскивал наверх что угодно менее уникальное, чем человек.
        if distinct > best_distinct:
            best, best_distinct = name, distinct
    return best


def find_entities(rows: List[Dict[str, Any]],
                  shape: Optional[Shape] = None) -> Optional[EntityFacts]:
    """Посчитать факты о клиентах: повторность, качество повторных, концентрация."""
    rows, _ = drop_total_rows(rows)
    sh = shape or read_shape(rows)
    field = find_entity_field(rows, sh)
    if not field:
        return None
    ef = EntityFacts(field=field, n_records=len(rows),
                     open_snapshot=sh.open_snapshot,
                     vocabulary=sh.vocabulary)

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        key = str(r.get(field) or "").strip()
        if key:
            groups.setdefault(key, []).append(r)
    ef.n_entities = len(groups)
    if not groups:
        return None

    def bad(r: Dict[str, Any]) -> bool:
        return is_adverse(r, sh)

    def money(r: Dict[str, Any]) -> float:
        return exposure_of(r, sh)

    rep_rows: List[Dict[str, Any]] = []
    once_rows: List[Dict[str, Any]] = []
    for recs in groups.values():
        (rep_rows if len(recs) > 1 else once_rows).extend(recs)
    ef.repeat_entities = sum(1 for recs in groups.values() if len(recs) > 1)
    ef.repeat_records = len(rep_rows)
    if sh.adverse_field:
        if rep_rows:
            ef.repeat_bad_rate = sum(1 for r in rep_rows if bad(r)) / len(rep_rows)
        if once_rows:
            ef.once_bad_rate = sum(1 for r in once_rows if bad(r)) / len(once_rows)
    if rep_rows:
        ef.repeat_ticket = sum(money(r) for r in rep_rows) / len(rep_rows)
    if once_rows:
        ef.once_ticket = sum(money(r) for r in once_rows) / len(once_rows)

    if sh.exposure_field:
        by_entity = sorted((sum(money(r) for r in recs) for recs in groups.values()),
                           reverse=True)
        total = sum(by_entity)
        top_n = max(1, len(by_entity) // 10)
        if total > 0:
            ef.top_share = sum(by_entity[:top_n]) / total
    return ef


def explain_away(rows: List[Dict[str, Any]], f: Finding,
                 shape: Shape) -> Tuple[bool, str]:
    """Не объясняется ли находка другим признаком, а не тем, на который грешим.

    У сотрудника доля списаний втрое выше средней — но если ему достались
    именно те продукты и районы, где списывают все, то виноват портфель, а не
    человек. Без этой проверки платформа уверенно назначает виноватого чужой
    статистикой, и это худший вид ошибки: он выглядит как результат.

    Проверка простая и честная: внутри каждого уровня другого признака
    сравниваем «тяжёлые» разрезы с остальными. Если перевес держится в
    большинстве слоёв — находка своя. Если исчезает — она заимствованная, и
    так и говорится.
    """
    heavy = {s.value for s in f.heavy}
    for other in shape.dimensions:
        if other == f.dimension:
            continue
        kept = lost = 0
        covered = 0
        heavy_rows = 0
        strata: Dict[str, List[Tuple[bool, bool]]] = {}
        for r in rows:
            lvl = str(r.get(other) or "").strip()
            key = str(r.get(f.dimension) or "").strip()
            if not lvl or not key:
                continue
            bad = is_adverse(r, shape)
            is_heavy = key in heavy
            heavy_rows += 1 if is_heavy else 0
            strata.setdefault(lvl, []).append((is_heavy, bad))
        for lvl, obs in strata.items():
            ins = [b for h, b in obs if h]
            outs = [b for h, b in obs if not h]
            if len(ins) < MIN_SEGMENT or len(outs) < MIN_SEGMENT:
                continue          # слой слишком мал, чтобы что-то говорить
            covered += len(ins)
            if sum(ins) / len(ins) > sum(outs) / len(outs):
                kept += 1
            else:
                lost += 1
        # Считать нужно не число слоёв, а ОХВАТ: у двухуровневого признака
        # сравнимый слой обычно один, и требование «минимум два» пропускало
        # подмену молча. Важно другое -- накрыли ли сравнением бо́льшую часть
        # подозреваемого сегмента.
        if lost and kept == 0 and heavy_rows and covered >= heavy_rows * 0.5:
            return (True, f"Разница пропадает, если сравнивать при одинаковом "
                          f"«{other}». Значит дело в нём, а не в "
                          f"«{f.dimension}».")
    return (False, "")


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _plural(n: int, one: str, few: str, many: str) -> str:
    """«321 сделка», «282 клиента», «75 сделок» — с числом, а не «321 сделок».

    Отчёт читает владелец бизнеса. Согласование числительных — не педантизм:
    неверная форма в первой же строке заставляет усомниться в остальном.
    """
    n = int(n)
    tail, hundred = n % 10, n % 100
    if 11 <= hundred <= 14:
        word = many
    elif tail == 1:
        word = one
    elif 2 <= tail <= 4:
        word = few
    else:
        word = many
    return f"{n} {word}"


def _join(items: List[str], limit: int = 3) -> str:
    items = [str(i) for i in items]
    head = items[:limit]
    tail = f" и ещё {len(items) - limit}" if len(items) > limit else ""
    return ", ".join(f"«{h}»" for h in head) + tail


# ------------------------------------------------------------ действие из находки
def derive_actions(rows: List[Dict[str, Any]],
                   shape: Optional[Shape] = None) -> Tuple[Shape, List[Finding],
                                                           List[DerivedAction]]:
    """Полный проход: форма -> находки -> действия, названные словами клиента."""
    rows, _ = drop_total_rows(rows)      # см. find_findings: считаем без итогов
    sh, findings = find_findings(rows, shape)

    # --- объём: падает или растёт, и через сколько изменение станет видно ---
    # Без этого платформа отвечает только «где теряем», и на вопрос «выдача
    # падает, как вернуть и побыстрее» выдаёт разбор потерь — то есть отвечает
    # не на то, что спросили.
    dyn = find_dynamics(rows, sh)
    speeds = find_speed(rows, sh)
    if not speeds:
        one = overall_speed(rows, sh)
        speeds = [one] if one is not None else []
    volume_actions: List[DerivedAction] = []
    if dyn is not None and dyn.falling and dyn.trustworthy and speeds:
        base_rate = 0.0
        if sh.adverse_field:
            tot = len(rows)
            bad = sum(1 for r in rows if is_adverse(r, sh))
            base_rate = bad / tot if tot else 0.0
        if sh.adverse_field:
            quality = {(s.dimension, s.value): s.bad_rate
                       for dim in sh.dimensions for s in segments_of(rows, dim, sh)}
            # быстрые разрезы, которые при этом не хуже среднего по потерям:
            # наращивать выдачу там, где она и обернётся быстрее, и не принесёт
            # обратно те же потери
            good_fast = [s for s in speeds
                         if not s.dimension        # оценка по портфелю целиком
                         or quality.get((s.dimension, s.value), 1.0) <= base_rate]
            quality_note = ""
        else:
            # Величины потерь в данных нет — качество разрезов проверить нечем.
            # Это не повод молчать про объём: клиент спросил про объём. Но и
            # выдавать «наращивайте здесь» за проверенное нельзя.
            good_fast = list(speeds)
            quality_note = (" Качество тут не проверялось: в выгрузке нет "
                            "ни колонки потерь, ни колонки с исходом — "
                            "сравнивалась только скорость оборота.")
        slow = [s for s in speeds if s.months >= 18]
        if good_fast:
            fast = good_fast[:3]
            whole = len(fast) == 1 and not fast[0].dimension
            names = _join([s.value for s in fast])
            soon = max(s.months for s in fast)
            terms_seen = sorted({round(s.months) for s in fast})
            terms_txt = " и ".join(f"{t} мес" for t in terms_seen)
            # весь блок ниже — на языке клиента: у кредитного портфеля свои
            # слова, у остальных они бессмысленны (см. Shape.vocabulary)
            credit = sh.vocabulary == "credit"
            body = "портфель" if credit else "весь объём"
            term = "срок кредита" if credit else "средний срок сделки"
            grow = "Наращивать выдачу" if credit else "Наращивать объём"
            flow = ("Новая выдача пойдёт в отчётность сразу"
                    if credit else "Новые сделки видно сразу")
            tail_why = ("это срок возврата ваших же денег" if credit else
                        "столько живёт то, что вы продаёте")
            worse = ("списаний по ним не больше, чем в среднем" if credit
                     else "неблагополучных случаев в них не больше среднего")
            if whole:
                why = (f"{dyn.text} Разложить {body} не по чему — в выгрузке "
                       f"одно значение на весь срез, поэтому считаем целиком: "
                       f"средний {term} {terms_txt}. {flow}, но {body} "
                       f"обновится только за {soon:.0f} мес — быстрее он не "
                       f"оборачивается.")
            else:
                why = (f"{dyn.text} Быстрее всего оборачивается {names}: "
                       f"{term} {terms_txt}. {flow}, но {body} подтянется за "
                       f"{soon:.0f} мес — {tail_why}.")
            if slow:
                why += (f" А {_join([s.value for s in slow[:2]])} раньше "
                        f"{min(s.months for s in slow):.0f} мес результата не "
                        f"дадут, сколько туда ни вкладывай: там просто длиннее "
                        f"{term}.")
            why += quality_note
            volume_actions.append(DerivedAction(
                text=(f"{grow}: он падает, а {body} оборачивается "
                      f"за {soon:.0f} мес" if whole else
                      (f"{grow} в {names} — они оборачиваются быстрее"
                       + ("" if quality_note else f" и {worse}"))),
                dimension=fast[0].dimension,
                move_from=[], move_to=[s.value for s in fast],
                exposure=sum(s.exposure for s in fast), rationale=why,
                levers={"risk_reduction": 0.0, "exposure_moved": 0.0,
                        "months_to_effect": round(soon, 1)}))

    kept: List[Finding] = []
    for f in findings:
        borrowed, why = explain_away(rows, f, sh)
        if borrowed:
            f.explained_away = why
            f.text += " " + why
        kept.append(f)
    # находки, объяснённые другим признаком, действий не порождают: действовать
    # по ним значит лечить не то
    findings = kept
    actions: List[DerivedAction] = []
    for f in [x for x in findings if not x.explained_away]:
        heavy_names = [s.value for s in f.heavy]
        healthy_names = [s.value for s in f.healthy[:3]]
        moved = f.exposure_at_risk
        # рычаг для симуляции: перенос объёма снижает средний риск портфеля
        # ровно на разницу долей, взвешенную перенесённым объёмом
        gain = max(0.0, max(s.bad_rate for s in f.heavy)
                   - min(s.bad_rate for s in f.healthy))
        about_people = _is_people_name(f.dimension)
        rationale = f.text
        if about_people:
            what = ("какие сделки ему достались" if sh.vocabulary == "credit"
                    else "с каким составом ему пришлось работать")
            rationale += (f" Речь о людях, поэтому это повод разобраться, а не "
                          f"основание для выводов о человеке: такая доля могла "
                          f"сложиться из того, {what}, а не из того, как он "
                          f"вёл работу.")
        # Слова действия — по тому, ЧТО за исход и есть ли деньги. «Перевести
        # выдачу» и «списания» верны для кредитного портфеля и бессмысленны
        # для учебного центра: там исход — метка «бросил обучение», а выдачи
        # нет вовсе. Чужие слова читаются как ошибка, и вслед за ними теряют
        # доверие и цифры, которые как раз верны.
        worse = ("списаний больше, чем у остальных" if sh.vocabulary == "credit"
                 else f"исход {_join(sh.adverse_bad_values, limit=2)} "
                      f"встречается чаще, чем у остальных")
        move = (f"Перевести выдачу с {_join(heavy_names)} "
                f"на {_join(healthy_names)} — по «{f.dimension}»"
                if sh.vocabulary == "credit" else
                f"Перенести объём с {_join(heavy_names)} "
                f"на {_join(healthy_names)} — по «{f.dimension}»")
        actions.append(DerivedAction(
            text=((f"Разобраться, почему у {_join(heavy_names)} "
                   f"(«{f.dimension}») {worse}")
                  if about_people else move),
            dimension=f.dimension, move_from=heavy_names, move_to=healthy_names,
            exposure=moved, about_people=about_people,
            rationale=rationale,
            levers={"risk_reduction": round(gain, 4),
                    "exposure_moved": round(moved, 2)}))
        actions.append(DerivedAction(
            text=(f"Оставить как есть: продолжать в {_join(heavy_names)} "
                  f"на прежних условиях"),
            dimension=f.dimension, move_from=[], move_to=[], exposure=0.0,
            rationale="Опорная точка сравнения: без неё любое действие выглядит "
                      "выигрышным просто потому, что оно действие.",
            levers={"risk_reduction": 0.0, "exposure_moved": 0.0}))
    # действия про объём идут первыми: если объём падает, это и есть вопрос,
    # с которым к платформе пришли
    return sh, findings, volume_actions + actions


__all__ = ["Segment", "Finding", "DerivedAction", "Shape", "read_shape",
           "segments_of", "find_findings", "derive_actions",
           "MIN_SEGMENT", "MAX_CARDINALITY", "MIN_LIFT"]
