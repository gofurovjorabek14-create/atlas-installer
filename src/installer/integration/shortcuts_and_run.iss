[Icons]
Name: "{autoprograms}\Атлас Банк (разработка)"; Filename: "{app}\Atlas.exe"; WorkingDir: "{app}"; IconFilename: "{app}\atlas.ico"
Name: "{autoprograms}\Атлас Банк — памятка разработчикам"; Filename: "{app}\РАЗРАБОТЧИКАМ.md"
Name: "{autodesktop}\Атлас Банк (разработка)"; Filename: "{app}\Atlas.exe"; WorkingDir: "{app}"; IconFilename: "{app}\atlas.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "Проверяю WebView2..."; Flags: waituntilterminated skipifdoesntexist
Filename: "{app}\Atlas.exe"; Description: "Запустить Атлас Банк"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent unchecked

