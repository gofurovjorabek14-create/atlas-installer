# Архитектура atlas-installer

Репозиторий хранит всё, из чего собирается установщик **Atlas-Bank-Dev-Setup-x64.exe** (банковская версия Атласа для команды
разработчиков, сборка 28.11.2026), кроме тяжёлых файлов (см. [EXTERNAL_ASSETS.md](EXTERNAL_ASSETS.md)).

Установщик получается в два шага, и репозиторий повторяет их:

1. **Подготовка папки stage** — Python-сценарий `src/atlas_installer` копирует из дерева исходников Атласа и из установленной копии
   только банковскую часть (без госконтура, ключей, исследований).
2. **Компиляция** — Inno Setup 6 (`src/installer`) упаковывает stage в один exe.

Содержимое stage, которое ставится на машину, лежит в `payload/` один к одному. `tools/build.py` собирает всё обратно и даёт
побайтово тот же exe (проверено, см. README, раздел «Сверка»).

## Дерево до 3-го уровня

Уровень 1 — раздел, уровень 2 — подраздел, уровень 3 — модуль (файл).

```
atlas-installer/
├── README.md · .gitignore · .gitattributes
├── src/
│   ├── installer/                       [1] сценарий Inno Setup
│   │   ├── atlas-bank-dev.iss               точка входа: только #include частей по порядку
│   │   ├── setup/                       [2] глобальные настройки
│   │   │   ├── defines.iss              [3] шапка-комментарий, #define AppName/AppVer/Src/Out
│   │   │   └── setup_section.iss        [3] секция [Setup]: идентичность, папка, права, сжатие, окно мастера
│   │   ├── content/                     [2] что ставится
│   │   │   ├── languages_tasks.iss      [3] [Languages], [Tasks]
│   │   │   └── files.iss                [3] [Files] и список Excludes (вторая линия защиты от ключей и следов запуска)
│   │   └── integration/                 [2] связь с Windows
│   │       ├── shortcuts_and_run.iss    [3] [Icons] ярлыки, [Run] WebView2 и запуск после установки
│   │       └── uninstall.iss            [3] [UninstallDelete]
│   └── atlas_installer/                 [1] пакет Python: подготовка stage
│       ├── __main__.py                      python -m atlas_installer [stage|retests]
│       ├── config/                      [2] правила поставки
│       │   └── rules.py                 [3] пути, исключаемые пакеты и страницы, банковские сценарии, regex отбора тестов
│       ├── fsutil/                      [2] файловые операции
│       │   └── copying.py               [3] мусор(), копировать_дерево()
│       └── pipeline/                    [2] шаги сборки
│           ├── stage.py                 [3] main(): сборка stage по шагам
│           └── retests.py               [3] возврат тестов, отсеянных прежним правилом (разовый помощник)
├── payload/                             установленное дерево 1:1 (без тяжёлых файлов)
│   ├── run_atlas.bat · Диагностика-Atlas.ps1 · РАЗРАБОТЧИКАМ.md · bank.profile · atlas.ico · значок.png
│   └── backend/
│       ├── market-brain/                движок: atlas, atlas_core, atlas_trade, iki (55 подпакетов), tests, data, ретро_проверка
│       ├── iki_core/                    ядро-хаб (его проверяет envcheck)
│       └── atlas-cycle-component/       компонент цикла
├── config/                              build.env.example, runtime.env.example (пустые значения)
├── assets/                              заглушка: тяжёлое хранится вне git
├── tools/                               build.py, snapshot_stage.py, payload_manifest.json
└── docs/                                эта документация и build-records/ (списки тестов из сборки)
```

## Ответственность разделов

