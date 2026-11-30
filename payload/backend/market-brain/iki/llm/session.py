# -*- coding: utf-8 -*-
"""Один разговор с локальной моделью на весь прогон: бюджет, кэш, протокол.

Зачем отдельный слой. Модель 3B на процессоре отвечает секундами, а сквозной
контур зовёт её шесть раз за прогон: разобрать вопрос, собрать агентов,
предложить формулы, прочитать результат, оценить прогноз, сформулировать урок.
Наивная реализация («каждый этап сам открывает модель») даёт три беды сразу:
модель грузится по нескольку раз, ответ приходит через минуты, а один
подвисший этап уносит весь разбор.

Здесь это закрыто тремя вещами.

**Бюджет.** У прогона есть потолок вызовов, выходных токенов и секунд. Кончился
— контур не падает, а честно доделывает работу без модели и говорит об этом.
Потолок нужен именно потому, что модель локальная: платить деньгами не за что,
а вот временем клиента — очень даже.

**Кэш.** Ответ запоминается по хэшу запроса, в памяти и на диске. Повторный
показ того же разбора обязан быть мгновенным: клиент возвращается к вопросу
чаще, чем задаёт новый.

**Протокол.** Модель просят вернуть JSON и разбирают его снисходительно (она
оборачивает ответ пояснениями, хотя её просили не делать этого). Не разобралось
— один повтор с ОТЧЁТОМ ОБ ОШИБКЕ в запросе. Это тот же приём, что в арене
формул: маленькая модель ошибается часто, но исправляется с первого замечания.

Граница приватности та же, что везде в платформе: разговор идёт только с этой
машиной. Сетевой отправитель проверяет адрес (``iki.hypotheses._post``), а
основной путь — вообще без сети: модель поднимается в этом же процессе из файла
``.gguf``.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

#: сколько символов запроса приходится на токен. Для кириллицы у Qwen выходит
#: около трёх; точность тут не нужна — нужен потолок, который нельзя молча
#: перешагнуть.
_CHARS_PER_TOKEN = 3.0

#: сколько ждать один ответ. Больше минуты на процессоре — значит машина не
#: тянет, и честнее доделать без модели, чем держать человека перед пустым
#: экраном.
CALL_TIMEOUT = 60.0

#: потолок длины запроса. Окно модели 4096 токенов; всё, что не влезает,
#: обрезается ЗДЕСЬ и явно, а не молча теряется в движке.
MAX_PROMPT_CHARS = 7000


@dataclass
class Budget:
    """Потолок прогона. Кончился — работаем без модели, а не падаем."""

    max_calls: int = 12
    max_output_tokens: int = 6000
    max_seconds: float = 180.0

    calls: int = 0
    output_tokens: int = 0
    seconds: float = 0.0

    def left(self) -> Dict[str, float]:
        return {"calls": self.max_calls - self.calls,
                "tokens": self.max_output_tokens - self.output_tokens,
                "seconds": round(self.max_seconds - self.seconds, 2)}

    def exhausted(self) -> str:
        """Что именно кончилось. Пусто — ещё можно спрашивать."""
        if self.calls >= self.max_calls:
            return "исчерпан лимит обращений к модели"
        if self.output_tokens >= self.max_output_tokens:
            return "исчерпан лимит ответа модели"
        if self.seconds >= self.max_seconds:
            return "исчерпано время, отведённое модели"
        return ""

    def charge(self, tokens: int, seconds: float) -> None:
        self.calls += 1
        self.output_tokens += max(0, int(tokens))
        self.seconds += max(0.0, float(seconds))


@dataclass
class Turn:
    """Строка журнала: кто, когда, сколько и чем кончилось."""

    stage: str
    ok: bool = False
    cached: bool = False
    tokens: int = 0
    seconds: float = 0.0
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"stage": self.stage, "ok": self.ok, "cached": self.cached,
                "tokens": self.tokens, "seconds": round(self.seconds, 2),
                "note": self.note}


@dataclass
class Answer:
    """Ответ модели. Никогда не исключение: контур обязан пережить отказ."""

    ok: bool = False
    text: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    note: str = ""
    cached: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "note": self.note, "cached": self.cached,
                "by": "локальная языковая модель"}


def _estimate_tokens(text: str) -> int:
    return int(len(text or "") / _CHARS_PER_TOKEN) + 1


def clip(text: str, limit: int = MAX_PROMPT_CHARS) -> str:
    """Обрезать контекст ЯВНО, с пометкой.

    Молчаливая обрезка — худший вариант: модель получает половину таблицы,
    отвечает уверенно и ошибается, а в журнале это выглядит как её глупость.
    """
    s = str(text or "")
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n… (обрезано, показано {limit} из {len(s)} знаков)"


def digest(value: Any, *, places: int = 4, limit: int = 12) -> Any:
    """Компактный слепок данных для передачи в модель.

    Числа округляются, длинные ряды сворачиваются до концов и статистики. Это
    не косметика: каждый лишний знак — это токен, а токен на процессоре стоит
    миллисекунды. Ряд из тысячи точек модели не нужен — ей нужна форма.
    """
    if isinstance(value, float):
        return round(value, places)
    if isinstance(value, dict):
        return {k: digest(v, places=places, limit=limit)
                for k, v in list(value.items())[:40]}
    if isinstance(value, (list, tuple)):
        nums = [v for v in value if isinstance(v, (int, float))]
        if len(value) > limit and len(nums) == len(value) and nums:
            head = [round(float(v), places) for v in nums[:3]]
            tail = [round(float(v), places) for v in nums[-3:]]
            return {"n": len(nums), "начало": head, "конец": tail,
                    "мин": round(min(nums), places),
                    "макс": round(max(nums), places),
                    "среднее": round(sum(nums) / len(nums), places)}
        return [digest(v, places=places, limit=limit) for v in value[:limit]]
    return value


def extract_json(text: str) -> Dict[str, Any]:
    """Достать объект из ответа модели.

    Модель оборачивает JSON пояснениями и ```-блоками, хотя её просили не
    делать этого. Терять из-за этого весь ответ незачем: берём первую фигурную
    скобку и последнюю.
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


class LocalSession:
    """Единственный вход к локальной модели на весь прогон.

    Модель поднимается один раз (``iki.hypotheses.runtime``) и живёт до конца
    процесса; сессия добавляет к ней бюджет, кэш и журнал. Нет модели — сессия
    не ошибка: :attr:`available` равно ``False``, и вызывающий обязан уметь
    работать без неё.
    """

    def __init__(self, *, send: Optional[Callable] = None, endpoint: str = "",
                 budget: Optional[Budget] = None, temperature: float = 0.4,
                 seed: int = 0, cache_dir: Optional[Path] = None,
                 use_disk_cache: bool = True):
        self.budget = budget or Budget()
        self.temperature = float(temperature)
        self.seed = int(seed)
        self.turns: List[Turn] = []
        self._mem: Dict[str, str] = {}
        self._use_disk = bool(use_disk_cache)
        self._cache_dir = cache_dir
        self._send = send
        self._endpoint = endpoint
        self._probed = send is not None or bool(endpoint)
        self._why_absent = ""
        self._tag = ""

    # ------------------------------------------------------------ модель
    def _resolve(self) -> None:
        """Найти, чем говорить: файл в поставке либо свой локальный сервер."""
        if self._probed:
            return
        self._probed = True
        try:
            from ..hypotheses import runtime
            self._send = runtime.in_process_sender()
            if self._send is None:
                from ..hypotheses import find_endpoint
                self._endpoint = find_endpoint()
                self._why_absent = (runtime.last_error()
                                    or "файл модели не найден")
        except Exception as e:                      # движка нет — не поломка
            self._send, self._endpoint = None, ""
            self._why_absent = f"{type(e).__name__}: {e}"

    @property
    def available(self) -> bool:
        """Есть ли чем спрашивать. Отсутствие модели — обычное состояние."""
        self._resolve()
        return self._send is not None or bool(self._endpoint)

    def why_absent(self) -> str:
        self._resolve()
        return self._why_absent

    # ------------------------------------------------------------- кэш
    def _model_tag(self) -> str:
        """Чем именно отвечали. Входит в ключ кэша — иначе после замены файла
        модели платформа продолжала бы отдавать ответы ПРЕДЫДУЩЕЙ, и заметить
        это было бы нечем: ответы правдоподобные, просто чужие."""
        if self._tag:
            return self._tag
        try:
            from ..hypotheses import runtime
            path = runtime.find_model_file()
            self._tag = Path(path).name if path else (self._endpoint or "нет")
        except Exception:
            self._tag = self._endpoint or "нет"
        return self._tag

    def _key(self, system: str, user: str, temperature: float,
             max_tokens: int) -> str:
        blob = json.dumps({"s": system, "u": user, "t": round(temperature, 3),
                           "m": max_tokens, "seed": self.seed,
                           "model": self._model_tag()},
                          ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    def _cache_path(self, key: str) -> Optional[Path]:
        if not self._use_disk:
            return None
        try:
            d = self._cache_dir
            if d is None:
                from .. import config
                d = config.llm_cache_dir()
            d = Path(d)
            d.mkdir(parents=True, exist_ok=True)
            return d / f"{key}.txt"
        except OSError:
            return None

    def _cached(self, key: str) -> str:
        if key in self._mem:
            return self._mem[key]
        p = self._cache_path(key)
        if p is not None and p.exists():
            try:
                text = p.read_text(encoding="utf-8")
                self._mem[key] = text
                return text
            except OSError:
                return ""
        return ""

    def _remember(self, key: str, text: str) -> None:
        self._mem[key] = text
        p = self._cache_path(key)
        if p is None:
            return
        try:
            p.write_text(text, encoding="utf-8")
        except OSError:
            pass                                    # кэш — удобство, не данные

    # ------------------------------------------------------------ запрос
    def ask(self, stage: str, system: str, user: str, *, max_tokens: int = 500,
            temperature: Optional[float] = None) -> Answer:
        """Спросить модель. Ошибка возвращается ответом, а не исключением."""
        temp = self.temperature if temperature is None else float(temperature)
        user = clip(user)
        key = self._key(system, user, temp, max_tokens)

        hit = self._cached(key)
        if hit:
            self.turns.append(Turn(stage, ok=True, cached=True,
                                   note="ответ взят из кэша"))
            return Answer(ok=True, text=hit, cached=True,
                          note="ответ взят из кэша")

        why = self.budget.exhausted()
        if why:
            self.turns.append(Turn(stage, ok=False, note=why))
            return Answer(note=why)

        self._resolve()
        if self._send is None and not self._endpoint:
            note = f"локальная модель недоступна: {self._why_absent}"
            self.turns.append(Turn(stage, ok=False, note=note))
            return Answer(note=note)

        payload = {
            "model": "local",
            "temperature": temp,
            "max_tokens": int(max_tokens),
            "seed": self.seed,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        url = self._endpoint or "http://127.0.0.1:0/v1/chat/completions"
        started = time.time()
        try:
            if self._send is not None:
                data = self._send(url, payload, CALL_TIMEOUT)
            else:
                from ..hypotheses import _post
                data = _post(url, payload, CALL_TIMEOUT)
        except Exception as e:                      # срыв модели ≠ срыв разбора
            spent = time.time() - started
            self.budget.charge(0, spent)
            note = f"модель не ответила: {type(e).__name__}"
            self.turns.append(Turn(stage, ok=False, seconds=spent, note=note))
            return Answer(note=note)
        spent = time.time() - started

        text = ""
        try:
            text = str(data["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError):
            text = ""
        used = 0
        try:
            used = int((data or {}).get("usage", {}).get("completion_tokens", 0))
        except (AttributeError, TypeError, ValueError):
            used = 0
        used = used or _estimate_tokens(text)
        self.budget.charge(used, spent)

        if not text.strip():
            note = "модель вернула пустой ответ"
            self.turns.append(Turn(stage, ok=False, tokens=used,
                                   seconds=spent, note=note))
            return Answer(note=note)

        self._remember(key, text)
        self.turns.append(Turn(stage, ok=True, tokens=used, seconds=spent))
        return Answer(ok=True, text=text)

    def ask_json(self, stage: str, system: str, user: str, *,
                 max_tokens: int = 500, temperature: Optional[float] = None,
                 retries: int = 1) -> Answer:
        """То же, но с разбором JSON и одним повтором с отчётом об ошибке.

        Маленькая модель ошибается в формате часто и исправляется с первого
        замечания. Один повтор окупается; три — уже дороже, чем доделать без
        модели.
        """
        note_back = ""
        for attempt in range(max(1, retries + 1)):
            body = user if not note_back else (
                user + "\n\nПРОШЛАЯ ПОПЫТКА НЕ ПРИНЯТА: " + note_back +
                "\nВерни ТОЛЬКО объект JSON, без пояснений вокруг.")
            got = self.ask(stage if attempt == 0 else f"{stage}:повтор",
                           system, body, max_tokens=max_tokens,
                           temperature=temperature)
            if not got.ok:
                return got
            data = extract_json(got.text)
            if data:
                got.data = data
                return got
            note_back = "ответ не разобран как JSON"
            if self.budget.exhausted():
                break
        return Answer(note="модель не вернула разбираемый JSON")

    # ------------------------------------------------------------ журнал
    def journal(self) -> List[Dict[str, Any]]:
        return [t.to_dict() for t in self.turns]

    def spent(self) -> Dict[str, Any]:
        return {"calls": self.budget.calls,
                "tokens": self.budget.output_tokens,
                "seconds": round(self.budget.seconds, 2),
                "cached": sum(1 for t in self.turns if t.cached),
                "left": self.budget.left()}


__all__ = ["Budget", "Turn", "Answer", "LocalSession", "clip", "digest",
           "extract_json", "CALL_TIMEOUT", "MAX_PROMPT_CHARS"]
