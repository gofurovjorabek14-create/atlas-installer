"""Реестр официальных источников данных по географиям (ТЗ 3.2, 11).

ТЗ 11: «Достоверность автоматически найденных данных требует верификации
источников и датирования» — поэтому реестр является белым списком: Алгоритм 5
(проверка достоверности) отбраковывает факты, чей источник не входит в реестр
для соответствующей страны/категории.

Реестр намеренно широкий (150+ источников): Алгоритм 4 не ограничивается
парой сайтов, а строит собственную базу данных фактов по всей ширине реестра
(широкая развёртка, см. ``a4_search.broad_sweep``) — по этой базе Алгоритм 10
проверяет, что сценарии Алгоритма 9 опираются на реально найденные прогнозы,
а не выдуманы.

Для каждой страны заданы первичные (rank=1) и альтернативные (rank≥2)
источники — повторный поиск при браке идёт по альтернативным, сохраняя уже
проверенные факты и исключая отбракованные источники.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence, Set, Tuple


@dataclass(frozen=True)
class OfficialSource:
    key: str  # стабильный ключ ("uz.cbu")
    name: str  # человекочитаемое имя
    domain: str  # официальный домен
    geo: str  # код страны либо "*" для международных
    categories: Tuple[str, ...]  # какие категории ТЗ 3.2 покрывает
    rank: int = 1  # 1 — первичный, 2+ — альтернативный


# короткие псевдонимы категорий для компактности таблиц
_CB = "central_bank"
_LG = "legislation"
_GP = "gov_programs"
_IN = "international"
_AN = "analytics"
_DM = "demography"


def _block(geo: str, rows) -> List[OfficialSource]:
    return [OfficialSource(k, n, d, geo, tuple(c), r) for k, n, d, c, r in rows]


# --------------------------------------------------------------------------
# Национальные источники по странам платформы (ТЗ 1.2/10.3)
# --------------------------------------------------------------------------
_NATIONAL: List[OfficialSource] = (
    _block("UZ", [
        ("uz.cbu", "Центральный банк Республики Узбекистан", "cbu.uz", [_CB], 1),
        ("uz.lex", "Национальная база законодательства Lex.uz", "lex.uz", [_LG], 1),
        ("uz.stat", "Агентство статистики (Госкомстат)", "stat.uz", [_DM], 1),
        ("uz.gov", "Правительственный портал", "gov.uz", [_GP], 1),
        ("uz.president", "Портал Президента (указы, программы)", "president.uz",
         [_GP, _LG], 2),
        ("uz.mf", "Министерство экономики и финансов", "imv.uz", [_GP, _CB], 2),
        ("uz.soliq", "Налоговый комитет", "soliq.uz", [_LG, _GP], 2),
        ("uz.mift", "Мин. инвестиций, промышленности и торговли", "mift.uz",
         [_GP, _IN], 3),
        ("uz.uza", "Национальное информагентство УзА", "uza.uz", [_IN, _GP], 2),
        ("uz.uzse", "Республиканская фондовая биржа «Тошкент»", "uzse.uz", [_AN], 3),
        ("uz.chamber", "Торгово-промышленная палата", "chamber.uz", [_AN, _GP], 3),
        ("uz.uzex", "Узбекская товарно-сырьевая биржа", "uzex.uz", [_AN], 4),
    ]) +
    _block("KZ", [
        ("kz.nbk", "Национальный банк Казахстана", "nationalbank.kz", [_CB], 1),
        ("kz.adilet", "ИПС «Әділет»", "adilet.zan.kz", [_LG], 1),
        ("kz.stat", "Бюро национальной статистики", "stat.gov.kz", [_DM], 1),
        ("kz.gov", "Правительство Казахстана", "gov.kz", [_GP], 1),
        ("kz.akorda", "Акорда (Президент РК)", "akorda.kz", [_GP, _LG], 2),
        ("kz.minfin", "Министерство финансов РК", "minfin.gov.kz", [_GP, _CB], 2),
        ("kz.kgd", "Комитет госдоходов", "kgd.gov.kz", [_LG, _GP], 3),
        ("kz.kazinform", "МИА «Казинформ»", "kazinform.kz", [_IN, _GP], 2),
        ("kz.kase", "Казахстанская фондовая биржа KASE", "kase.kz", [_AN], 3),
        ("kz.atameken", "НПП «Атамекен»", "atameken.kz", [_AN, _GP], 3),
        ("kz.damu", "Фонд развития предпринимательства «Даму»", "damu.kz", [_GP], 3),
        ("kz.baiterek", "Холдинг «Байтерек»", "baiterek.gov.kz", [_GP, _AN], 4),
    ]) +
    _block("TJ", [
        ("tj.nbt", "Национальный банк Таджикистана", "nbt.tj", [_CB], 1),
        ("tj.mmk", "Нац. центр законодательства", "mmk.tj", [_LG], 1),
        ("tj.stat", "Агентство по статистике", "stat.tj", [_DM], 1),
        ("tj.gov", "Правительство Таджикистана", "mfa.tj", [_GP], 1),
        ("tj.president", "Президент Республики Таджикистан", "president.tj",
         [_GP, _LG], 2),
        ("tj.moliya", "Министерство финансов", "moliya.tj", [_GP, _CB], 2),
        ("tj.medt", "Мин. экономразвития и торговли", "medt.tj", [_AN, _GP], 3),
        ("tj.andoz", "Налоговый комитет", "andoz.tj", [_LG], 3),
        ("tj.gki", "Госкоминвест", "gki.tj", [_GP], 3),
        ("tj.khovar", "НИАТ «Ховар»", "khovar.tj", [_IN, _GP], 2),
        ("tj.tpp", "Торгово-промышленная палата", "tpp.tj", [_AN], 4),
    ]) +
    _block("KG", [
        ("kg.nbkr", "Национальный банк Кыргызской Республики", "nbkr.kg", [_CB], 1),
        ("kg.minjust", "Минюст КР (база законодательства)", "cbd.minjust.gov.kg",
         [_LG], 1),
        ("kg.stat", "Нацстатком КР", "stat.kg", [_DM], 1),
        ("kg.gov", "Кабинет министров КР", "gov.kg", [_GP], 1),
        ("kg.president", "Президент КР", "president.kg", [_GP, _LG], 2),
        ("kg.minfin", "Министерство финансов КР", "minfin.kg", [_GP, _CB], 2),
        ("kg.mineconom", "Минэкономики и коммерции КР", "mineconom.gov.kg",
         [_AN, _GP], 2),
        ("kg.sti", "Государственная налоговая служба", "sti.gov.kg", [_LG], 3),
        ("kg.kabar", "Агентство «Кабар»", "kabar.kg", [_IN, _GP], 2),
        ("kg.kse", "Кыргызская фондовая биржа", "kse.kg", [_AN], 4),
        ("kg.cci", "ТПП Кыргызской Республики", "cci.kg", [_AN, _GP], 4),
    ]) +
    _block("AZ", [
        ("az.cbar", "Центральный банк Азербайджана", "cbar.az", [_CB], 1),
        ("az.eqanun", "Единая база законодательства e-qanun", "e-qanun.az", [_LG], 1),
        ("az.stat", "Госкомстат Азербайджана", "stat.gov.az", [_DM], 1),
        ("az.economy", "Министерство экономики", "economy.gov.az", [_GP], 1),
        ("az.president", "Президент Азербайджана", "president.az", [_GP, _LG], 2),
        ("az.maliyye", "Министерство финансов", "maliyye.gov.az", [_GP, _CB], 2),
        ("az.taxes", "Государственная налоговая служба", "taxes.gov.az", [_LG], 3),
        ("az.azertag", "АЗЕРТАДЖ (гос. информагентство)", "azertag.az", [_IN, _GP], 2),
        ("az.bfb", "Бакинская фондовая биржа", "bfb.az", [_AN], 4),
        ("az.azpromo", "Агентство AZPROMO", "azpromo.az", [_GP, _IN], 3),
        ("az.customs", "Государственный таможенный комитет", "customs.gov.az",
         [_LG, _IN], 3),
    ]) +
    _block("GE", [
        ("ge.nbg", "Национальный банк Грузии", "nbg.gov.ge", [_CB], 1),
        ("ge.matsne", "Законодательный вестник «Мацне»", "matsne.gov.ge", [_LG], 1),
        ("ge.geostat", "Нацслужба статистики Geostat", "geostat.ge", [_DM], 1),
        ("ge.gov", "Правительство Грузии", "gov.ge", [_GP], 1),
        ("ge.president", "Президент Грузии", "president.gov.ge", [_GP], 3),
        ("ge.mof", "Министерство финансов Грузии", "mof.ge", [_GP, _CB], 2),
        ("ge.economy", "Мин. экономики и устойчивого развития", "economy.ge",
         [_AN, _GP], 2),
        ("ge.rs", "Налоговая служба Грузии", "rs.ge", [_LG], 3),
        ("ge.agenda", "Agenda.ge (гос. новостной портал)", "agenda.ge", [_IN, _GP], 2),
        ("ge.gse", "Грузинская фондовая биржа", "gse.ge", [_AN], 4),
        ("ge.gcci", "ТПП Грузии", "gcci.ge", [_AN], 4),
    ])
)

# --------------------------------------------------------------------------
# Международные источники (доступны любой географии)
# --------------------------------------------------------------------------
_INT_ROWS = [
    # финансовые институты и институты развития
    ("int.imf", "Международный валютный фонд", "imf.org", [_AN, _IN, _CB], 1),
    ("int.worldbank", "Всемирный банк", "worldbank.org", [_AN, _IN, _DM], 1),
    ("int.adb", "Азиатский банк развития", "adb.org", [_AN], 2),
    ("int.ebrd", "ЕБРР", "ebrd.com", [_AN], 2),
    ("int.aiib", "Азиатский банк инфраструктурных инвестиций", "aiib.org", [_AN], 3),
    ("int.isdb", "Исламский банк развития", "isdb.org", [_AN], 3),
    ("int.ifc", "Международная финансовая корпорация", "ifc.org", [_AN], 3),
    ("int.miga", "MIGA (гарантии инвестиций)", "miga.org", [_AN], 4),
    ("int.eabr", "Евразийский банк развития", "eabr.org", [_AN], 2),
    ("int.ifad", "Межд. фонд с/х развития IFAD", "ifad.org", [_AN], 4),
    ("int.undp", "Программа развития ООН", "undp.org", [_AN, _IN], 3),
    ("int.unctad", "ЮНКТАД", "unctad.org", [_IN, _AN], 2),
    ("int.unido", "ЮНИДО", "unido.org", [_AN], 4),
    ("int.ilo", "Международная организация труда", "ilo.org", [_DM, _AN], 3),
    ("int.fao", "ФАО", "fao.org", [_AN], 4),
    ("int.un", "ООН (данные и обзоры)", "un.org", [_IN, _DM], 2),
    ("int.unescap", "ЭСКАТО ООН", "unescap.org", [_AN], 3),
    ("int.unece", "ЕЭК ООН", "unece.org", [_AN], 4),
    ("int.who", "ВОЗ", "who.int", [_DM], 3),
    ("int.oecd", "ОЭСР", "oecd.org", [_AN], 2),
    ("int.bis", "Банк международных расчётов", "bis.org", [_CB, _AN], 2),
    ("int.fsb", "Совет по финансовой стабильности", "fsb.org", [_CB], 4),
    ("int.wto", "ВТО", "wto.org", [_IN], 3),
    ("int.intracen", "Межд. торговый центр ITC", "intracen.org", [_IN], 4),
    ("int.cgap", "CGAP (микрофинансы, Всемирный банк)", "cgap.org", [_AN], 3),
    ("int.ifsb", "Совет исламских финансовых услуг IFSB", "ifsb.org", [_AN, _LG], 3),
    ("int.aaoifi", "AAOIFI (стандарты исламских финансов)", "aaoifi.com",
     [_AN, _LG], 4),
    ("int.cibafi", "Совет исламских банков CIBAFI", "cibafi.org", [_AN], 4),
    # мировые центробанки (международная среда ставок)
    ("int.ecb", "Европейский центральный банк", "ecb.europa.eu", [_CB, _IN], 3),
    ("int.fed", "ФРС США", "federalreserve.gov", [_CB, _IN], 3),
    ("int.boe", "Банк Англии", "bankofengland.co.uk", [_CB], 4),
    ("int.boj", "Банк Японии", "boj.or.jp", [_CB], 4),
    # региональные объединения и статистика
    ("int.eaeu", "Евразийская экономическая комиссия", "eaeunion.org",
     [_GP, _LG, _IN], 2),
    ("int.cisstat", "Статкомитет СНГ", "cisstat.org", [_DM, _AN], 3),
    ("int.carec", "Программа ЦАРЭС (CAREC)", "carecprogram.org", [_AN], 4),
    ("int.sesric", "SESRIC (статистика стран ОИС)", "sesric.org", [_AN, _DM], 4),
    ("int.comcec", "COMCEC (эконом. сотрудничество ОИС)", "comcec.org", [_AN], 4),
    # рейтинговые агентства
    ("int.sp", "S&P Global Ratings", "spglobal.com", [_AN], 3),
    ("int.moodys", "Moody's", "moodys.com", [_AN], 3),
    ("int.fitch", "Fitch Ratings", "fitchratings.com", [_AN], 3),
    # мировые информагентства и деловая пресса
    ("int.reuters", "Reuters (мировые новости)", "reuters.com", [_IN], 1),
    ("int.bloomberg", "Bloomberg", "bloomberg.com", [_IN], 2),
    ("int.ap", "Associated Press", "apnews.com", [_IN], 2),
    ("int.afp", "Agence France-Presse", "afp.com", [_IN], 3),
    ("int.ft", "Financial Times", "ft.com", [_IN], 3),
    ("int.economist", "The Economist", "economist.com", [_IN, _AN], 3),
    ("int.bbc", "BBC World Service", "bbc.com", [_IN], 3),
    ("int.aljazeera", "Al Jazeera", "aljazeera.com", [_IN], 4),
    # аналитические центры и исследовательские институты
    ("int.brookings", "Brookings Institution", "brookings.edu", [_AN], 4),
    ("int.piie", "Peterson Institute (PIIE)", "piie.com", [_AN], 4),
    ("int.cfr", "Council on Foreign Relations", "cfr.org", [_AN], 4),
    ("int.csis", "CSIS", "csis.org", [_AN], 4),
    ("int.carnegie", "Carnegie Endowment", "carnegieendowment.org", [_AN], 4),
    ("int.chatham", "Chatham House", "chathamhouse.org", [_AN], 4),
    ("int.bruegel", "Bruegel", "bruegel.org", [_AN], 4),
    ("int.cepr", "CEPR", "cepr.org", [_AN], 4),
    ("int.nber", "NBER", "nber.org", [_AN], 4),
    ("int.eiu", "Economist Intelligence Unit", "eiu.com", [_AN], 3),
    ("int.oxfordecon", "Oxford Economics", "oxfordeconomics.com", [_AN], 3),
    ("int.ifpri", "IFPRI (продовольственная политика)", "ifpri.org", [_AN], 4),
    ("int.cgdev", "Center for Global Development", "cgdev.org", [_AN], 4),
    ("int.odi", "ODI Global", "odi.org", [_AN], 4),
    ("int.rand", "RAND Corporation", "rand.org", [_AN], 4),
    ("int.weforum", "Всемирный экономический форум", "weforum.org", [_AN], 3),
    ("int.transparency", "Transparency International", "transparency.org", [_AN], 4),
    # демография
    ("int.unpop", "Отдел народонаселения ООН", "population.un.org", [_DM], 2),
    ("int.prb", "Population Reference Bureau", "prb.org", [_DM], 4),
    # отраслевые и секторальные (международная среда: IT, энергетика, логистика)
    ("int.itu", "Межд. союз электросвязи (ИТ)", "itu.int", [_IN], 4),
    ("int.gsma", "GSMA (мобильная индустрия)", "gsma.com", [_IN], 4),
    ("int.iea", "Международное энергетическое агентство", "iea.org", [_IN], 4),
    ("int.opec", "ОПЕК", "opec.org", [_IN], 4),
    ("int.irena", "IRENA (возобновляемая энергетика)", "irena.org", [_IN], 4),
    ("int.imo", "Межд. морская организация (логистика)", "imo.org", [_IN], 4),
    ("int.iata", "IATA (авиаперевозки)", "iata.org", [_IN], 4),
    ("int.iru", "IRU (автоперевозки)", "iru.org", [_IN], 4),
    ("int.wipo", "ВОИС (интеллектуальная собственность)", "wipo.int", [_IN], 4),
    ("int.unwto", "UN Tourism (туризм)", "unwto.org", [_IN], 4),
    # стандартизаторы и надзорные ассоциации
    ("int.iosco", "IOSCO (регуляторы рынков ценных бумаг)", "iosco.org", [_AN], 4),
    ("int.iais", "IAIS (страховой надзор)", "iaisweb.org", [_AN], 4),
    ("int.icc", "Международная торговая палата ICC", "iccwbo.org", [_IN, _AN], 4),
    # доноры и агентства развития, активные в Центральной Азии
    ("int.usaid", "USAID", "usaid.gov", [_AN, _IN], 4),
    ("int.jica", "JICA (Япония)", "jica.go.jp", [_AN], 4),
    ("int.giz", "GIZ (Германия)", "giz.de", [_AN], 4),
    ("int.tika", "TİKA (Турция)", "tika.gov.tr", [_AN], 4),
]

_INTERNATIONAL: List[OfficialSource] = [
    OfficialSource(k, n, d, "*", tuple(c), r) for k, n, d, c, r in _INT_ROWS
]

ALL_SOURCES: List[OfficialSource] = _NATIONAL + _INTERNATIONAL

_BY_KEY: Dict[str, OfficialSource] = {s.key: s for s in ALL_SOURCES}
assert len(_BY_KEY) == len(ALL_SOURCES), "дубликат ключа в реестре источников"


def get_source(key: str) -> OfficialSource:
    return _BY_KEY[key]


def registry_size() -> int:
    return len(ALL_SOURCES)


def sources_for(geo: str, category: str,
                exclude: Sequence[str] = ()) -> List[OfficialSource]:
    """Источники для страны и категории: национальные раньше международных,
    внутри — по возрастанию rank; исключённые (отбракованные А5) не выдаются."""
    geo = geo.upper()
    banned: Set[str] = set(exclude)
    national = [s for s in _NATIONAL
                if s.geo == geo and category in s.categories
                and s.key not in banned]
    international = [s for s in _INTERNATIONAL
                     if category in s.categories and s.key not in banned]
    national.sort(key=lambda s: s.rank)
    international.sort(key=lambda s: s.rank)
    return national + international


def all_sources_for_geo(geo: str,
                        exclude: Sequence[str] = ()) -> List[OfficialSource]:
    """Вся ширина реестра для страны (национальные + международные) — для
    широкой развёртки Алгоритма 4 (построение базы данных фактов)."""
    geo = geo.upper()
    banned: Set[str] = set(exclude)
    national = [s for s in _NATIONAL if s.geo == geo and s.key not in banned]
    international = [s for s in _INTERNATIONAL if s.key not in banned]
    national.sort(key=lambda s: s.rank)
    international.sort(key=lambda s: s.rank)
    return national + international


def is_official(source_key: str, geo: str, category: str) -> bool:
    """Входит ли источник в белый список для страны/категории (проверка А5)."""
    s = _BY_KEY.get(source_key)
    if s is None:
        return False
    if s.geo != "*" and s.geo != geo.upper():
        return False
    return category in s.categories