| Раздел / подраздел | Отвечает за | Зависит от | От него зависят |
|---|---|---|---|
| `src/installer/setup` | имя, версия, AppId, папка установки `{localappdata}\AtlasBankDev`, права `lowest`, x64, сжатие lzma2/max | — | `content`, `integration` (используют `{#Src}`, `{#AppName}`) |
| `src/installer/content` | язык мастера, задача «ярлык на рабочем столе», правило копирования stage и исключения | `setup` | `integration` (задача `desktopicon`) |
| `src/installer/integration` | ярлыки в «Пуске» и на столе, установка WebView2, запуск после установки, чистка при удалении | `setup`, `content` | — |
| `src/atlas_installer/config` | откуда брать код (дерево `C:\Iki\Atlas-1004`), окружение (`%LOCALAPPDATA%\Atlas`), куда класть (stage), что вырезать | стандартная библиотека | `fsutil`, `pipeline` |
| `src/atlas_installer/fsutil` | фильтр мусора и копирование дерева | `config` | `pipeline` |
| `src/atlas_installer/pipeline` | порядок шагов сборки stage; возврат тестов | `config`, `fsutil` | `__main__` |
| `payload/` | всё, что ставится на машину | — | `tools/build.py` |
| `tools/` | пересборка исходных файлов, stage и exe; снимок stage | `src/`, `payload/`, манифест, внешние файлы | — |

Внутреннее устройство `payload/` не перекладывалось: пути модулей (`iki.банк.платформа`, `atlas_core.публичные` …), `run_atlas.bat`
и `start_pc.py` завязаны на эту раскладку, а правило 1 запрещает менять поведение. Карта движка для ориентира:

| `payload/backend/market-brain/` | Что внутри |
|---|---|
| `start_pc.py`, `main.py`, `envcheck.py`, `run_demo.py` | запуск сервера кабинета, проверка окружения, демо |
| `iki/` | ядро продукта: `банк/` (банковский контур и платформа 11 блоков), `api/` (сервер и веб-кабинет `api/web`), `brain/`, `engine/`, `mfi/`, `groundtruth/`, `integrations/`, `intake/`, `licensing/`, `онтология/`, `сущности/` и др. |
| `atlas/`, `atlas_core/`, `atlas_trade/` | рыночный слой и общие источники данных |
| `tests/` | pytest-набор (тесты вырезанных частей убраны, список в `docs/build-records/`) |
| `data/` | условная банковская база (JSON здесь, `*.sqlite` — внешние), каталоги доменов и правил |
| `ретро_проверка/показ/` | три сценария, которые строят условный банк и АБС |

## Зависимости

```mermaid
graph TD
  subgraph build["Сборка (этот репозиторий)"]
    B[tools/build.py] --> ISS[src/installer]
    B --> P[payload/]
    B --> M[tools/payload_manifest.json]
    B --> A[(внешние файлы<br/>ATLAS_ASSETS_DIR)]
    MAIN[atlas_installer.__main__] --> PIPE[pipeline]
    PIPE --> FS[fsutil]
    PIPE --> CFG[config]
    FS --> CFG
  end
  PIPE -. создаёт .-> ST[stage]
  ISS -. упаковывает .-> ST
  ST --> EXE[Atlas-Bank-Dev-Setup-x64.exe]

  subgraph app["payload: приложение"]
    SH[Atlas.exe / run_atlas.bat] --> SP[start_pc.py]
    SP --> IKI[iki]
    SP --> AC[atlas_core]
    IKI <--> AC
    IKI <--> CORE[iki_core]
    T[tests] --> IKI
    T --> AC
  end
```

Новый пакет `src/atlas_installer` проверен на циклы — их нет (`pipeline → fsutil → config`). Циклы внутри приложения
(`iki ↔ atlas_core`, `iki ↔ iki_core`) были в оригинале и оставлены; они записаны в [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Как части собираются обратно

* `.iss`: `atlas-bank-dev.iss` содержит только `#include`; ISCC разворачивает их сам, `tools/build.py sources` делает то же
  текстом и сравнивает с оригиналом.
* Python: каждая часть — непрерывный кусок оригинала. Импорты, нужные только пакету, стоят между
  `# <split:package-only>` и `# </split:package-only>`; при склейке эти блоки вырезаются. Поэтому в `config/rules.py` остались
  импорты `shutil` и `sys`, которые в нём не используются: это шапка исходного файла, нужная склейке.
* `payload/` + внешние файлы + времена из манифеста = stage. Inno Setup записывает время файлов в установщик, поэтому без
  манифеста побайтовая пересборка невозможна.
