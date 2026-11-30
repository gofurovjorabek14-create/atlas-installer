# -*- coding: utf-8 -*-
"""Мозг предлагающего агента: локальная модель Атласа (Qwen GGUF) — и только она.

ЗАЧЕМ (06.10.2026). Владелец: «пусть мозгом агентов будет своя модель
Атласа». Модель здесь — генератор КАНДИДАТОВ: она получает задачу и сводку
обучающих данных, отвечает строгим JSON ``{"предложения": [...]}``, каждое
предложение разбирает и проверяет сама задача (``кандидат_из_мозга``), брак
выбрасывается и считается. Принимает правку не модель, а проверяющий и судья
по отложенным данным — модель их не видит и на решение не влияет.

Внешнего ИИ нет и не будет (``iki-no-external-ai``): только
``iki.hypotheses.runtime`` (llama.cpp в процессе) через ``iki.llm.LocalSession``.

ДОСТУПНОСТЬ — ДЁШЕВО И БЕЗ ЗАВИСАНИЙ. ``доступность()`` модель не грузит:
файл ``.gguf`` найден, ``llama_cpp`` ставится, процессор умеет AVX2 (на ПК
владельца — нет, загрузка там падает с 0xc000001d), прошлой ошибки загрузки
не было, памяти хватает. Иначе круг идёт на детерминированных поисковиках, и в
итог пишется «мозг недоступен — работают детерминированные поисковики». Сам
вызов модели — в отдельном потоке с жёстким сроком (llama.cpp срок не
соблюдает), как в ``iki/llm/reading.py``.
"""

from __future__ import annotations

import concurrent.futures as cf
import importlib.util
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

СООБЩЕНИЕ_НЕДОСТУПЕН = "мозг недоступен — работают детерминированные поисковики"
#: Предложений из одного ответа не больше — модель 0,5B любит повторяться.
ПРЕДЛОЖЕНИЙ_МАКС = 12

_СИСТЕМА = ("Ты — предлагающий агент самоулучшения аналитической системы. "
            "Ты предлагаешь только КАНДИДАТОВ; их проверят на данных, которых "
            "ты не видишь. Отвечай ТОЛЬКО JSON-объектом вида "
            '{"предложения": [ ... ]} без пояснений вокруг.')


def доступность() -> Tuple[bool, str]:
    """(можно ли звать модель, почему) — без загрузки модели."""
    try:
        from ..hypotheses import runtime
    except Exception as e:                               # noqa: BLE001
        return False, f"нет слоя модели: {type(e).__name__}"
    try:
        if runtime.is_loaded():
            return True, "модель уже загружена"
        путь = runtime.find_model_file()
        if not путь:
            return False, "файл модели .gguf не найден"
        if importlib.util.find_spec("llama_cpp") is None:
            return False, "llama_cpp не установлен"
        try:
            from ..selfcheck import _has_avx2
            if _has_avx2() is False:
                return False, "процессор без AVX2 — модель здесь не запускается"
        except Exception:                                # noqa: BLE001
            pass
        if runtime.last_error():
            return False, f"прошлая загрузка не удалась: {runtime.last_error()[:120]}"
        хватит = runtime.enough_memory_for(путь)
        if isinstance(хватит, tuple) and хватит and not хватит[0]:
            return False, "не хватает памяти для модели"
        return True, "модель найдена"
    except Exception as e:                               # noqa: BLE001
        return False, f"проверка модели упала: {type(e).__name__}"


class Мозг:
    """Обёртка сессии локальной модели под предлагающего агента.

    ``сессия`` — объект с ``ask_json(stage, system, user, max_tokens=…)`` →
    ответ с ``.ok`` и ``.data`` (как ``iki.llm.LocalSession``); в тестах —
    заглушка. ``срок`` — жёсткий предел ожидания одного ответа, секунд."""

    def __init__(self, сессия: Any, срок: float = 60.0):
        self.сессия = сессия
        self.срок = срок
        self.вызовов = 0
        self.отказов = 0

    @classmethod
    def если_доступен(cls) -> Optional["Мозг"]:
        ок, почему = доступность()
        if not ок:
            log.info("%s (%s)", СООБЩЕНИЕ_НЕДОСТУПЕН, почему)
            return None
        try:
            from ..llm.session import Budget, LocalSession
            с = LocalSession(budget=Budget(max_calls=6, max_seconds=240.0), temperature=0.3)
            if not getattr(с, "available", False):
                log.info("%s (сессия не поднялась)", СООБЩЕНИЕ_НЕДОСТУПЕН)
                return None
            return cls(с)
        except Exception as e:                           # noqa: BLE001
            log.info("%s (%s)", СООБЩЕНИЕ_НЕДОСТУПЕН, type(e).__name__)
            return None

    def предложить(self, запрос: str, таймаут: Optional[float] = None
                   ) -> Optional[List[Dict[str, Any]]]:
        """Список предложений-словарей или ``None`` (модель не ответила).

        Никогда не бросает и не ждёт дольше срока."""
        срок = min(self.срок, таймаут or self.срок)
        self.вызовов += 1
        пул = cf.ThreadPoolExecutor(max_workers=1)
        try:
            б = пул.submit(self.сессия.ask_json, "самоулучшение", _СИСТЕМА, запрос,
                           max_tokens=600)
            ответ = б.result(timeout=срок)
        except Exception as e:                           # noqa: BLE001 — срок или сбой
            self.отказов += 1
            log.info("мозг не ответил: %s", type(e).__name__)
            return None
        finally:
            пул.shutdown(wait=False)
        if not getattr(ответ, "ok", False):
            self.отказов += 1
            return None
        return разобрать(getattr(ответ, "data", None))


def разобрать(данные: Any) -> List[Dict[str, Any]]:
    """Строгий разбор: только словари из ``{"предложения": [...]}`` (или
    голый список), не больше ``ПРЕДЛОЖЕНИЙ_МАКС``. Смысл проверяет задача."""
    if isinstance(данные, dict):
        данные = данные.get("предложения")
    if not isinstance(данные, list):
        return []
    return [п for п in данные if isinstance(п, dict)][:ПРЕДЛОЖЕНИЙ_МАКС]


class ЗаглушкаСессии:
    """Сессия-заглушка для тестов: отдаёт заранее заданный ответ."""

    def __init__(self, ответ: Any = None, *, ок: bool = True, задержка: float = 0.0,
                 падать: bool = False):
        self.ответ, self.ок, self.задержка, self.падать = ответ, ок, задержка, падать
        self.вызовы: List[str] = []

    def ask_json(self, stage, system, user, **кв):
        import time
        self.вызовы.append(user)
        if self.падать:
            raise RuntimeError("заглушка упала")
        if self.задержка:
            time.sleep(self.задержка)

        class _О:
            pass
        о = _О()
        о.ok = self.ок
        о.data = self.ответ
        return о


__all__ = ["Мозг", "доступность", "разобрать", "ЗаглушкаСессии", "СООБЩЕНИЕ_НЕДОСТУПЕН"]
