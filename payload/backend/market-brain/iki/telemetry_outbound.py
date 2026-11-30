# -*- coding: utf-8 -*-
"""Доставка обучающего сигнала «прогноз↔факт↔причина» на приёмник — с гарантией
«не потерять», store-and-forward.

Модель ровно та, что просил владелец словами «стучимся, пока не откроют»:

* каждая машина флота держит СВОЮ очередь на диске (``TelemetryExportStore``);
* отправитель берёт только НЕ подтверждённые записи (``store.unsent()``) и шлёт
  их пачкой на настроенный приёмник;
* приёмник открыт → отвечает списком принятых prediction_id → они помечаются
  доставленными (``store.mark_sent``) и больше не шлются;
* приёмник закрыт (ваш узел выключен / сети нет) → запись остаётся в очереди и
  повторится в следующий цикл. Ничего не теряется, даже если приёмник лежал днями.

Доставка «хотя бы один раз» (at-least-once): дубликат при повторе безвреден —
приёмник дедуплицирует по prediction_id, и ``mark_sent`` идемпотентен.

Честные границы:
* транспорт ИНЪЕЦИРУЕТСЯ (``post_fn``) — тесты не ходят в сеть, а прод подставляет
  реальный HTTP POST;
* адрес приёмника берётся из конфигурации (``IKI_TELEMETRY_ENDPOINT``), а не
  захардкожен — платформа никуда не «звонит» сама по себе, пока адрес не задан;
* полезная нагрузка — те же анонимизированные записи, что видны в
  ``GET /api/telemetry/pending`` (без свободного текста решения, без PII —
  структурная граница ``iki.telemetry``), плюс метка узла ``client_id``.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import config
from .telemetry_store import TelemetryExportStore

#: транспорт: (endpoint, payload_dict, token) -> список принятых prediction_id.
#: Бросает исключение, если «дверь закрыта» (сеть/сервер недоступны) — отправитель
#: тогда просто оставляет записи в очереди до следующего раза.
PostFn = Callable[[str, Dict[str, Any], str], List[str]]

_MAX_BATCH = 500


@dataclass
class FlushResult:
    """Итог одного прохода доставки — честный, для лога и стеклянного ящика."""
    attempted: int = 0          # сколько неподтверждённых было в очереди
    delivered: int = 0          # сколько приёмник подтвердил в этот раз
    endpoint: str = ""
    reachable: bool = True       # False = «дверь закрыта», записи остались ждать
    error: str = ""
    accepted_ids: List[str] = field(default_factory=list)


def http_post(endpoint: str, payload: Dict[str, Any], token: str,
              *, timeout: float = 15.0) -> List[str]:
    """Реальный транспорт: POST JSON, Bearer-токен, ответ ``{"accepted": [...]}``.

    Любая сетевая/HTTP-ошибка ПРОБРАСЫВАЕТСЯ — это сигнал «дверь закрыта»,
    отправитель по нему сохраняет записи в очереди."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    data = json.loads(raw) if raw.strip() else {}
    accepted = data.get("accepted", [])
    return [str(x) for x in accepted] if isinstance(accepted, list) else []


class TelemetryOutbound:
    """Отправитель очереди на приёмник с повтором до подтверждения."""

    def __init__(self, *,
                 export_store: Optional[TelemetryExportStore] = None,
                 endpoint: Optional[str] = None,
                 token: Optional[str] = None,
                 client_id: Optional[str] = None,
                 post_fn: PostFn = http_post,
                 max_batch: int = _MAX_BATCH):
        self.export_store = export_store if export_store is not None else TelemetryExportStore()
        #: конфиг читается лениво (может быть переопределён явно в тестах)
        self.endpoint = endpoint if endpoint is not None else config.telemetry_endpoint()
        self.token = token if token is not None else config.telemetry_token()
        self.client_id = client_id if client_id is not None else config.telemetry_client_id()
        self._post = post_fn
        self._max_batch = max_batch

    def flush_once(self) -> FlushResult:
        """Один проход доставки. Не бросает наружу: недоступность приёмника —
        штатная ситуация (записи ждут), а не ошибка контура."""
        if not self.endpoint:
            #: адрес не настроен — платформа сознательно молчит (прежнее поведение)
            return FlushResult(endpoint="", reachable=False,
                               error="endpoint не задан (IKI_TELEMETRY_ENDPOINT)")

        outstanding = self.export_store.unsent()
        res = FlushResult(attempted=len(outstanding), endpoint=self.endpoint)
        if not outstanding:
            return res   # доставлять нечего — честный ноль

        batch = outstanding[:self._max_batch]
        payload = {"client_id": self.client_id, "records": batch}
        try:
            accepted = self._post(self.endpoint, payload, self.token)
        except Exception as e:   # «дверь закрыта» — оставляем всё в очереди
            res.reachable = False
            res.error = f"{type(e).__name__}: {e}"
            return res

        # приёмник мог принять не всё (или вернуть меньше) — помечаем ровно то,
        # что он подтвердил; остальное поедет в следующий раз
        newly = self.export_store.mark_sent(accepted)
        res.delivered = newly
        res.accepted_ids = list(accepted)
        return res


__all__ = ["TelemetryOutbound", "FlushResult", "http_post", "PostFn"]
