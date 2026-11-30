# -*- coding: utf-8 -*-
"""Порождение гипотез локальной языковой моделью.

Зачем это здесь. Разбор данных умеет проверять вопросы, но не умеет их
ПРИДУМЫВАТЬ: каждая операция, которую он выполняет, была заранее написана
человеком, и потолок платформы — это множество вопросов, которые её авторы
успели предусмотреть. Модель поднимает этот потолок: она смотрит на форму
таблицы и предлагает, что ещё стоит посчитать.

Три правила, на которых всё держится, и ни одно нельзя ослабить:

1. **Модель порождает только ВОПРОСЫ, никогда — ответы.** Она возвращает не
   текст для клиента, а замысел расчёта: «сгруппируй по такой-то колонке,
   сравни долю потерь». Ответ по-прежнему считает детерминированный движок по
   настоящим данным, с интервалами и отсевом подмены причины. Придумала модель
   чушь — проверка вернёт «ничего не нашлось», и чушь до отчёта не доедет.

2. **Модель не выполняет код.** Она выбирает из закрытого списка операций и
   называет колонки. Никакого исполнения того, что она сгенерировала, — иначе
   это была бы дыра, через которую в платформу приезжает произвольный код.

3. **Наружу по-прежнему не уходит ничего.** Модель локальная, разговор идёт с
   127.0.0.1. Больше того — ей передаются только ИМЕНА колонок и обезличенная
   форма данных (сколько строк, сколько различных значений), но не сами
   значения: даже локальной модели незачем видеть, кого как зовут.

Движок выполнения не навязывается: подходит любой, кто отдаёт
OpenAI-совместимый ответ на 127.0.0.1 — llama.cpp server, LM Studio, Ollama.
Ядро при этом остаётся без внешних зависимостей: разговор идёт через
``http.client`` из стандартной библиотеки. Нет запущенного движка — платформа
работает ровно как раньше, просто без подсказанных гипотез.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

#: где ищем локальный движок. Порядок — по распространённости.
DEFAULT_ENDPOINTS = (
    "http://127.0.0.1:8080/v1/chat/completions",   # llama.cpp server
    "http://127.0.0.1:1234/v1/chat/completions",   # LM Studio
    "http://127.0.0.1:11434/v1/chat/completions",  # Ollama
)

#: сколько ждать ответа. Модель на процессоре думает секунды; больше минуты —
#: значит что-то не так, и лучше отдать разбор без гипотез, чем держать
#: человека перед пустым экраном.
TIMEOUT = 60.0

#: сколько гипотез брать. Больше десятка человек не прочтёт, а проверка
#: каждой стоит времени.
MAX_HYPOTHESES = 6

#: операции, которые платформа умеет проверять. Модель выбирает ИЗ ЭТОГО
#: списка и не может предложить ничего другого — она называет замысел, а не
#: пишет код.
KINDS = ("segment", "entity", "trend", "concentration")


@dataclass
class Hypothesis:
    """Замысел расчёта: что с чем сравнить. Не текст и не код."""
    kind: str = ""
    group_by: str = ""
    question: str = ""
    why: str = ""

    def valid(self, columns: Sequence[str]) -> bool:
        """Гипотеза годна, только если названа известная операция и настоящая
        колонка. Модель ошибается и выдумывает имена — это нормально, такие
        предложения просто отбрасываются молча."""
        if self.kind not in KINDS:
            return False
        if self.kind == "concentration":
            return True
        return bool(self.group_by) and self.group_by in columns

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "group_by": self.group_by,
                "question": self.question, "why": self.why}


@dataclass
class Proposal:
    """Что вернула модель — вместе с честной пометкой, откуда это взялось."""
    hypotheses: List[Hypothesis] = field(default_factory=list)
    endpoint: str = ""
    model: str = ""
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"hypotheses": [h.to_dict() for h in self.hypotheses],
                "endpoint": self.endpoint, "model": self.model,
                "note": self.note,
                "source": "локальная языковая модель: только гипотезы, "
                          "проверка — движком платформы"}


def _post(url: str, payload: Dict[str, Any], timeout: float) -> Optional[Dict[str, Any]]:
    """POST в локальный движок. Только стандартная библиотека."""
    import http.client
    from urllib.parse import urlparse
    u = urlparse(url)
    if u.hostname not in ("127.0.0.1", "localhost"):
        # Жёсткая граница: обращаться разрешено ТОЛЬКО к этой машине. Иначе
        # достаточно подменить адрес в настройке, чтобы данные клиента поехали
        # на чужой сервер — ровно то, чего платформа обещает не делать.
        raise ValueError("модель гипотез допускается только локальная")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        conn.request("POST", u.path or "/", body,
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return None
        return json.loads(raw or b"{}")
    except (OSError, ValueError):
        return None
    finally:
        try:
            conn.close()
        except OSError:
            pass


def find_endpoint(endpoints: Sequence[str] = DEFAULT_ENDPOINTS,
                  timeout: float = 3.0) -> str:
    """Найти запущенный локальный движок. Пусто — значит его нет."""
    for url in endpoints:
        probe = {"messages": [{"role": "user", "content": "ping"}],
                 "max_tokens": 1, "temperature": 0}
        try:
            if _post(url, probe, timeout) is not None:
                return url
        except ValueError:
            continue
    return ""


def _describe(shape: Any, rows_count: int) -> str:
    """Обезличенное описание таблицы для модели.

    Передаются ИМЕНА колонок и числа, но не значения: модели незачем видеть,
    кого как зовут и сколько кто должен. Это не перестраховка — это то же
    правило, что и для внешних сервисов, просто применённое внутрь.
    """
    def lst(x: Any) -> str:
        return ", ".join(str(i) for i in (x or [])) or "нет"
    return (
        f"Таблица клиента: {rows_count} строк.\n"
        f"Колонка с суммой (чем рискует): {getattr(shape, 'exposure_field', '') or 'нет'}\n"
        f"Колонка потерь: {getattr(shape, 'adverse_field', '') or 'нет'}\n"
        f"Колонка даты: {getattr(shape, 'date_field', '') or 'нет'}\n"
        f"Колонки-категории (по ним можно группировать): {lst(getattr(shape, 'dimensions', []))}\n"
        f"Колонки-идентификаторы (номера, имена): {lst(getattr(shape, 'identifiers', []))}\n"
        # Полный список нужен, иначе модель не сможет предложить проверку по
        # колонке, которая не попала ни в разрезы, ни в номера, — а именно там
        # (в колонке клиента) живёт самое ценное.
        f"Все колонки таблицы: {lst(getattr(shape, 'columns', []))}\n"
    )


_SYSTEM = (
    "Ты помогаешь аналитику решить, ЧТО ещё стоит посчитать в таблице бизнеса. "
    "Ты не считаешь и не делаешь выводов — ты только предлагаешь проверки.\n"
    "Верни JSON: {\"hypotheses\":[{\"kind\":..., \"group_by\":..., "
    "\"question\":..., \"why\":...}]}\n"
    "kind — строго одно из: segment (сравнить доли потерь между значениями "
    "категории), entity (посмотреть на повторные обращения одного и того же "
    "лица), trend (изменение во времени), concentration (на скольких держится "
    "основная сумма).\n"
    "group_by — ТОЧНОЕ имя колонки из списка. question — короткий вопрос "
    "по-русски. why — зачем это бизнесу, одной фразой.\n"
    "Предлагай проверки, которые могут вскрыть неочевидное. Не повторяй одно и "
    "то же разными словами. Только JSON, без пояснений вокруг."
)


def propose(shape: Any, rows_count: int, *, endpoint: str = "",
            model: str = "local", timeout: float = TIMEOUT,
            post_fn: Any = None) -> Proposal:
    """Спросить у модели, что ещё стоит посчитать.

    ``post_fn`` подменяется в тестах — иначе проверка требовала бы поднятой
    модели, и её просто перестали бы запускать.
    """
    p = Proposal()
    send = post_fn or _post
    url = endpoint or (find_endpoint() if post_fn is None else "тест")
    if not url:
        p.note = ("локальная модель не запущена — разбор идёт без "
                  "подсказанных гипотез")
        return p
    p.endpoint, p.model = url, model

    payload = {
        "model": model,
        "temperature": 0.7,           # нужна не точность, а разнообразие идей
        "max_tokens": 700,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": _describe(shape, rows_count)},
        ],
    }
    try:
        data = send(url, payload, timeout)
    except ValueError as e:
        p.note = str(e)
        return p
    if not data:
        p.note = "локальная модель не ответила — разбор идёт без гипотез"
        return p

    text = ""
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        p.note = "ответ модели не разобран"
        return p

    # Проверяем по ВСЕМ колонкам таблицы, а не только по разрезам и номерам.
    # Самая ценная колонка — та, где записан клиент, — не попадает ни туда, ни
    # туда: значений слишком много для разреза и слишком мало уникальных для
    # номера. Пока список был узким, гипотеза про повторные обращения
    # отбрасывалась как «выдуманная колонка» — то есть терялось ровно то, ради
    # чего модель и позвали.
    columns = set(getattr(shape, "columns", []) or [])
    columns |= set(getattr(shape, "dimensions", []) or [])
    columns |= set(getattr(shape, "identifiers", []) or [])
    for name in ("exposure_field", "adverse_field", "date_field"):
        v = getattr(shape, name, "")
        if v:
            columns.add(v)

    for h in _parse(text):
        if h.valid(columns) and len(p.hypotheses) < MAX_HYPOTHESES:
            p.hypotheses.append(h)
    if not p.hypotheses:
        p.note = "модель не предложила проверок, которые можно выполнить"
    return p


def _parse(text: str) -> List[Hypothesis]:
    """Достать гипотезы из ответа модели.

    Модель нередко оборачивает JSON в пояснения или в ```-блок, хотя её просили
    не делать этого. Это не повод терять весь ответ: берём первую фигурную
    скобку и последнюю.
    """
    s = str(text or "")
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        return []
    try:
        data = json.loads(s[a:b + 1])
    except json.JSONDecodeError:
        return []
    out: List[Hypothesis] = []
    for item in (data.get("hypotheses") or []):
        if not isinstance(item, dict):
            continue
        out.append(Hypothesis(
            kind=str(item.get("kind") or "").strip().lower(),
            group_by=str(item.get("group_by") or "").strip(),
            question=str(item.get("question") or "").strip(),
            why=str(item.get("why") or "").strip()))
    return out


__all__ = ["Hypothesis", "Proposal", "propose", "find_endpoint",
           "DEFAULT_ENDPOINTS", "KINDS", "MAX_HYPOTHESES"]
