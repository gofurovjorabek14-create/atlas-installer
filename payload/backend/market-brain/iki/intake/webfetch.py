"""Сетевой слой Алгоритма 4 — HTTP и разборщики официальных форматов.

Никакого LLM: обычные HTTP-запросы стандартной библиотекой (urllib) и
детерминированные разборщики ответов — JSON/XML-API центробанков, RSS-ленты,
извлечение показателей из HTML-страниц регулярными выражениями. Все функции
разбора чистые (текст → значение), поэтому тестируются без сети.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.request import Request, urlopen

from .. import config

_UA = ("Mozilla/5.0 (compatible; IkiPlatform/1.0; "
       "+https://iki.example; data-collection)")


def _build_ssl_context() -> ssl.SSLContext:
    """Доверенный TLS-контекст для сбора Алгоритма 4.

    Порядок доверия: хранилище ОС (``truststore`` — ровно то, чему доверяет
    браузер и что автообновляется системой) → корни ``certifi`` → системный
    дефолт. Причина: Python на Windows часто не имеет доверенного CA-хранилища,
    и проверка сертификатов части официальных источников (напр. lex.uz, stat.uz)
    падает ``CERTIFICATE_VERIFY_FAILED``. Тогда ``http_get`` бросает исключение,
    источник молча считается «не ответившим», база фактов беднеет, а выдача
    выглядит «офлайн» — хотя система ищет с нуля из сети (config: офлайн-файлов
    нет). Верификация НЕ отключается — только чинится доверие."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


#: единый доверенный TLS-контекст (строится один раз на процесс)
_SSL_CTX = _build_ssl_context()

# ── Кеш ответов ────────────────────────────────────────────────────────────
#
# Профилирование разбора на машине клиента: 53 секунды, из них
#
#     17.3 c  чтение из SSL-сокета     (12 367 вызовов)
#     16.6 c  TLS-рукопожатия          ( 1 146 раз)
#      4.1 c  socket.connect           ( 1 173 раза)
#
# то есть ОДИН анализ делает около 1 200 запросов в интернет. Время не
# зависит ни от выборки агентов, ни от объёма данных клиента: и на 2 000
# агентов, и на 120 000 разбор занимает те же 48 секунд. Владелец,
# задающий пять вопросов подряд, пять раз ждёт по минуте, пока платформа
# заново скачивает те же самые макропрогнозы и те же тексты законов.
#
# Кеш это чинит: постановление о поддержке экспорта не меняется за час, и
# перечитывать его на каждый вопрос незачем. Свежесть при этом остаётся
# честной — срок жизни короткий, а возраст записи виден вызывающему коду,
# и «данные из сети» не превращается в «данные из старой офлайн-базы».
_CACHE_TTL = float(os.environ.get("IKI_WEB_CACHE_TTL", "21600"))  # 6 часов
_CACHE_ON = os.environ.get("IKI_WEB_CACHE", "1") not in ("0", "off", "нет")
#: Ответы больше этого в кеш не кладём: файл на сотню мегабайт не окупает
#: экономии, а место на машине клиента не резиновое.
_CACHE_MAX_BYTES = 4 * 1024 * 1024


def _cache_dir() -> Path:
    env = os.environ.get("IKI_DATA_DIR")
    корень = (Path(env) if env
              else Path(__file__).resolve().parent.parent.parent / "data")
    d = корень / "webcache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_file(url: str) -> Path:
    return _cache_dir() / (hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
                           + ".txt")


#: Сколько помнить, что источник НЕ ОТВЕТИЛ. Отдельный, короткий срок.
#:
#: Кеш успешных ответов сам по себе не ускорил разбор ни на секунду: 49 c
#: до, 48 c после. Причина оказалась не в попаданиях, а в промахах. Из 640
#: адресов часть не отвечает вовсе, и каждый такой висит полный таймаут
#: (INTAKE_HTTP_TIMEOUT = 6 c). Отказы не кешировались, поэтому КАЖДЫЙ
#: следующий разбор заново выстаивал ту же очередь молчащих источников —
#: и общее время держали именно они, а не те, что отвечали быстро.
#:
#: Срок короткий и намеренно: сайт, лежавший десять минут назад, вполне мог
#: подняться. Но переспрашивать его в том же разборе и в следующем, идущем
#: через минуту, — это не свежесть, это потерянное время клиента.
_FAIL_TTL = float(os.environ.get("IKI_WEB_FAIL_TTL", "600"))   # 10 минут
_ОТКАЗ = "\x00НЕ_ОТВЕТИЛ\x00"


