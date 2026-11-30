# Диагностика и починка Atlas: причина "Failed to fetch" на этом ПК.
# Запуск: правый клик -> "Выполнить с помощью PowerShell", или:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\Диагностика-Atlas.ps1
# Запускать из ПАПКИ Atlas (там, где run_atlas.bat). Системные настройки НЕ меняет — только сообщает.
# Ключ -NoServer пропускает живой запуск сервера (быстрая проверка).

param([switch]$NoServer)

$ErrorActionPreference = "Continue"
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$root = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$venvPy   = Join-Path $root ".venv\Scripts\python.exe"
$envcheck = Join-Path $root "backend\market-brain\envcheck.py"
$launcher = Join-Path $root "run_atlas.bat"
$проблемы = New-Object System.Collections.Generic.List[string]

function S($s){ Write-Host $s }
function Hdr($s){ Write-Host ""; Write-Host ("=== " + $s + " ===") -ForegroundColor Cyan }
function YN($b){ if ($b) { "есть" } else { "НЕТ" } }

Hdr "1. Система"
S ("ОС: " + (Get-CimInstance Win32_OperatingSystem).Caption)
$archOS = $env:PROCESSOR_ARCHITECTURE
S ("Архитектура процессора: " + $archOS)
if ($archOS -match "ARM") {
  $проблемы.Add("ПК на ARM: сборка Atlas (Python/модель/wheels) под x64 (AMD64). На ARM-Windows x64-колёса и llama.cpp могут не встать — вероятная причина. Нужна сборка под ARM64 или запуск на x64-ПК.")
  S "  [!] ARM-процессор — см. ИТОГ."
}
$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB,1)
S ("Оперативная память: " + $ram + " ГБ")
if ($ram -lt 7) { $проблемы.Add("Мало памяти ($ram ГБ): тяжёлый разбор/локальная модель могут ронять расчётную часть. Для показа хватит, большие прогоны урезайте.") }

Hdr "2. Папка Atlas"
foreach ($p in @("run_atlas.bat","backend\market-brain\start_pc.py","backend\wheels","backend\market-brain\iki")) {
  $full = Join-Path $root $p
  S ("  {0,-34} {1}" -f $p, (YN (Test-Path $full)))
  if (-not (Test-Path $full)) { $проблемы.Add("Нет '$p' — скрипт запущен не из папки Atlas, или архив распакован не полностью.") }
}
$model = Test-Path (Join-Path $root "backend\market-brain\models\*.gguf")
S ("  модель (.gguf)                     " + $(if ($model) {"есть"} else {"нет — Atlas работает без модели (не ошибка)"}))

Hdr "3. Python и окружение"
$havePy = Test-Path $venvPy
S ("  .venv\Scripts\python.exe           " + (YN $havePy))
if ($havePy) { S ("  версия/битность .venv: " + (& $venvPy -c "import platform,struct;print(platform.python_version(), platform.machine(), struct.calcsize('P')*8, 'bit')" 2>&1)) }
$sysPy = Get-Command python -ErrorAction SilentlyContinue
S ("  системный python в PATH:           " + $(if ($sysPy) { $sysPy.Source } else { "НЕ найден" }))
if (-not $havePy -and -not $sysPy) { $проблемы.Add("Python не установлен и окружение не собрано. Поставьте Python 3.10+ с python.org (галочка 'Add Python to PATH'), затем run_atlas.bat.") }

