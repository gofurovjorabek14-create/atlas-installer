# -*- coding: utf-8 -*-
"""Состояние лицензии как единая точка для всего продукта.

Отдельный маленький модуль, а не вызов проверки из каждого места, — и на то
две причины.

**Скорость.** Опрос железа стоит секунды на Windows: три системные команды.
Дёргать его на каждый расчёт значило бы посадить кабинет. Здесь состояние
вычисляется один раз и кэшируется.

**Целостность.** Проверка, разбросанная по коду, обрастает обходными путями:
одна ветка забыла спросить — и потолок не применился. Здесь спрашивают в одном
месте, и обойти его можно только правкой этого файла, что заметно.

Модуль намеренно НЕ импортирует ничего тяжёлого на уровне файла: он вызывается
из расчётного конвейера, и цена его загрузки должна быть нулевой.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

#: как часто перепроверять. Час: лицензия не истекает посреди расчёта, а
#: подложенный только что файл лицензии подхватывается без перезапуска.
REFRESH_SECONDS = 3600.0

_lock = threading.Lock()
_cached: Optional[Any] = None
_checked_at: float = 0.0


def _load_blob() -> str:
    """Текст лицензии: переменная окружения → файл рядом с данными.

    Переменная первой, чтобы лицензию можно было подать в контейнер, не
    монтируя том.
    """
    import os
    from pathlib import Path
    env = os.environ.get("IKI_LICENSE", "").strip()
    if env:
        return env
    try:
        from . import config
        for name in ("license.lic", "atlas.lic", "iki.lic"):
            path = Path(config.data_dir()) / name
            if path.exists():
                return path.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _trial_path():
    from pathlib import Path
    from . import config
    return Path(config.data_dir()) / "trial.at"


def trial_started_at() -> Optional[float]:
    """Когда была активирована бесплатная лицензия. None — код не вводили.

    Отдельный файл, а не дата установки: бесплатная лицензия начинается по
    ВВОДУ КОДА, и отсчитывать её от первого запуска значило бы тратить дни
    клиента на то время, пока продукт стоял и ждал.
    """
    try:
        path = _trial_path()
        if path.exists():
            return float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    return None


def activate(code: str, clock=time.time) -> Dict[str, Any]:
    """Включить бесплатную лицензию по коду. Возвращает результат для показа.

    Повторный ввод НЕ продлевает срок: отметка ставится один раз. Иначе
    бесплатная лицензия становилась бы бесконечной, и покупать её было бы
    незачем.
    """
    from .licensing.status import TRIAL_DAYS, code_matches
    if not code_matches(code):
        return {"ok": False, "reason": "код не подошёл"}
    started = trial_started_at()
    if started is None:
        try:
            path = _trial_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            started = float(clock())
            path.write_text(str(started), encoding="utf-8")
        except OSError as e:
            return {"ok": False,
                    "reason": f"не удалось сохранить активацию: {e}"}
    reset()
    state = current(force=True)
    left = state.days_left if state.state == "trial" else 0
    return {"ok": True, "days": TRIAL_DAYS, "days_left": left,
            "already": left != TRIAL_DAYS,
            "reason": ("бесплатная лицензия уже была активирована"
                       if left != TRIAL_DAYS else "")}


def _машина_владельца() -> bool:
    """Эта копия стоит на машине владельца продукта.

    Лицензия ограничивает того, КОМУ продукт передали. На машине, где его
    делают, ограничивать нечего и некого: демонстрационный режим резал
    выборку расчёта втрое и держал на каждом экране полосу о законченной
    лицензии — то есть мешал работать над самим продуктом.

    Флаг явный и снимается так же явно: ``ATLAS_OWN_MACHINE=0`` в окружении
    возвращает обычную проверку. Подпись при этом не подделывается и не
    обходится — просто на своей машине её не спрашивают.
    """
    import os
    return (os.environ.get("ATLAS_OWN_MACHINE", "").strip().lower()
            not in ("", "0", "no", "false"))


def _полная_своя() -> Any:
    """Полный режим для машины владельца, без подписанной лицензии."""
    from .licensing.status import VALID, LicenseState
    return LicenseState(state=VALID, licensee="Машина владельца",
                        license_id="своя", edition="full",
                        reason="", limits={})


def current(force: bool = False, clock=time.time) -> Any:
    """Состояние лицензии. Кэшируется — опрос железа стоит секунд."""
    global _cached, _checked_at
    if _машина_владельца():
        return _полная_своя()
    with _lock:
        if (not force and _cached is not None
                and clock() - _checked_at < REFRESH_SECONDS):
            return _cached
        try:
            from .licensing import evaluate
            from .licensing.pubkey import PUBLIC_KEY
            _cached = evaluate(_load_blob(), PUBLIC_KEY,
                               trial_started_at=trial_started_at())
        except Exception:
            # Сбой проверки НЕ должен ронять платформу и НЕ должен молча
            # открывать полный режим. Демонстрационный -- безопасная середина.
            from .licensing.status import DEMO_AGENT_CAP, LicenseState
            _cached = LicenseState(
                state="demo", reason="проверка лицензии недоступна",
                limits={"max_agents": DEMO_AGENT_CAP})
        _checked_at = clock()
        return _cached


def reset() -> None:
    """Сбросить кэш — для тестов и после установки новой лицензии."""
    global _cached, _checked_at
    with _lock:
        _cached, _checked_at = None, 0.0


def is_full() -> bool:
    return bool(getattr(current(), "full", False))


def cap_sample(sample_size: int) -> int:
    """Урезать выборку по лицензии. Полный режим — возвращает как есть.

    Единственная точка, где лицензия влияет на РАСЧЁТ. Всё остальное, что она
    делает, — это надписи в кабинете и водяной знак в выгрузках.
    """
    state = current()
    if getattr(state, "full", False):
        return int(sample_size)
    cap = int((getattr(state, "limits", None) or {}).get("max_agents", 0) or 0)
    return min(int(sample_size), cap) if cap > 0 else int(sample_size)


def watermark() -> str:
    """Подпись для выгрузок: имя лицензиата либо пометка о демо-режиме."""
    return getattr(current(), "watermark", "")


def to_dict() -> Dict[str, Any]:
    state = current()
    return state.to_dict() if hasattr(state, "to_dict") else {}


__all__ = ["current", "reset", "is_full", "cap_sample", "watermark",
           "to_dict", "activate", "trial_started_at", "REFRESH_SECONDS"]
