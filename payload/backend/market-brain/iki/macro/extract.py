# -*- coding: utf-8 -*-
"""Неструктурный текст новости → структурные метаданные макро-события.

Три вещи, ради которых это существует:

* **сущности** — о ком/о чём новость: страны и регионы, валюты, сырьё и
  материалы, отрасли, действующие лица (регулятор, таможня, перевозчик);
* **временные рамки** — с какого момента и на какой срок («с 1 сентября»,
  «в течение 30 дней», «со следующего квартала»). Без них предупреждение
  нельзя ни приоритизировать, ни потом проверить фактом;
* **векторы воздействия** — куда и насколько сильно давит событие: не «плохая
  новость», а ``{"cost.energy": +0.6, "logistics.leadtime": +0.4}``.

Почему правилами, а не моделью. Платформа считает НА КОНТУРЕ КЛИЕНТА и не
вызывает внешние ИИ-API — это условие самохостинга, а не стилистика. Значит
выбор такой: явные правила, которые человек может прочитать и оспорить, либо
локальная модель, которой у продукта нет. Правила ещё и проверяемы построчно.

Граница честности одна и жёсткая: **нераспознанное остаётся нераспознанным**.
Событие без гео не получает гео «по умолчанию», без срока — не получает срок
«ну пусть месяц». Такие поля пустые, и корреляция ниже это видит и учитывает
(см. ``correlate``), вместо того чтобы принять догадку за факт.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# ==========================================================================
# Словари распознавания. Границы слова обязательны — та же защита от ложных
# совпадений по подстроке, что в events.py::_ROOT_KEYWORDS ("ставк" ловит
# "выставка", если не поставить \b).
# ==========================================================================

#: страна/регион → канонический ключ. Ключи русские и в нижнем регистре:
#: с ними же сравниваются значения гео-колонок клиента (см. exposure).
_GEO_TERMS: Dict[str, List[str]] = {
    # Домашний рынок узнаётся и по ОБЛАСТЯМ, не только по названию страны.
    # У местного клиента в данных стоит «САМАРКАНД ВИЛОЯТИ» или
    # «Kattaqo'rg'on filiali» — страна не написана нигде, и география клиента
    # не распознавалась вовсе. А без географии внешние новости не с чем
    # сопоставлять: контур исправно собирал повестку и молчал, потому что не
    # знал, кого она касается.
    "узбекистан": [
        r"узбекистан\w*", r"uzbekistan", r"o'?zbekiston\w*",
        r"ташкент\w*", r"tashkent", r"toshkent\w*",
        r"самарканд\w*", r"samarqand\w*", r"samarkand\w*",
        r"бухар\w*", r"buxoro\w*", r"bukhara\w*",
        r"андижан\w*", r"andijon\w*", r"andijan\w*",
        r"ферган\w*", r"farg'?ona\w*", r"fergana\w*",
        r"наманган\w*", r"namangan\w*",
        r"кашкадар\w*", r"qashqadaryo\w*",
        r"сурхандар\w*", r"surxondaryo\w*",
        r"джизак\w*", r"jizzax\w*", r"jizzakh\w*",
        r"сырдар\w*", r"sirdaryo\w*",
        r"навои\w*", r"navoiy\w*",
        r"хорезм\w*", r"xorazm\w*", r"khorezm\w*",
        r"каракалпак\w*", r"qoraqalpog'?iston\w*", r"karakalpak\w*",
        r"вилояти", r"viloyat\w*", r"tumani", r"filiali",
    ],
    "казахстан": [r"казахстан\w*", r"kazakhstan", r"алмат\w*"],
    "россия": [r"росси[йяи]\w*", r"russia\w*", r"москв\w*"],
    "китай": [r"кита[йея]\w*", r"china", r"chinese"],
    "турция": [r"турци[ияю]\w*", r"turkey", r"turkish"],
    "евросоюз": [r"евросоюз\w*", r"европейск\w+ союз", r"\beu\b",
                 r"european union"],
    "сша": [r"\bсша\b", r"америк\w*", r"\bu\.?s\.?a?\b", r"united states"],
    "иран": [r"иран\w*", r"iran\w*"],
    "афганистан": [r"афганистан\w*", r"afghanistan"],
    "киргизия": [r"киргиз\w*", r"кыргыз\w*", r"kyrgyz\w*"],
    "таджикистан": [r"таджикистан\w*", r"tajikistan"],
    "туркменистан": [r"туркменистан\w*", r"turkmenistan"],
}

#: валюта → ключ
_CURRENCY_TERMS: Dict[str, List[str]] = {
    "usd": [r"доллар\w*", r"\busd\b", r"dollar\w*"],
    "eur": [r"евро\b", r"\beur\b", r"euro\b"],
    "rub": [r"рубл\w*", r"\brub\b", r"rouble\w*", r"ruble\w*"],
    "cny": [r"юан\w*", r"\bcny\b", r"yuan\b", r"renminbi"],
    "uzs": [r"\bсум\b", r"сум[аеоуы]\w*", r"\buzs\b"],
}

#: сырьё/материал → ключ
_COMMODITY_TERMS: Dict[str, List[str]] = {
    "энергия": [r"электроэнерг\w*", r"энерг\w*", r"electricity", r"energy",
                r"\bгаз\b", r"газ[аеоуы]\w*", r"\bgas\b"],
    "нефть": [r"нефт\w*", r"\boil\b", r"\bбрент\b", r"brent", r"дизел\w*"],
    "металл": [r"металл\w*", r"стал[ьи]\w*", r"\bsteel\b", r"алюмини\w*",
               r"\bмедь\b", r"\bcopper\b"],
    "зерно": [r"зерн\w*", r"пшениц\w*", r"\bwheat\b", r"\bgrain\b", r"мук[аи]\b"],
    "удобрения": [r"удобрени\w*", r"fertilizer\w*", r"карбамид\w*"],
    "хлопок": [r"хлопк\w*", r"хлопок", r"\bcotton\b"],
    "полимеры": [r"полимер\w*", r"пластик\w*", r"\bplastic\w*", r"полиэтилен\w*"],
}

#: действующее лицо / институт → ключ
_ACTOR_TERMS: Dict[str, List[str]] = {
    "центробанк": [r"центр\w*\s+банк\w*", r"\bцб\b", r"central bank",
                   r"ключев\w+ ставк\w*", r"policy rate"],
    "таможня": [r"таможн\w*", r"customs", r"пошлин\w*", r"tariff\w*",
                r"\bduty\b", r"\bduties\b"],
    "регулятор": [r"регулятор\w*", r"regulator\w*", r"минист\w*", r"ministry",
                  r"правительств\w*", r"government"],
    "перевозчик": [r"перевозчик\w*", r"железн\w+ дорог\w*", r"railway",
                   r"\bпорт\b", r"порт[аеоуы]\w*", r"\bport\b", r"shipping",
                   r"логистик\w*", r"logistic\w*"],
    "санкции": [r"санкци\w*", r"sanction\w*", r"эмбарго", r"embargo"],
}

# ==========================================================================
# Векторы воздействия: (правило) → сдвиг по каналу. Знак — направление
# ДАВЛЕНИЯ на канал, не «хорошо/плохо»: cost.* вверх = дороже, demand.* вверх
# = спроса больше. Куда это двигает конкретного клиента, решает корреляция.
# ==========================================================================
IMPACT_CHANNELS = (
    "cost.energy",          # себестоимость энергии/топлива
    "cost.materials",       # закупочные цены сырья и материалов
    "cost.finance",         # стоимость денег (ставка, кредит)
    "logistics.leadtime",   # сроки поставки, проходимость маршрутов
    "logistics.cost",       # стоимость перевозки
    "demand.consumer",      # потребительский спрос
    "fx.local",             # курс локальной валюты (вверх = крепче)
    "regulation.burden",    # регуляторная/налоговая нагрузка
    "supply.availability",  # физическая доступность поставок
)

#: промежуток между связываемыми словами: внутри одного предложения, без
#: отрицания. Голое ``\W{0,N}`` (только неслова) требовало бы, чтобы слова
#: стояли ВПЛОТНУЮ, и «повысил ключевую ставку» не связывалось бы вовсе;
#: голое ``.{0,N}`` связало бы «ставка не изменилась, но выросли цены» в «рост
#: ставки». Здесь допускаются любые символы, кроме конца предложения, но
#: промежуток не имеет права содержать отрицание.
_GAP_CHAR = r"(?:(?!\bне\b|\bбез\b|\bnot\b)[^.!?])"


def _near(a: str, b: str, gap: int = 28) -> str:
    """«A рядом с B» В ЛЮБОМ ПОРЯДКЕ и в одном предложении.

    В русском порядок слов свободный: «ЦБ повысил ставку» и «ставка повышена» —
    одна и та же новость. Правило, требующее только одного порядка, молча
    пропускает половину формулировок (поймано тестом: «Ставка повышена» не
    давала вообще никакого воздействия).
    """
    return (rf"(?:(?:{a}){_GAP_CHAR}{{0,{gap}}}(?:{b})"
            rf"|(?:{b}){_GAP_CHAR}{{0,{gap}}}(?:{a}))")


#: Основы даются классами символов, а не одной формой: в русском чередование
#: с/ш и з/ж меняет основу («повысил» → «повышена», «снизил» → «снижена»), и
#: правило на одну форму теряет вторую, хотя это одна и та же новость.
_UP = r"повы[сш]\w*|подня\w*|поднят\w*|рост\w*|увелич\w*|выросл\w*|растёт|растет|" \
      r"raise[sd]?|hike[sd]?|increase[sd]?|rose|surge[sd]?"
_DOWN = r"сни[зж]\w*|пони[зжм]\w*|сокращ\w*|уменьш\w*|упал\w*|падени\w*|" \
        r"cut[s]?|lower(?:ed|s)?|reduce[sd]?|fell|drop(?:ped|s)?"
_RATE = r"ставк\w*|policy rate|key rate|interest rate"

#: «Ставка» по-русски сама по себе НЕ означает денежную политику: бывает ставка
#: пошлины, налога, акциза, фрахта. Без этого условия заголовок «вводят пошлины:
#: ставка вырастет на 15%» читался как решение центробанка, и заводу-импортёру
#: металла в мерах появлялись «плавающие кредитные линии» — совет, не имеющий к
#: событию отношения (поймано на живой выдаче интерфейса, не тестом).
#: Достаточно ЛЮБОГО денежного маркера в тексте: сам регулятор, базисные пункты
#: (в пошлинах их не считают) или явный вид ставки.
_MONETARY_CONTEXT = (r"\bцб\b|центр\w*\W{0,3}банк\w*|central bank|"
                     r"б\.?\s?п\.?|базисн\w+\W{0,3}пункт\w*|bps|basis points|"
                     r"ключев\w*|учётн\w*|учетн\w*|процентн\w*|"
                     r"policy rate|key rate|monetary")
_DEMAND = r"спрос\w*|demand"
_PRICE = r"цен[аыуе]\w*|цен\b|price[s]?"
_FX = r"курс\w*|валют\w*|currency"

#: (правило, {канал: знак}, приоритет[, обязательный контекст]). Четвёртый
#: элемент — условие, которое должно выполняться В ТЕКСТЕ помимо самого
#: совпадения: некоторые слова меняют смысл в зависимости от окружения, и
#: втискивать это в один регэкс — путь к нечитаемому правилу.
#: Приоритет решает КОНФЛИКТЫ на одном
#: канале: более специфичное правило ВЫТЕСНЯЕТ общее, а не складывается с ним.
#: Без этого «отменили пошлины» = «пошлины» (+1) + «отмена пошлин» (−1) = 0,
#: и важное событие становилось невидимым — ровно тот случай, когда сумма
#: правил даёт не осторожность, а слепое пятно.
#: Цена приоритета честная: в тексте «пошлины отменили, но ввели акциз»
#: победит отмена. Это хуже, чем разобрать оба факта, и лучше, чем обнулить оба.
#: ФИНАНСОВЫЕ НОВОСТИ (05.09.2026). Словарь был написан под торговлю и
#: логистику; на лентах профиля «банки и финансы» канал получали 7% записей,
#: и часть неверно. Замер на размеченной выборке (`tests/данные/
#: новости_финансы_разметка.json`, проверочная половина, 29 записей с
#: ожиданием): до правок точность 0,15, покрытие 0,07. Правила ниже писались
#: по ПОИСКОВОЙ половине, судятся по проверочной — см. `tests/
#: test_vozdeystvie_finansy.py`.
#: Границы слова — в начале каждого набора: «прирост денежной массы»
#: содержит «рост», и без `\b` рост читался из прироста.
_АКТИВНОСТЬ = (r"\b(?:делов\w+\W{0,3}активност\w*|бизнес-активност\w*|"
               r"потребительск\w+\W{0,3}активност\w*|активност\w*|экономик\w*|"
               r"рын[ок]\w+\W{0,3}(?:жиль|недвиж|труд\w*|авто)\w*|авторын\w*|"
               r"продаж\w*|темп\w+\W{0,3}рост\w*|business activity|"
               r"economic activity|economy\b|sales\b)")
_ЗАМЕДЛЕНИЕ = (r"\b(?:замедл\w*|сни[зж]\w*|сокра[тщ]\w*|коррекци\w*|ослаб\w*|"
               r"упал\w*|падени\w*|спад\w*|slow(?:ed|s|ing)?|eas(?:ed|es|ing)|"
               r"cool(?:ed|s|ing)?|decline[sd]?|fell|drop(?:ped|s)?)")
_УСКОРЕНИЕ = (r"\b(?:ускор\w*|усили\w*|выросл\w*|вырос\w*|рост\w*|росл[аио]\w*|"
              r"растёт|растет|раст[уи]\w*|высок\w*|продолжил\w+\W{0,3}рост\w*|"
              r"accelerat\w*|pick(?:ed|s)?\W{0,3}up|rose|surge[sd]?|higher)")
_ИНФЛЯЦИЯ = (r"\b(?:инфляц\w*|рост\w*\W{0,3}цен\w*|цен[аы]?\W{0,3}(?:рост|вырос)|"
             r"inflation|prices?\b)")
_КРЕДИТ = (r"\b(?:кредит\w*|займ\w*|выдач\w*|портфел\w*|ипотек\w*|микрозайм\w*|"
           r"денежн\w+\W{0,3}масс\w*|платеж\w*|lending|credit|loans?\b|payments?\b)")
_ЭНЕРГИЯ = (r"\b(?:нефт\w*|oil\b|газ\b|газа\b|энерги\w*|энергоносител\w*|energy|"
            r"топлив\w*|бензин\w*|дизел\w*|ормуз\w*|hormuz|танкер\w*|tanker\w*)")
_ДОРОЖАЕТ = (r"\b(?:подорож\w*|дорожа\w*|рост\w*|растут|растёт|раст[уи]\w*|вырос\w*|"
             r"выросл\w*|rise[sd]?|rising|surge[sd]?|higher|climb\w*)")
_ДЕШЕВЕЕТ = (r"\b(?:дешеве\w*|подешев\w*|падени\w*|упал\w*|сни[зж]\w*|fell|fall\w*|"
             r"drop\w*|lower|decline\w*)")
_СОХРАНЕНИЕ = (r"сохран\w*|остави\w*|без\W{0,3}изменен\w*|не\W{0,3}измен\w*|"
               r"на\W{0,3}прежнем|held|hold[s]?|unchanged|steady|on hold|maintain\w*")
#: «Не изменился», «тем же темпом» — новость без давления. Не путать с
#: «сохранением роста»: там рост продолжается, и это плюс.
_НЕ_ИЗМЕНИЛСЯ = (r"\b(?:не\W{0,3}измени\w*|без\W{0,3}изменен\w*|на\W{0,3}прежнем|"
                 r"тем\W{0,3}же\W{0,3}темп\w*|unchanged|steady|on\W{0,3}hold)")
_ПОСЛАБЛЕНИЕ = (r"\b(?:больше\W{0,3}не\W{0,3}буд\w*|упрощ\w*|освобожд\w*|разреш\w*|"
                r"либерализ\w*|liberali[sz]\w*|eas(?:ed|es|ing)\W{0,3}(?:rules?|requirement\w*))")
_ОБЯЗАНИЕ = (r"\b(?:обяж\w*|обязал\w*|обязыва\w*|требовани\w+\W{0,3}к\W{0,3}"
             r"(?:банк\w*|план\w*|капитал\w*|мфо|микрофинанс\w*)|"
             r"положени\w+\W{0,3}о\W{0,3}требовани\w*|обязательн\w+\W{0,3}(?:раскрыт|норм)\w*)")
_РЕЙТИНГ = r"\b(?:рейтинг\w*|прогноз\W{0,3}(?:до|на)\W{0,3}«?(?:позитив|негатив|стабильн)\w*|rating\w*|outlook)"
_НОРМАТИВ = (r"норматив\w*|макропруденц\w*|долгов\w+\W{0,3}нагрузк\w*|dsti|"
             r"каникул\w*|резервн\w+\W{0,3}требован\w*|требовани\w+\W{0,3}к\W{0,3}капитал\w*|"
             r"лимит\w+\W{0,3}(?:на|по)\W{0,3}(?:кредит|займ|выдач)\w*|"
             r"capital requirement\w*|macroprudential|reserve requirement\w*")
#: Отчёт о мониторинге ставок, доклад, интервью — не решение по ставке:
#: слово «ставка» в них стоит, а направления нет. Денежный контекст без
#: этих слов — ниже, отдельным условием.
_НЕ_РЕШЕНИЕ = r"мониторинг\w*|обзор\w*|доклад\w*|интервью|опрос\w*|survey|monitoring"
_МОНЕТАРНОЕ_РЕШЕНИЕ = rf"(?s)^(?!.*(?:{_НЕ_РЕШЕНИЕ})).*(?:{_MONETARY_CONTEXT})"
_СТАВКА_ШИРЕ = (_RATE + r"|funds rate|benchmark rate|bank rate|repo rate|"
                r"cash rate|rates?\b")

_IMPACT_RULES: List[tuple] = [
    (_near(_UP, _СТАВКА_ШИРЕ), {"cost.finance": +1}, 1, _МОНЕТАРНОЕ_РЕШЕНИЕ),
    (_near(_DOWN, _СТАВКА_ШИРЕ), {"cost.finance": -1}, 1, _МОНЕТАРНОЕ_РЕШЕНИЕ),
    # Ставка сохранена — новость есть, давления нет: нулевой сдвиг на более
    # высоком приоритете вытесняет случайное «рост» из соседней фразы («ставку
    # сохранили на фоне роста инфляции» читалось как повышение).
    (_near(_СОХРАНЕНИЕ, _СТАВКА_ШИРЕ, gap=20), {"cost.finance": 0}, 2,
     _MONETARY_CONTEXT),
    (r"(инфляц\w*|inflation)", {"cost.materials": +1, "demand.consumer": -1}, 1),
    # Направление инфляции важнее самого слова: «рост цен замедлился» — это
    # снижение давления, а первая редакция давала плюс на любое «инфляц».
    (_near(_ЗАМЕДЛЕНИЕ, _ИНФЛЯЦИЯ, gap=40), {"cost.materials": -1}, 2),
    (_near(_УСКОРЕНИЕ, _ИНФЛЯЦИЯ, gap=40),
     {"cost.materials": +1, "demand.consumer": -1}, 2),
    # Деловая активность и экономика: рост — спрос вверх, замедление — вниз.
    (_near(_УСКОРЕНИЕ, _АКТИВНОСТЬ, gap=48), {"demand.consumer": +1}, 1),
    (_near(_ЗАМЕДЛЕНИЕ, _АКТИВНОСТЬ, gap=48), {"demand.consumer": -1}, 2),
    # Кредит и выдачи: растут — спрос на деньги вверх; замедлились — вниз;
    # «не изменился» — новость без давления (нулевой сдвиг выше приоритетом).
    (_near(_УСКОРЕНИЕ, _КРЕДИТ, gap=45), {"demand.consumer": +1}, 1),
    (_near(_ЗАМЕДЛЕНИЕ, _КРЕДИТ, gap=45), {"demand.consumer": -1}, 2),
    (_near(_НЕ_ИЗМЕНИЛСЯ, _КРЕДИТ, gap=45), {"demand.consumer": 0}, 3),
    # Меры ПРОТИВ инфляции и вопросы о ней — не движение цен: нулевой сдвиг
    # выше приоритетом гасит плюс от самого слова «инфляция».
    (_near(r"\b(?:сдержива\w*|стабилизац\w*|таргет\w*|борьб\w*\W{0,3}с|против)",
           _ИНФЛЯЦИЯ, gap=30), {"cost.materials": 0, "demand.consumer": 0}, 3),
    # Цены на максимуме/рекорде — дороже, даже без слова «рост».
    (_near(r"\b(?:максимум\w*|рекорд\w*|record\W{0,3}high\w*|peak\w*|all-time)",
           r"\b(?:цен\w*|prices?)", gap=40), {"cost.materials": +1}, 2),
    # Обязали, ввели требования — нагрузка; послабление — снятие нагрузки.
    (_ОБЯЗАНИЕ, {"regulation.burden": +1}, 1),
    (_ПОСЛАБЛЕНИЕ, {"regulation.burden": -1}, 2),
    # Рейтинг и прогноз агентств: повышение — деньги дешевле, понижение — дороже.
    (_near(r"\b(?:повы[сш]\w*|улучш\w*|подтверд\w*|upgrade\w*|raise[sd]?|affirm\w*)",
           _РЕЙТИНГ, gap=40), {"cost.finance": -1}, 2),
    (_near(r"\b(?:пони[зж]\w*|сни[зж]\w*|ухудш\w*|downgrade\w*|cut[s]?|lower\w*)",
           _РЕЙТИНГ, gap=40), {"cost.finance": +1}, 2),
    # Энергия: нефть, газ, топливо дорожают — и энергия, и себестоимость;
    # перебои в проливе или на танкерах — то же давление через дефицит.
    (_near(_ДОРОЖАЕТ, _ЭНЕРГИЯ, gap=30), {"cost.energy": +1, "cost.materials": +1}, 2),
    (_near(_ДЕШЕВЕЕТ, _ЭНЕРГИЯ, gap=30), {"cost.energy": -1, "cost.materials": -1}, 2),
    (_near(r"\b(?:перебо\w*|дефицит\w*|shortage\w*|disruption\w*|блокад\w*)", _ЭНЕРГИЯ,
           gap=30), {"cost.energy": +1}, 2),
    # Нормативы, макропруденциальные меры, каникулы — нагрузка на кредитора.
    (rf"({_НОРМАТИВ})", {"regulation.burden": +1}, 1),
    (r"(пошлин\w*|тариф\w*|tariff\w*|\bduty\b|\bduties\b|акциз\w*)",
     {"cost.materials": +1, "regulation.burden": +1}, 1),
    (r"(санкци\w*|sanction\w*|эмбарго|embargo)",
     {"supply.availability": -1, "logistics.leadtime": +1, "cost.materials": +1}, 1),
    (_near(r"закрыт\w*|перекр\w*|блокиров\w*|closed|blockade|congestion|заторы?",
           r"границ\w*|порт\w*|border|route|маршрут\w*|коридор\w*"),
     {"logistics.leadtime": +1, "logistics.cost": +1, "supply.availability": -1}, 1),
    (r"(дефицит\w*|shortage|нехватк\w*|перебо[йия]\w*)",
     {"supply.availability": -1, "cost.materials": +1}, 1),
    (r"(подорожа\w*|price surge)", {"cost.materials": +1}, 1),
    (_near(_UP, _PRICE), {"cost.materials": +1}, 1),
    (r"(подешеве\w*)", {"cost.materials": -1}, 1),
    (_near(_DOWN, _PRICE), {"cost.materials": -1}, 1),
    (r"(девальваци\w*)", {"fx.local": -1, "cost.materials": +1}, 1),
    (_near(r"ослаб\w*", _FX), {"fx.local": -1, "cost.materials": +1}, 1),
    (_near(r"укреп\w*|strengthen\w*", _FX), {"fx.local": +1}, 1),
    (_near(r"топлив\w*|горюч\w*|бензин\w*|дизел\w*|\bfuel\b",
           r"подорож\w*|рост\w*|дефицит\w*|price|shortage"), {"cost.energy": +1}, 1),
    (_near(r"отключени\w*|веерн\w*|лимит\w*", r"электро\w*|энерг\w*|газ\w*"),
     {"cost.energy": +1, "supply.availability": -1}, 1),
    # Налог — давление, когда его ВВОДЯТ или МЕНЯЮТ; «заплатили больше
    # налогов» и «совершенствование налогового администрирования» — отчёт и
    # намерение, направления в них нет (разметка живых лент 05.09.2026).
    (_near(r"введ\w*|введён\w*|повы[сш]\w*|подня\w*|нов\w+|ужесточ\w*|"
           r"расшир\w*|обяза\w*|вводит\w*|introduc\w*|impos\w*|hike\w*",
           r"налог\w*|\btax(es)?\b|сбор\w*", gap=24),
     {"regulation.burden": +1}, 1),
    # Запрет и ограничение — давление, когда их ВВОДЯТ, ужесточают или
    # продлевают. Голое упоминание в выдержке («…с ограничениями по срокам»)
    # у отчёта о мониторинге ставок давало регуляторную нагрузку, и веер
    # сценариев строил на этом «запрет на сбор платежей» (живой снимок
    # 05.09.2026).
    (_near(r"введ\w*|ввод\w*|ужесточ\w*|нов\w+|расшир\w*|продл\w*|сохран\w*|"
           r"установ\w*|действу\w*|impos\w*|introduc\w*|tighten\w*|extend\w*|new\b",
           r"лицензир\w*|запрет\w*|\bban\b|ограничени\w*|restriction\w*", gap=24),
     {"regulation.burden": +1}, 1),
    (_near(_UP, _DEMAND), {"demand.consumer": +1}, 1),
    (_near(_DOWN, _DEMAND), {"demand.consumer": -1}, 1),
    # --- специфичнее общего: снятие нагрузки вытесняет её упоминание ---------
    (r"(субсиди\w*|льгот\w*|subsidy|subsidies)",
     {"regulation.burden": -1, "cost.materials": -1}, 2),
    # «Снятие» — только не «снятие наличных»: «сохранил ограничения на
    # снятие наличной валюты» читалось как снятие ограничений, со знаком
    # наоборот (живая лента Банка России, 05.09.2026).
    # Просмотр вперёд стоит ДО `\w*`: с `снят\w*(?!…наличн)` регэкс откатывал
    # хвост до «сняти» и просмотр проходил — «снятие наличных» снова читалось
    # снятием ограничений.
    (_near(r"отмен\w*|снят(?!\w*\W{0,3}наличн)\w*|обнул\w*|lift(?:ed|s)?|scrap(?:ped|s)?",
           r"пошлин\w*|тариф\w*|tariff\w*|акциз\w*|налог\w*|запрет\w*|ограничени\w*",
           gap=16),
     {"regulation.burden": -1, "cost.materials": -1}, 2),
    # Сохранил/продлил ограничения — нагрузка остаётся, и это плюс, а не
    # отмена; приоритет выше «снятия», чтобы победить в спорной фразе.
    (_near(r"сохран\w*|продл\w*|оставил\w*|extend\w*|keep\w*|kept",
           r"запрет\w*|ограничени\w*|restriction\w*|\bban\b", gap=48),
     {"regulation.burden": +1}, 3),
]

_COMPILED_RULES = [
    (re.compile(rule[0], re.IGNORECASE | re.UNICODE), rule[1], rule[2],
     re.compile(rule[3], re.IGNORECASE | re.UNICODE) if len(rule) > 3 else None)
    for rule in _IMPACT_RULES]


def _compile(terms: Dict[str, List[str]]) -> Dict[str, "re.Pattern"]:
    return {k: re.compile(r"\b(?:" + "|".join(v) + r")\b",
                          re.IGNORECASE | re.UNICODE)
            for k, v in terms.items()}


_GEO_PAT = _compile(_GEO_TERMS)
_CUR_PAT = _compile(_CURRENCY_TERMS)
_COM_PAT = _compile(_COMMODITY_TERMS)
_ACT_PAT = _compile(_ACTOR_TERMS)


# ==========================================================================
# Временные рамки
# ==========================================================================
_MONTHS = {
    "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма[йя]": 5, "июн": 6,
    "июл": 7, "август": 8, "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
}
_DATE_FROM = re.compile(
    r"\bс\s+(\d{1,2})\s+(" + "|".join(_MONTHS) + r")\w*", re.IGNORECASE | re.UNICODE)
_WITHIN_DAYS = re.compile(
    r"\b(?:в течение|через|within)\s+(\d{1,3})\s*(дн\w*|day|days|"
    r"недел\w*|week|weeks|месяц\w*|month|months)", re.IGNORECASE | re.UNICODE)
_QUARTER = re.compile(r"\b(следующ\w+ квартал\w*|next quarter|"
                      r"квартал\w*)", re.IGNORECASE | re.UNICODE)
_IMMEDIATE = re.compile(r"\b(немедленн\w*|с сегодняшнего дня|immediately|"
                        r"вступ\w+ в силу сегодня|effective today)",
                        re.IGNORECASE | re.UNICODE)

_UNIT_DAYS = {"дн": 1, "day": 1, "недел": 7, "week": 7, "месяц": 30, "month": 30}

#: сколько дней «действует» событие, если срок в тексте не назван вовсе.
#: Это НЕ догадка о сроке события, а окно, в течение которого предупреждение
#: считается свежим; ``horizon_explicit=False`` честно помечает, что срок не
#: назывался, и корреляция понижает уверенность.
DEFAULT_HORIZON_DAYS = 30


@dataclass
class Timeline:
    """Когда начинает действовать и насколько."""
    starts_in_days: Optional[int] = None     # None = не названо
    horizon_days: int = DEFAULT_HORIZON_DAYS
    horizon_explicit: bool = False
    raw: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"starts_in_days": self.starts_in_days,
                "horizon_days": self.horizon_days,
                "horizon_explicit": self.horizon_explicit, "raw": self.raw}


def extract_timeline(text: str) -> Timeline:
    """Срок из текста. Не нашли — говорим, что не нашли, а не подставляем."""
    m = _WITHIN_DAYS.search(text)
    if m:
        n = int(m.group(1))
        unit = m.group(2).lower()
        mult = next((v for k, v in _UNIT_DAYS.items() if unit.startswith(k)), 1)
        days = max(1, n * mult)
        return Timeline(starts_in_days=0, horizon_days=days,
                        horizon_explicit=True, raw=m.group(0))
    if _IMMEDIATE.search(text):
        return Timeline(starts_in_days=0, horizon_days=DEFAULT_HORIZON_DAYS,
                        horizon_explicit=False, raw="немедленно")
    m = _DATE_FROM.search(text)
    if m:
        return Timeline(starts_in_days=None, horizon_days=DEFAULT_HORIZON_DAYS,
                        horizon_explicit=False, raw=m.group(0))
    if _QUARTER.search(text):
        return Timeline(starts_in_days=None, horizon_days=90,
                        horizon_explicit=True, raw="квартал")
    return Timeline()


# ==========================================================================
# Величина: числа в тексте задают СИЛУ, а не только направление
# ==========================================================================
_PERCENT = re.compile(r"(\d{1,3}(?:[.,]\d{1,2})?)\s*%", re.UNICODE)
_BPS = re.compile(r"(\d{1,4})\s*(?:б\.?\s?п\.?|базисн\w+ пункт\w*|bps|basis points)",
                  re.IGNORECASE | re.UNICODE)
_MULTIPLE = re.compile(r"\bв\s+(\d{1,2}(?:[.,]\d)?)\s*раз", re.IGNORECASE | re.UNICODE)


def extract_magnitude(text: str) -> float:
    """Сила события в 0..1 по названным в тексте числам.

    Без чисел — 0.35: «что-то произошло, насколько сильно не сказано». Это
    осознанно НЕ ноль (событие всё же есть) и заметно ниже любого события с
    названной величиной — числа в новости должны перевешивать их отсутствие.
    """
    best = 0.0
    for m in _BPS.finditer(text):
        best = max(best, min(1.0, int(m.group(1)) / 300.0))
    for m in _PERCENT.finditer(text):
        val = float(m.group(1).replace(",", "."))
        best = max(best, min(1.0, val / 25.0))
    for m in _MULTIPLE.finditer(text):
        val = float(m.group(1).replace(",", "."))
        best = max(best, min(1.0, val / 3.0))
    return round(best, 4) if best > 0 else 0.35


# ==========================================================================
# Событие
# ==========================================================================
@dataclass
class MacroEvent:
    """Структурированное макро-событие — то, с чем работает корреляция."""

    event_id: str
    headline: str
    summary: str = ""
    source_key: str = ""
    link: str = ""
    ts: float = 0.0
    geos: List[str] = field(default_factory=list)
    currencies: List[str] = field(default_factory=list)
    commodities: List[str] = field(default_factory=list)
    actors: List[str] = field(default_factory=list)
    impact: Dict[str, float] = field(default_factory=dict)   # канал -> знак×сила
    magnitude: float = 0.0
    timeline: Timeline = field(default_factory=Timeline)
    #: что распознать НЕ удалось — не декоративное поле: корреляция снижает по
    #: нему уверенность, а человек видит, чего не хватило
    unresolved: List[str] = field(default_factory=list)

    @property
    def is_actionable(self) -> bool:
        """Есть ли вообще куда действовать: без вектора воздействия событие —
        просто новость, и поднимать по нему тревогу нечестно."""
        return bool(self.impact)

    def severity(self) -> str:
        peak = max((abs(v) for v in self.impact.values()), default=0.0)
        if peak >= 0.6:
            return "critical"
        if peak >= 0.3:
            return "watch"
        return "info"

    def to_dict(self) -> Dict[str, Any]:
        return {"event_id": self.event_id, "headline": self.headline,
                "summary": self.summary, "source_key": self.source_key,
                "link": self.link, "ts": self.ts, "geos": list(self.geos),
                "currencies": list(self.currencies),
                "commodities": list(self.commodities), "actors": list(self.actors),
                "impact": dict(self.impact), "magnitude": self.magnitude,
                "timeline": self.timeline.to_dict(),
                "unresolved": list(self.unresolved),
                "severity": self.severity()}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MacroEvent":
        tl = d.get("timeline") or {}
        return cls(
            event_id=d["event_id"], headline=d.get("headline", ""),
            summary=d.get("summary", ""), source_key=d.get("source_key", ""),
            link=d.get("link", ""), ts=float(d.get("ts", 0.0)),
            geos=list(d.get("geos", [])), currencies=list(d.get("currencies", [])),
            commodities=list(d.get("commodities", [])),
            actors=list(d.get("actors", [])),
            impact={k: float(v) for k, v in (d.get("impact") or {}).items()},
            magnitude=float(d.get("magnitude", 0.0)),
            timeline=Timeline(starts_in_days=tl.get("starts_in_days"),
                              horizon_days=int(tl.get("horizon_days",
                                                      DEFAULT_HORIZON_DAYS)),
                              horizon_explicit=bool(tl.get("horizon_explicit", False)),
                              raw=tl.get("raw", "")),
            unresolved=list(d.get("unresolved", [])))


def _found(text: str, patterns: Dict[str, "re.Pattern"]) -> List[str]:
    return sorted(k for k, pat in patterns.items() if pat.search(text))


def extract_impact(text: str, magnitude: float) -> Dict[str, float]:
    """Векторы воздействия: направление из правил, сила из чисел текста.

    На каждом канале работает ТОЛЬКО самый специфичный из совпавших уровней
    правил: «отменили пошлины» вытесняет общее «пошлины», а не складывается с
    ним в ноль. Внутри одного уровня совпадения суммируются (одно событие
    вправе давить на канал по нескольким основаниям), результат ограничен ±1 —
    сумма измеряет уверенность в направлении, а не удваивает физическую силу.
    """
    # канал -> приоритет -> накопленный сдвиг
    by_channel: Dict[str, Dict[int, float]] = {}
    for pat, effects, prio, require in _COMPILED_RULES:
        if not pat.search(text):
            continue
        if require is not None and not require.search(text):
            continue      # слово совпало, но смысл в этом окружении другой
        for channel, sign in effects.items():
            lvl = by_channel.setdefault(channel, {})
            lvl[prio] = lvl.get(prio, 0.0) + sign * magnitude
    out: Dict[str, float] = {}
    for channel, levels in sorted(by_channel.items()):
        value = levels[max(levels)]
        if abs(value) > 1e-9:
            out[channel] = round(max(-1.0, min(1.0, value)), 4)
    return out


def extract_event(headline: str, summary: str = "", *, source_key: str = "",
                  link: str = "", ts: float = 0.0,
                  scope_hint: Optional[Sequence[str]] = None) -> MacroEvent:
    """Текст новости → :class:`MacroEvent`. Чистая функция, без сети и часов."""
    text = f"{headline} {summary}"
    magnitude = extract_magnitude(text)
    geos = _found(text, _GEO_PAT)
    if not geos and scope_hint:
        # подсказка ИСТОЧНИКА (лента ЦБ Узбекистана — про Узбекистан), а не
        # догадка по тексту; отмечается в unresolved, чтобы это было видно
        geos = sorted({g.lower() for g in scope_hint})
    ev = MacroEvent(
        event_id=hashlib.sha1(f"{source_key}::{link or headline}".encode("utf-8")
                              ).hexdigest()[:16],
        headline=headline, summary=summary, source_key=source_key, link=link,
        ts=ts, geos=geos, currencies=_found(text, _CUR_PAT),
        commodities=_found(text, _COM_PAT), actors=_found(text, _ACT_PAT),
        magnitude=magnitude, timeline=extract_timeline(text))
    ev.impact = extract_impact(text, magnitude)
    if not _found(text, _GEO_PAT):
        ev.unresolved.append("гео не названо в тексте")
    if not ev.timeline.horizon_explicit:
        ev.unresolved.append("срок действия не назван")
    if not ev.impact:
        ev.unresolved.append("экономическое воздействие из текста не выводится")
    return ev


def extract_many(items: Sequence[Any],
                 scope_hints: Optional[Dict[str, List[str]]] = None
                 ) -> List[MacroEvent]:
    """Пачка находок (``worldnews.NewsItem``) → события. Порядок сохраняется."""
    hints = scope_hints or {}
    out: List[MacroEvent] = []
    for it in items:
        out.append(extract_event(
            getattr(it, "title", ""), getattr(it, "summary", ""),
            source_key=getattr(it, "source_key", ""),
            link=getattr(it, "link", ""),
            ts=float(getattr(it, "fetched_at", 0.0) or 0.0),
            scope_hint=hints.get(getattr(it, "source_key", ""))))
    return out


__all__ = ["MacroEvent", "Timeline", "IMPACT_CHANNELS", "DEFAULT_HORIZON_DAYS",
           "extract_event", "extract_many", "extract_impact", "extract_timeline",
           "extract_magnitude"]
