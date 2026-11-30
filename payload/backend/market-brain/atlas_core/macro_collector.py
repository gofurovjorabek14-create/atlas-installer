# -*- coding: utf-8 -*-
"""Подсистема А: глобальные котировки бесплатно — вместо терминала за $24 000.

ЗАЧЕМ. Терминал Bloomberg стоит порядка двадцати четырёх тысяч долларов в год
на рабочее место. У платформы этот бюджет равен нулю. Те же базовые ряды —
золото, нефть, индекс доллара, курс сума — отдаются публично и без ключей;
разница не в данных, а в том, что за них никто не платит.

ПОЧЕМУ ИСТОЧНИК СМЕННЫЙ, А НЕ ЖЁСТКО yfinance.

Библиотека `yfinance` тянет за собой pandas и requests — это около сотни
мегабайт. Установщик Атласа клиент получает через Телеграм, и сейчас он весит
сто сорок четыре мегабайта; удвоить его ради обёртки над HTTP-запросом нельзя.

Поэтому источников два, и выбираются они сами:

* есть `yfinance` — берётся он (техзадание называет его прямо);
* нет — тот же Yahoo напрямую, `urllib` из стандартной библиотеки, без единой
  зависимости.

Проверено на этой машине: второй путь отдаёт те же пять рядов, включая
USD/UZS. То есть отказ от тяжёлой зависимости ничего не стоит по данным.

ЧЕГО ЭТОТ МОДУЛЬ НЕ ДЕЛАЕТ НИКОГДА — НЕ ПАДАЕТ. Нет сети, лёг источник,
сменился формат ответа — возвращается последнее сохранённое значение с честной
пометкой `source="local_cache"` и возрастом в часах. Платформа, которая
перестаёт отвечать оттого, что кто-то снаружи не ответил ей, бесполезна ровно
в тот момент, когда нужна.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

#: Таймаут одного запроса. Больше пятнадцати секунд ждать нельзя: сбор идёт в
#: фоне, но занимает поток, а потоки в Python делят один замок интерпретатора.
TIMEOUT = 15.0

#: Ровно одна повторная попытка. Две и больше превращают недоступный источник
#: в минутную паузу; ноль — теряет данные из-за единственного обрыва.
RETRIES = 1

#: Шапка настоящего браузера. Без неё часть публичных источников отвечает 403:
#: они отсекают не по личности, а по признаку «это не человек».
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/124.0.0.0 Safari/537.36"),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "ru,en;q=0.8",
}

#: Что собираем. Ключ — тикер, значение — как это называется по-русски и зачем
#: оно платформе. Назначение записано рядом намеренно: показатель, о котором
#: нельзя сказать, на что он влияет, собирать незачем.
INDICATORS: Dict[str, Dict[str, str]] = {
    "GC=F": {"name": "Золото",
             "purpose": "залоговая база: в займах под золото это прямая цена "
                        "обеспечения"},
    "CL=F": {"name": "Нефть",
             "purpose": "доходы бюджета и курс в сырьевых экономиках региона"},
    "DX-Y.NYB": {"name": "Индекс доллара",
                 "purpose": "давление на курс сума и стоимость валютного "
                            "фондирования"},
    "UZS=X": {"name": "Сум к доллару",
              "purpose": "прямая переоценка валютных обязательств"},
    "RUB=X": {"name": "Рубль к доллару",
              "purpose": "переводы мигрантов идут через рубль: его падение "
                         "бьёт по платёжеспособности заёмщиков"},
    "KZT=X": {"name": "Тенге к доллару",
              "purpose": "Казахстан вводит ограничения по DSTI раньше, и его "
                         "макро идёт впереди узбекского"},
}

#: Сколько дней истории тянуть. Пять торговых дней хватает, чтобы увидеть
#: движение и посчитать изменение; больше — лишний трафик на каждом обходе.
RANGE = "5d"


def cache_path() -> Path:
    """Файл кэша. Путь берётся из общей настройки платформы, а не выдумывается."""
    try:
        from iki import config

        корень = Path(config.data_dir())
    except Exception:                                        # noqa: BLE001
        корень = Path(__file__).resolve().parent.parent / "data"
    return корень / "macro_cache.json"


# --------------------------------------------------------------------------
# Атомарная запись
# --------------------------------------------------------------------------

def write_atomic(path: Path, payload: Any) -> None:
    """Записать JSON так, чтобы внезапное выключение не оставило огрызок.

    Сначала во временный файл рядом, потом ``os.replace`` — на одном томе это
    неделимая операция. Прямая запись в целевой файл оставляет его пустым или
    оборванным, если питание пропало посередине; на машине владельца выключения
    от электросети уже случались, так что это не теоретическая осторожность.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    времянка = path.with_suffix(path.suffix + ".tmp")
    данные = json.dumps(payload, ensure_ascii=False, indent=1)
    with open(времянка, "w", encoding="utf-8") as ф:
        ф.write(данные)
        ф.flush()
        os.fsync(ф.fileno())
    os.replace(времянка, path)


