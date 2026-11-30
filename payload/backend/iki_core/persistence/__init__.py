"""Долговечное хранилище (SQLite, stdlib) — данные накопителя переживают перезапуск.

Подключается через `AccumulatorService(persist_path=...)`: журнал событий накопителя,
сейф контента и согласия ложатся в файлы БД; при старте витрины/сейф восстанавливаются.
"""

from iki_core.persistence.sqlite_store import (
    SqliteConsentStore,
    SqliteContentStore,
    SqliteSinkStore,
)

__all__ = ["SqliteSinkStore", "SqliteContentStore", "SqliteConsentStore"]
