"""Сетевой сервис-накопитель — один общий инстанс МЕЖДУ процессами (stdlib, zero-dep).

`AccumulatorService` — синглтон В ПРОЦЕССЕ. Чтобы платформы в РАЗНЫХ процессах делили
ОДИН накопитель («единый сервер»), он оборачивается тонким HTTP-слоем на стандартной
библиотеке (`http.server`) — без внешних зависимостей, как и весь фундамент.

`AccumulatorHTTPServer` держит один `AccumulatorService`; `AccumulatorClient` повторяет
его интерфейс (`ingest`/`query`/`grant_consent`/…) поверх HTTP, поэтому мост платформы
может смотреть на удалённый накопитель ТЕМ ЖЕ вызовом `service.ingest(...)`.

Приватность контура не меняется: по сети идёт тот же обезличенный CanonicalEvent,
идентифицированный контент так же роутится в isolated vault на стороне сервера, k-
анонимность и согласие применяются там же. Клиент не получает «сырьё» — только витрины.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterable
from urllib.parse import urlencode, urlparse, parse_qs
from urllib.request import Request, urlopen

from iki_core.anonymity.kanon import MartRow
from iki_core.events.envelope import CanonicalEvent
from iki_core.service.accumulator import AccumulatorService


#: страница для браузера без токена — ни счётчиков, ни источников
_LOCKED_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>Iki Platform — доступ закрыт</title>
<style>body{font-family:Segoe UI,sans-serif;max-width:640px;margin:3em auto;
padding:0 1em;color:#222} code{background:#f2f2f2;padding:2px 6px;border-radius:4px}
</style></head><body>
<h1>Iki Platform</h1>
<p>Накопитель работает, но доступ закрыт: нужен токен.</p>
<p>Передайте заголовок <code>Authorization: Bearer &lt;токен&gt;</code>. Токен
печатается при старте сервера или задаётся переменной <code>IKI_HUB_TOKEN</code>.</p>
</body></html>"""


