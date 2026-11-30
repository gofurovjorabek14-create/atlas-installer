"""Профиль клиента — настройка развёртывания Атласа под конкретного заказчика.

Зачем. Атлас разворачивается по одному экземпляру на клиента (см. README форка
и DEPLOY.md — не многоарендный SaaS-сервер на много клиентов сразу). При
внедрении интеграционная команда должна настроить ЭТОТ конкретный экземпляр:
бизнес-категория клиента (какая из 10 надгрупп таксономии Атласа ему ближе),
какие продукты движка ему реально нужны (банку — кредит/депозит, заводу —
товарная цена, никому не нужны сразу все 9), и какие новостные источники
кормят его ленту событий (см. worldnews.py -- DEFAULT_SOURCES общие, у
конкретного клиента может быть своя отраслевая пресса).

Хранилище — ОДНА запись на развёртывание (не реестр), append-only NDJSON —
тот же стиль, что остальные сторы платформы: обновление = новая запись,
последняя по журналу побеждает.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config

#: Страна, если в профиле не задана. Не «нейтральное значение», а факт: Атлас
#: развёрнут в Узбекистане, и внешние контуры (ЦБ, статистика, ленты) по
#: умолчанию смотрят туда же. Названо здесь одним местом, чтобы его можно было
#: сменить при развёртывании в другой стране, а не искать по коду.
СТРАНА_ПО_УМОЛЧАНИЮ = "UZ"


@dataclass
class ClientProfile:
    business_category: str = ""          # ключ надгруппы atlas_taxonomy_10x10.json, или "" (не задано)
    industry_code: str = ""               # код iki.industry_classification (ISIC-based, детальнее надгруппы), или ""
    enabled_products: List[str] = field(default_factory=list)   # [] = все продукты каталога доступны
    news_sources: List[Dict[str, Any]] = field(default_factory=list)  # [] = worldnews.DEFAULT_SOURCES
    #: Страна клиента. Была переключателем в шапке экрана, рядом с «Период» и
    #: «Продукт», — то есть выглядела как фильтр, который меняют по ходу
    #: работы. На деле страна у клиента одна и не меняется от экрана к
    #: экрану: это настройка развёртывания, и место ей здесь, вместе с
    #: отраслью и продуктами. Пусто = UZ (см. СТРАНА_ПО_УМОЛЧАНИЮ).
    country: str = ""
    #: ОТКУДА ВЗЯЛАСЬ ОТРАСЛЬ (06.10.2026). Атлас научился опознавать отрасль
    #: по данным клиента, и с этого дня у одной и той же строки профиля
    #: бывает три происхождения: выбрал владелец, подтвердил владелец
    #: опознанное, записал сам Атлас. Экран обязан их различать — отрасль,
    #: записанная машиной, показывается с пометкой и кнопкой отмены, иначе
    #: она выглядит как знание (правило test_otrasl_ne_vydumyvaetsya).
    #: Пусто — происхождение не записано (профили до этой правки).
    industry_source: str = ""
    #: Своё название отрасли, когда её нет в каталоге: Атлас описал её по
    #: данным, владелец подтвердил. Надгруппа при этом остаётся ключом
    #: каталога — по ней считаются каналы, а название идёт только на экран.
    industry_label: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {"business_category": self.business_category,
                "industry_code": self.industry_code,
                "industry_source": self.industry_source,
                "industry_label": self.industry_label,
                "enabled_products": list(self.enabled_products),
                "news_sources": list(self.news_sources),
                "country": self.country or СТРАНА_ПО_УМОЛЧАНИЮ,
                "updated_at": self.updated_at}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ClientProfile":
        return cls(business_category=d.get("business_category", ""),
                   industry_code=d.get("industry_code", ""),
                   industry_source=str(d.get("industry_source", "") or ""),
                   industry_label=str(d.get("industry_label", "") or ""),
                   enabled_products=list(d.get("enabled_products", [])),
                   news_sources=list(d.get("news_sources", [])),
                   country=str(d.get("country", "") or "").strip().upper()[:2],
                   updated_at=d.get("updated_at", 0.0))


class ClientProfileStore:
    """Append-only NDJSON, одна актуальная запись (последняя по журналу)."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else (config.data_dir() / "client_profile")
        self._path = self.root / "profile.ndjson"
        self._current = ClientProfile()
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        with self._path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._current = ClientProfile.from_dict(d)

    def get(self) -> ClientProfile:
        return self._current

    def update(self, business_category: Optional[str] = None,
              industry_code: Optional[str] = None,
              enabled_products: Optional[List[str]] = None,
              news_sources: Optional[List[Dict[str, Any]]] = None,
              country: Optional[str] = None,
              industry_source: Optional[str] = None,
              industry_label: Optional[str] = None,
              now: Optional[float] = None) -> ClientProfile:
        cur = self._current
        новая_кат = (business_category if business_category is not None
                     else cur.business_category)
        новый_код = (industry_code if industry_code is not None
                     else cur.industry_code)
        # Отрасль сменилась, а откуда — не сказано: прежняя пометка к новой
        # отрасли не относится. «Подтверждено владельцем» на отрасли, которую
        # потом переписал кто-то другой, было бы враньём о происхождении.
        сменилась = (новая_кат != cur.business_category
                     or новый_код != cur.industry_code)
        if industry_source is None:
            industry_source = "" if сменилась else cur.industry_source
        if industry_label is None:
            industry_label = "" if сменилась else cur.industry_label
        p = ClientProfile(
            country=(str(country).strip().upper()[:2] if country
                     else cur.country),
            business_category=новая_кат,
            industry_code=новый_код,
            industry_source=str(industry_source or ""),
            industry_label=str(industry_label or "")[:120],
            enabled_products=(list(enabled_products) if enabled_products is not None
                              else list(cur.enabled_products)),
            news_sources=(list(news_sources) if news_sources is not None
                         else list(cur.news_sources)),
            updated_at=now if now is not None else time.time())
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(p.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n")
        self._current = p
        return p


def business_categories() -> List[Dict[str, str]]:
    """10 надгрупп бизнес-таксономии Атласа -- то же, что atlas_taxonomy.py читает
    для механизмов, здесь просто список для выбора в профиле клиента."""
    here = Path(__file__).resolve().parent
    fp = here / ".." / "data" / "atlas_domains_catalog" / "atlas_taxonomy_10x10.json"
    try:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    return [{"key": s["key"], "label": s["label"]} for s in data.get("supergroups", [])]


# ── Опознанная отрасль → профиль (06.10.2026) ──────────────────────────────
#
# ЗАЧЕМ. `iki/опознание_отрасли.py` говорит, какую отрасль Атлас видит в
# данных клиента. Профилем это становится ТОЛЬКО через владельца: угаданная
# отрасль хуже неуказанной (tests/test_otrasl_ne_vydumyvaetsya.py). Здесь —
# две развилки этого решения: «да, это мы» и «нет». Своего опознания здесь
# нет; модуль опознания импортируется лениво, его может ещё не быть.

ИСТОЧНИК_ВЫБРАНО = "выбрано владельцем"
ИСТОЧНИК_ПОДТВЕРЖДЕНО = "подтверждено владельцем"
ИСТОЧНИК_ОПОЗНАНО = "опознано Атласом"
ИСТОЧНИКИ_ВЛАДЕЛЬЦА = (ИСТОЧНИК_ВЫБРАНО, ИСТОЧНИК_ПОДТВЕРЖДЕНО)


def _путь_отказа(store: Optional["ClientProfileStore"] = None) -> Path:
    корень = store.root if store is not None else (config.data_dir()
                                                   / "client_profile")
    return Path(корень) / "опознание_отклонено.json"


def опознание_последнее() -> Dict[str, Any]:
    """Сохранённое опознание или ``{}``. Модуля может не быть — это не ошибка."""
    try:
        from .опознание_отрасли import последнее
        рез = последнее()
    except Exception:                                        # noqa: BLE001
        return {}
    return рез if isinstance(рез, dict) else {}


def отпечаток_опознания(рез: Dict[str, Any]) -> str:
    """Чем одно опознание отличается от другого — для памяти об отказе.
    Отказ относится к ТОМУ ответу, который владелец видел: другой ответ после
    новой выгрузки — новый вопрос, и показать его снова честно."""
    о = (рез or {}).get("отрасль") or {}
    return "|".join(str(о.get(к) or "") for к in ("код_isic", "надгруппа",
                                                  "название"))


def опознание_отклонено(store: Optional["ClientProfileStore"] = None) -> str:
    """Отпечаток отклонённого опознания или ``""``."""
    try:
        with _путь_отказа(store).open("r", encoding="utf-8") as f:
            return str((json.load(f) or {}).get("отпечаток") or "")
    except (OSError, ValueError):
        return ""


def опознание_в_силе(store: Optional["ClientProfileStore"] = None
                     ) -> Dict[str, Any]:
    """Опознание, которое ещё есть смысл показать владельцу, или ``{}``."""
    рез = опознание_последнее()
    if not рез.get("есть"):
        return {}
    if отпечаток_опознания(рез) == опознание_отклонено(store):
        return {}
    return рез


def подтвердить_опознание(тело: Dict[str, Any],
                          store: Optional["ClientProfileStore"] = None
                          ) -> Dict[str, Any]:
    """«Да, это мы»: записать отрасль в профиль с пометкой владельца.

    Принимает ``код_isic`` ЛИБО ``надгруппа`` ЛИБО ``свой_текст`` (для
    отрасли, которой нет в каталоге; надгруппу тогда берём из тела или из
    опознания). Возвращает ``{"ок", "профиль", ...}`` или ``{"ок": False,
    "ошибка", "код"}`` — код HTTP для обработчика.
    """
    store = store or ClientProfileStore()
    тело = тело or {}
    код = str(тело.get("код_isic") or "").strip()
    надгр = str(тело.get("надгруппа") or "").strip()
    свой = str(тело.get("свой_текст") or тело.get("свой текст") or "").strip()
    if not (код or надгр or свой):
        return {"ок": False, "код": 400,
                "ошибка": "нужно одно из: код_isic, надгруппа, свой_текст"}
    ключи = {c["key"] for c in business_categories()}
    if код:
        try:
            from .industry_classification import get_industry
            надгр = get_industry(код).get("supergroup") or надгр
        except KeyError:
            return {"ок": False, "код": 400,
                    "ошибка": f"неизвестный код отрасли: {код}"}
    if свой and not надгр:
        # Надгруппа — то, по чему считаются каналы. Своё название без неё
        # записывается, но отрасль остаётся «не задана»: выдумать надгруппу
        # за владельца значило бы угадать.
        о = (опознание_последнее().get("отрасль") or {})
        надгр = str(о.get("надгруппа") or "").strip()
    if надгр and ключи and надгр not in ключи:
        return {"ок": False, "код": 400,
                "ошибка": f"неизвестная надгруппа: {надгр}"}
    cur = store.get()
    if not код and cur.industry_code:
        # Детальный код старше категории (отрасль_клиента.отрасль): код из
        # другой надгруппы перебил бы только что подтверждённую.
        try:
            from .industry_classification import get_industry
            if get_industry(cur.industry_code).get("supergroup") == надгр:
                код = cur.industry_code
        except KeyError:
            pass
    p = store.update(business_category=надгр or cur.business_category,
                     industry_code=код,
                     industry_source=ИСТОЧНИК_ПОДТВЕРЖДЕНО,
                     industry_label=свой[:120])
    try:
        _путь_отказа(store).unlink()          # подтверждение снимает отказ
    except OSError:
        pass
    return {"ок": True, "профиль": p.to_dict(),
            "нужна_надгруппа": not bool(p.business_category)}


def отклонить_опознание(store: Optional["ClientProfileStore"] = None
                        ) -> Dict[str, Any]:
    """«Нет, выберу сам» и «отменить» на отрасли, записанной Атласом.

    Запоминает отказ (это опознание больше не предлагается) и, если
    отрасль в профиль записал сам Атлас, а владелец её не подтверждал, —
    снимает её. Отрасль владельца отказ не трогает никогда."""
    store = store or ClientProfileStore()
    рез = опознание_последнее()
    отп = отпечаток_опознания(рез)
    путь = _путь_отказа(store)
    путь.parent.mkdir(parents=True, exist_ok=True)
    with путь.open("w", encoding="utf-8") as f:
        json.dump({"отпечаток": отп, "когда": time.time()}, f,
                  ensure_ascii=False)
    cur = store.get()
    о = (рез.get("отрасль") or {})
    снято = False
    if cur.industry_source not in ИСТОЧНИКИ_ВЛАДЕЛЬЦА:
        код_оп = str(о.get("код_isic") or "")
        надгр_оп = str(о.get("надгруппа") or "")
        от_атласа = (cur.industry_source == ИСТОЧНИК_ОПОЗНАНО
                     or (код_оп and cur.industry_code == код_оп))
        if от_атласа:
            store.update(industry_code="",
                         business_category=("" if cur.business_category
                                            in ("", надгр_оп)
                                            else cur.business_category),
                         industry_source="", industry_label="")
            снято = True
    return {"ок": True, "снято_из_профиля": снято,
            "профиль": store.get().to_dict()}


def resolve_news_sources(profile: ClientProfile):
    """Ленты по СВОЕЙ отрасли, а не одни на всех.

    Владелец, выбравший «Образование», видел новости про нефть, продовольствие
    и фрахт — потому что набор лент был один (торгово-логистический) на всех.
    Клиенту учебного центра суда и пошлины безразличны; ему нужны визы, приём
    иностранных студентов, экзамены и его местный рынок.

    Порядок выбора: явные ленты профиля (клиент задал сам) → отраслевой набор по
    business_category → общий DEFAULT_SOURCES. Отраслевые адреса проверены живым
    запросом 27.08.2026; не ответившая лента в список не попала."""
    from .worldnews import DEFAULT_SOURCES, NewsSource
    свои = [NewsSource(key=s["key"], name=s.get("name", s["key"]),
                       url=s["url"],
                       category=s.get("category", "international"),
                       topic_filter=s.get("topic_filter", True))
            for s in profile.news_sources] if profile.news_sources else None
    if свои is not None:
        # Свой список клиента НЕ отменяет добора, и это решение, а не
        # недосмотр. Добор существует потому, что клиент не может знать, где
        # платформа слепа: перекос внимания против денег измеряется по его
        # же журналу, а не выбирается вкусом. Ранний возврат оставлял такого
        # клиента без добора вовсе — то есть без лечения ровно там, где оно
        # понадобилось бы первым.
        return _с_добором(свои)
    категория = getattr(profile, "business_category", "") or ""
    отраслевые = list(ЛЕНТЫ_ОТРАСЛИ.get(категория) or [])
    if категория == "education":
        # РАДАР 500 ТОЧЕК: живые профильные ленты радара (College Board,
        # Inside Higher Ed, UKVI, WIPO, McKinsey…) входят в набор образования
        # и крутятся демоном событий постоянно. Ленивый импорт — профиль не
        # должен требовать всего движка, чтобы прочитать себя.
        try:
            from atlas_core.радар_образования import ленты_радара
            # Дедупликация по URL, а не по ключу: ICEF и EdSurge живут и в
            # отраслевом наборе, и в лентах радара под разными ключами — по
            # ключу оба прошли бы, и одна лента опрашивалась бы дважды за цикл.
            видел = {s["url"] for s in отраслевые}
            for л in ленты_радара():
                if л["url"] not in видел:
                    видел.add(л["url"])
                    отраслевые.append(л)
        except Exception:
            pass                      # радар не должен ломать чтение профиля
    набор = [NewsSource(**s) for s in отраслевые] if отраслевые else list(
        DEFAULT_SOURCES)
    return _с_добором(набор)


def _с_добором(набор):
    """Дописать к набору ленты добора по деньгам клиента.

    Отраслевой набор отвечает на вопрос «чем живёт такая отрасль», и этого
    мало: замер 20.09.2026 показал, что внимание распределено с
    тридцатидвухкратным перекосом против того, где у ЭТОГО клиента лежит
    остаток. Узел с 35,5% книги получал 13 событий при 34,4 ожидаемых, а узел
    с нулём денег — семь. Добор закрывает разрыв поиском по самому
    недонаблюдённому узлу, и тем самым поисковое пространство оказывается
    замкнуто картой денег клиента, а не свободой агента.

    Дедупликация по URL, а не по ключу: тот же приём, что у лент радара, и по
    той же причине — под разными ключами один адрес опрашивался бы дважды.
    """
    from .worldnews import NewsSource
    итог = list(набор)
    видел = {getattr(s, "url", "") for s in итог}
    for л in ленты_добора():
        if л["url"] not in видел:
            видел.add(л["url"])
            итог.append(NewsSource(key=л["ключ"], name=л["имя"], url=л["url"],
                                   category="international",
                                   topic_filter=False))
    return итог


#: Добор считается по журналу приёма и журналу событий — это секунды, а не
#: миллисекунды, и звать его на каждый запрос нельзя. Список меняется вместе
#: с выгрузками клиента, то есть редко; шесть часов — та же каденция, что у
#: фонового разбора картины мира.
_ДОБОР_КЭШ: Dict[str, Any] = {"когда": 0.0, "ленты": [], "считали": False}
ДОБОР_СВЕЖЕСТЬ_С = 6 * 3600.0


def ленты_добора() -> List[Dict[str, Any]]:
    """Поисковые ленты по недонаблюдённым узлам с деньгами.

    Пустой список — законный ответ: узлов без наблюдения может не быть, а на
    свежей установке нет ни реестра, ни журнала событий. Отказ здесь молчит
    намеренно: это не вывод для клиента, а состав опроса, и объясняется он
    на экране «Командный пункт», где для этого есть своя панель с числами.
    """
    import time as _t
    # ПУСТОЙ ОТВЕТ КЭШИРУЕТСЯ ТОЖЕ. Первая редакция держала в условии сам
    # список, и «добирать нечего» не запоминалось вовсе: у клиента, где все
    # узлы наблюдаются ровно, покрытие пересчитывалось на КАЖДЫЙ вызов —
    # полторы секунды на журнале владельца. Тот же класс, что «ноль вместо
    # не знаю»:
    # пустой ответ — это ответ, и он имеет право быть запомненным.
    if (_ДОБОР_КЭШ["считали"]
            and (_t.time() - float(_ДОБОР_КЭШ["когда"])) < ДОБОР_СВЕЖЕСТЬ_С):
        return list(_ДОБОР_КЭШ["ленты"])
    ленты: List[Dict[str, Any]] = []
    try:
        from .онтология_рисков import покрытие, добор
        п = покрытие()
        if п.get("есть"):
            ленты = [д["лента"] for д in добор(п) if д.get("лента")]
    except Exception:                                        # noqa: BLE001
        ленты = []                   # добор не должен ломать опрос новостей
    _ДОБОР_КЭШ.update({"когда": _t.time(), "ленты": ленты, "считали": True})
    return list(ленты)


_ИМЕНА_КЭШ: Dict[str, str] = {}


def _имена_лент() -> Dict[str, str]:
    """«ключ ленты → её имя», собранное из тех же наборов, что и опрос."""
    if _ИМЕНА_КЭШ:
        return _ИМЕНА_КЭШ
    for набор in ЛЕНТЫ_ОТРАСЛИ.values():
        for л in набор:
            if л.get("key") and л.get("name"):
                _ИМЕНА_КЭШ[л["key"]] = л["name"]
    try:
        from .worldnews import DEFAULT_SOURCES
        for s in DEFAULT_SOURCES:
            ключ, имя = getattr(s, "key", ""), getattr(s, "name", "")
            if ключ and имя:
                _ИМЕНА_КЭШ.setdefault(ключ, имя)
    except Exception:                                        # noqa: BLE001
        pass
    # Ленты радара образования живут отдельным модулем и опрашиваются наравне
    # с отраслевыми: без них у клиента-учебного центра половина заголовков
    # осталась бы без подписи вовсе.
    try:
        from atlas_core.радар_образования import ленты_радара
        for л in ленты_радара():
            if л.get("key") and л.get("name"):
                _ИМЕНА_КЭШ.setdefault(л["key"], л["name"])
    except Exception:                                        # noqa: BLE001
        pass
    return _ИМЕНА_КЭШ


def имя_ленты(ключ: str) -> str:
    """Человеческое имя ленты по её ключу: «ru.rbc» → «РБК».

    ПОЙМАНО НА ЭКРАНЕ 18.09.2026. В разборе причин стояло: «Близкое по теме в
    ленте: „Высокие ставки и рынок капитала“ — ru.rbc». Латиница с точкой
    посередине — в тексте, который читает директор.

    Имя при этом СУЩЕСТВУЕТ и лежит рядом с самим адресом ленты
    (`name="РБК — новости экономики"`). Девятый раз на этом проекте один и тот
    же класс: искать надо не «где англицизм», а где готовое русское имя не
    подхвачено.

    Второго словаря не заводится: имена берутся из тех же наборов, по которым
    ленты и опрашиваются, — расхождение двух списков об одном ловилось здесь
    восемь раз.

    На экран идёт КОРОТКАЯ часть имени, до тире: полное «РБК — новости
    экономики» внутри фразы про заголовок читается как вторая новость.
    Незнакомый ключ (лента из профиля клиента или из радара) даёт пустую
    строку: точка и латиница на экране хуже, чем отсутствие подписи.
    """
    к = (ключ or "").strip()
    if not к:
        return ""
    # Ленты добора заводятся по данным клиента и в статических наборах их
    # нет по построению. Имя ВЫВОДИТСЯ из ключа, а не хранится вторым
    # списком: «добор.fergana» → узел FERGANA → его же человеческое имя.
    if к.startswith("добор."):
        try:
            from .геополитика import УЗЛЫ
            узел = к.split(".", 1)[1].upper()
            if узел in УЗЛЫ:
                return "Поиск по узлу «%s»" % УЗЛЫ[узел]["имя"]
        except Exception:                                    # noqa: BLE001
            pass
        return ""
    полное = _имена_лент().get(к)
    if not полное:
        return "" if ("." in к or к.isascii()) else к
    return полное.split("—")[0].strip(" -–—") or полное


#: Отраслевые наборы лент. Ключ — business_category из каталога отраслей (тот,
#: что клиент выбирает на первом экране). Локальный контур (Gazeta/Spot/ЦБ)
#: остаётся у всех: рынок сбыта и курс валюты общие для любой отрасли в стране.
ЛЕНТЫ_ОТРАСЛИ = {
    # БАНК И МФО СЛУШАЛИ АМЕРИКАНСКИЕ ГРУЗОПЕРЕВОЗКИ. Набор по умолчанию —
    # торгово-логистический, и у клиента с профилем «банки и финансы» лента
    # за сутки была на две трети из FreightWaves, JOC и gCaptain: «Maersk
    # unfurls new sail power», «Amazon Shipping readies holiday surcharges».
    # Каналов давления из такого потока не выходило (5 событий из 242 с
    # ключом), и картина мира для кредитора была картиной чужого мира.
    # Ниже — ленты, проверенные живым запросом 05.09.2026 (число записей в
    # ответе в скобках); не ответившие (НБК, ЕЦБ по сертификату, МВФ 403,
    # kun.uz 404, stat.uz 404) в список не попали.
    "banking_and_finance": [
        dict(key="uz.cbu.press", name="Центральный банк РУз — пресс-релизы",
             url="https://cbu.uz/ru/press_center/news/rss/",
             category="central_bank"),                               # (1)
        dict(key="uz.lex", name="Lex.uz — новые нормативные акты",
             url="https://lex.uz/ru/rss", category="international"),  # (72)
        dict(key="uz.gazeta", name="Gazeta.uz — новости Узбекистана",
             url="https://www.gazeta.uz/ru/rss/", category="international"),
        dict(key="uz.spot", name="Spot.uz — бизнес Узбекистана",
             url="https://www.spot.uz/ru/rss/", category="international"),
        dict(key="uz.podrobno", name="Podrobno.uz — экономика и общество",
             url="https://podrobno.uz/rss/", category="international"),  # (30)
        dict(key="uz.uzdaily", name="UzDaily — деловые новости",
             url="https://uzdaily.uz/ru/rss", category="international"),  # (20)
        dict(key="uz.review", name="Экономическое обозрение (review.uz)",
             url="https://review.uz/ru/rss", category="international"),   # (60)
        dict(key="uz.uza", name="УзА — официальные новости",
             url="https://uza.uz/ru/rss", category="international"),      # (20)
        dict(key="ru.cbr.press", name="Банк России — пресс-релизы",
             url="https://www.cbr.ru/rss/RssPress", category="central_bank"),  # (9)
        dict(key="ru.cbr.events", name="Банк России — календарь событий",
             url="https://www.cbr.ru/rss/eventrss", category="central_bank"),  # (100)
        dict(key="us.fed.press", name="ФРС США — пресс-релизы",
             url="https://www.federalreserve.gov/feeds/press_all.xml",
             category="central_bank"),                               # (20)
        dict(key="intl.bis", name="Банк международных расчётов — речи центробанков",
             url="https://www.bis.org/doclist/cbspeeches.rss",
             category="central_bank"),                               # (50)
        dict(key="ru.rbc", name="РБК — новости экономики",
             url="https://rssexport.rbc.ru/rbcnews/news/30/full.rss",
             category="international"),                              # (30)
    ],
    "education": [
        dict(key="uz.cbu.press", name="Центральный банк РУз — пресс-релизы",
             url="https://cbu.uz/ru/press_center/news/rss/",
             category="central_bank"),
        dict(key="uz.gazeta", name="Gazeta.uz — новости Узбекистана",
             url="https://www.gazeta.uz/ru/rss/", category="international"),
        dict(key="uz.spot", name="Spot.uz — бизнес Узбекистана",
             url="https://www.spot.uz/ru/rss/", category="international"),
        # Международное образование: студенческие визы, квоты на приём,
        # правила экзаменов — ровно то, чем живёт центр подготовки за рубеж.
        dict(key="intl.icef", name="ICEF Monitor — международное образование",
             url="https://monitor.icef.com/feed/", category="education"),
        dict(key="intl.edsurge", name="EdSurge — индустрия образования",
             url="https://www.edsurge.com/articles_rss", category="education"),
    ],
}


__all__ = ["ClientProfile", "ClientProfileStore", "business_categories",
           "resolve_news_sources", "ленты_добора", "имя_ленты",
           "подтвердить_опознание", "отклонить_опознание", "опознание_в_силе",
           "ИСТОЧНИК_ВЫБРАНО", "ИСТОЧНИК_ПОДТВЕРЖДЕНО", "ИСТОЧНИК_ОПОЗНАНО"]
