# -*- coding: utf-8 -*-
"""Второй адаптер модели: веса HuggingFace с квантованием 4/8 бит.

Зачем он рядом с llama.cpp. Путь поставки — GGUF: один файл, голый процессор,
никаких зависимостей. Он покрывает клиентскую установку целиком. Но два случая
он не покрывает:

* **видеокарта.** На узле с cuda ``transformers`` + bitsandbytes дают выигрыш,
  ради которого видеокарту и ставили;
* **модель, которой нет в GGUF.** Своя дообученная или свежая — ждать конверсии
  значит не работать.

Устройство ровно то же, что у :class:`~atlas.core.llm.engine.LocalQwenEngine`:
общий интерфейс :class:`~atlas.core.llm.engine.BaseLLMEngine`, тот же LRU-кэш,
тот же контроль схемы с одним самоисправлением, те же исключения и тот же
принцип «недоступно — не поломка». Отличается только загрузка и сам вызов.

Квантование по умолчанию четырёхбитное: модель 3B занимает около двух гигабайт
вместо шести, и на машине с 8 ГБ это разница между «работает» и «не влезло».
``bitsandbytes`` на узле может отсутствовать — тогда квантование отключается с
записью причины, а не с падением.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any, Dict, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from .config import LLMSettings, load_settings
from .engine import SELF_CORRECTION_ROUNDS, BaseLLMEngine, _LRU, extract_json
from .errors import (EngineUnavailable, InferenceFailed, InferenceTimeout,
                     ResourceExhausted, SchemaViolation)
from .schemas import EngineMetrics

T = TypeVar("T", bound=BaseModel)


class TransformersQwenEngine(BaseLLMEngine):
    """Адаптер весов HuggingFace с квантованием.

    Args:
        settings: настройки узла; ``None`` — прочитать штатно.

    Attributes:
        metrics: счётчики узла — те же, что у GGUF-адаптера, чтобы мониторинг
            не различал бэкенды.
        device_note: почему устройство или квантование оказались не теми, что
            просили. Пусто — вопросов нет.

    Example:
        >>> e = TransformersQwenEngine()
        >>> e.available          # без весов и без transformers — False
        False
    """

    def __init__(self, settings: Optional[LLMSettings] = None) -> None:
        self.settings: LLMSettings = settings or load_settings()
        self.metrics = EngineMetrics()
        self.device_note: str = ""
        self._model: Any = None
        self._tokenizer: Any = None
        self._load_error: str = ""
        self._load_lock = threading.Lock()
        self._call_gate = asyncio.Semaphore(1)
        self._cache = _LRU(self.settings.cache_size)

    # ------------------------------------------------------------ загрузка
    def _quantization_config(self) -> Any:
        """Собрать конфиг квантования. ``None`` — считать в полной точности."""
        if self.settings.quantization == "none":
            return None
        try:
            from transformers import BitsAndBytesConfig
            import bitsandbytes  # noqa: F401  (проверка наличия ядра)
        except ImportError:
            # Квантование недоступно — это не отказ работать, а вчетверо
            # больше памяти. Сказать об этом обязательно: иначе «не влезло»
            # выглядит как поломка модели.
            self.device_note = ("bitsandbytes не установлен — веса грузятся "
                                "без квантования, памяти нужно вчетверо больше")
            return None
        if self.settings.quantization == "8bit":
            return BitsAndBytesConfig(load_in_8bit=True)
        return BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True)

    def _load_blocking(self) -> Any:
        """Поднять веса. Тяжёлая операция, выполняется под замком, один раз."""
        name = self.settings.hf_model
        if not name:
            raise EngineUnavailable(
                "веса HuggingFace не заданы (hf_model) — бэкенд transformers "
                "поднимать нечем")
        try:
            from transformers import AutoModelForCausalLM, AutoTokenizer
        except ImportError as e:
            raise EngineUnavailable(
                "пакет transformers не установлен на узле") from e

        device_map: Any = "auto" if self.settings.device != "cpu" else "cpu"
        kwargs: Dict[str, Any] = {"device_map": device_map}
        quant = self._quantization_config()
        if quant is not None:
            kwargs["quantization_config"] = quant
        try:
            tok = AutoTokenizer.from_pretrained(name)
            model = AutoModelForCausalLM.from_pretrained(name, **kwargs)
        except (MemoryError, OSError) as e:
            raise ResourceExhausted(
                f"веса {name} не поднялись (память или отсутствие файлов): {e}"
            ) from e
        except Exception as e:                       # torch/accelerate/bnb
            raise ResourceExhausted(f"веса {name} не поднялись: {e}") from e
        self._tokenizer = tok
        return model

    def _ensure_loaded(self) -> Any:
        """Вернуть поднятую модель. Провал загрузки запоминается навсегда."""
        with self._load_lock:
            if self._model is not None:
                return self._model
            if self._load_error:
                raise EngineUnavailable(
                    f"веса уже не поднялись ранее, повтор не выполняется: "
                    f"{self._load_error}")
            try:
                self._model = self._load_blocking()
            except (EngineUnavailable, ResourceExhausted) as e:
                self._load_error = str(e)
                self.metrics.unavailable += 1
                raise
            return self._model

    @property
    def available(self) -> bool:
        """Есть ли шанс получить ответ, без попытки загрузки."""
        if self._model is not None:
            return True
        if self._load_error or not self.settings.hf_model:
            return False
        import importlib.util
        return importlib.util.find_spec("transformers") is not None

    # ------------------------------------------------------------ вызов
    def _cache_key(self, system: str, prompt: str, max_tokens: int,
                   temperature: float) -> str:
        import hashlib
        blob = json.dumps({"s": system, "p": prompt, "m": max_tokens,
                           "t": round(temperature, 3),
                           "seed": self.settings.seed,
                           "model": self.settings.hf_model},
                          ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    def _infer_blocking(self, system: str, prompt: str, max_tokens: int,
                        temperature: float) -> str:
        """Один синхронный вызов. Зовётся из рабочего потока."""
        model = self._ensure_loaded()
        tok = self._tokenizer
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": prompt}]
        try:
            text = tok.apply_chat_template(messages, tokenize=False,
                                           add_generation_prompt=True)
        except Exception:
            text = (system + "\n\n" if system else "") + prompt
        try:
            inputs = tok(text, return_tensors="pt").to(model.device)
            out = model.generate(
                **inputs, max_new_tokens=max_tokens,
                do_sample=temperature > 0.0,
                temperature=max(temperature, 1e-5),
                top_p=self.settings.top_p,
                pad_token_id=getattr(tok, "eos_token_id", None))
            gen = out[0][inputs["input_ids"].shape[-1]:]
            return str(tok.decode(gen, skip_special_tokens=True))
        except MemoryError as e:
            raise ResourceExhausted(f"не хватило памяти на генерацию: {e}") from e
        except Exception as e:
            raise InferenceFailed(f"генерация сорвалась: {e}") from e

    async def _call(self, system: str, prompt: str, max_tokens: int,
                    temperature: float) -> str:
        """Асинхронная обёртка: тяжёлый счёт уходит в поток, цикл свободен."""
        key = self._cache_key(system, prompt, max_tokens, temperature)
        hit = self._cache.get(key)
        if hit is not None:
            self.metrics.cached += 1
            return hit

        async with self._call_gate:
            started = time.monotonic()
            self.metrics.calls += 1
            try:
                text = await asyncio.wait_for(
                    asyncio.to_thread(self._infer_blocking, system, prompt,
                                      max_tokens, temperature),
                    timeout=self.settings.timeout_seconds)
            except asyncio.TimeoutError as e:
                self.metrics.timeouts += 1
                raise InferenceTimeout(
                    f"модель не уложилась в {self.settings.timeout_seconds} с"
                ) from e
            finally:
                self.metrics.total_seconds += time.monotonic() - started
        self.metrics.ok += 1
        self.metrics.total_output_tokens += max(1, len(text) // 3)
        self._cache.put(key, text)
        return text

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

        Логика самоисправления та же, что у GGUF-адаптера: схема уходит в
        системное сообщение, ответ разбирается снисходительно и проверяется
        строго, при несовпадении — один повтор с показом собственной ошибки.
        """
        ctx = dict(context or {})
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        base_system = str(ctx.get("system", "")).strip()
        ctx["system"] = (base_system + "\n\n" if base_system else "") + (
            "Отвечай ТОЛЬКО объектом JSON по этой схеме, без пояснений вокруг:\n"
            + schema_json)

        rounds = 1 + (SELF_CORRECTION_ROUNDS
                      if self.settings.enable_self_correction else 0)
        last_error, last_raw, body = "", "", prompt
        for attempt in range(rounds):
            if attempt > 0:
                self.metrics.self_corrections += 1
                body = (prompt + "\n\nПРОШЛЫЙ ОТВЕТ НЕ ПРИНЯТ.\nОтвет был:\n"
                        + last_raw[:1500] + "\nОшибка проверки:\n"
                        + last_error[:800])
            raw = await self.generate(body, ctx, max_tokens)
            last_raw = raw
            data = extract_json(raw)
            if not data:
                last_error = "в ответе нет объекта JSON"
                self.metrics.schema_failures += 1
                continue
            try:
                return schema(**data)
            except ValidationError as e:
                last_error = str(e)
                self.metrics.schema_failures += 1
        raise SchemaViolation(last_error or "схема не сошлась", last_raw)

    async def close(self) -> None:
        """Отпустить веса. Идемпотентно."""
        with self._load_lock:
            self._model = None
            self._tokenizer = None


__all__ = ["TransformersQwenEngine"]