# ---------------------------------------------------------------------------
# Сервер
# ---------------------------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    """Маршрутизация HTTP → один общий AccumulatorService (в self.server.accumulator)."""

    def log_message(self, *args) -> None:      # тишина в тестах/логах
        pass

    @property
    def _svc(self) -> AccumulatorService:
        return self.server.accumulator          # type: ignore[attr-defined]

    # -- доступ ------------------------------------------------------------
    def _actor(self) -> str | None:
        """Кто предъявил верный токен, либо None.

        Раньше слой не проверял НИЧЕГО: любой, кто дотянулся до порта, мог стереть
        согласия (`POST /revoke`) и вычитать витрины. Защитой служил только bind на
        127.0.0.1 — то есть отсутствие защиты. Сравнение постоянное по времени.

        Имя актора — не украшение: по нему `QuerySetGuard` ведёт раздельные журналы
        наблюдённых размеров групп, поэтому разные потребители не мешают друг другу,
        а один потребитель не может подсмотреть прирост группы по одному субъекту."""
        tokens: dict = self.server.tokens       # type: ignore[attr-defined]
        if not tokens:                          # auth явно отключён (dev)
            return "anonymous"
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return None
        presented = header[len(prefix):]
        for actor, token in tokens.items():
            if hmac.compare_digest(presented, token):
                return actor
        return None

    def _authorized(self) -> bool:
        return self._actor() is not None

    def _deny(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Bearer realm="iki-hub"')
        self.send_header("Content-Type", "application/json")
        body = json.dumps({"error": "unauthorized"}).encode("utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length", 0) or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not self._authorized():
            return self._deny()
        try:
            data = self._read_json()
            if path == "/ingest":
                r = self._svc.ingest(CanonicalEvent.from_dict(data))
                self._send(200, {"ingested": r.ingested, "reason": r.reason})
            elif path == "/consent/grant":
                self._svc.grant_consent(
                    data["subject"], scope=tuple(data.get("scope") or ("metadata_analytics",)),
                    policy_version=data.get("policy_version", "v3"))
                self._send(200, {"ok": True})
            elif path == "/revoke":
                self._send(200, {"known": self._svc.handle_revocation(data["subject"])})
            else:
                self._send(404, {"error": "not_found"})
        except Exception as exc:                # честный 400 вместо падения соединения
            self._send(400, {"error": type(exc).__name__, "detail": str(exc)})

    def _send_html(self, code: int, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _status_page(self) -> str:
        """Человеческая страница для браузера: что за сервис и жив ли он.

        Отдаёт ТОЛЬКО обезличенные агрегаты (те же, что /stats и /sources) —
        никакого контента и никаких субъектов, приватный контур не расширяется."""
        svc = self._svc
        sources = sorted(svc.sources())
        vault = svc.vault
        vault_n = vault.total() if vault is not None else 0
        src_html = ("".join(f"<li><code>{s}</code></li>" for s in sources)
                    or "<li><i>пока пусто — события ещё не поступали</i></li>")
        return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<title>Iki Platform — центральный накопитель</title>
<style>
 body{{font-family:Segoe UI,sans-serif;max-width:640px;margin:3em auto;padding:0 1em;color:#222}}
 code{{background:#f2f2f2;padding:2px 6px;border-radius:4px}}
 .ok{{color:#0a7d33;font-weight:600}} li{{margin:.2em 0}}
 table{{border-collapse:collapse}} td{{padding:4px 12px 4px 0}}
</style></head><body>
<h1>Iki Platform</h1>
<p class="ok">Центральный накопитель работает.</p>
<table>
 <tr><td>Обезличенных событий</td><td><b>{svc.total()}</b></td></tr>
 <tr><td>В изолированном сейфе</td><td><b>{vault_n}</b></td></tr>
</table>
<h3>Источники</h3><ul>{src_html}</ul>
<h3>API</h3><ul>
 <li><code>GET /stats</code> — метрики контура</li>
 <li><code>GET /sources</code> — активные источники</li>
 <li><code>GET /mart?source=…</code> — k-анонимные витрины</li>
 <li><code>POST /ingest</code>, <code>/consent/grant</code>, <code>/revoke</code></li>
</ul>
<p><small>Наружу отдаются только обезличенные агрегаты; идентифицированный
контент — в изолированном сейфе (доступ: право + обоснование + аудит).</small></p>
</body></html>"""

    def do_GET(self) -> None:
        u = urlparse(self.path)
        actor = self._actor()
        if actor is None:
            # человеку в браузере — вежливая страница без единой цифры;
            # машине — обычный 401. Счётчики и источники уже являются данными.
            if u.path in ("/", "/index.html"):
                return self._send_html(401, _LOCKED_PAGE)
            return self._deny()
        try:
            if u.path in ("/", "/index.html"):
                self._send_html(200, self._status_page())
            elif u.path == "/mart":
                q = parse_qs(u.query)
                source = q.get("source", [None])[0]
                raw = q.get("metric_fields", [""])[0]
                fields = tuple(f for f in raw.split(",") if f)
                # актор обязателен: по сети защита от разностных атак включена
                rows = self._svc.query(source=source, metric_fields=fields, actor=actor)
                self._send(200, {"rows": [asdict(r) for r in rows]})
            elif u.path == "/sources":
                self._send(200, {"sources": sorted(self._svc.sources())})
            elif u.path == "/stats":
                self._send(200, self._svc.stats())
            else:
                self._send(404, {"error": "not_found"})
        except Exception as exc:
            self._send(400, {"error": type(exc).__name__, "detail": str(exc)})


class _DaemonThreadingHTTPServer(ThreadingHTTPServer):
    """`daemon_threads=True` — иначе процесс не завершается по Ctrl+C, пока жив
    хоть один поток-обработчик keep-alive соединения (stdlib-дефолт — False,
    а браузер держит соединение открытым; процесс тогда виснет неопределённо)."""

    daemon_threads = True
    allow_reuse_address = True   # мгновенный повторный bind после остановки


class AccumulatorHTTPServer:
    """HTTP-обёртка над одним `AccumulatorService` — единый сервер для всех платформ.

    `port=0` → эфемерный порт (удобно для тестов); реальный — в `.port`/`.base_url`.

    Доступ ЗАКРЫТ ПО УМОЛЧАНИЮ. Токен берётся в порядке: явный аргумент → переменная
    `IKI_HUB_TOKEN` → случайно сгенерированный (доступен в `.token`). Открыть сервер
    наружу можно только осознанно — передав `token=""`; молчаливого «без пароля»,
    как было раньше, больше нет.
    """

    def __init__(self, service: AccumulatorService | None = None, *,
                 host: str = "127.0.0.1", port: int = 0,
                 token: str | None = None,
                 tokens: dict[str, str] | None = None) -> None:
        self.service = service if service is not None else AccumulatorService()
        if tokens is None:
            if token is None:
                token = os.environ.get("IKI_HUB_TOKEN") or secrets.token_urlsafe(32)
            tokens = {"default": token} if token else {}
        self.tokens = dict(tokens)
        self._httpd = _DaemonThreadingHTTPServer((host, port), _Handler)
        self._httpd.accumulator = self.service   # type: ignore[attr-defined]
        self._httpd.tokens = self.tokens         # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    @property
    def token(self) -> str:
        """Токен одноакторного режима (шорткат для `tokens["default"]`)."""
        return self.tokens.get("default", "")

    def client(self, actor: str = "default", *,
               timeout: float = 5.0) -> "AccumulatorClient":
        """Клиент к этому серверу с уже подставленным токеном указанного актора."""
        return AccumulatorClient(self.base_url, token=self.tokens.get(actor, ""),
                                 timeout=timeout)

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "AccumulatorHTTPServer":
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def __enter__(self) -> "AccumulatorHTTPServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# Клиент — тот же интерфейс, что у AccumulatorService, поверх HTTP
# ---------------------------------------------------------------------------
class _RemoteResult:
    """Утка под `PipelineResult`: у моста есть только `.ingested`/`.reason`."""

    __slots__ = ("ingested", "reason")

    def __init__(self, ingested: bool, reason: str) -> None:
        self.ingested = ingested
        self.reason = reason


class AccumulatorClient:
    """Удалённый накопитель как локальный сервис: мост зовёт `.ingest(event)` — и
    событие уходит в ОБЩИЙ сервер по HTTP. Разные процессы-платформы, один накопитель."""

    def __init__(self, base_url: str, *, timeout: float = 5.0,
                 token: str | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout
        # токен по умолчанию — из окружения: мост платформы в другом процессе
        # получает его так же, как сервер (одна переменная на развёртывание)
        self._token = token if token is not None else os.environ.get("IKI_HUB_TOKEN", "")

    def _headers(self, extra: dict | None = None) -> dict:
        headers = dict(extra or {})
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        return headers

    def _post(self, path: str, obj: dict) -> dict:
        req = Request(self._base + path, data=json.dumps(obj).encode("utf-8"),
                      headers=self._headers({"Content-Type": "application/json"}),
                      method="POST")
        with urlopen(req, timeout=self._timeout) as resp:
            return json.loads(resp.read() or b"{}")

    def _get(self, path: str) -> dict:
        req = Request(self._base + path, headers=self._headers(), method="GET")
        with urlopen(req, timeout=self._timeout) as resp:
            return json.loads(resp.read() or b"{}")

    def ingest(self, event: CanonicalEvent) -> _RemoteResult:
        r = self._post("/ingest", event.to_dict())
        return _RemoteResult(bool(r.get("ingested", False)), str(r.get("reason", "")))

    def grant_consent(self, subject: str, *, scope: Iterable[str] = ("metadata_analytics",),
                      policy_version: str = "v3") -> None:
        self._post("/consent/grant", {"subject": subject, "scope": list(scope),
                                      "policy_version": policy_version})

    def handle_revocation(self, subject: str) -> bool:
        return bool(self._post("/revoke", {"subject": subject}).get("known", False))

    def query(self, *, source: str | None = None,
              metric_fields: Iterable[str] = ()) -> list[MartRow]:
        params: dict[str, str] = {}
        if source is not None:
            params["source"] = source
        mf = ",".join(metric_fields)
        if mf:
            params["metric_fields"] = mf
        path = "/mart" + ("?" + urlencode(params) if params else "")
        return [MartRow(**row) for row in self._get(path).get("rows", [])]

    def sources(self) -> set[str]:
        return set(self._get("/sources").get("sources", []))

    def stats(self) -> dict:
        return self._get("/stats")
