# Внешние файлы (не в git)

Установщику нужно ~757 МБ файлов, которые в git не хранятся: веса модели, встроенный Python, колёса, условные базы
и готовые бинарники окна. Каждый файл с размером, SHA-256 и временем изменения перечислен в `tools/payload_manifest.json`
(поле `source` = группа ниже). `python tools/build.py stage --assets <папка>` сверяет каждый хэш и останавливается на
расхождении.

## Куда класть

Одна папка, внутри — те же относительные пути, что в установленной программе. Подходят:

* исходная папка сборки `C:\Iki\Сборка-Атлас-Банк\stage` (на ПК владельца);
* папка установленной программы `%LOCALAPPDATA%\AtlasBankDev` сразу после установки (до первого запуска; запуск пишет в `data`).

Путь передаётся так: `--assets <папка>` или переменная `ATLAS_ASSETS_DIR` (`config/build.env.example`).

## Группы

| Группа (`source`) | Путь в установке | Файлов | Объём | Что это и откуда берётся |
|---|---|---|---|---|
| `asset:model` | `backend/market-brain/models/qwen2.5-0.5b-instruct-q4_k_m.gguf` | 1 | 468,6 МБ | веса локальной языковой модели (Qwen2.5 0.5B Instruct, GGUF Q4_K_M); в сборке копируются из установленного Атласа `%LOCALAPPDATA%\Atlas\backend\market-brain\models` |
| `asset:python-runtime` | `.venv/` | 4427 | 162,5 МБ | встроенный CPython 3.12 с пакетами, без editable-ссылок и `pyvenv.cfg`; из `%LOCALAPPDATA%\Atlas\.venv` |
| `asset:wheels` | `backend/wheels/*.whl` | 41 | 83,3 МБ | колёса для пересборки окружения без сети; из дерева `C:\Iki\Atlas-1004\backend\wheels` (или PyPI по именам файлов) |
| `asset:demo-databases` | `backend/market-brain/data/банк/банк.sqlite`, `data/банк_как_настоящий/абс.sqlite` | 2 | 40,0 МБ | условные (синтетические) базы банка и АБС; строятся сценариями `ретро_проверка/показ/собрать_банк.py` и `собрать_банк_абс.py` |
| `asset:window-shell` | корень установки | 5 | 2,6 МБ | `Atlas.exe` (оболочка окна, собрана отдельно), `Microsoft.Web.WebView2.Core.dll`, `…WinForms.dll`, `WebView2Loader.dll`, `MicrosoftEdgeWebview2Setup.exe` (распространяемые файлы Microsoft) |

## Контрольные суммы крупных и исполняемых файлов

| Файл | Размер, байт | SHA-256 |
|---|---|---|
| `backend/market-brain/models/qwen2.5-0.5b-instruct-q4_k_m.gguf` | 491 400 032 | `74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db` |
| `backend/market-brain/data/банк/банк.sqlite` | 16 793 600 | `9c6d68ee4b2994fac53e7084dfc595fd996e1135102cc006889b93869f99fbbd` |
| `backend/market-brain/data/банк_как_настоящий/абс.sqlite` | 25 128 960 | `80d8cd75ebb27db052ef2bdc8aec186df215747fb634e59745a96566f9b55e86` |
| `Atlas.exe` | 34 816 | `0ef8d11b54ad83871a67bc1b28461f59d2697b86d850171f9031270968e18ada` |
| `Microsoft.Web.WebView2.Core.dll` | 698 208 | `958efdb7f13a6d1f3079756c96956cc96cf713ae46fa085c8b1e7f44316a4f7e` |
| `Microsoft.Web.WebView2.WinForms.dll` | 38 752 | `a7b8be525030f19d9e88c6e684bca053dc7a3b080c31c3d9428f7438e7b6768f` |
| `WebView2Loader.dll` | 164 704 | `a9a09232c25805323d4cfb3fc8f545a190a9c8a99c93262ea99d0b88df99ec90` |
| `MicrosoftEdgeWebview2Setup.exe` | 1 783 512 | `26fce08907a0059bbb44e86b4af3b69bf91ae58bb491b13e81debd8a22550341` |

Хэши колёс и файлов `.venv` — в манифесте.

## Как проверить целостность

```powershell
python tools/build.py stage --assets "C:\путь\к\внешним\файлам"
```

Сообщение `ASSET HASH MISMATCH` или `MISSING` означает, что файл не тот или его нет; stage при этом не годится для сборки.
Готовый установщик (`Atlas-Bank-Dev-Setup-x64.exe`) тоже не хранится в git: он собирается командой `build.py all`.
