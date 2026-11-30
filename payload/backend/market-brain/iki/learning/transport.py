# -*- coding: utf-8 -*-
"""Транспорт обмена с ядром. Отдельным модулем — и на то есть причина.

Контур обучения не должен зависеть от подсистемы, которой в конкретном
развёртывании может не быть (телеметрия флота, например, есть не везде).
Протокол общий, приёмник общий — но код свой, и федерация не ломается оттого,
что рядом чего-то не собрали.

Ошибка сети ПРОБРАСЫВАЕТСЯ наружу: это сигнал «дверь закрыта», по которому
отправитель оставляет знание в очереди до следующего раза. Проглоченная тут
ошибка выглядела бы как успешная отправка, и знание потерялось бы молча.
"""

from __future__ import annotations

import itertools
import json
import urllib.request
from typing import Any, Callable, Dict, Optional

#: номер сообщения в пределах запуска. Нужен приёмнику, чтобы отбить повтор:
#: перехваченный пакет со старым номером второй раз не пройдёт.
_counter = itertools.count(1)


def http_post_json(endpoint: str, payload: Dict[str, Any], token: str = "",
                   *, timeout: float = 20.0) -> Dict[str, Any]:
    """POST JSON с Bearer-токеном. Ответ — свод ядра (тоже JSON)."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(endpoint, data=body, headers=headers,
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw.strip() else {}


def sealed_post(endpoint: str, payload: Dict[str, Any], token: str = "",
                *, secret: str = "", sender: str = "",
                post_fn: Optional[Callable] = None,
                timeout: float = 20.0) -> Dict[str, Any]:
    """Отправить знание запечатанным, если задан общий секрет.

    Секрета нет — уходит как раньше, открытым JSON поверх HTTPS. Это НЕ
    «шифрование по желанию»: канал и без того обязан быть ``https``, а
    запечатывание — второй слой на случай, когда TLS оканчивается раньше, чем
    данные доходят до места (обратный прокси, журнал, промежуточное хранилище).
    Молча включить шифр нельзя: ядро без ключа не сможет прочитать пакет, и
    обмен встал бы без единого сообщения об ошибке.

    Ответ ядра расшифровывается тем же ключом, если он пришёл запечатанным.
    """
    post = post_fn or http_post_json
    if not secret:
        return post(endpoint, payload, token, timeout=timeout)

    from . import crypto
    if not sender:
        # без отправителя защита от повтора не работает: номера разных машин
        # слились бы в один ряд, и ядро отбивало бы честные пакеты соседа
        raise ValueError("запечатанная отправка требует идентификатор машины")
    envelope = crypto.seal(payload, secret, sender=sender,
                           counter=next(_counter))
    answer = post(endpoint, {"sealed": envelope.to_dict()}, token,
                  timeout=timeout)
    if isinstance(answer, dict) and "sealed" in answer:
        return crypto.unseal(answer["sealed"], secret)
    return answer if isinstance(answer, dict) else {}


__all__ = ["http_post_json", "sealed_post"]
