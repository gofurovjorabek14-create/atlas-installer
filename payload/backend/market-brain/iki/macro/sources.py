# -*- coding: utf-8 -*-
"""Откуда контур берёт макро-повестку: бесплатные ленты + место под платных.

Форма провайдера одна на всех: ``(source, credential, fetch_fn) -> [NewsItem]``.
Бесплатный RSS — такой же провайдер, как платный API, поэтому добавление
Bloomberg/Reuters не требует трогать ни демон, ни извлечение, ни корреляцию:
регистрируется имя, приходит ключ из окружения — источник начинает работать.

Почему платные провайдеры здесь заглушками, а не «почти работающим кодом».
У нас нет ни их ключей, ни их контрактов, а форма ответа у каждого своя.
Написать разбор их JSON вслепую — значит положить в продукт код, который
никогда не проверялся и с большой вероятностью неверен, но выглядит рабочим.
Вместо этого объявлено ЧЕСТНОЕ состояние: провайдер известен контуру, но не
настроен (:class:`ProviderNotConfigured`), и это видно в статусе. Когда
появится ключ и документация — реализация вписывается одной функцией, ничего
вокруг не меняя.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from ..worldnews import NewsItem, NewsSource, parse_feed


class ProviderNotConfigured(Exception):
    """Источник объявлен, но пользоваться им нечем (нет ключа/контракта)."""


@dataclass
class MacroSource:
    """Один источник макро-повестки.

    ``provider`` — имя зарегистрированного провайдера (``rss`` из коробки).
    ``paid`` только маркирует, что источник требует оплаченного доступа: сама
    проверка — наличие ключа в ``credentials``, а не этот флаг.
    """

    key: str
    name: str
    url: str = ""
    provider: str = "rss"
    category: str = "international"      # каденция опроса (см. macro_daemon)
    paid: bool = False
    #: гео/тематическая подсказка источника — попадает в событие как слабый
    #: приор, когда в самом тексте гео не названо явно
    scope_hint: List[str] = field(default_factory=list)


#: Бесплатно и без ключей. Сознательно НЕ дублирует ленты ``worldnews`` — там
#: общая деловая повестка для ленты событий, здесь макро/геополитический срез,
#: у которого другая каденция и другой разбор.
DEFAULT_MACRO_SOURCES: List[MacroSource] = [
    MacroSource(key="macro.gnews.macro_ru",
                name="Google News — макроэкономика (RU)",
                url=("https://news.google.com/rss/search?"
                     "q=%D0%BC%D0%B0%D0%BA%D1%80%D0%BE%D1%8D%D0%BA%D0%BE%D0%BD"
                     "%D0%BE%D0%BC%D0%B8%D0%BA%D0%B0+OR+%D1%81%D0%B0%D0%BD%D0%BA"
                     "%D1%86%D0%B8%D0%B8+OR+%D0%BF%D0%BE%D1%88%D0%BB%D0%B8%D0%BD"
                     "%D1%8B&hl=ru&gl=UZ&ceid=UZ:ru"),
                category="international"),
    MacroSource(key="macro.gnews.logistics_ru",
                name="Google News — логистика и цепочки поставок (RU)",
                url=("https://news.google.com/rss/search?"
                     "q=%D0%BB%D0%BE%D0%B3%D0%B8%D1%81%D1%82%D0%B8%D0%BA%D0%B0+"
                     "OR+%D0%BF%D0%BE%D1%81%D1%82%D0%B0%D0%B2%D0%BA%D0%B8+OR+"
                     "%D0%B3%D1%80%D0%B0%D0%BD%D0%B8%D1%86%D0%B0&hl=ru&gl=UZ&ceid=UZ:ru"),
                category="international"),
    MacroSource(key="macro.gnews.commodities_en",
                name="Google News — commodities & energy prices (EN)",
                url=("https://news.google.com/rss/search?"
                     "q=commodity+prices+OR+oil+price+OR+wheat+price&hl=en&gl=US&ceid=US:en"),
                category="international"),
    # Адрес ленты ЦБ был мёртв (404), и контур молча терял ЕДИНСТВЕННЫЙ
    # источник по домашнему рынку: собиралась только мировая повестка, чья
    # география с клиентом не пересекается, поэтому предупреждений не
    # выпускалось ни одного. Проверенный адрес — /ru/press_center/news/rss/.
    MacroSource(key="macro.cbu.press", name="Центральный банк Узбекистана",
                url="https://cbu.uz/ru/press_center/news/rss/",
                category="central_bank", scope_hint=["узбекистан"]),
    # Повестка ПО САМОМУ рынку клиента. Без неё все события мировые, их гео с
    # клиентским не совпадает, и связка «внешнее состояние → прецедент →
    # история» не запускается ни разу, сколько новостей ни собери.
    MacroSource(key="macro.gnews.uz_econ",
                name="Google News — экономика Узбекистана (RU)",
                url=("https://news.google.com/rss/search?"
                     "q=%D0%A3%D0%B7%D0%B1%D0%B5%D0%BA%D0%B8%D1%81%D1%82%D0%B0"
                     "%D0%BD+%D1%8D%D0%BA%D0%BE%D0%BD%D0%BE%D0%BC%D0%B8%D0%BA"
                     "%D0%B0+OR+%D0%B8%D0%BD%D1%84%D0%BB%D1%8F%D1%86%D0%B8%D1%8F"
                     "+OR+%D1%81%D1%82%D0%B0%D0%B2%D0%BA%D0%B0"
                     "&hl=ru&gl=UZ&ceid=UZ:ru"),
                category="central_bank", scope_hint=["узбекистан"]),
    MacroSource(key="macro.gnews.uz_credit",
                name="Google News — банки и кредитование Узбекистана (RU)",
                url=("https://news.google.com/rss/search?"
                     "q=%D0%A3%D0%B7%D0%B1%D0%B5%D0%BA%D0%B8%D1%81%D1%82%D0%B0"
                     "%D0%BD+%D0%B1%D0%B0%D0%BD%D0%BA+OR+%D0%BA%D1%80%D0%B5%D0"
                     "%B4%D0%B8%D1%82+OR+%D0%BC%D0%B8%D0%BA%D1%80%D0%BE%D0%B7"
                     "%D0%B0%D0%B9%D0%BC&hl=ru&gl=UZ&ceid=UZ:ru"),
                category="central_bank", scope_hint=["узбекистан"]),
]

#: Платные — объявлены, чтобы контур знал об их существовании и показывал
#: честный статус «ключ не задан», а не делал вид, что их не бывает.
PAID_MACRO_SOURCES: List[MacroSource] = [
    MacroSource(key="macro.bloomberg", name="Bloomberg", provider="bloomberg",
                category="analytics", paid=True),
    MacroSource(key="macro.reuters", name="Reuters", provider="reuters",
                category="international", paid=True),
    MacroSource(key="macro.economist", name="The Economist", provider="economist",
                category="analytics", paid=True),
    MacroSource(key="macro.nyt", name="The New York Times", provider="nyt",
                category="international", paid=True),
]


#: провайдер: (источник, ключ доступа, транспорт) -> находки
Provider = Callable[[MacroSource, str, Callable[[str], str]], List[NewsItem]]

_PROVIDERS: Dict[str, Provider] = {}


def register_provider(name: str, fn: Provider) -> None:
    """Подключить реализацию провайдера. Единственная точка расширения контура."""
    _PROVIDERS[name] = fn


def provider_names() -> List[str]:
    return sorted(_PROVIDERS)


def rss_provider(source: MacroSource, credential: str,
                 fetch_fn: Callable[[str], str]) -> List[NewsItem]:
    """Бесплатный путь: тот же разбор RSS/Atom, что у ленты событий."""
    if not source.url:
        raise ProviderNotConfigured(f"у источника «{source.name}» не задан адрес ленты")
    return parse_feed(fetch_fn(source.url), source.key)


def _unconfigured(vendor: str) -> Provider:
    def _fn(source: MacroSource, credential: str,
            fetch_fn: Callable[[str], str]) -> List[NewsItem]:
        raise ProviderNotConfigured(
            f"{vendor}: доступ не настроен. Задайте ATLAS_{vendor.upper()}_API_KEY "
            f"и реализацию провайдера — до этого контур источник не использует "
            f"и данными за него не подменяет.")
    return _fn


register_provider("rss", rss_provider)
for _vendor in ("bloomberg", "reuters", "economist", "nyt"):
    register_provider(_vendor, _unconfigured(_vendor))


@dataclass
class SourceStatus:
    """Честное состояние источника — то, что показывается человеку."""
    key: str
    name: str
    provider: str
    paid: bool
    configured: bool
    reason: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {"key": self.key, "name": self.name, "provider": self.provider,
                "paid": self.paid, "configured": self.configured,
                "reason": self.reason}


def source_status(sources: Sequence[MacroSource],
                  credentials: Optional[Dict[str, str]] = None
                  ) -> List[SourceStatus]:
    creds = credentials or {}
    out: List[SourceStatus] = []
    for s in sources:
        if s.provider not in _PROVIDERS:
            out.append(SourceStatus(s.key, s.name, s.provider, s.paid, False,
                                    "провайдер не зарегистрирован"))
        elif s.paid and not creds.get(s.provider):
            out.append(SourceStatus(s.key, s.name, s.provider, s.paid, False,
                                    "ключ доступа не задан"))
        elif s.provider == "rss" and not s.url:
            out.append(SourceStatus(s.key, s.name, s.provider, s.paid, False,
                                    "не задан адрес ленты"))
        else:
            out.append(SourceStatus(s.key, s.name, s.provider, s.paid, True))
    return out


@dataclass
class CollectResult:
    """Итог одного сбора: находки + ЧТО не получилось, поимённо.

    Молча проглоченная ошибка источника — худший вариант: контур выглядит
    работающим, а половина повестки до него не доходит.
    """
    items: List[NewsItem] = field(default_factory=list)
    failed: Dict[str, str] = field(default_factory=dict)     # ключ источника -> причина
    skipped: Dict[str, str] = field(default_factory=dict)    # ненастроенные


def collect(sources: Sequence[MacroSource], fetch_fn: Callable[[str], str],
            credentials: Optional[Dict[str, str]] = None) -> CollectResult:
    """Собрать со всех переданных источников. Сеть инъецируется (``fetch_fn``)."""
    creds = credentials or {}
    res = CollectResult()
    seen = set()
    for s in sources:
        provider = _PROVIDERS.get(s.provider)
        if provider is None:
            res.skipped[s.key] = f"провайдер «{s.provider}» не зарегистрирован"
            continue
        try:
            items = provider(s, creds.get(s.provider, ""), fetch_fn)
        except ProviderNotConfigured as e:
            res.skipped[s.key] = str(e)
            continue
        except Exception as e:                      # сеть/кривой ответ источника
            res.failed[s.key] = f"{type(e).__name__}: {e}"
            continue
        for it in items:
            k = it.dedup_key()
            if k in seen:
                continue
            seen.add(k)
            res.items.append(it)
    return res


def as_news_source(source: MacroSource) -> NewsSource:
    """Совместимость с лентой событий (``iki.worldnews``) — один и тот же
    источник не должен описываться в платформе дважды."""
    return NewsSource(key=source.key, name=source.name, url=source.url,
                      category=source.category, topic_filter=False)


__all__ = ["MacroSource", "DEFAULT_MACRO_SOURCES", "PAID_MACRO_SOURCES",
           "Provider", "ProviderNotConfigured", "register_provider",
           "provider_names", "rss_provider", "SourceStatus", "source_status",
           "CollectResult", "collect", "as_news_source"]