def cache_lookup(url: str) -> Optional[Tuple[str, float]]:
    """Ответ из кеша и его возраст в секундах, либо None.

    Возвращает ``(_ОТКАЗ, возраст)``, если этот адрес недавно не ответил.
    """
    if not _CACHE_ON:
        return None
    f = _cache_file(url)
    try:
        возраст = time.time() - f.stat().st_mtime
        текст = f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    предел = _FAIL_TTL if текст == _ОТКАЗ else _CACHE_TTL
    return (текст, возраст) if возраст <= предел else None


def _cache_store(url: str, текст: str) -> None:
    if not _CACHE_ON or len(текст.encode("utf-8", "ignore")) > _CACHE_MAX_BYTES:
        return
    try:
        # пишем через временный файл: оборванная запись не должна оставить
        # половину ответа, которую потом прочитают как целую
        f = _cache_file(url)
        врем = f.with_suffix(".part")
        врем.write_text(текст, encoding="utf-8")
        врем.replace(f)
    except OSError:
        pass                    # кеш — ускорение, его отказ не ломает разбор


_замки: dict = {}
_замок_реестра = threading.Lock()


def _замок_на(url: str) -> threading.Lock:
    """Один замок на адрес — чтобы в сеть за ним пошёл ровно один поток."""
    with _замок_реестра:
        замок = _замки.get(url)
        if замок is None:
            замок = _замки[url] = threading.Lock()
            if len(_замки) > 5000:          # реестр не должен расти вечно
                for k in list(_замки)[:2500]:
                    if not _замки[k].locked():
                        _замки.pop(k, None)
    return замок


def cache_stats() -> dict:
    """Сколько всего лежит в кеше — для экрана «Данные»."""
    try:
        файлы = list(_cache_dir().glob("*.txt"))
    except OSError:
        return {"файлов": 0, "мб": 0.0, "ttl_ч": _CACHE_TTL / 3600.0}
    сейчас = time.time()
    свежих = sum(1 for f in файлы
                 if сейчас - f.stat().st_mtime <= _CACHE_TTL)
    return {
        "файлов": len(файлы), "свежих": свежих,
        "мб": sum(f.stat().st_size for f in файлы) / (1024 * 1024),
        "ttl_ч": _CACHE_TTL / 3600.0, "включён": _CACHE_ON,
    }


def cache_clear(только_протухшие: bool = True) -> int:
    """Убрать из кеша протухшее (или всё). Возвращает число удалённых."""
    сейчас = time.time()
    убрано = 0
    try:
        for f in _cache_dir().glob("*.txt"):
            if только_протухшие and сейчас - f.stat().st_mtime <= _CACHE_TTL:
                continue
            f.unlink(missing_ok=True)
            убрано += 1
    except OSError:
        pass
    return убрано


def http_get(url: str, timeout: Optional[float] = None) -> str:
    """GET текст по HTTPS. Бросает исключение при любой сетевой проблеме —
    вызывающий код Алгоритма 4 трактует это как «источник не ответил».

    Успешный ответ кладётся в кеш на ``IKI_WEB_CACHE_TTL`` секунд; повторный
    запрос того же адреса в этот срок сети не касается.
    """
    if not url.lower().startswith("https://"):
        raise ValueError(f"разрешён только https: {url}")
    из_кеша = cache_lookup(url)
    if из_кеша is not None:
        if из_кеша[0] == _ОТКАЗ:
            raise OSError(f"источник не отвечал {int(из_кеша[1])} c назад — "
                          f"повторно не опрашиваем ({url})")
        return из_кеша[0]
    # Один и тот же адрес запрашивается в разборе по нескольку раз, и
    # запросы идут параллельно: пока первый ещё качает, остальные успевают
    # проверить кеш, увидеть пусто и полезть в сеть следом. Замок на адрес
    # оставляет в сети ровно одного, остальные дожидаются и берут готовое.
    with _замок_на(url):
        из_кеша = cache_lookup(url)          # мог появиться, пока ждали
        if из_кеша is not None:
            if из_кеша[0] == _ОТКАЗ:
                raise OSError(f"источник не отвечал — повторно не "
                              f"опрашиваем ({url})")
            return из_кеша[0]
        req = Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
        try:
            with urlopen(req, timeout=timeout or config.INTAKE_HTTP_TIMEOUT,
                         context=_SSL_CTX) as resp:
                raw = resp.read()
        except Exception:
            _cache_store(url, _ОТКАЗ)
            raise
        текст = None
        for enc in ("utf-8", "cp1251"):
            try:
                текст = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if текст is None:
            текст = raw.decode("utf-8", errors="replace")
        _cache_store(url, текст)
        return текст


