"""Изолированное хранилище секретов подключений (DSN, API-ключи).

Когда пользователь сам подключает источник, он вводит секрет (строку БД, ключ API).
Класть сырой секрет в биндинг (``bindings.ndjson``) нельзя — биндинги перечисляются
в UI и логируются. Поэтому секрет уходит СЮДА, в отдельный файл с правами 0600, а
биндинг хранит только ХЭНДЛ (``credentials_ref``). При приёме/тесте секрет
резолвится по хэндлу и никуда не печатается.

Граница честности: это базовая изоляция (отдельный файл, только владелец), а не
криптосейф. Для продакшна секреты выносятся в настоящий vault (KMS/Secrets Manager) —
интерфейс (``put``/``get``/``delete`` по хэндлу) при этом не меняется. По образцу
того, как в платформе лежат ``web.token`` и ``pseudonym.key``.
"""

from __future__ import annotations

import getpass
import json
import logging
import os
import secrets as _secrets
import subprocess
import threading
from pathlib import Path
from typing import Dict, Optional

from ..config import integrations_dir

_log = logging.getLogger("iki.secrets")


def _harden_perms(path: Path) -> None:
    """Ограничить доступ к файлу секретов только владельцем — на POSIX и Windows.

    На POSIX ``chmod 0600``. На Windows ``chmod`` меняет лишь флаг «только чтение»
    и НЕ ограничивает доступ — поэтому там снимаем наследование ACL и оставляем
    полный доступ только текущему пользователю через ``icacls``. Если ограничить
    не удалось — не молчим (как раньше), а предупреждаем в лог: обещание «только
    владелец» не должно быть ложным."""
    if os.name == "nt":
        try:
            user = getpass.getuser()
            from ..подпроцесс import без_окна
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                check=True, capture_output=True, timeout=15, **без_окна())
        except (OSError, subprocess.SubprocessError) as e:
            _log.warning("не удалось ограничить права на %s (%s) — секреты могут "
                         "быть читаемы другими локальными пользователями", path, e)
    else:
        try:
            os.chmod(path, 0o600)
        except OSError as e:
            _log.warning("не удалось выставить 0600 на %s (%s)", path, e)


class SecretStore:
    """Хэндл → секрет, в файле 0600, отдельно от биндингов."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self._root = Path(root) if root is not None else integrations_dir()
        self._path = self._root / "secrets.json"
        self._lock = threading.Lock()

    def _load(self) -> Dict[str, str]:
        if not self._path.exists():
            return {}
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def _save(self, data: Dict[str, str]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        if os.name != "nt":
            # атомарно создаём с 0600 — иначе между write_text и chmod есть окно,
            # где файл лежит с умаск-правами (обычно 0644) и секрет читаем всеми
            fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
        else:
            self._path.write_text(payload.decode("utf-8"), encoding="utf-8")
        _harden_perms(self._path)            # только владелец (POSIX и Windows)

    def put(self, secret: str) -> str:
        """Сохранить секрет, вернуть хэндл. Пустой секрет → пустой хэндл (нет секрета)."""
        if not secret:
            return ""
        handle = "sec_" + _secrets.token_urlsafe(12)
        with self._lock:
            data = self._load()
            data[handle] = secret
            self._save(data)
        return handle

    def get(self, handle: str) -> Optional[str]:
        if not handle:
            return None
        with self._lock:
            return self._load().get(handle)

    def delete(self, handle: str) -> bool:
        if not handle:
            return False
        with self._lock:
            data = self._load()
            if handle in data:
                del data[handle]
                self._save(data)
                return True
        return False


__all__ = ["SecretStore"]
