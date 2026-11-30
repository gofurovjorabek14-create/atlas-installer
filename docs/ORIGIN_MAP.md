# Карта происхождения

Оригинал — установщик `Atlas-Bank-Dev-Setup-x64.exe` (615 678 640 байт, SHA-256
`03aac2781f3439bc20b6089b4e8ca96e458aca93b8ea93cccf414a5fcbd67e1b`). Он собран из трёх файлов-исходников и папки stage
в `C:\Iki\Сборка-Атлас-Банк\`. Ниже — куда попала каждая строка и каждый файл. Ничего не задвоено: `tools/build.py sources --check`
склеивает части и сравнивает с оригиналами побайтово.

## atlas-bank-dev.iss (54 строки, UTF-8 без BOM, LF)

| Строки оригинала | Новый файл | Что это |
|---|---|---|
| 1–8 | `src/installer/setup/defines.iss` | комментарий-шапка, `#define AppName`, `AppVer`, `Src`, `Out`, пустая строка |
| 9–31 | `src/installer/setup/setup_section.iss` | секция `[Setup]` целиком |
| 32–37 | `src/installer/content/languages_tasks.iss` | `[Languages]` (русский), `[Tasks]` (ярлык на столе) |
| 38–41 | `src/installer/content/files.iss` | `[Files]`: копирование stage и список Excludes |
| 42–50 | `src/installer/integration/shortcuts_and_run.iss` | `[Icons]` три ярлыка, `[Run]` WebView2 и запуск Атласа |
| 51–54 | `src/installer/integration/uninstall.iss` | `[UninstallDelete]` |
| — | `src/installer/atlas-bank-dev.iss` | новый: шесть `#include` в том же порядке |

## собрать_папку.py (151 строка, UTF-8 без BOM, LF)

| Строки оригинала | Новый файл | Что это |
|---|---|---|
| 1–21 | `src/atlas_installer/config/rules.py` | кодировка, docstring (что не едет в поставку), импорты |
| 22–39 | `src/atlas_installer/config/rules.py` | `ДЕРЕВО`, `УСТАНОВЛЕННАЯ`, `ЦЕЛЬ`, `ИСКЛЮЧИТЬ_ПАКЕТЫ`, `ИСКЛЮЧИТЬ_ВЕБ`, `ФАЙЛЫ_КОРНЯ_ДВИЖКА`, `ФАЙЛЫ_КОРНЯ_ПРОДУКТА`, `БАНК_СЦЕНАРИИ`, `МУСОР` |
| 40–48 | `src/atlas_installer/config/rules.py` | `_ИМЕНА`, `ТЕСТ_ВЫРЕЗАННОГО` (regex отбора тестов) |
| 49–51 | `src/atlas_installer/fsutil/copying.py` | `мусор()` |
| 52–56 | `src/atlas_installer/fsutil/copying.py` | `копировать_дерево()` |
| 57–148 | `src/atlas_installer/pipeline/stage.py` | `main()` |
| 149–151 | `src/atlas_installer/pipeline/stage.py` | `if __name__ == "__main__": main()` |
| — | `copying.py`, `stage.py` (блоки `# <split:package-only>`) | новые: импорты, нужные пакету; при склейке вырезаются |

## дотесты.py (25 строк)

| Строки оригинала | Новый файл | Что это |
|---|---|---|
| 1–25 | `src/atlas_installer/pipeline/retests.py` | целиком, без изменений (модуль выполняется при импорте, поэтому вызывается через `runpy`) |

## Новые файлы без аналога в оригинале

`src/atlas_installer/__init__.py`, `config/__init__.py`, `fsutil/__init__.py`, `pipeline/__init__.py` (пустые), `__main__.py`,
все `README.md`, `config/*.example`, `tools/*`, `docs/*`, `.gitignore`, `.gitattributes`.

## Папка stage → payload/ и внешние файлы

Папка stage (`C:\Iki\Сборка-Атлас-Банк\stage`) разложена по манифесту `tools/payload_manifest.json` (676 папок, 5667 файлов).

| Что в stage | Куда | Файлов | Объём |
|---|---|---|---|
| код, веб-кабинет, тесты, JSON-данные, значки, `run_atlas.bat`, `Диагностика-Atlas.ps1`, `РАЗРАБОТЧИКАМ.md`, `bank.profile` | `payload/` по тем же путям | 1191 | 25,1 МБ |
| `.venv/` (встроенный Python 3.12) | внешний файл, группа `asset:python-runtime` | 4427 | 162,5 МБ |
| `backend/wheels/*.whl` | `asset:wheels` | 41 | 83,3 МБ |
| `backend/market-brain/models/*.gguf` | `asset:model` | 1 | 468,6 МБ |
| `data/банк/банк.sqlite`, `data/банк_как_настоящий/абс.sqlite` | `asset:demo-databases` | 2 | 40,0 МБ |
| `Atlas.exe`, три WebView2-библиотеки, `MicrosoftEdgeWebview2Setup.exe` | `asset:window-shell` | 5 | 2,6 МБ |
| `__pycache__`, `*.pyc` (установщик их исключает) | не перенесены | 49 записей (папки и файлы) | — |
| `data/crisis`, `data/market_forecast_log`, `data/tracking`, `data/webcache` — созданы тестовым запуском 28.11 в 03:00–03:06, уже после компиляции exe (02:19:54) | не перенесены | 4 папки | — |

Единственный файл `payload/`, который отличается от stage: `backend/market-brain/iki/config.py` (одна строка docstring,
см. [SECRETS_MIGRATION.md](SECRETS_MIGRATION.md)).
