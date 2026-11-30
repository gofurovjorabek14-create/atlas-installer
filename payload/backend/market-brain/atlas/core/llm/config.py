# -*- coding: utf-8 -*-
"""Настройка контура: файл, переменные окружения, разумные умолчания.

Порядок разрешения жёсткий и объявлен: **аргумент кода → переменная окружения
→ файл → умолчание**. Настройка, которую можно задать в четырёх местах без
объявленного приоритета, рано или поздно задаётся в двух — и узел работает не
на том, на чём думает администратор.

Файл читается в YAML, если есть PyYAML, и в JSON всегда. Оба формата
поддержаны намеренно: YAML удобнее человеку, JSON не требует ничего сверх
стандартной библиотеки, а закрытый контур — не то место, где стоит зависеть от
пакета ради двоеточия.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import ConfigError

#: имя файла настройки по умолчанию
DEFAULT_FILENAME = "config.yaml"

#: префикс переменных окружения
ENV_PREFIX = "ATLAS_LLM_"


class LLMSettings(BaseModel):
    """Настройки локальной модели узла.

    Attributes:
        model_path: путь к файлу весов ``.gguf``. Пусто — искать там же, где
            ищет остальная платформа (поставка, каталог данных, ``IKI_MODEL_DIR``).
        n_ctx: контекстное окно. Меньше 4096 не допускается: в это окно кладётся
            состояние агента, схема ответа и отчёт об ошибке при самоисправлении.
        max_tokens: потолок ответа на один вызов.
        temperature: разброс. Для извлечения причин нужен низкий, для генерации
            гипотез — высокий, поэтому вызывающий может его переопределить.
        backend: чем считать. ``gguf`` — llama.cpp по файлу весов (основной
            путь поставки, работает на голом процессоре). ``transformers`` —
            веса HuggingFace с квантованием 4/8 бит: нужен для видеокарты и
            для моделей, которых нет в GGUF. ``auto`` берёт gguf, если файл
            весов найден, иначе transformers, если задан ``hf_model``.
        hf_model: имя или путь весов HuggingFace для бэкенда ``transformers``.
        quantization: разрядность для ``transformers``: ``4bit`` | ``8bit`` |
            ``none``. Четыре бита — это около двух гигабайт на модель 3B
            вместо шести; на слабой машине это разница между «работает» и
            «не влезло».
        device: где считать: ``cpu`` | ``cuda`` | ``mps``. Для gguf это число
            слоёв, уезжающих на ускоритель (``gpu_layers``), для transformers —
            ``device_map``. Указать ускоритель, которого на машине нет, не
            опасно: движок откатывается на процессор и записывает это в
            ``device_note``, а не падает у клиента.
        gpu_layers: сколько слоёв gguf отдать ускорителю. ``-1`` — все (так
            и надо для cuda/mps), ``0`` — считать на процессоре.
        timeout_seconds: сколько ждать один ответ.
        max_calls_per_step: сколько раз за один такт симуляции разрешено звать
            модель. Предел обязателен: без него цикл на тысяче агентов
            превращает секунды в часы.
        cache_size: размер LRU-кэша ответов по состоянию.
        enable_self_correction: разрешён ли один повтор с отчётом об ошибке.
        fail_open: продолжать ли работу узла, когда модель недоступна. По
            умолчанию — да: детерминированные движки считают и без неё.
    """

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    model_path: str = ""
    n_ctx: int = Field(default=4096, ge=4096, le=131072)
    max_tokens: int = Field(default=512, ge=32, le=8192)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, ge=0.0, le=1.0)
    seed: int = Field(default=0)
    n_threads: int = Field(default=0, ge=0, le=256)
    backend: Literal["auto", "gguf", "transformers"] = "auto"
    hf_model: str = ""
    quantization: Literal["4bit", "8bit", "none"] = "4bit"
    device: Literal["cpu", "cuda", "mps"] = "cpu"
    gpu_layers: int = Field(default=-1, ge=-1, le=1024)
    timeout_seconds: float = Field(default=60.0, gt=0.0, le=900.0)
    max_calls_per_step: int = Field(default=2, ge=0, le=32)
    cache_size: int = Field(default=512, ge=0, le=65536)
    enable_self_correction: bool = True
    fail_open: bool = True
    node_id: str = Field(default="", max_length=128)

    @field_validator("model_path")
    @classmethod
    def _expand(cls, v: str) -> str:
        return os.path.expandvars(os.path.expanduser(v.strip())) if v else ""

    def resolved_model_path(self) -> str:
        """Найти файл весов. Пусто — модели на узле нет.

        Сначала явно заданный путь, потом общий для платформы поиск
        (``iki.hypotheses.runtime``): установщик кладёт модель туда, и
        дублировать эту логику здесь означало бы, что однажды они разойдутся.
        """
        if self.model_path and Path(self.model_path).is_file():
            return self.model_path
        try:
            from iki.hypotheses import runtime
            return runtime.find_model_file()
        except Exception:
            return ""

    def resolved_backend(self) -> str:
        """Какой бэкенд реально будет поднят: ``gguf`` | ``transformers`` | ``""``.

        ``auto`` выбирает по тому, что на узле ЕСТЬ, а не по тому, что задано:
        файл весов ``.gguf`` — путь поставки и главный; иначе ``transformers``,
        если названы веса HuggingFace. Пусто — поднимать нечего.

        Returns:
            Имя бэкенда либо пустую строку.
        """
        if self.backend == "gguf":
            return "gguf" if self.resolved_model_path() else ""
        if self.backend == "transformers":
            return "transformers" if self.hf_model else ""
        if self.resolved_model_path():
            return "gguf"
        return "transformers" if self.hf_model else ""

    def effective_gpu_layers(self) -> int:
        """Сколько слоёв gguf отдать ускорителю с учётом устройства.

        На ``cpu`` — ноль, что бы ни стояло в ``gpu_layers``: иначе настройка,
        оставшаяся от другой машины, тихо уводила бы счёт на несуществующий
        ускоритель и падала при загрузке.
        """
        return 0 if self.device == "cpu" else self.gpu_layers


def _from_env() -> Dict[str, Any]:
    """Собрать переопределения из ``ATLAS_LLM_*``."""
    out: Dict[str, Any] = {}
    for field in LLMSettings.model_fields:
        raw = os.environ.get(ENV_PREFIX + field.upper())
        if raw is None:
            continue
        out[field] = raw
    return out


def _read_file(path: Path) -> Dict[str, Any]:
    """Прочитать YAML или JSON. Формат определяется по расширению."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"не читается файл настройки {path}: {e}") from e
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as e:
            raise ConfigError(
                f"{path} в формате YAML, но PyYAML не установлен. Положите "
                f"настройку в .json либо поставьте pyyaml из backend/wheels"
            ) from e
        data = yaml.safe_load(text) or {}
    else:
        try:
            data = json.loads(text or "{}")
        except json.JSONDecodeError as e:
            raise ConfigError(f"{path}: не разбирается как JSON: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: ожидался словарь настроек")
    return data


