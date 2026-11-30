# Atlas Installer (Atlas Bank, сборка для разработчиков)

Исходники установщика **Atlas-Bank-Dev-Setup-x64.exe** — банковской версии платформы Атлас компании Iki,
подготовленной для команды разработчиков 28.11.2026. Установщик ставит программу в `%LOCALAPPDATA%\AtlasBankDev`
без прав администратора, со встроенным Python 3.12, локальной моделью и условной (синтетической) банковской базой.
Госконтур (Метатрон и его подконтуры), вуз, геостратегия, ключи лицензий и исследовательские данные в поставку не входят.

Репозиторий получен разбором готового установщика и его файлов сборки на части. Поведение не менялось:
из репозитория и внешних файлов собирается побайтово тот же exe (см. «Сверка»).

## Структура

```
atlas-installer/
├── src/
│   ├── installer/            сценарий Inno Setup 6
│   │   ├── atlas-bank-dev.iss    точка входа (#include частей)
│   │   ├── setup/                #define и [Setup]
│   │   ├── content/              [Languages], [Tasks], [Files] + исключения
│   │   └── integration/          ярлыки, запуск после установки, удаление
│   └── atlas_installer/      пакет Python: подготовка папки stage
│       ├── config/               правила поставки (что брать и что вырезать)
│       ├── fsutil/               копирование и фильтр мусора
│       └── pipeline/             шаги сборки stage, возврат тестов
├── payload/                  всё, что ставится на машину, по тем же путям (без тяжёлых файлов)
│   └── backend/              market-brain (движок и кабинет), iki_core, atlas-cycle-component
├── config/                   *.example с пустыми значениями
├── assets/                   заглушка: тяжёлое хранится вне git
├── tools/                    build.py, snapshot_stage.py, payload_manifest.json
└── docs/                     архитектура, карта происхождения, проблемы, секреты, внешние файлы
```

Подробно: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Требования

* Windows 10/11 x64.
* Python 3.10+ для `tools/build.py` (только стандартная библиотека).
* Inno Setup 6 (`ISCC.exe`) для компиляции установщика.
* Внешние файлы ~757 МБ: встроенный Python, веса модели, колёса, условные базы, оболочка окна
  ([docs/EXTERNAL_ASSETS.md](docs/EXTERNAL_ASSETS.md)).

## Сборка

```powershell
# 1. Склеить исходные однофайловые сценарии (dist/source) и сверить с оригиналами, если они есть
python tools/build.py sources --check "C:\Iki\Сборка-Атлас-Банк"

# 2. Собрать папку stage из payload/ и внешних файлов (хэши сверяются по манифесту)
python tools/build.py stage --assets "C:\путь\к\внешним\файлам"

# 3. Скомпилировать установщик в dist/out/
python tools/build.py installer

# или всё сразу
python tools/build.py all --assets "C:\путь\к\внешним\файлам"
```

Пакет подготовки stage (нужен полный исходник Атласа в `C:\Iki\Atlas-1004` и установленная копия в `%LOCALAPPDATA%\Atlas`):

```powershell
$env:PYTHONPATH = "src"
python -m atlas_installer stage      # собрать stage (папка не должна существовать)
python -m atlas_installer retests    # вернуть тесты, отсеянные прежним правилом
```

## Запуск

Готовый `Atlas-Bank-Dev-Setup-x64.exe` — обычный мастер установки: ставит программу в `%LOCALAPPDATA%\AtlasBankDev`,
при необходимости тихо ставит WebView2, создаёт ярлыки «Атлас Банк (разработка)» и памятку разработчикам. Программа
открывается через `Atlas.exe` (окно) или `run_atlas.bat` (сервер кабинета `start_pc.py`). Удаление — через «Приложения» Windows;
при удалении стирается `backend\market-brain\data`.

## Конфигурация

* Сборка: `ATLAS_ASSETS_DIR`, `ISCC` — шаблон [config/build.env.example](config/build.env.example).
* Программа: всё секретное и клиентское читается из переменных окружения — шаблон
  [config/runtime.env.example](config/runtime.env.example), полный список из 144 переменных —
  [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Безопасность

* В репозитории нет ключей, токенов, паролей, приватных ключей и баз данных. Отчёт о проверке и единственная замена —
  [docs/SECRETS_MIGRATION.md](docs/SECRETS_MIGRATION.md).
* Ключи лицензий (`data\ключи`, `*.seed`) не попадают ни в stage, ни в установщик: их отсекают `atlas_installer` и Excludes в `.iss`.
* Тяжёлые и бинарные файлы исключены `.gitignore` и описаны в [docs/EXTERNAL_ASSETS.md](docs/EXTERNAL_ASSETS.md).
* `.gitattributes` отключает перевод концов строк: файлы хранятся байт в байт.

## Сверка

| Что | Результат |
|---|---|
| `atlas-bank-dev.iss`, `собрать_папку.py`, `дотесты.py`, склеенные из частей | побайтово совпадают с оригиналами |
| установщик из частей + `payload` до замены в `config.py` (цикл 1) | SHA-256 `03aac278…cd67e1b`, совпадает с оригиналом |
| установщик из текущего репозитория (цикл 2) | 615 677 930 байт, SHA-256 `a79702e1…22fb54ec`: отличается одним файлом `iki/config.py` (строка docstring, см. SECRETS_MIGRATION) |
| тот же stage, в который возвращён исходный `config.py` (цикл 2) | SHA-256 `03aac278…cd67e1b`, совпадает с оригиналом: других расхождений нет |

Внешние файлы для проверки брались из исходной папки сборки; установщик не запускался.

## Документация

* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — дерево, ответственность разделов, диаграмма зависимостей
* [docs/ORIGIN_MAP.md](docs/ORIGIN_MAP.md) — какие строки оригинала куда попали
* [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) — найденные проблемы (в коде не исправлены)
* [docs/SECRETS_MIGRATION.md](docs/SECRETS_MIGRATION.md) — проверка на секреты и замены
* [docs/EXTERNAL_ASSETS.md](docs/EXTERNAL_ASSETS.md) — тяжёлые файлы вне git
* [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — переменные окружения

---

All rights reserved © Iki. Проприетарное ПО; лицензия на использование, копирование и распространение не предоставляется.
