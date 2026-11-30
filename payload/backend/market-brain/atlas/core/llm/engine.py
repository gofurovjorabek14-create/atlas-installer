# -*- coding: utf-8 -*-
"""Движок локальной модели: абстракция, адаптер Qwen, детерминированный запас.

Три решения, на которых стоит модуль.

**Асинхронность через пул, а не «асинхронный движок».** llama.cpp считает
синхронно и не умеет иначе; честный способ не блокировать цикл симуляции —
уводить вызов в отдельный поток (``asyncio.to_thread``) и ограничивать
параллелизм семафором в единицу. Семафор не перестраховка: два одновременных
вызова в одну модель на процессоре не ускоряют, а замедляют оба, попутно
удваивая пиковую память.

**Модель поднимается один раз и лениво.** Загрузка трёх гигабайт с диска — это
десятки секунд; делать её на импорте значило бы платить их даже на узлах, где
модель не нужна. Провал загрузки запоминается: процессор без AVX2 не отрастит
инструкции от повторных попыток, а каждая попытка стоит секунды.

**Отказ — это ответ, а не исключение наружу.** Узел обязан пережить любой сбой
модели. Наружу летят только типизированные исключения из :mod:`.errors`, и на
каждом стоит ловушка в вызывающем коде; при ``fail_open`` цикл симуляции
продолжается на детерминированной ветке (:class:`DeterministicFallback`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import Any, Dict, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from .config import LLMSettings, load_settings
from .errors import (EngineUnavailable, InferenceFailed, InferenceTimeout,
                     ResourceExhausted, SchemaViolation)
from .schemas import EngineMetrics

T = TypeVar("T", bound=BaseModel)

#: сколько раз позволено чинить ответ по отчёту об ошибке
SELF_CORRECTION_ROUNDS = 1


def extract_json(text: str) -> Dict[str, Any]:
    """Достать объект JSON из ответа модели.

    Модель оборачивает JSON пояснениями и ```-блоками, хотя её просили не
    делать этого. Терять из-за оформления рабочий ответ незачем: берётся
    первая фигурная скобка и последняя.

    Args:
        text: сырой текст ответа.

    Returns:
        Разобранный словарь; пустой, если объекта в тексте нет.
    """
    s = str(text or "")
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        return {}
    try:
        got = json.loads(s[a:b + 1])
    except json.JSONDecodeError:
        return {}
    return got if isinstance(got, dict) else {}


class _LRU:
    """Потокобезопасный LRU-кэш «ключ → текст ответа».

    Свой, а не ``functools.lru_cache``: тому нужен хэшируемый вызов одной
    функции, а здесь ключ строится из содержимого запроса и настроек, и его
    надо уметь спрашивать до вызова.
    """

    def __init__(self, size: int) -> None:
        self._size = max(0, int(size))
        self._data: "OrderedDict[str, str]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[str]:
        if self._size == 0:
            return None
        with self._lock:
            if key not in self._data:
                return None
            self._data.move_to_end(key)
            return self._data[key]

    def put(self, key: str, value: str) -> None:
        if self._size == 0:
            return
        with self._lock:
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self._size:
                self._data.popitem(last=False)


# ==========================================================================
# Интерфейс
# ==========================================================================
class BaseLLMEngine(ABC):
    """Абстрактный движок: генерация текста и структур по схеме.

    Контракт для вызывающего кода:

    * методы асинхронные и не блокируют событийный цикл;
    * :meth:`generate_structured` возвращает УЖЕ проверенную модель pydantic —
      сырой словарь наружу не выходит;
    * все отказы — подклассы :class:`~atlas.core.llm.errors.AtlasLLMError`.
    """

    metrics: EngineMetrics

    @abstractmethod
    async def generate(self, prompt: str, context: Optional[Dict[str, Any]] = None,
                       max_tokens: int = 512) -> str:
        """Свободная генерация.

        Args:
            prompt: запрос пользователя (уже собранный).
            context: системная часть и служебные поля; ``context["system"]``
                уходит системным сообщением.
            max_tokens: потолок длины ответа.

        Returns:
            Текст ответа модели.

        Raises:
            EngineUnavailable: модели на узле нет.
            InferenceTimeout: ответ не уложился в отведённое время.
            InferenceFailed: вызов сорвался.
            ResourceExhausted: не хватило памяти либо процессор не тянет.
        """

    @abstractmethod
    async def generate_structured(self, prompt: str, schema: Type[T],
                                  context: Optional[Dict[str, Any]] = None,
                                  max_tokens: int = 512) -> T:
        """Генерация с проверкой по схеме и одним кругом самоисправления.

        Args:
            prompt: запрос.
            schema: класс pydantic, которому обязан соответствовать ответ.
            context: как в :meth:`generate`.
            max_tokens: потолок длины ответа.

        Returns:
            Экземпляр ``schema``.

        Raises:
            SchemaViolation: ответ не сошёлся со схемой и не починился.
            EngineUnavailable, InferenceTimeout, InferenceFailed,
            ResourceExhausted: как в :meth:`generate`.
        """

    @property
    def available(self) -> bool:
        """Есть ли шанс получить ответ, БЕЗ попытки загрузки.

        Свойство интерфейса, а не деталь адаптера: по нему сборщик решает,
        поднимать движок или сразу отдавать детерминированную ветку, и
        спрашивать его у чего-то, что «вроде бы движок», приходится и коду
        федерации, и мониторингу.

        Returns:
            ``True``, если вызов имеет смысл. Базовая реализация — ``True``:
            заглушка отвечает всегда.
        """
        return True

    async def close(self) -> None:
        """Освободить ресурсы. По умолчанию — ничего."""
        return None


# ==========================================================================
# Адаптер локального Qwen
# ==========================================================================
class LocalQwenEngine(BaseLLMEngine):
    """Локальная модель Qwen через llama-cpp-python (GGUF).

    Модель загружается лениво при первом вызове и живёт до конца процесса.
    Повторная загрузка после провала не выполняется: причина провала (память,
    инструкции процессора) не лечится повтором, а стоит секунды на каждый.

    Example:
        >>> engine = LocalQwenEngine()          # настройки по умолчанию
        >>> # asyncio.run(engine.generate("привет"))   # doctest: +SKIP
    """

    def __init__(self, settings: Optional[LLMSettings] = None) -> None:
        self.settings = settings or load_settings()
        self.metrics = EngineMetrics()
        #: почему устройство оказалось не тем, что просили. Пусто — вопросов
        #: нет. Поле публичное: оно попадает в мониторинг узла, и «ускоритель
        #: не поддержан» обязано быть видно, а не выясняться по времени ответа.
        self.device_note: str = ""
        self._llm: Any = None
        self._load_error: str = ""
        self._load_lock = threading.Lock()
        self._call_gate = asyncio.Semaphore(1)
        self._cache = _LRU(self.settings.cache_size)

    # ------------------------------------------------------------ загрузка
    def _load_blocking(self) -> Any:
        """Поднять модель (в рабочем потоке). Вызывается под замком."""
        path = self.settings.resolved_model_path()
        if not path:
            raise EngineUnavailable(
                "файл модели (.gguf) на узле не найден — контур работает на "
                "детерминированных эвристиках")
        try:
            from llama_cpp import Llama
        except ImportError as e:
            raise EngineUnavailable(
                "движок llama-cpp-python не установлен (колесо лежит в "
                "backend/wheels)") from e
        kwargs: Dict[str, Any] = dict(
            model_path=path,
            n_ctx=self.settings.n_ctx,
            n_threads=self.settings.n_threads or None,
            seed=self.settings.seed,
            verbose=False,
        )
        # Ускоритель у llama.cpp — это число слоёв, уезжающих на устройство,
        # и оно одинаково для cuda и Metal (mps). Раньше проверялась только
        # cuda: настройка ``device: mps`` стояла, а считалось всё равно на
        # процессоре — то есть параметр был, а эффекта не было.
        layers = self.settings.effective_gpu_layers()
        if layers:
            kwargs["n_gpu_layers"] = layers
        try:
            return Llama(**kwargs)
        except MemoryError as e:
            raise ResourceExhausted(f"не хватило памяти под модель: {e}") from e
        except (ValueError, RuntimeError) as e:
            # Колесо без поддержки ускорителя — обычная ситуация у клиента.
            # Откат на процессор с ЗАПИСЬЮ причины: счёт медленнее, но идёт, а
            # молча проглоченный откат выглядел бы как «ускоритель работает».
            if not layers:
                raise ResourceExhausted(f"модель не поднялась: {e}") from e
            self.device_note = (
                f"ускоритель {self.settings.device} этой сборкой "
                f"llama-cpp-python не поддержан — счёт идёт на процессоре")
            kwargs.pop("n_gpu_layers", None)
            try:
                return Llama(**kwargs)
            except Exception as inner:
                raise ResourceExhausted(
                    f"модель не поднялась и на процессоре: {inner}") from inner
        except OSError as e:
            # самый частый случай на месте: процессор без AVX2 (0xc000001d)
            raise ResourceExhausted(
                f"модель не поднялась (обычно это процессор без AVX2 или "
                f"нехватка памяти): {e}") from e

    def _ensure_loaded(self) -> Any:
        with self._load_lock:
            if self._llm is not None:
                return self._llm
            if self._load_error:
                raise EngineUnavailable(
                    f"модель уже не поднялась ранее и повтор не выполняется: "
                    f"{self._load_error}")
            try:
                self._llm = self._load_blocking()
            except (EngineUnavailable, ResourceExhausted) as e:
                self._load_error = str(e)
                self.metrics.unavailable += 1
                raise
            return self._llm

    @property
    def available(self) -> bool:
        """Есть ли шанс получить ответ (без попытки загрузки).

        Проверяется и файл весов, и наличие движка ``llama_cpp``. Без второй
        проверки узел с моделью, но без движка выбирал бы «настоящий» адаптер,
        и каждый такт симуляции жёг бюджет вызовов на обречённые попытки —
        деградация честная, но платная. Дешевле узнать это один раз здесь.
        """
        if self._llm is not None:
            return True
        if self._load_error:
            return False
        if not self.settings.resolved_model_path():
            return False
        import importlib.util
        return importlib.util.find_spec("llama_cpp") is not None

    # ------------------------------------------------------------ вызов
    def _cache_key(self, system: str, prompt: str, max_tokens: int,
                   temperature: float) -> str:
        blob = json.dumps(
            {"s": system, "p": prompt, "m": max_tokens,
             "t": round(temperature, 3), "seed": self.settings.seed,
             "model": self.settings.resolved_model_path()},
            ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    def _infer_blocking(self, system: str, prompt: str, max_tokens: int,
                        temperature: float) -> str:
        llm = self._ensure_loaded()
        messages = ([{"role": "system", "content": system}] if system else []) \
            + [{"role": "user", "content": prompt}]
        try:
            out = llm.create_chat_completion(
                messages=messages, max_tokens=max_tokens,
                temperature=temperature, top_p=self.settings.top_p)
        except MemoryError as e:
            raise ResourceExhausted(f"память кончилась на инференсе: {e}") from e
        except Exception as e:
            raise InferenceFailed(f"вызов модели сорвался: {type(e).__name__}: {e}") from e
        try:
            text = str(out["choices"][0]["message"]["content"] or "")
            usage = int(out.get("usage", {}).get("completion_tokens", 0))
        except (KeyError, IndexError, TypeError) as e:
            raise InferenceFailed(f"ответ движка не разобран: {e}") from e
        self.metrics.total_output_tokens += usage or max(1, len(text) // 3)
        return text

    async def _call(self, system: str, prompt: str, max_tokens: int,
                    temperature: float) -> str:
        """Один вызов: кэш → поток → тайм-аут → счётчики."""
        key = self._cache_key(system, prompt, max_tokens, temperature)
        hit = self._cache.get(key)
        if hit is not None:
            self.metrics.cached += 1
            return hit

        async with self._call_gate:           # одна генерация за раз
            started = time.monotonic()
            self.metrics.calls += 1
            try:
                text = await asyncio.wait_for(
                    asyncio.to_thread(self._infer_blocking, system, prompt,
                                      max_tokens, temperature),
                    timeout=self.settings.timeout_seconds)
            except asyncio.TimeoutError as e:
                self.metrics.timeouts += 1
                # Поток с инференсом прервать нельзя — он дорабатывает вхолостую.
                # Это осознанная цена: убить llama.cpp посреди генерации можно
                # только вместе с процессом узла.
                raise InferenceTimeout(
                    f"модель не ответила за {self.settings.timeout_seconds:g} с"
                ) from e
            finally:
                spent = time.monotonic() - started
                self.metrics.total_seconds += spent
                self._track_memory()

        self.metrics.ok += 1
        self._cache.put(key, text)
        return text

    def _track_memory(self) -> None:
        """Пиковая память процесса — в счётчики (best effort, только Windows/Linux)."""
        try:
            # POSIX-ветка. mypy проверяет модуль под Windows, где у stdlib-
            # заглушки resource нет ни getrusage, ни RUSAGE_SELF — обращение
            # через getattr держит проверку типов честной на обеих системах,
            # не пряча настоящую ошибку под глобальным ignore.
            import resource
            usage = getattr(resource, "getrusage")(
                getattr(resource, "RUSAGE_SELF"))
            peak = float(usage.ru_maxrss) / 1024.0
        except ImportError:
            try:
                import ctypes
                from ctypes import wintypes

                class _PMC(ctypes.Structure):
                    _fields_ = [("cb", wintypes.DWORD),
                                ("PageFaultCount", wintypes.DWORD),
                                ("PeakWorkingSetSize", ctypes.c_size_t),
                                ("WorkingSetSize", ctypes.c_size_t),
                                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                                ("PagefileUsage", ctypes.c_size_t),
                                ("PeakPagefileUsage", ctypes.c_size_t)]

                pmc = _PMC()
                pmc.cb = ctypes.sizeof(_PMC)
                h = ctypes.windll.kernel32.GetCurrentProcess()
                if ctypes.windll.psapi.GetProcessMemoryInfo(
                        h, ctypes.byref(pmc), pmc.cb):
                    peak = pmc.PeakWorkingSetSize / (1024.0 * 1024.0)
                else:
                    return
            except Exception:
                return
        except Exception:
            return
        if peak > self.metrics.peak_rss_mb:
            self.metrics.peak_rss_mb = round(peak, 1)

    # ------------------------------------------------------------ интерфейс
    async def generate(self, prompt: str, context: Optional[Dict[str, Any]] = None,
                       max_tokens: int = 512) -> str:
        """См. :meth:`BaseLLMEngine.generate`."""
        ctx = context or {}
        return await self._call(
            system=str(ctx.get("system", "")),
            prompt=prompt,
            max_tokens=min(max_tokens, self.settings.max_tokens),
            temperature=float(ctx.get("temperature", self.settings.temperature)))

    async def generate_structured(self, prompt: str, schema: Type[T],
                                  context: Optional[Dict[str, Any]] = None,
                                  max_tokens: int = 512) -> T:
        """См. :meth:`BaseLLMEngine.generate_structured`.

        Схема уходит модели прямо в системное сообщение (JSON Schema), ответ
        разбирается снисходительно (:func:`extract_json`) и проверяется строго
        (pydantic). Не сошлось — ОДИН повтор, в котором модель видит свой же
        сырой ответ и текст ошибки. Маленькая модель ошибается в формате часто
        и чинится с первого замечания; второй повтор уже дороже, чем честный
        отказ.
        """
        ctx = dict(context or {})
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        base_system = str(ctx.get("system", "")).strip()
        ctx["system"] = (base_system + "\n\n" if base_system else "") + (
            "Отвечай ТОЛЬКО объектом JSON по этой схеме, без пояснений вокруг:\n"
            + schema_json)

        rounds = 1 + (SELF_CORRECTION_ROUNDS
                      if self.settings.enable_self_correction else 0)
        last_error, last_raw = "", ""
        body = prompt
        for attempt in range(rounds):
            if attempt > 0:
                self.metrics.self_corrections += 1
                body = (prompt +
                        "\n\nПРОШЛЫЙ ОТВЕТ НЕ ПРИНЯТ.\nОтвет был:\n" +
                        last_raw[:1500] +
                        "\nОшибка проверки:\n" + last_error[:800] +
                        "\nВерни ИСПРАВЛЕННЫЙ объект JSON по схеме и ничего "
                        "кроме него.")
            raw = await self._call(ctx["system"], body,
                                   min(max_tokens, self.settings.max_tokens),
                                   float(ctx.get("temperature",
                                                 self.settings.temperature)))
            data = extract_json(raw)
            if not data:
                last_error, last_raw = "в ответе нет объекта JSON", raw
                self.metrics.schema_failures += 1
                continue
            try:
                return schema.model_validate(data)
            except ValidationError as e:
                self.metrics.schema_failures += 1
                last_error, last_raw = str(e), raw
        raise SchemaViolation(last_error or "ответ не разобран", raw=last_raw)


# ==========================================================================
# Детерминированный запас
# ==========================================================================
class DeterministicFallback(BaseLLMEngine):
    """Ветка «модели нет»: та же сигнатура, ноль интеллекта, полная честность.

    Нужна, чтобы оркестратор был написан ОДИН раз: он всегда говорит с
    :class:`BaseLLMEngine`, а кто на другом конце — Qwen или заглушка —
    решается доступностью модели на узле. Заглушка не притворяется умной:
    свободная генерация недоступна, а структурные ответы собираются кодом по
    правилам и помечены нулевой уверенностью.
    """

    def __init__(self) -> None:
        self.metrics = EngineMetrics()

    async def generate(self, prompt: str, context: Optional[Dict[str, Any]] = None,
                       max_tokens: int = 512) -> str:
        """Свободной генерации без модели не бывает — и врать тут нельзя."""
        raise EngineUnavailable("узел работает без локальной модели")

    async def generate_structured(self, prompt: str, schema: Type[T],
                                  context: Optional[Dict[str, Any]] = None,
                                  max_tokens: int = 512) -> T:
        """Минимальный честный экземпляр схемы, если она это позволяет."""
        try:
            instance = schema.model_validate(
                _deterministic_defaults(schema, context or {}))
        except ValidationError as e:
            raise EngineUnavailable(
                f"без модели схему {schema.__name__} заполнить нечем") from e
        return instance


def _deterministic_defaults(schema: Type[BaseModel],
                            context: Dict[str, Any]) -> Dict[str, Any]:
    """Заполнение схем без модели — по именам полей, из контекста движка."""
    from .schemas import CausalChainDraft, HeuristicSet, StructuredExtract
    if schema is CausalChainDraft:
        deviation = float(context.get("deviation", 0.0))
        direction = "выше прогноза" if deviation > 0 else "ниже прогноза"
        return {
            "cause": (f"Отклонение {direction} на {abs(deviation) * 100:.1f}%. "
                      f"Причина не установлена: узел работает без локальной "
                      f"модели, разбор причин выполняет аналитик."),
            "mechanism": "неизвестно",
            "confidence": 0.0,
            "uncertainty_note": "детерминированная ветка: модель недоступна",
        }
    if schema is HeuristicSet:
        return {"proposals": [],
                "note": "гипотезы не порождались: узел без модели"}
    if schema is StructuredExtract:
        return {"entities": [], "unresolved": [],
                "note": "текст не разбирался: узел без модели"}
    return {}


def make_engine(settings: Optional[LLMSettings] = None) -> BaseLLMEngine:
    """Собрать движок узла. Единственная точка выбора бэкенда.

    Порядок: что настроено (``backend``), затем что на узле реально ЕСТЬ.
    ``auto`` предпочитает GGUF — это путь поставки, он работает на голом
    процессоре и не тянет ни torch, ни accelerate. ``transformers`` берётся,
    когда файла весов нет, а имя HuggingFace задано.

    Args:
        settings: настройки узла; ``None`` — прочитать штатно.

    Returns:
        Готовый движок. На узле без модели — :class:`DeterministicFallback`
        (при ``fail_open``), иначе адаптер, который честно поднимет
        :class:`~atlas.core.llm.errors.EngineUnavailable` на первом вызове.
    """
    s = settings or load_settings()
    chosen = s.resolved_backend()

    if chosen == "transformers":
        from .transformers_engine import TransformersQwenEngine
        hf: BaseLLMEngine = TransformersQwenEngine(s)
        if hf.available:
            return hf
        return DeterministicFallback() if s.fail_open else hf

    if chosen == "gguf":
        engine = LocalQwenEngine(s)
        if engine.available:
            return engine

    # ничего не настроено или настроенное недоступно
    if s.fail_open:
        return DeterministicFallback()
    return LocalQwenEngine(s)   # первый вызов честно скажет, чего не хватает


__all__ = ["BaseLLMEngine", "LocalQwenEngine", "DeterministicFallback",
           "make_engine", "extract_json", "SELF_CORRECTION_ROUNDS"]