def load_settings(path: Optional[Path] = None, **overrides: Any) -> LLMSettings:
    """Собрать настройки узла.

    Args:
        path: файл настройки. ``None`` — искать ``config.yaml`` рядом с этим
            модулем, затем ``config.json`` там же; нет ни того ни другого —
            работать на умолчаниях.
        **overrides: переопределения из кода. Имеют высший приоритет.

    Returns:
        Проверенные настройки.

    Raises:
        ConfigError: файл не читается, не разбирается или значения
            противоречивы.

    Example:
        >>> s = load_settings(temperature=0.0)
        >>> s.n_ctx >= 4096
        True
    """
    data: Dict[str, Any] = {}

    here = Path(__file__).resolve().parent
    candidates = [path] if path is not None else [here / DEFAULT_FILENAME,
                                                  here / "config.json"]
    for c in candidates:
        if c is not None and Path(c).is_file():
            data.update(_read_file(Path(c)))
            break

    data.update(_from_env())
    data.update({k: v for k, v in overrides.items() if v is not None})

    try:
        return LLMSettings(**data)
    except Exception as e:                      # ValidationError и всё прочее
        raise ConfigError(f"настройки узла противоречивы: {e}") from e


__all__ = ["LLMSettings", "load_settings", "DEFAULT_FILENAME", "ENV_PREFIX"]
