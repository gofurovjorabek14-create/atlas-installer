"""Защищённый контентный контур — изолированное хранение идентифицированного контента.

Для класса IDENTIFIED_CONTENT (расшифровка речи + голосовая биометрия, «Iki
субтитры»): контент НЕ обезличивается и НЕ идёт в общий k-анонимный накопитель,
а хранится здесь под строгим доступом (право + обоснование + аудит), отдельно от
обезличенного аналитического потока.
"""

from iki_core.content.vault import (
    AccessDenied,
    ContentAccessEntry,
    ProtectedContentVault,
    WrongPrivacyClass,
)

__all__ = ["AccessDenied", "ContentAccessEntry", "ProtectedContentVault", "WrongPrivacyClass"]
