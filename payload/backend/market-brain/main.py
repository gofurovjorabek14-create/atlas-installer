"""Точка входа для облачного хостинга (Justrunmyapp и аналоги).

Хостинг передаёт порт через переменную окружения PORT; слушаем на 0.0.0.0.
Локальный запуск: ``python main.py`` → http://127.0.0.1:8000
"""

import os

from iki.api.server import serve

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "0.0.0.0")
    serve(host=host, port=port)
