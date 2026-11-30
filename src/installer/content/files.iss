[Files]
; Вторая линия защиты после собрать_папку.py: ключи, кэши и следы запусков не едут никогда.
Source: "{#Src}\*"; DestDir: "{app}"; Excludes: "__pycache__,*.pyc,*.pyo,.pytest_cache,*.seed,*\data\ключи\*,*\keys\*,*\data\users\*,*\data\поток\*,*\data\webcache\*,*\data\банк\платформа\*,*\data\банк_как_настоящий\платформа\*,ЗАПУСК_ОШИБКА.txt,*.log,window-profile\*,WebView2\*"; Flags: recursesubdirs createallsubdirs ignoreversion