# --------------------------------------------------------------------------
# Чистые разборщики (текст → значения); сеть им не нужна
# --------------------------------------------------------------------------
_TAG_RE = re.compile(r"<script.*?</script>|<style.*?</style>|<[^>]+>",
                     re.S | re.I)
_WS_RE = re.compile(r"\s+")


def strip_tags(html: str) -> str:
    """HTML → плоский текст (скрипты и стили выброшены)."""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", html))


def extract_percent(text: str, patterns: List[str]) -> Optional[float]:
    """Найти процентный показатель по списку регулярных выражений.

    Каждый шаблон обязан содержать одну группу с числом; запятая как
    десятичный разделитель допускается. Возвращается первое найденное
    значение в диапазоне [0; 100].
    """
    for pat in patterns:
        m = re.search(pat, text, re.I | re.S)
        if not m:
            continue
        try:
            value = float(m.group(1).replace(",", "."))
        except ValueError:
            continue
        if 0.0 <= value <= 100.0:
            return value
    return None


def parse_number(s: str) -> Optional[float]:
    """«12 650,55» → 12650.55 (пробелы-разряды и запятая допускаются)."""
    try:
        return float(s.replace(" ", "").replace(" ", "").replace(",", "."))
    except (ValueError, AttributeError):
        return None


def parse_cbu_usd_json(text: str) -> Optional[Tuple[float, str]]:
    """ЦБ Узбекистана, /ru/arkhiv-kursov-valyut/json/USD/ →
    (курс, ISO-дата)."""
    data = json.loads(text)
    if isinstance(data, dict):
        data = [data]
    for row in data or []:
        if str(row.get("Ccy", "USD")).upper() != "USD":
            continue
        rate = parse_number(str(row.get("Rate", "")))
        if rate is None:
            continue
        iso = _dmy_to_iso(str(row.get("Date", "")))
        return rate, iso or _today_iso()
    return None


def parse_xml_usd(text: str) -> Optional[float]:
    """Общий разбор XML-курсов (НБКР, ЦБ Азербайджана, НБТ):
    находит узел с кодом USD и ближайшее значение Value."""
    m = re.search(
        r"(?:ISOCode=\"USD\"|<CharCode>\s*USD\s*</CharCode>|Code=\"USD\")"
        r".{0,300}?<Value>\s*([\d\s.,]+)\s*</Value>",
        text, re.S | re.I)
    if not m:
        # порядок узлов может быть обратным (Value раньше кода)
        m = re.search(
            r"<Value>\s*([\d\s.,]+)\s*</Value>.{0,300}?"
            r"(?:ISOCode=\"USD\"|<CharCode>\s*USD\s*</CharCode>)",
            text, re.S | re.I)
    return parse_number(m.group(1)) if m else None


def parse_nbg_usd_json(text: str) -> Optional[Tuple[float, str]]:
    """Нацбанк Грузии, gw/api/.../currencies/en/json?currencies=USD."""
    data = json.loads(text)
    try:
        for block in data:
            for cur in block.get("currencies", []):
                if str(cur.get("code", "")).upper() == "USD":
                    rate = float(cur["rate"]) / max(int(cur.get("quantity", 1)), 1)
                    date_iso = str(cur.get("date", ""))[:10] or _today_iso()
                    return rate, date_iso
    except (TypeError, KeyError, ValueError):
        return None
    return None