def read_cache(path: Optional[Path] = None) -> Dict[str, Any]:
    """Прочитать кэш. Битый или отсутствующий — пустой словарь, не исключение."""
    путь = Path(path or cache_path())
    try:
        with open(путь, "r", encoding="utf-8") as ф:
            данные = json.load(ф)
        return данные if isinstance(данные, dict) else {}
    except Exception:                                        # noqa: BLE001
        return {}


# --------------------------------------------------------------------------
# Два источника котировок
# --------------------------------------------------------------------------

def _fetch_url(url: str, timeout: float = TIMEOUT) -> str:
    """Скачать адрес с ровно одной повторной попыткой."""
    последняя: Optional[Exception] = None
    for попытка in range(RETRIES + 1):
        try:
            запрос = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(запрос, timeout=timeout) as ответ:
                return ответ.read().decode("utf-8", "replace")
        except Exception as e:                               # noqa: BLE001
            последняя = e
            if попытка < RETRIES:
                time.sleep(1.0)
    raise последняя if последняя else RuntimeError("источник не ответил")


def fetch_stdlib(ticker: str, fetch: Optional[Callable[[str], str]] = None
                 ) -> List[float]:
    """Ряд закрытий одного тикера — только стандартной библиотекой.

    Разбирается публичный ответ графика Yahoo. Ключ не нужен, регистрация не
    нужна, зависимостей нет. ``fetch`` подменяется в проверках, чтобы они шли
    без сети.
    """
    адрес = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
             f"?range={RANGE}&interval=1d")
    сырое = (fetch or _fetch_url)(адрес)
    данные = json.loads(сырое)
    результат = (данные.get("chart") or {}).get("result") or []
    if not результат:
        raise ValueError(f"пустой ответ по {ticker}")
    котировки = (результат[0].get("indicators") or {}).get("quote") or [{}]
    закрытия = котировки[0].get("close") or []
    ряд = [float(з) for з in закрытия if з is not None]
    if not ряд:
        raise ValueError(f"нет закрытий по {ticker}")
    return ряд


def fetch_yfinance(ticker: str) -> List[float]:
    """Тот же ряд через ``yfinance``, если библиотека установлена."""
    import yfinance                                          # noqa: WPS433

    история = yfinance.Ticker(ticker).history(period=RANGE)
    ряд = [float(з) for з in история["Close"].tolist()
           if з is not None and з == з]                      # NaN != NaN
    if not ряд:
        raise ValueError(f"yfinance вернул пустой ряд по {ticker}")
    return ряд


def has_yfinance() -> bool:
    """Установлена ли библиотека. Проверяется один раз за вызов сбора."""
    try:
        import yfinance                                      # noqa: F401,WPS433

        return True
    except Exception:                                        # noqa: BLE001
        return False


