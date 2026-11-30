# -*- coding: utf-8 -*-
"""Выученные заготовки планов — то, чем платформа обходится без модели.

Здесь измеряется главное обещание всей конструкции: языковая модель —
временная мера. Каждый удачный прогон оставляет заготовку: по каким словам
вопроса какой мир собирался и чем это кончилось. В следующий раз похожий вопрос
собирается из заготовки — мгновенно, без секунд на размышление модели.

Заготовка живёт по тем же правилам, что и формула: приходит кандидатом, растёт
только за счёт подтверждённых прогонов и снимается, когда начинает промахиваться.
Иначе первая же удача закрепилась бы навсегда, и платформа уверенно повторяла бы
одну и ту же ошибку.

Совпадение считается по словам, а не по смыслу: у слова берутся первые пять
букв, и этого хватает, чтобы «выдача падает» встретилось с «падение выдачи».
Никакой хитрости тут не нужно — а вот ошибиться хитрым сопоставлением и собрать
не тот мир очень легко, и это не будет видно ни в одном отчёте.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..brain.schema import CANDIDATE, PROMOTED, REFERENCE, RETIRED, can_transition

#: сколько букв слова считается корнем
STEM = 5

#: какая доля слов должна совпасть
MATCH_SHARE = 0.5

#: сколько корней должно совпасть минимум. Одного мало всегда: по слову «рост»
#: подошёл бы любой вопрос про рост чего угодно, и платформа собрала бы не тот
#: мир — молча и уверенно.
MIN_OVERLAP = 2

#: сколько подтверждённых прогонов делают заготовку опорной
PROMOTE_WINS = 3

#: сколько промахов отправляют её в отставку
RETIRE_LOSSES = 2

#: слова, по которым нельзя опознать задачу
_STOP = {"как", "что", "чтобы", "если", "наш", "наши", "нам", "это", "для",
         "при", "над", "под", "его", "их", "мы", "у", "в", "на", "и", "с",
         "по", "из", "от", "до", "не", "а", "но", "же", "ли", "бы", "то"}

_WORD = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)


def keywords(text: str, limit: int = 8) -> List[str]:
    """Корни значимых слов вопроса — по ним и ищется заготовка."""
    out: List[str] = []
    for w in _WORD.findall(str(text or "").lower()):
        if len(w) < 3 or w in _STOP:
            continue
        stem = w[:STEM]
        if stem not in out:
            out.append(stem)
        if len(out) >= limit:
            break
    return out


@dataclass
class Heuristic:
    """Заготовка плана вместе с историей её попаданий."""

    pattern: List[str] = field(default_factory=list)
    plan: Dict[str, Any] = field(default_factory=dict)
    question: str = ""
    wins: int = 0
    confirmed_wins: int = 0
    losses: int = 0
    score: float = 0.0
    confidence: str = CANDIDATE
    note: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            import hashlib
            blob = json.dumps({"p": sorted(self.pattern), "n": self.plan},
                              ensure_ascii=False, sort_keys=True)
            self.id = "h_" + hashlib.md5(blob.encode("utf-8")).hexdigest()[:12]

    def usable(self) -> bool:
        return self.confidence in (REFERENCE, PROMOTED)

    def overlap(self, question: str) -> int:
        """Сколько корней совпало. Одного мало всегда: по слову «рост»
        подходит любой вопрос про рост чего угодно."""
        asked = set(keywords(question, limit=24))
        return sum(1 for p in self.pattern if p in asked)

    def covers(self, question: str) -> float:
        """Насколько вопрос и заготовка про одно и то же.

        Мера СИММЕТРИЧНАЯ: берётся большая из двух долей. Иначе короткий вопрос
        («у нас падает выдача, что делать?») никогда не находил бы заготовку,
        снятую с подробного вопроса про то же самое, — а это ровно тот случай,
        ради которого заготовки и заводились.
        """
        if not self.pattern:
            return 0.0
        asked = keywords(question, limit=24)
        if not asked:
            return 0.0
        hit = self.overlap(question)
        return max(hit / float(len(self.pattern)), hit / float(len(asked)))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Heuristic":
        known = {f for f in cls.__dataclass_fields__}   # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


class HeuristicStore:
    """Журнал заготовок: дописывается, не переписывается."""

    def __init__(self, root: Optional[Path] = None):
        if root is None:
            from .. import config
            root = config.morph_dir()
        self.root = Path(root)

    def _journal(self) -> Path:
        return self.root / "heuristics.ndjson"

    def all(self) -> List[Heuristic]:
        path = self._journal()
        if not path.exists():
            return []
        latest: Dict[str, Heuristic] = {}
        try:
            with path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        h = Heuristic.from_dict(json.loads(line))
                    except (json.JSONDecodeError, TypeError):
                        continue
                    latest[h.id] = h
        except OSError:
            return []
        return list(latest.values())

    def _append(self, h: Heuristic) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        h.updated_at = time.time()
        with self._journal().open("a", encoding="utf-8") as f:
            f.write(json.dumps(h.to_dict(), ensure_ascii=False,
                               separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())

    # ------------------------------------------------------------ подбор
    def match(self, question: str, *, share: float = MATCH_SHARE
              ) -> Optional[Heuristic]:
        """Лучшая пригодная заготовка под вопрос. ``None`` — собирать заново."""
        best: Optional[Heuristic] = None
        best_key = (0, 0.0, 0.0)
        for h in self.all():
            if not h.usable():
                continue
            if h.overlap(question) < MIN_OVERLAP:
                continue
            cover = h.covers(question)
            if cover < share:
                continue
            key = (1 if h.confidence == PROMOTED else 0, cover, h.score)
            if key > best_key:
                best, best_key = h, key
        return best

    # ------------------------------------------------------------ обучение
    def learn(self, question: str, plan: Dict[str, Any], *, score: float,
              ok: bool, confirmed: bool = False, note: str = "") -> Heuristic:
        """Записать исход прогона. Уровень поднимает только счёт попаданий.

        ``confirmed`` — сверялся ли прогон с фактом. Без фактов заготовка может
        дорасти только до ссылочной: прогон, который никто не сверял, говорит
        лишь о том, что мир получился связным, а не о том, что он верен. Опорной
        заготовку делают только подтверждённые попадания.
        """
        item = Heuristic(pattern=keywords(question), plan=plan,
                         question=str(question)[:200])
        for existing in self.all():
            if existing.id == item.id:
                item = Heuristic.from_dict(existing.to_dict())
                break
        if ok:
            item.wins += 1
            item.losses = 0
            if confirmed:
                item.confirmed_wins += 1
            item.score = max(item.score, float(score))
            level = PROMOTED if item.confirmed_wins >= PROMOTE_WINS else REFERENCE
        else:
            item.losses += 1
            level = RETIRED if (item.usable() and item.losses >= RETIRE_LOSSES) \
                else item.confidence
        item.note = note
        if can_transition(item.confidence, level):
            item.confidence = level
        self._append(item)
        return item

    def stats(self) -> Dict[str, Any]:
        items = self.all()
        by_level: Dict[str, int] = {}
        for h in items:
            by_level[h.confidence] = by_level.get(h.confidence, 0) + 1
        return {"всего": len(items), "по уровням": by_level,
                "рабочих": sum(1 for h in items if h.usable())}


__all__ = ["Heuristic", "HeuristicStore", "keywords", "MATCH_SHARE",
           "MIN_OVERLAP", "PROMOTE_WINS", "RETIRE_LOSSES", "STEM"]
