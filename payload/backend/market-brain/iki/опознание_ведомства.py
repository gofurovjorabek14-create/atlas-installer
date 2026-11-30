# -*- coding: utf-8 -*-
"""Чьи это данные: какой сфере государства (какому ведомству) принадлежит выгрузка.

ЗАЧЕМ (06.10.2026). Метатрону приносят выгрузки без пояснений: «таблица_7.xlsx»,
«export_2026_03.csv», три листа из разных систем. Прежде чем строить по ним
что-либо, платформа обязана сама сказать, ЧТО это: госпитализации минздрава,
таможенные декларации, начисления водоканала или обращения махалли. Иначе
аналитик тратит первый час на то, ради чего платформу и ставили, а контуры
получают данные с неверной меткой сферы.

ЧТО ДЕЛАЕТ. Потоком читает записи приёма ({binding_id, pk, props, pii_fields}),
держит память ПОСТОЯННОЙ (выборка-резервуар строк, ограниченный топ значений на
колонку, маленький HyperLogLog для числа различных — без новых зависимостей) и
взвешивает признаки сфер:

* имена источников и файлов;
* имена колонок (RU / EN / узбекский латиницей и кириллицей);
* значения категорий (коды МКБ-10 вида J45.9, коды ТН ВЭД, «таможенный пост»,
  «хлопок», «водоканал»…);
* административную иерархию регион → район → махалля (идёт в ответ как
  структура набора, а не как довод в пользу сферы).

Сферы — надгруппы гос-таксономии 50×50
(``data/gov_domains_catalog/gov_taxonomy_50x50.json``); внутри найденной сферы
ближайший кластер подбирается по совпадению слов с его названием и составом.

ГРАНИЦА (согласовано с владельцем): АНАЛИТИКА, НЕ НАБЛЮДЕНИЕ. Модуль
классифицирует НАБОРЫ ДАННЫХ по функции государства и никогда не строит
профиль человека. Личные колонки (ФИО, ПИНФЛ, паспорт, телефон, адрес — то же
правило, что ``_личная`` в ``iki/онтология/самосборка.py``, плюс узбекские
формы и распознавание по виду значений) исключаются из доказательств целиком и
НЕ попадают в ответ ни именем, ни значением. Из значений в «почему» выводится
только слово словаря сфер, а не само значение.

Контракт ответа повторяет ``iki/опознание_отрасли.py`` Атласа (там «отрасль»,
здесь «сфера»), чтобы экран и код обращались с обоими одинаково.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

# ------------------------------------------------------------- пороги --

#: Колонок на таблицу и таблиц на набор, которые разбираются. Свыше — только счёт
#: строк: память не должна зависеть ни от ширины, ни от длины выгрузки.
МАКС_КОЛОНОК = 120
МАКС_ТАБЛИЦ = 64
#: Размер топа значений на колонку (Space-Saving) и резервуара строк на таблицу.
ТОП_ЗНАЧЕНИЙ = 24
РЕЗЕРВУАР = 40
#: Строк таблицы, которые разбираются ВСЕ. Дальше — каждая k-я, где k растёт с
#: длиной таблицы (k = строк // ПОЛНО): на миллионе строк разбирается ~100 тыс.
#: ЗАЧЕМ (замер 06.10.2026, ПК владельца): полный разбор — ~90 мкс на строку,
#: миллион строк — полторы минуты ради ответа, который устанавливается на
#: первых десятках тысяч. Счёт строк и оценка числа ключей идут по ВСЕМ строкам.
ПОЛНО = 20_000
#: Значений колонки, на которых проверяется вид (МКБ, ТН ВЭД, ПИНФЛ, число).
ПРОБА_ВИДА = 5000
#: Регистров HyperLogLog (2^8): ошибка оценки ~6,5 %, 256 байт на колонку.
_HLL_БИТ = 8
#: Минимум доводов, ниже которого сфера не называется (предлагается новая).
МИН_ДОВОДОВ = 2.0
#: Уверенность, с которой ответ считается уверенным.
ПОРОГ_УВЕРЕННО = 0.6

# Веса доводов: специфичное слово сферы, среднее, слабое.
_С, _М, _Сл = 3.0, 1.5, 0.6
# Множители по месту, где найдено слово.
_МЕСТО = {"источник": 1.0, "колонка": 1.0, "значения": 0.5, "текст": 0.3, "вид": 1.0}

# --------------------------------------------------------- нормализация --

_УЗ = str.maketrans({"ў": "у", "қ": "к", "ғ": "г", "ҳ": "х", "ё": "е"})
_АПОСТРОФ = re.compile(r"[ʻʼ’'`‘]")
_ВЕРБЛЮД = re.compile(r"([a-zа-яё]{2})([A-ZА-ЯЁ][a-zа-яё])")
_СЛОВО = re.compile(r"[a-zа-я]+|\d+")


def _текст(s: Any) -> str:
    s = _ВЕРБЛЮД.sub(r"\1 \2", str(s if s is not None else ""))
    return _АПОСТРОФ.sub("", s.lower().translate(_УЗ))


def _токены(s: Any) -> List[str]:
    return _СЛОВО.findall(_текст(s))


# ------------------------------------------------------ личные колонки --

try:  # то же правило, что у самосборки онтологии — одно определение «личного»
    from .онтология.самосборка import _ЛИЧНОЕ as _ЛИЧНОЕ_ОНТ
except Exception:  # pragma: no cover — самосборка недоступна в усечённой поставке
    _ЛИЧНОЕ_ОНТ = re.compile(r"фио|фамил|паспорт|пинфл|телефон|phone|e-?mail|адрес|address|birth", re.I)
# Узбекские и иные формы, которых нет в правиле онтологии. «F.I.Sh» — узбекское
# ФИО: без него колонка с именами читалась бы как «fish» (рыболовство).
_ЛИЧНОЕ_ДОП = re.compile(
    r"f\.?\s?i\.?\s?sh\b|ф\.?\s?и\.?\s?ш\b|\bfio\b|ф\.?и\.?о\b|familiya|фамилия|\bismi?\b|\bисми?\b|sharif|"
    r"otasining|отасининг|pasport|паспорт|manzil|манзил|jshshir|жшшир|pinfl|telefon|mobile|\bmail\b|"
    r"name_?surname|surname|patronym|\bssn\b|national_?id|guvohnoma|туғилган|tugilgan", re.I)
# Значения, по виду которых колонка личная, как бы она ни называлась:
# ПИНФЛ (14 цифр), паспорт (AA1234567), телефон (+998…), e-mail.
_ЛИЧНОЕ_ЗНАЧ = re.compile(
    r"^\d{14}$|^[A-ZА-Я]{2}\s?\d{7}$|^\+?998[\s\-()]?\d{2}[\s\-()]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}$|^[^@\s]+@[^@\s]+\.\w+$")


def _личное_имя(колонка: str) -> bool:
    return bool(_ЛИЧНОЕ_ОНТ.search(колонка) or _ЛИЧНОЕ_ДОП.search(колонка))


# ------------------------------------------------------------ словарь --
# Слово: «основа» — совпадение по началу слова; «=слово» — только целиком;
# «а+б» — подряд идущие слова (каждая часть — основа или «=»).

_СЛОВАРЬ_СЫРОЙ: List[Tuple[str, float, str]] = [
    # Оказание медицинской помощи
    ("healthcare_service_delivery", _С, "диагноз|мкб|=icd|diagnos|госпитал|hospital|стационар|поликлин|clinic|"
     "клиник|пациент|patient|койк|tashxis|ташхис|kasalxona|касалхона|shifoxona|шифохона|бемор|bemor|тиббий|"
     "tibbiy|амбулатор|outpatient|inpatient|admission|выписан из|шифокор|shifokor|отделение+=скорой"),
    ("healthcare_service_delivery", _М, "врач|doctor|physician|медицин|medical|лечен|treatment|скорой|скорая|"
     "ambulance|терапевт|хирург|surgery|surgical|davolash|даволаш|лечебн|медучрежд"),
    # Общественное здоровье и эпиднадзор
    ("public_health_and_epidemiology", _С, "вакцин|vaccin|emlash|эмлаш|прививк|иммуниз|immuniz|эпидем|epidem|"
     "заболеваем|incidence|инфекц|infect|санитарн|sanitar|карантин|quarantin|outbreak|эпиднадзор|covid|"
     "коронавир|грипп|influenza|туберкул|tubercul|кор+=прививк"),
    ("public_health_and_epidemiology", _М, "вспышк|охват+привив|coverage|доза|dose|=kasallik|касаллик"),
    # Регулирование лекарств и финансирование здравоохранения
    ("pharmaceutical_regulation_and_health_financing", _С, "лекарств|препарат|pharma|аптек|pharmacy|dorixona|"
     "дорихона|prescription|=омс|медицин+страхов|обязательн+медицин"),
    ("pharmaceutical_regulation_and_health_financing", _М, "drug|рецепт|dori|=дори"),
    # Образование
    ("early_and_general_education", _С, "школ|school|maktab|мактаб|учени|pupil|oquvchi|укувчи|успеваем|детсад|"
     "детск+сад|kindergarten|bogcha|богча|дошкол|preschool|учител|teacher|oqituvchi|укитувчи|=sinf|=синф|"
     "первоклас|classroom"),
    ("early_and_general_education", _М, "четверт|экзамен|exam|=baho|=бахо|attendance|посещаем|davomat|давомат"),
    ("early_and_general_education", _Сл, "=класс|=grade|оценк|=class"),
    ("higher_education_and_science", _С, "университ|universit|вуз|=oliy|=олий|студент|student|talaba|талаба|"
     "абитуриент|факультет|faculty|кафедр|бакалавр|bachelor|магистр|диссертац|dissertation|стипенд|stipend|"
     "scholarship|semester|семестр|enrol|зачислен|ректор|=otm|=отм"),
    ("higher_education_and_science", _М, "грант|grant|applicant|master|kontrakt|контракт+обучен|научн|research"),
    ("vocational_and_technical_education", _С, "колледж|college|техникум|профтех|=kasb|=касб|vocational|"
     "apprentic|профессиональн+образ|профучилищ"),
    ("vocational_and_technical_education", _М, "лицей|lyceum|litsey"),
    # Налоги и бюджетная политика
    ("fiscal_budget_and_tax_policy", _С, "налог|=tax|taxpay|taxable|=vat|=ндс|=qqs|=ккс|soliq|солик|=инн|"
     "=stir|=стир|=tin|недоимк|акциз|excise|=ндфл|income+=tax|налогоплат"),
    ("fiscal_budget_and_tax_policy", _М, "декларац|arrears|пеня|=пени|penalty|начислен|assessed|undirish|"
     "ундириш|льгот"),
    ("fiscal_budget_and_tax_policy", _Сл, "бюджет|budget|byudjet"),
    # Казначейство, госдолг, госимущество
    ("public_debt_treasury_and_state_property", _С, "казначей|treasury|gazna|газна|ассигнован|appropriation|"
     "=кбк|бюджетополуч|госдолг|public+=debt|госимуществ|state+propert|приватизац|privatiz|kassa+ijro|"
     "кассов+исполн|бюджетн+classif|budget+classif|лимит+обязат|outlay|disburse"),
    ("public_debt_treasury_and_state_property", _М, "бюджет|budget|byudjet|облигац|bond|расходн+обязат|"
     "смет|ijro|ижро|получател+средств|xarajat|харажат|expenditur"),
    # Таможня и внешняя торговля
    ("foreign_trade_and_customs_administration", _С, "таможен|customs|bojxona|божхона|=тнвэд|тн+вэд|=hs+code|"
     "=hscode|=гтд|декларант|declarant|пошлин|incoterm|инкотермс|страна+происх|country+=of+origin|"
     "kelib+chiqish|келиб+чикиш|=bkd|tif+tn|=тиф"),
    ("foreign_trade_and_customs_administration", _М, "декларац|declaration|tariff|=duty|=duties|импорт|экспорт|"
     "transit|транзит|=import|=eksport|consignment|груз+отправ|вывоз+товар|ввоз|контрагент+иностр"),
    ("foreign_trade_and_customs_administration", _Сл, "=export|акциз"),
    # Конкуренция и потребители
    ("competition_and_consumer_protection", _С, "антимонопол|antimonopol|защит+прав+потреб|consumer+protect|"
     "монопол|monopol|картел|cartel"),
    ("competition_and_consumer_protection", _М, "потребител|consumer|iste'molchi|истеъмолчи|=istemolchi"),
    # Промышленность, наука
    ("industrial_policy_and_manufacturing", _С, "промышлен|industrial|=sanoat|=саноат|выпуск+продукц|"
     "manufactur"),
    ("industrial_policy_and_manufacturing", _М, "завод|factory|zavod|фабрик|производствен"),
    ("innovation_science_technology_and_space", _С, "=ниокр|стартап|startup|технопарк|technopark|космос|"
     "космическ|spacecraft|innovats|инновац|innovation"),
    ("innovation_science_technology_and_space", _М, "патент|patent"),
    # Транспорт
    ("road_and_rail_infrastructure", _С, "автодорог|железнодор|railway|railroad|temir+=yol|темир+=йул|=дтп|"
     "ремонт+дорог|road+repair|highway|магистрал|=avtomobil+=yol"),
    ("road_and_rail_infrastructure", _М, "=road|=roads|вагон|wagon|трасс|покрыт+дорог|pavement|мост|bridge"),
    ("aviation_and_maritime_transport", _С, "аэропорт|airport|airline|авиакомп|авиарейс|судн|vessel|aviaport|"
     "flight"),
    ("aviation_and_maritime_transport", _М, "=порт|=port|авиа|aviation"),
    ("urban_and_public_transit", _С, "автобус|=bus|=buses|avtobus|пассажир|passenger|yolovchi|йуловчи|метро|"
     "=metro|трамва|tram|троллейб|trolley|остановк|bekat|бекат|транспортн+карт|проездн|ridership|"
     "общественн+транспорт|public+transit"),
    ("urban_and_public_transit", _М, "маршрут|route|yonalish|йуналиш|валидац|validation|ticket|билет|"
     "рейс|depot|=депо|=avtopark|автопарк"),
    # Энергетика
    ("electric_power_grid_and_renewables", _С, "=квт|квтч|=kwh|kwt|электроэнерг|электрич|electric|elektr|"
     "электр|подстанц|substation|=мвт|=mw|=mwh|=квт+=ч|energosotish|энергосбыт|энергоснабж"),
    ("electric_power_grid_and_renewables", _М, "счетчик|=meter|hisoblagich|хисоблагич|мощност|=power|"
     "solar|солнечн|трансформатор|transformer|линия+электропер|=лэп"),
    ("electric_power_grid_and_renewables", _Сл, "абонент|subscriber|лицев+счет|показан+счетч"),
    ("oil_gas_and_fuel_sector", _С, "нефт|=oil|бензин|petrol|gasoline|скважин|=neft|нефтегаз|газопровод|"
     "pipeline|азс|=lpg|пропан"),
    ("oil_gas_and_fuel_sector", _М, "=газ|=gas|=gaz|топлив|fuel|yoqilgi|ёкилги|екилги"),
    # Жильё и строительство
    ("housing_urban_planning_and_construction", _С, "строительств|construction|qurilish|курилиш|застройщ|"
     "разрешен+на+строит|building+permit|многоквартир|капремонт|жилищн|housing|градострои|ввод+жиль|"
     "uy+joy|уй+жой|=ижс|kadastr|кадастр"),
    ("housing_urban_planning_and_construction", _М, "квартир|apartment|=permit|жиль|dwelling|этажн|storey|"
     "floors|developer|подрядчик|contractor|площад+застр|экспертиз+проект|ruxsatnoma|рухсатнома|=qavat|"
     "qavatli|=кават|каватли|quruvchi|курувчи|pudratchi|пудратчи"),
    # Сельское хозяйство
    ("crop_production_and_agribusiness", _С, "урожа|harvest|hosil|хосил|гектар|hectare|gektar|хлоп|cotton|"
     "paxta|пахта|пшениц|wheat|bugdoy|бугдой|посев|sowing|=ekin|=экин|ekin+maydon|фермер|farmer|fermer|"
     "агро|agri|удобрен|fertiliz|урожайн|yield+per|tomorqa|томорка|зерн|grain|=ц+=га"),
    ("crop_production_and_agribusiness", _М, "=crop|=crops|полив|орошен|irrigat|=yield|=га|=ga|культур+сельск"),
    ("livestock_fisheries_and_veterinary_safety", _С, "=скот|скотовод|livestock|chorva|чорва|ветеринар|"
     "veterin|поголов|=крс|cattle|овец|овца|sheep|poultry|птицефаб|рыбн|рыбовод|=fish|fishery|fisheries|"
     "=baliq|=балик|убой|slaughter|ящур|бруцелл|=qoramol|корамол|=sigir|=сигир|herd"),
    ("livestock_fisheries_and_veterinary_safety", _М, "=птиц|=parranda|=парранда|=goat|коз|=echki|корм|fodder"),
    ("forestry_land_and_mineral_resources", _С, "лесн|=лес|forest|=ormon|недр|месторожд|mineral|земельн+участ|"
     "land+plot|деградац+земел|бонитет|=yer+=uchastka"),
    ("forestry_land_and_mineral_resources", _М, "земельн|=land|=yer|карьер|quarry|добыч|mining"),
    # Вода и коммунальное водоснабжение
    ("water_resources_and_utilities", _С, "водоканал|водоснабж|водопотребл|водоотвед|канализ|sewage|sewer|"
     "водомер|water+=supply|water+=meter|ичимлик+сув|ichimlik+suv|suvoqova|сувокова|=suvokova|водозабор|"
     "водопровод|waterworks"),
    ("water_resources_and_utilities", _М, "=water|=suv|=сув|=вода|=воды|=воду|насосн|pump|ирригац|irrigation|"
     "арык|=ariq|=арик|водохранил|reservoir|=m3|кубометр|куб+=м"),
    ("water_resources_and_utilities", _Сл, "счетчик|=meter|hisoblagich|хисоблагич|абонент|subscriber|лицев+счет"),
    # Экология
    ("environmental_protection_and_climate_policy", _С, "выброс|emission|загрязн|pollut|=пдк|экологи|ecolog|"
     "ekologiya|отход|waste|chiqindi|чикинди|=aqi|air+quality|качеств+воздух|парников|greenhouse|атмосфер|"
     "концентрац+веществ|=pm|диоксид|dioxide"),
    ("environmental_protection_and_climate_policy", _М, "климат|climate|=воздух|=air|=havo|=хаво|мониторинг+сред"),
    # Госуправление
    ("civil_service_and_public_administration", _С, "госслуж|civil+servant|davlat+xizmat|давлат+хизмат|"
     "аттестац+служащ|штатн+распис"),
    ("civil_service_and_public_administration", _М, "кадров|=hr|должност|position|штатн|=lavozim|=лавозим"),
    ("elections_and_political_system", _С, "избират|=voter|voters|saylov|сайлов|бюллетен|ballot|явка|turnout|"
     "участков+комисс|polling"),
    ("elections_and_political_system", _М, "голосов|=vote|=votes|кандидат"),
    ("regional_development_and_local_governance", _С, "хокимият|хоким|hokimiyat|=hokim|благоустр|"
     "обращен+граждан|murojaat|мурожаат|=mfy|=мфй|сход+граждан|obodonlashtirish|ободонлаштириш|вывоз+мусор|"
     "citizen+appeal|=appeals|освещен+улиц|street+light|дворов"),
    ("regional_development_and_local_governance", _М, "обращени|=appeal|жалоб|complaint|коммунальн|=uborka|"
     "уборк|=hovli|=ховли|=двор|=дворы|благоустр|=ariza|=ариза|=заявк+=граждан"),
    ("regional_development_and_local_governance", _Сл, "махалл|mahalla|=маҳалла"),
    ("digital_government_statistics_and_connectivity", _С, "перепис|census|домохозяйств|household|респондент|"
     "respondent|=survey|=surveys|статист|statist|индекс+потреб+цен|=ипц|=cpi|численн+населен|госуслуг|"
     "e+=gov|=egov|broadband|=uy+=xojaligi|уй+хужалиги|xonadon|хонадон|выборочн+обследов|анкет"),
    ("digital_government_statistics_and_connectivity", _М, "обследован|questionnaire|=aholi|=ахоли|population|"
     "населен|интернет|internet|connectivity|сотов|mobile+=network|=веса+=выборки|=weight|выборк"),
    # Соцзащита и пенсии
    ("pension_and_social_welfare", _С, "пенси|pension|pensiya|пособи|allowance|nafaqa|нафака|малообеспеч|"
     "малоимущ|low+income|инвалидност|disabilit|nogironlik|ногиронлик|социальн+защит|social+protect|"
     "social+assist|ijtimoiy|ижтимоий|темир+дафтар|temir+daftar|соцвыплат|welfare|=ссп|"
     "получател+пособ|многодетн"),
    ("pension_and_social_welfare", _М, "=benefit|=benefits|выплат|payout|=tolov|малообесп|опек|=yordam|ёрдам"),
    # Труд и занятость
    ("labor_market_employment_and_occupational_safety", _С, "ваканс|vacanc|безработ|unemploy|=ishsiz|=ишсиз|"
     "трудоустр|bandlik|бандлик|охран+труда|occupational|несчастн+случа|=mehnat|=мехнат|бирж+труда|"
     "job+seeker|jobseeker|ish+=orni|иш+=урни|ishga+joylash|ишга+жойлаш|центр+занятост|занятост"),
    ("labor_market_employment_and_occupational_safety", _М, "employ|работодател|employer|зарплат|=wage|"
     "wages|salary|=ish+=haqi|=иш+=хаки|=labor|=labour|профобуч|переобуч|retrain|=ish|=иш"),
    # Миграция
    ("migration_and_border_control", _С, "мигра|migra|=виза|=visa|visas|пограни|=chegara|=чегара|въезд|"
     "=entry+=exit|пункт+пропуск|border+cross|гражданств"),
    ("migration_and_border_control", _М, "border|выезд|=патент+иностр"),
    # ЧС
    ("emergency_response_and_disaster_management", _С, "чрезвычайн|=чс|=emergency|emergenc|favqulodda|"
     "фавкулодда|пожар|=yongin|=енгин|наводнен|=flood|floods|flooding|=сель|селев|землетрясен|earthquake|"
     "спасат|rescue|эвакуац|evacuat|бедстви|disaster|=wildfire|wildfire|=мчс|оповещен+насел|=fvv|=фвв"),
    ("emergency_response_and_disaster_management", _М, "=fire|=fires|пострадавш|victims|ущерб|damage|"
     "сирен|=hodisa|=ходиса|происшеств|incident|=оползен|landslide|=lavina|лавин"),
    # Правопорядок, суды, прокуратура
    ("police_and_public_order", _С, "правонаруш|offence|offense|патрул|patrol|=дпс|=гаи|=yhxb|=йхxб|"
     "общественн+порядк|public+order|=ички+=ишлар|участков+инспект"),
    ("police_and_public_order", _М, "преступлен|crime|=crimes|=штраф|=fine|=fines|нарушени|violation"),
    ("courts_and_judiciary", _С, "=суд|=суда|=суде|=судом|=суды|судебн|=court|courts|=sud|=суди|sudya|судья|"
     "=судьи|=judge|=judges|истец|plaintiff|ответчик|defendant|приговор|verdict|апелляц|appellate|кассац|"
     "исков|=иск|=даъво|=davo|da'vo|судопроизв|hearing|заседан|инстанц|=da'vogar|даъвогар"),
    ("courts_and_judiciary", _М, "=appeal|=дело|=case|=cases|=ish+=raqami|решени+суда|ruling|litigation"),
    ("prosecution_and_penitentiary_system", _С, "прокур|prosecut|осужден|convict|пенитенц|penitent|колони+"
     "=поселен|следстви|=прокуратура|=prokuratura|прокуратур|=тергов|=tergov|заключенн|prison|inmate"),
    ("prosecution_and_penitentiary_system", _М, "уголовн|criminal|=jinoyat|=жиноят"),
    ("anti_corruption_and_public_integrity", _С, "коррупц|corrupt|korrupsiya|коррупция|конфликт+интерес|"
     "conflict+=of+interest|=декларац+=доход"),
    ("anti_corruption_and_public_integrity", _М, "госзакуп|procurement|тендер|tender|xarid|харид"),
    ("monetary_policy_and_financial_regulation", _С, "ставк+рефинанс|ключев+ставк|денежн+масс|exchange+rate|"
     "микрофинанс|microfinanc|центробанк|central+=bank|=markaziy+=bank|money+supply|=refinancing"),
    ("monetary_policy_and_financial_regulation", _М, "=банк|=bank|=banks|депозит|deposit|валют|currency|"
     "инфляц|inflation|=kredit"),
    # Международное, СМИ, культура, спорт, оборона
    ("foreign_policy_and_diplomacy", _С, "посольств|embassy|консульск|consular|diplomat|=elchixona|элчихона|"
     "=мид"),
    ("international_development_and_humanitarian_aid", _С, "донор|donor|гуманитарн|humanitarian|=undp|=прооон|"
     "=usaid|грантополуч|official+development"),
    ("media_broadcasting_and_information_policy", _С, "телеканал|broadcast|=сми|тираж|circulation|радиостан|"
     "=ommaviy+=axborot|телерадио|=smi"),
    ("culture_heritage_and_tourism", _С, "музе|museum|турист|tourist|=turizm|памятник|heritage|театр|theatre|"
     "theater|=meros|=мерос|tourism|=sayyoh|=саййох"),
    ("culture_heritage_and_tourism", _М, "гостиниц|hotel|=mehmonxona|меҳмонхона|=мехмонхона|культур"),
    ("sport_and_physical_culture", _С, "=спорт|спортив|=sport|sports|стадион|stadium|соревнован|athlet|"
     "атлет|олимпи|olymp|чемпионат|championship"),
    ("civil_defense_and_mobilization", _С, "убежищ|мобилизац|mobiliz|гражданск+оборон|civil+defen"),
]

# Административная иерархия: колонки уровня 1 (регион) → 2 (район) → 3 (махалля).
_АДМ = (
    (1, "регион", re.compile(r"^(?:регион|област|вилоят|viloyat|region|province|oblast|республик)", re.I)),
    (2, "район", re.compile(r"^(?:район|туман|tuman|district|город|shahar|шахар|city)", re.I)),
    (3, "махалля", re.compile(r"^(?:махалл|mahall|mfy|мфй|махалла|community|сход)", re.I)),
)

# Слова, которые в имени файла ничего не говорят о сфере («export», «выгрузка»).
_ПУСТЫЕ_В_ИМЕНИ = {"export", "import", "выгрузка", "выгрузки", "report", "отчет", "data", "table", "таблица",
                   "лист", "sheet", "копия", "copy", "final", "новый", "new", "jadval", "жадвал", "hisobot",
                   "хисобот", "файл", "file", "dataset", "xlsx", "csv", "json", "xls", "txt"}

# Слова «вообще про государство», которые в каталоге встречаются повсюду и не
# различают сферы (сверх отбора по частоте).
_СТОП_КАТАЛОГ = {"включ", "вопрос", "деятел", "регули", "государ", "систем", "управл", "обеспеч", "развит",
                 "организ", "контрол", "политик", "програм", "услуги", "органов", "органы", "граждан",
                 "надзор", "оценки", "оценка", "учетом", "данных", "данные", "работы", "работа", "сферы",
                 "сфере", "област", "наличи", "провед", "статус", "период", "количе", "сумма", "номер",
                 "наимен", "назван", "значен", "показа", "объект", "учрежд", "регион", "районн", "района",
                 "итого", "примеч", "коммен", "отдель", "служеб", "рамках", "числе", "други", "также"}


def _разобрать_слово(с: str) -> Tuple[Tuple[bool, str], ...]:
    части = []
    for ч in с.split("+"):
        точно = ч.startswith("=")
        ч = _текст(ч.lstrip("="))
        ч = "".join(_СЛОВО.findall(ч))
        if ч:
            части.append((точно, ч))
    return tuple(части)


@lru_cache(maxsize=1)
def _словарь() -> Tuple[Dict[str, List[Tuple[Tuple[Tuple[bool, str], ...], str, float]]], ...]:
    """Индекс по первым трём буквам первой части: (части, сфера, вес)."""
    индекс: Dict[str, List[Tuple[Tuple[Tuple[bool, str], ...], str, float]]] = {}
    for сфера, вес, слова in _СЛОВАРЬ_СЫРОЙ:
        for с in слова.split("|"):
            части = _разобрать_слово(с.strip())
            if not части:
                continue
            индекс.setdefault(части[0][1][:3], []).append((части, сфера, вес))
    return (индекс,)


def _часть_подходит(часть: Tuple[bool, str], т: str) -> bool:
    точно, основа = часть
    return т == основа if точно else т.startswith(основа)


def _совпадения(токены: List[str]) -> List[Tuple[str, float, str, str]]:
    """(сфера, вес, основа-словаря, совпавшее слово) по списку слов."""
    индекс = _словарь()[0]
    найдено: List[Tuple[str, float, str, str]] = []
    for i, т in enumerate(токены):
        for части, сфера, вес in индекс.get(т[:3], ()):
            if len(части) > len(токены) - i:
                continue
            if all(_часть_подходит(части[j], токены[i + j]) for j in range(len(части))):
                основа = " ".join(ч[1] for ч in части)
                слово = " ".join(токены[i:i + len(части)])
                найдено.append((сфера, вес, основа, слово))
    return найдено


# ------------------------------------------------------ каталог сфер --

def _каталог_путь() -> Path:
    return Path(__file__).resolve().parents[1] / "data" / "gov_domains_catalog" / "gov_taxonomy_50x50.json"


_БЛОКИ = {
    "Оборона и безопасность": ("ground_forces_and_combined_operations", "naval_and_maritime_defense",
                               "air_missile_defense_and_military_space", "military_intelligence_and_defense_cyber",
                               "defense_industry_and_procurement", "military_personnel_logistics_and_welfare",
                               "civil_defense_and_mobilization",
                               "domestic_security_counterintelligence_and_counterterrorism",
                               "foreign_intelligence_service", "migration_and_border_control",
                               "emergency_response_and_disaster_management"),
    "Право и правопорядок": ("police_and_public_order", "courts_and_judiciary", "prosecution_and_penitentiary_system",
                             "anti_corruption_and_public_integrity"),
    "Экономика и финансы": ("fiscal_budget_and_tax_policy", "monetary_policy_and_financial_regulation",
                            "public_debt_treasury_and_state_property", "foreign_trade_and_customs_administration",
                            "competition_and_consumer_protection", "industrial_policy_and_manufacturing",
                            "innovation_science_technology_and_space"),
    "Внешние связи": ("foreign_policy_and_diplomacy", "international_development_and_humanitarian_aid"),
    "Социальная сфера": ("healthcare_service_delivery", "public_health_and_epidemiology",
                         "pharmaceutical_regulation_and_health_financing", "early_and_general_education",
                         "vocational_and_technical_education", "higher_education_and_science",
                         "pension_and_social_welfare", "labor_market_employment_and_occupational_safety",
                         "culture_heritage_and_tourism", "sport_and_physical_culture"),
    "Инфраструктура и ресурсы": ("road_and_rail_infrastructure", "aviation_and_maritime_transport",
                                 "urban_and_public_transit", "electric_power_grid_and_renewables",
                                 "oil_gas_and_fuel_sector", "housing_urban_planning_and_construction",
                                 "crop_production_and_agribusiness", "livestock_fisheries_and_veterinary_safety",
                                 "forestry_land_and_mineral_resources", "water_resources_and_utilities",
                                 "environmental_protection_and_climate_policy"),
    "Государственное управление": ("civil_service_and_public_administration", "elections_and_political_system",
                                   "regional_development_and_local_governance",
                                   "digital_government_statistics_and_connectivity",
                                   "media_broadcasting_and_information_policy"),
}
_БЛОК_СФЕРЫ = {к: б for б, кк in _БЛОКИ.items() for к in кк}


def _включает(scope: str) -> str:
    """Только часть «Включает: …» — «Не включает» перечисляет чужие темы."""
    s = str(scope or "")
    s = s.split("Не включает")[0]
    return s.replace("Включает:", " ")


def _основы6(текст: str) -> Set[str]:
    return {т[:6] for т in _токены(текст) if len(т) >= 5 and not т.isdigit() and т[:6] not in _СТОП_КАТАЛОГ}


@lru_cache(maxsize=1)
def _каталог() -> Dict[str, Any]:
    """Сферы, кластеры и слабый словарь из таксономии 50×50 (один раз)."""
    try:
        с = json.loads(_каталог_путь().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        с = {"supergroups": [], "clusters": []}
    сферы = {g["key"]: g.get("label") or g["key"] for g in с.get("supergroups", [])}
    кластеры: Dict[str, List[Tuple[str, str, Set[str], Set[str]]]] = {}
    тексты: Dict[str, Set[str]] = {k: _основы6(сферы[k] + " " + _включает(g.get("scope", "")))
                                   for k, g in ((g["key"], g) for g in с.get("supergroups", []))}
    for кл in с.get("clusters", []):
        сг = кл.get("supergroup_key")
        if сг not in сферы:
            continue
        метка = _основы6(кл.get("label", ""))
        состав = _основы6(_включает(кл.get("scope", "")))
        кластеры.setdefault(сг, []).append((кл["key"], кл.get("label") or кл["key"], метка, состав))
        тексты[сг] |= метка
    df: Dict[str, int] = {}
    for осн in тексты.values():
        for о in осн:
            df[о] = df.get(о, 0) + 1
    слабый: Dict[str, List[Tuple[str, float]]] = {}
    for сг, осн in тексты.items():
        for о in осн:
            if df[о] <= 2:
                слабый.setdefault(о, []).append((сг, 0.5 if df[о] == 1 else 0.25))
    return {"сферы": сферы, "кластеры": кластеры, "слабый": слабый}


def _название(ключ: str) -> str:
    return _каталог()["сферы"].get(ключ) or ключ.replace("_", " ")


# ----------------------------------------------- потоковые сводки --

_М64 = (1 << 64) - 1


class _HLL:
    """HyperLogLog на 2^8 регистров — 256 байт, ошибка ~6,5 %."""
    __slots__ = ("р",)

    def __init__(self) -> None:
        self.р = bytearray(1 << _HLL_БИТ)

    def добавить(self, v: Any) -> None:
        # Строка: hash() уже перемешан (SipHash). Число: hash(int) — само число,
        # подряд идущие ключи легли бы в соседние регистры и оценка ушла бы
        # вдвое; хэш кортежа тоже плох (+37 % на миллионе, замер 06.10.2026).
        # repr → SipHash на стороне C: точно и без цепочки умножений в Python.
        x = (hash(v) if v.__class__ is str else hash(repr(v))) & _М64
        i = x >> (64 - _HLL_БИТ)
        остаток = x & ((1 << (64 - _HLL_БИТ)) - 1)
        ранг = (64 - _HLL_БИТ) - остаток.bit_length() + 1
        if ранг > self.р[i]:
            self.р[i] = ранг

    def оценка(self) -> int:
        m = len(self.р)
        z = sum(2.0 ** -r for r in self.р)
        e = 0.7213 / (1 + 1.079 / m) * m * m / z
        нули = self.р.count(0)
        if e <= 2.5 * m and нули:
            e = m * math.log(m / нули)
        return int(round(e))


class _Колонка:
    __slots__ = ("имя", "n", "числ", "топ", "замёрз", "hll", "проба", "мкб", "тнвэд", "тнвэд_точки", "личн",
                 "дата")

    def __init__(self, имя: str) -> None:
        self.имя = имя
        self.n = 0
        self.числ = 0
        self.топ: Dict[str, int] = {}
        self.замёрз = False
        self.hll = _HLL()
        self.проба = 0
        self.мкб = 0
        self.тнвэд = 0
        self.тнвэд_точки = 0
        self.личн = 0
        self.дата = 0


_МКБ = re.compile(r"^[A-TV-Z]\d{2}(?:\.\d{1,2})?$")
_ТНВЭД_ТОЧКИ = re.compile(r"^\d{4}[.\s]\d{2}(?:[.\s]?\d{2,4})?$")
_ТНВЭД_ЦИФРЫ = re.compile(r"^(?:\d{6}|\d{8}|\d{10})$")
_ДАТА = re.compile(r"^\d{4}-\d{2}-\d{2}|^\d{2}[./]\d{2}[./]\d{4}")
_ИД = re.compile(r"(?:^|_|\b)(?:id|pk|uid|код|code|kod|номер|nomer|raqam|№|no)(?:$|_|\b)", re.I)


class _Таблица:
    __slots__ = ("ид", "строк", "разобрано", "колонки", "личные", "резервуар", "ключи", "_сл")

    def __init__(self, ид: str, сл: random.Random) -> None:
        self.ид = ид
        self.строк = 0
        self.разобрано = 0
        self.колонки: Dict[str, _Колонка] = {}
        self.личные: Set[str] = set()
        self.резервуар: List[Dict[str, str]] = []
        self.ключи = _HLL()
        self._сл = сл

    def принять(self, props: Dict[str, Any], pii: Iterable[str], pk: Any) -> None:
        self.строк += 1
        if pk is not None:
            self.ключи.добавить(pk)
        for p in pii or ():
            if p not in self.личные and len(self.личные) < МАКС_КОЛОНОК * 2:
                self.личные.add(str(p))
        if self.строк > ПОЛНО and self.строк % (self.строк // ПОЛНО):
            return
        self.разобрано += 1
        строка: Dict[str, str] = {}
        for имя, v in props.items():
            if v is None or v == "":
                continue
            к = self.колонки.get(имя)
            if к is None:
                if len(self.колонки) >= МАКС_КОЛОНОК:
                    continue
                к = _Колонка(str(имя))
                self.колонки[имя] = к
                if _личное_имя(к.имя):
                    self.личные.add(к.имя)
            к.n += 1
            к.hll.добавить(v)
            число = isinstance(v, (int, float)) and not isinstance(v, bool)
            if число:
                к.числ += 1
            if к.проба < ПРОБА_ВИДА:
                к.проба += 1
                if число:
                    # ПИНФЛ и телефон, выгруженные числом, — тоже личное.
                    if isinstance(v, int) and (10 ** 13 <= v < 10 ** 14 or 998 * 10 ** 9 <= v < 999 * 10 ** 9):
                        к.личн += 1
                else:
                    s = str(v).strip()
                    if _МКБ.match(s):
                        к.мкб += 1
                    elif _ТНВЭД_ТОЧКИ.match(s):
                        к.тнвэд_точки += 1
                    elif _ТНВЭД_ЦИФРЫ.match(s):
                        к.тнвэд += 1
                    if _ЛИЧНОЕ_ЗНАЧ.match(s):
                        к.личн += 1
                    if _ДАТА.match(s):
                        к.дата += 1
                    else:
                        try:
                            float(s.replace(",", ".").replace(" ", ""))
                            к.числ += 1
                        except ValueError:
                            pass
                if к.проба in (1000, 2000) and not к.замёрз:
                    # Колонка ключей или сплошных чисел: топ значений ничего не
                    # даст, а обновлять его на каждом промахе — O(k).
                    if к.числ >= 0.95 * к.n or к.hll.оценка() > 0.5 * к.n:
                        к.замёрз = True
                        к.топ.clear()
            не_личная = к.имя not in self.личные
            if не_личная:
                if not к.замёрз and not число:
                    s = str(v)[:80]
                    т = к.топ
                    if s in т:
                        т[s] += 1
                    elif len(т) < ТОП_ЗНАЧЕНИЙ:
                        т[s] = 1
                    else:  # Space-Saving: вытеснить наименьший
                        мин = min(т, key=т.get)
                        т[s] = т.pop(мин) + 1
                if не_личная and not число and len(строка) < 12 and isinstance(v, str) and len(v) > 3:
                    строка[к.имя] = v[:200]
        if строка:
            if len(self.резервуар) < РЕЗЕРВУАР:
                self.резервуар.append(строка)
            else:
                j = self._сл.randrange(self.разобрано)
                if j < РЕЗЕРВУАР:
                    self.резервуар[j] = строка

    def личная(self, к: _Колонка) -> bool:
        if к.имя in self.личные:
            return True
        # Доля личных по виду значений среди проверенных (пустые не считаются).
        return к.проба >= 5 and к.личн >= 0.6 * к.проба


# ---------------------------------------------------------- опознание --

def _записи(поток: Any) -> Iterable[Any]:
    if callable(поток):
        поток = поток()
    return поток or ()


def _снять(поток: Any, предел_строк: Optional[int]) -> Tuple[Dict[str, _Таблица], int, bool]:
    сл = random.Random(20261006)
    таблицы: Dict[str, _Таблица] = {}
    всего = 0
    обрезано = False
    for р in _записи(поток):
        if предел_строк is not None and всего >= предел_строк:
            обрезано = True
            break
        if not isinstance(р, dict):
            continue
        всего += 1
        if isinstance(р.get("props"), dict):
            ид = str(р.get("binding_id") or "таблица")
            props, pii, pk = р["props"], р.get("pii_fields") or (), р.get("pk")
        else:
            ид, props, pii, pk = "таблица", р, (), None
        т = таблицы.get(ид)
        if т is None:
            if len(таблицы) >= МАКС_ТАБЛИЦ:
                continue
            т = _Таблица(ид, сл)
            таблицы[ид] = т
        т.принять(props, pii, pk)
    return таблицы, всего, обрезано


def _доводы(таблицы: Dict[str, _Таблица], имена: Dict[str, str]) -> Tuple[
        Dict[str, float], List[Dict[str, Any]], Dict[str, Any]]:
    """Счёт сфер и список доводов. Личные колонки не участвуют ни в чём."""
    слабый = _каталог()["слабый"]
    # (сфера, основа) → лучший довод; повтор в других таблицах даёт малую прибавку.
    лучшее: Dict[Tuple[str, str], Dict[str, Any]] = {}
    повторы: Dict[Tuple[str, str], int] = {}
    служебное: Dict[str, Any] = {"адм": {}, "показатели": [], "личных": 0, "колонок": 0, "основы": set(),
                                 "незнакомые": {}}

    def учесть(сфера: str, вес: float, основа: str, где: str, что: str, таблица: str) -> None:
        к = (сфера, основа)
        в = вес * _МЕСТО[где]
        старое = лучшее.get(к)
        if старое is None or в > старое["вес"]:
            лучшее[к] = {"сфера": сфера, "вес": в, "основа": основа, "где": где, "что": что, "таблица": таблица}
        if старое is not None:
            повторы[к] = повторы.get(к, 0) + 1

    def слова(токены: List[str], где: str, что_по_слову: Callable[[str, str], str], таблица: str,
              со_слабым: bool = True) -> int:
        n = 0
        for сфера, вес, основа, слово in _совпадения(токены):
            учесть(сфера, вес, основа, где, что_по_слову(основа, слово), таблица)
            n += 1
        if со_слабым:
            for т in токены:
                if len(т) >= 5 and т[:6] in слабый:
                    for сфера, вес in слабый[т[:6]]:
                        учесть(сфера, вес, "~" + т[:6], где, что_по_слову(т[:6], т), таблица)
                        n += 1
        return n

    for ид, т in таблицы.items():
        имя_ист = имена.get(ид) or ид
        ток_ист = [x for x in _токены(имя_ист) if x not in _ПУСТЫЕ_В_ИМЕНИ and not x.isdigit()]
        слова(ток_ист, "источник", lambda о, с: f"в имени источника — «{с}»", ид)
        служебное["основы"].update(x[:6] for x in ток_ист if len(x) >= 4)
        for к in т.колонки.values():
            служебное["колонок"] += 1
            if т.личная(к):
                служебное["личных"] += 1
                continue
            ток = _токены(к.имя)
            служебное["основы"].update(x[:6] for x in ток if len(x) >= 4)
            if not слова(ток, "колонка", lambda о, с, кк=к.имя: f"колонка «{кк}» — «{с}»", ид):
                for x in ток:
                    if len(x) >= 4 and not x.isdigit() and not _ИД.search(x):
                        служебное["незнакомые"][x] = служебное["незнакомые"].get(x, 0) + 1
            for уровень, назв, рег in _АДМ:
                if ток and рег.match(ток[0]) and not _ИД.search(к.имя):
                    служебное["адм"].setdefault(уровень, (назв, к.имя))
            проба = max(1, min(к.проба, к.n))
            if к.мкб >= 0.6 * проба and к.hll.оценка() >= 3:
                учесть("healthcare_service_delivery", 4.0, "#мкб", "вид",
                       f"значения колонки «{к.имя}» имеют вид кодов МКБ-10", ид)
            if к.тнвэд_точки >= 0.6 * проба or (к.тнвэд >= 0.6 * проба and re.search(
                    r"код|code|kod|hs|тн|tn|товар|tovar|mahsulot", к.имя, re.I)):
                учесть("foreign_trade_and_customs_administration", 3.0, "#тнвэд", "вид",
                       f"значения колонки «{к.имя}» имеют вид кодов ТН ВЭД", ид)
            if к.числ >= 0.9 * к.n and к.n and not _ИД.search(к.имя) and len(служебное["показатели"]) < 12:
                служебное["показатели"].append({"колонка": к.имя, "таблица": имя_ист,
                                                "различных_оценка": к.hll.оценка()})
            # Значения категорий: слово сферы → довод, но в ответ идёт только
            # слово словаря, не само значение.
            for знач in list(к.топ)[:ТОП_ЗНАЧЕНИЙ]:
                ток_з = _токены(знач)
                if len(служебное["основы"]) < 4000:
                    служебное["основы"].update(x[:6] for x in ток_з if len(x) >= 4)
                слова(ток_з, "значения", lambda о, с, кк=к.имя: f"значения колонки «{кк}»: «{о}…»", ид)
        личные = {к.имя for к in т.колонки.values() if т.личная(к)}
        for строка in т.резервуар:
            for имя, v in строка.items():
                if имя in личные:
                    continue
                слова(_токены(v), "текст", lambda о, с, кк=имя: f"текст в колонке «{кк}»: «{о}…»", ид,
                      со_слабым=False)

    счёт: Dict[str, float] = {}
    доводы: List[Dict[str, Any]] = []
    for к, д in лучшее.items():
        прибавка = min(повторы.get(к, 0), 2) * 0.25 * д["вес"]
        в = д["вес"] + прибавка
        счёт[д["сфера"]] = счёт.get(д["сфера"], 0.0) + в
        доводы.append({**д, "вес": в})
    return счёт, доводы, служебное


def _кластер(сфера: str, основы: Set[str]) -> Optional[Dict[str, str]]:
    # Кластер называется, только если он один явно впереди: «пенсия» есть в
    # названиях пяти пенсионных кластеров, и первый по порядку — не ответ.
    лучший, лучший_счёт, второй = None, 0, 0
    for ключ, метка, м, с in _каталог()["кластеры"].get(сфера, ()):
        s = 2 * len(м & основы) + len(с & основы)
        if s > лучший_счёт:
            лучший, лучший_счёт, второй = {"ключ": ключ, "название": метка}, s, лучший_счёт
        elif s > второй:
            второй = s
    return лучший if лучший_счёт >= 3 and лучший_счёт > второй else None


def _уверенность(s1: float, s2: float) -> float:
    if s1 <= 0:
        return 0.0
    запас = (s1 - s2) / s1
    return round((1 - math.exp(-s1 / 4.0)) * (0.45 + 0.55 * запас), 3)


def опознать(поток: Any, *, имена_источников: Optional[Dict[str, str]] = None,
             предел_строк: Optional[int] = None, сохранить: bool = False) -> Dict[str, Any]:
    """Опознать сферу государства (ведомство), которой принадлежит набор данных.

    ``поток`` — итерируемое записей приёма ``{binding_id, pk, props, pii_fields}``
    (или функция, возвращающая такое; или просто словари-строки). Память не
    растёт с числом строк. Нет данных — ``есть: False``. Ничего не подошло —
    ``сфера: None`` и ``новая_сфера`` с признаками, которые не узнаны."""
    t0 = time.perf_counter()
    имена = {str(k): str(v) for k, v in (имена_источников or {}).items()}
    таблицы, всего, обрезано = _снять(поток, предел_строк)
    if not всего or not таблицы:
        return {"есть": False, "сфера": None, "уверенность": 0.0, "уверенно": False, "альтернативы": [],
                "почему": ["данных нет: подключите выгрузку — сфера опознаётся по её колонкам и значениям"],
                "новая_сфера": None, "иерархия": None,
                "масштаб": {"таблиц": 0, "строк": 0}, "показатели": [],
                "секунд": round(time.perf_counter() - t0, 3)}
    счёт, доводы, сл = _доводы(таблицы, имена)
    ряд = sorted(счёт.items(), key=lambda x: -x[1])
    s1 = ряд[0][1] if ряд else 0.0
    s2 = ряд[1][1] if len(ряд) > 1 else 0.0
    масштаб = {"таблиц": len(таблицы), "строк": всего, "обрезано": обрезано,
               "строк_разобрано": sum(т.разобрано for т in таблицы.values()),
               "колонок": сл["колонок"], "личных_колонок_исключено": сл["личных"],
               "ключей_оценка": sum(т.ключи.оценка() for т in таблицы.values())}
    адм = [{"уровень": у, "что": сл["адм"][у][0], "колонка": сл["адм"][у][1]} for у in sorted(сл["адм"])]
    общее = sum(в for _, в in ряд) or 1.0
    альтернативы = [{"ключ": к, "название": _название(к), "надгруппа": _БЛОК_СФЕРЫ.get(к, "Прочее"),
                     "доля": round(в / общее, 3), "доводов": round(в, 2)} for к, в in ряд[1:4]]
    if s1 < МИН_ДОВОДОВ:
        незн = sorted(сл["незнакомые"].items(), key=lambda x: (-x[1], x[0]))[:8]
        res = {"есть": True, "сфера": None, "уверенность": _уверенность(s1, s2), "уверенно": False,
               "альтернативы": [{"ключ": к, "название": _название(к), "надгруппа": _БЛОК_СФЕРЫ.get(к, "Прочее"),
                                 "доля": round(в / общее, 3), "доводов": round(в, 2)} for к, в in ряд[:3]],
               "почему": [д["что"] for д in sorted(доводы, key=lambda d: -d["вес"])[:5]] or
                         ["ни одна колонка не похожа на учёт известной сферы государства"],
               "новая_сфера": {"есть": True,
                               "словами": "Набор не похож ни на одну из 50 сфер каталога: возможно, это новая "
                                          "сфера или служебная таблица. Признаки, которые не узнаны, — ниже.",
                               "признаки": [x for x, _ in незн]},
               "иерархия": {"путь": [], "кластер": None, "административная": адм},
               "масштаб": масштаб, "показатели": сл["показатели"]}
    else:
        ключ = ряд[0][0]
        блок = _БЛОК_СФЕРЫ.get(ключ, "Прочее")
        кл = _кластер(ключ, сл["основы"])
        уверенность = _уверенность(s1, s2)
        за = sorted((д for д in доводы if д["сфера"] == ключ), key=lambda d: (-d["вес"], d["что"]))
        почему = []
        for д in за:
            if д["что"] not in почему:
                почему.append(д["что"])
            if len(почему) >= 8:
                break
        res = {"есть": True,
               "сфера": {"ключ": ключ, "название": _название(ключ), "надгруппа": блок},
               "уверенность": уверенность,
               "уверенно": bool(уверенность >= ПОРОГ_УВЕРЕННО),
               "альтернативы": альтернативы,
               "почему": почему,
               "новая_сфера": None,
               "иерархия": {"путь": [блок, _название(ключ)] + ([кл["название"]] if кл else []),
                            "кластер": кл, "административная": адм},
               "масштаб": масштаб, "показатели": сл["показатели"]}
    res["доводов"] = round(s1, 2)
    res["секунд"] = round(time.perf_counter() - t0, 3)
    res["когда"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if сохранить:
        _сохранить(res)
    return res


# ----------------------------------------------------------- хранение --

def _путь() -> Path:
    from .config import data_dir
    return data_dir() / "metatron" / "опознание_ведомства.json"


def подпись_приёма() -> Optional[list]:
    """Подпись журнала приёма — см. ``integrations.store.подпись_приёма``."""
    try:
        from .integrations.store import подпись_приёма as _подпись
        return _подпись()
    except Exception:                                        # noqa: BLE001
        return None


def _сохранить(res: Dict[str, Any], подпись: Optional[list] = None) -> None:
    from .замок_файла import записать_атомарно
    данные = dict(res)
    данные["подпись_приёма"] = подпись if подпись is not None else подпись_приёма()
    try:
        записать_атомарно(_путь(), json.dumps(данные, ensure_ascii=False, indent=1))
    except OSError:
        pass


def последнее() -> Dict[str, Any]:
    """Последний сохранённый ответ (или ``есть: False``)."""
    try:
        return json.loads(_путь().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"есть": False, "сфера": None, "почему": ["опознание ещё не запускалось"]}


def устарело(res: Optional[Dict[str, Any]]) -> bool:
    """Журнал приёма изменился с тех пор, как посчитан ``res``."""
    return not res or res.get("подпись_приёма") != подпись_приёма()


def запустить_в_фоне() -> bool:
    from .после_приёма import в_фоне
    return в_фоне("опознание_ведомства", опознать_по_приёму)


def для_экрана() -> Dict[str, Any]:
    """Ответ GET /api/metatron/recognize.

    ЗАЧЕМ (07.10.2026, ревью). Раньше при ``есть: False`` КАЖДЫЙ заход на вид
    «Страна» заново читал весь журнал приёма. Теперь ответ хранится с подписью
    журнала: та же подпись — отдаётся сохранённый (и пустой тоже); другая и
    опознания не было — считается сразу; опознание было, но журнал изменился —
    прежнее отдаётся с ``пересчитывается``, пересчёт идёт фоном."""
    п = последнее()
    if not устарело(п):
        return п
    if п.get("есть"):
        п = dict(п)
        п["пересчитывается"] = True
        запустить_в_фоне()
        return п
    return опознать_по_приёму()


def опознать_по_приёму(*, предел_строк: Optional[int] = None) -> Dict[str, Any]:
    """Опознать сферу по журналу приёма платформы и сохранить ответ — вместе с
    подписью журнала, снятой ДО чтения (07.10.2026)."""
    from .integrations.store import IntegrationStore
    подпись = подпись_приёма()
    стор = IntegrationStore()
    имена = {b["binding_id"]: (b.get("name") or b["binding_id"]) for b in стор.bindings()}
    if not имена:
        res = {"есть": False, "сфера": None, "уверенность": 0.0, "уверенно": False, "альтернативы": [],
               "почему": ["данных ещё нет: подключите выгрузку ведомства — сфера опознаётся по её колонкам"],
               "новая_сфера": None, "иерархия": None, "масштаб": {"таблиц": 0, "строк": 0},
               "показатели": [], "секунд": 0.0}
        return res
    res = опознать(стор.stream_ingest, имена_источников=имена, предел_строк=предел_строк)
    _сохранить(res, подпись)
    return res


__all__ = ["опознать", "последнее", "опознать_по_приёму", "устарело", "запустить_в_фоне", "для_экрана"]