# --------------------------------------------------------------------------
# Сбор
# --------------------------------------------------------------------------

def collect(*, fetch: Optional[Callable[[str], str]] = None,
            path: Optional[Path] = None,
            now: Optional[float] = None) -> Dict[str, Any]:
    """Собрать все показатели. Сеть недоступна — отдать кэш, а не упасть.

    Возвращает словарь с полями ``indicators`` (по одному на тикер),
    ``ok`` (сколько собрано живьём), ``from_cache`` (сколько взято из кэша) и
    ``source`` у каждого показателя: ``live`` или ``local_cache``.
    """
    сейчас = now if now is not None else time.time()
    путь = Path(path or cache_path())
    кэш = read_cache(путь)
    прежние = кэш.get("indicators") or {}

    берём_yf = fetch is None and has_yfinance()
    итог: Dict[str, Any] = {}
    живых = из_кэша = 0

    for тикер, о in INDICATORS.items():
        try:
            ряд = (fetch_yfinance(тикер) if берём_yf
                   else fetch_stdlib(тикер, fetch=fetch))
            последнее = ряд[-1]
            прежнее = ряд[0] if len(ряд) > 1 else None
            изменение = ((последнее - прежнее) / прежнее * 100.0
                         if прежнее else None)
            итог[тикер] = {
                "name": о["name"], "purpose": о["purpose"],
                "value": последнее,
                "change_pct": round(изменение, 2) if изменение is not None else None,
                "points": len(ряд), "at": сейчас, "source": "live",
            }
            живых += 1
        except Exception as e:                               # noqa: BLE001
            старое = прежние.get(тикер)
            if старое:
                возраст = max(0.0, (сейчас - float(старое.get("at") or сейчас))
                              / 3600.0)
                запись = dict(старое)
                запись["source"] = "local_cache"
                запись["age_hours"] = round(возраст, 1)
                запись["why"] = (f"живьём не получено: {type(e).__name__}. "
                                 f"Показано последнее известное значение "
                                 f"возрастом {возраст:.1f} ч")
                итог[тикер] = запись
                из_кэша += 1
            else:
                итог[тикер] = {
                    "name": о["name"], "purpose": о["purpose"],
                    "value": None, "source": "unavailable",
                    "why": (f"источник не ответил ({type(e).__name__}), и в "
                            f"кэше этого показателя ещё нет — значение "
                            f"появится после первого удачного обхода"),
                }

    ответ = {"indicators": итог, "at": сейчас, "ok": живых,
             "from_cache": из_кэша,
             "engine": "yfinance" if берём_yf else "stdlib",
             "total": len(INDICATORS)}

    # В кэш пишется только то, что получено ЖИВЬЁМ: иначе значение из кэша
    # перезаписало бы само себя с новым временем и постарело бы незаметно.
    if живых:
        свежие = dict(прежние)
        for тикер, з in итог.items():
            if з.get("source") == "live":
                свежие[тикер] = з
        try:
            write_atomic(путь, {"indicators": свежие, "at": сейчас})
        except Exception:                                    # noqa: BLE001
            pass                    # кэш не условие работы: данные уже собраны
    return ответ


def words(report: Dict[str, Any]) -> str:
    """Сводка сбора человеческими словами — для журнала и для экрана."""
    всего = report.get("total") or 0
    живых = report.get("ok") or 0
    из_кэша = report.get("from_cache") or 0
    нет = всего - живых - из_кэша
    части = [f"Показателей собрано живьём: {живых} из {всего}."]
    if из_кэша:
        части.append(f"Ещё {из_кэша} взято из локального кэша — источник не "
                     f"ответил, и платформа показывает последнее известное "
                     f"значение, а не молчит.")
    if нет:
        части.append(f"{нет} недоступно и в кэше отсутствует: они появятся "
                     f"после первого удачного обхода.")
    if живых == всего:
        части.append("Все ряды свежие.")
    return " ".join(части)