Hdr "4. Целостность окружения (envcheck)"
$envOK = $false
if ($havePy -and (Test-Path $envcheck)) {
  & $venvPy $envcheck 2>&1 | ForEach-Object { S ("  " + $_) }
  if ($LASTEXITCODE -eq 0) { $envOK = $true; S "  -> окружение своё и рабочее." }
  else {
    S "  -> окружение перенесено с другой машины / связи битые (КОД 3). Частая причина 'Failed to fetch'."
    $проблемы.Add("Окружение Python не связано с этой папкой (editable iki_core ведёт в чужой каталог).")
    H "4a. Пересборка окружения (без интернета, из backend\wheels)"
    if (Test-Path $launcher) {
      $env:ATLAS_SETUP_ONLY = "1"; $env:IKI_NOPAUSE = "1"
      & cmd /c "`"$launcher`"" 2>&1 | ForEach-Object { S ("  " + $_) }
      Remove-Item Env:ATLAS_SETUP_ONLY -ErrorAction SilentlyContinue
      if (Test-Path $venvPy) {
        & $venvPy $envcheck 2>&1 | ForEach-Object { S ("  " + $_) }
        if ($LASTEXITCODE -eq 0) { $envOK = $true; S "  -> ПОСЛЕ ПЕРЕСБОРКИ окружение рабочее. Вероятно, это и была причина." }
        else { S "  -> после пересборки всё ещё не связано — см. ARM/Python в ИТОГЕ." }
      }
    } else { S "  run_atlas.bat не найден — пересобрать не могу." }
  }
}

Hdr "5. Порт 8000"
$busy = $null
try { $busy = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue } catch {}
if ($busy) {
  $pid8000 = ($busy | Select-Object -First 1).OwningProcess
  $pname = (Get-Process -Id $pid8000 -ErrorAction SilentlyContinue).ProcessName
  S ("  порт 8000 ЗАНЯТ: " + $pname + " (PID " + $pid8000 + ") — Atlas сам возьмёт следующий свободный, не фатально.")
} else { S "  порт 8000 свободен." }

Hdr "6. Системный прокси (частая причина 'Failed to fetch' к localhost в окне)"
$ie = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings"
$pe = (Get-ItemProperty -Path $ie -Name ProxyEnable -ErrorAction SilentlyContinue).ProxyEnable
if ($pe -eq 1) {
  $psrv = (Get-ItemProperty -Path $ie -Name ProxyServer -ErrorAction SilentlyContinue).ProxyServer
  $po   = (Get-ItemProperty -Path $ie -Name ProxyOverride -ErrorAction SilentlyContinue).ProxyOverride
  S ("  ПРОКСИ ВКЛЮЧЁН: " + $psrv)
  S ("  исключения (ProxyOverride): " + $po)
  $hasLocal = ($po -match "localhost") -and (($po -match "127\.0\.0\.1") -or ($po -match "<local>"))
  if (-not $hasLocal) {
    $проблемы.Add("Включён системный прокси БЕЗ исключения для localhost. Окно (WebView2) шлёт запросы к http://localhost через прокси -> 'Failed to fetch'. Исправление: Параметры -> Сеть и интернет -> Прокси -> в 'Не использовать прокси для' добавить  localhost;127.0.0.1;<local>  (или выключить прокси). Скрипт системную настройку НЕ меняет.")
    S "  [!] В исключениях нет localhost/127.0.0.1 — ВЕРОЯТНАЯ причина."
  } else { S "  localhost в исключениях есть — прокси ок." }
} else { S "  системный прокси выключен — ок." }

Hdr "7. WebView2 (движок окна Atlas.exe)"
$wv = $false
foreach ($k in @("HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}","HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}","HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}")) {
  $pv = (Get-ItemProperty -Path $k -Name pv -ErrorAction SilentlyContinue).pv
  if ($pv) { $wv = $true; S ("  WebView2 Runtime: " + $pv) }
}
if (-not $wv) { S "  WebView2 Runtime в реестре не найден — рядом с Atlas есть MicrosoftEdgeWebview2Setup.exe (но без него окно бы вообще не открылось)." }

Hdr "8. Живая проверка: поднять сервер и постучаться"
if ($NoServer) { S "  пропущено (-NoServer)." }
elseif ($envOK -and (Test-Path $launcher)) {
  S "  запускаю run_atlas.bat в фоне (до ~2 минут на первый запуск)..."
  $log = Join-Path $env:TEMP "atlas_diag.log"
  "" | Out-File -FilePath $log -Encoding utf8
  $job = Start-Process -FilePath "cmd.exe" -ArgumentList "/c","set IKI_NOPAUSE=1&& `"$launcher`" > `"$log`" 2>&1" -PassThru -WindowStyle Hidden
  $ok = $false; $url = $null
  for ($i=0; $i -lt 40 -and -not $ok; $i++) {
    Start-Sleep -Seconds 3
    foreach ($port in 8000..8006) {
      try {
        $r = Invoke-WebRequest -Uri ("http://127.0.0.1:{0}/" -f $port) -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
        if ($r.StatusCode -ge 200) { $ok = $true; $url = ("http://127.0.0.1:{0}" -f $port); break }
      } catch {}
    }
  }
  if ($ok) { S ("  -> СЕРВЕР ОТВЕЧАЕТ на " + $url + ". Расчётная часть поднимается. Если окно всё равно пишет 'Failed to fetch' — причина в прокси (п.6) или окно открыли ДО готовности сервера.") }
  else {
    S "  -> сервер НЕ ответил. Последние строки лога запуска:"
    if (Test-Path $log) { Get-Content $log -Tail 20 | ForEach-Object { S ("    " + $_) } }
    $проблемы.Add("Сервер не поднялся — смотрите лог выше (нехватка памяти, падение импортов, нет Python).")
  }
  try { if ($job -and -not $job.HasExited) { Stop-Process -Id $job.Id -Force -ErrorAction SilentlyContinue } } catch {}
  Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*start_pc.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
} else { S "  пропускаю: окружение не готово (п.4) или нет run_atlas.bat." }

Hdr "ИТОГ"
if ($проблемы.Count -eq 0) {
  S "Явных причин не найдено. Если 'Failed to fetch' повторяется:"
  S "  1) запускайте Atlas через run_atlas.bat (а не только Atlas.exe) — он чинит окружение;"
  S "  2) после открытия окна подождите ~1.5 минуты первого запуска, ничего не нажимая;"
  S ("  3) пришлите лог: " + (Join-Path $env:TEMP 'atlas_diag.log'))
} else {
  S "Найденные причины (сверху — вероятнее):"
  $n = 1; foreach ($p in $проблемы) { S ("  " + $n + ") " + $p); $n++ }
}
S ""
S "Готово."
try { Read-Host "Нажмите Enter, чтобы закрыть" | Out-Null } catch {}