def parse_rss_items(text: str, limit: int = 5) -> List[Tuple[str, str]]:
    """RSS/Atom → [(заголовок, ISO-дата)], новые первыми, максимум limit."""
    items: List[Tuple[str, str]] = []
    for m in re.finditer(r"<(?:item|entry)\b(.*?)</(?:item|entry)>", text, re.S | re.I):
        chunk = m.group(1)
        t = re.search(r"<title[^>]*>(.*?)</title>", chunk, re.S | re.I)
        if not t:
            continue
        title = _WS_RE.sub(" ", re.sub(r"<!\[CDATA\[|\]\]>|<[^>]+>", "",
                                       t.group(1))).strip()
        if len(title) < 8:
            continue
        d = re.search(r"<(?:pubDate|published|updated|dc:date)[^>]*>(.*?)</",
                      chunk, re.S | re.I)
        items.append((title, _rss_date_to_iso(d.group(1).strip()) if d else ""))
        if len(items) >= limit:
            break
    return items


_DOC_EXT = {".pdf": "report", ".xlsx": "dataset", ".xls": "dataset",
            ".docx": "report", ".csv": "dataset", ".epub": "book"}


def parse_links(html: str, base_domain: str,
                limit: int = 12) -> List[Tuple[str, str, str]]:
    """Ссылки на документы со страницы → [(заголовок, url, тип документа)].

    Тип определяется расширением файла (pdf/xlsx/docx/csv/epub) либо словами
    в заголовке (отчёт/прогноз/обзор/report/outlook/книга). Прочие ссылки
    пропускаются — нужен материал, а не навигация.
    """
    out: List[Tuple[str, str, str]] = []
    seen = set()
    for m in re.finditer(
            r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>",
            html, re.S | re.I):
        href, raw = m.group(1).strip(), m.group(2)
        title = _WS_RE.sub(" ", re.sub(r"<[^>]+>", " ", raw)).strip()
        if len(title) < 12 or title.lower() in seen:
            continue
        url = href if href.lower().startswith("http") else (
            f"https://{base_domain}/{href.lstrip('/')}")
        low = url.lower()
        doc_type = ""
        for ext, dt in _DOC_EXT.items():
            if low.split("?")[0].endswith(ext):
                doc_type = dt
                break
        if not doc_type:
            tl = title.lower()
            if any(w in tl for w in ("прогноз", "forecast", "outlook")):
                doc_type = "forecast"
            elif any(w in tl for w in ("отчет", "отчёт", "report", "обзор",
                                       "review", "доклад", "paper")):
                doc_type = "report"
            elif any(w in tl for w in ("книга", "book", "монограф")):
                doc_type = "book"
            else:
                continue
        seen.add(title.lower())
        out.append((title, url, doc_type))
        if len(out) >= limit:
            break
    return out


_SECTION_HINTS = ("news", "press", "publication", "novosti", "yangilik",
                  "akt", "lex", "doc", "stat", "analytic", "material")


def parse_internal_links(html: str, base_domain: str,
                         limit: int = 3) -> List[str]:
    """Внутренние разделы сайта (новости/публикации/документы) — для
    глубокого обхода, когда лента и главная дали мало материалов."""
    out: List[str] = []
    seen = set()
    for m in re.finditer(r"<a\b[^>]*href=[\"']([^\"'#?]+)[\"']", html, re.I):
        href = m.group(1).strip()
        low = href.lower()
        if low.startswith("http") and base_domain not in low:
            continue  # чужой домен
        if not any(h in low for h in _SECTION_HINTS):
            continue
        url = href if low.startswith("http") else (
            f"https://{base_domain}/{href.lstrip('/')}")
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
        if len(out) >= limit:
            break
    return out


def parse_page_headlines(html: str, limit: int = 6) -> List[str]:
    """Заголовки страницы (title, h1–h3, подписи ссылок) — содержательные,
    без повторов. Резервный способ, когда у источника нет RSS/API."""
    out: List[str] = []
    seen = set()
    for m in re.finditer(
            r"<(title|h1|h2|h3)[^>]*>(.*?)</\1>|<a\b[^>]*>([^<>]{25,140})</a>",
            html, re.S | re.I):
        raw = m.group(2) if m.group(2) is not None else m.group(3)
        text = _WS_RE.sub(" ", re.sub(r"<[^>]+>", " ", raw or "")).strip()
        if len(text) < 15 or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append(text)
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------
# Даты
# --------------------------------------------------------------------------
def _today_iso() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _dmy_to_iso(s: str) -> Optional[str]:
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", s or "")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def _rss_date_to_iso(s: str) -> str:
    try:
        return parsedate_to_datetime(s).date().isoformat()
    except (TypeError, ValueError):
        pass
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s or "")
    return m.group(1) if m else ""
