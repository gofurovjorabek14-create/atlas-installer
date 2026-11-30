[Setup]
AppId={{6F2C9A14-3B8E-4D71-A5C0-91E7D2B4F803}
AppName={#AppName}
AppVersion={#AppVer}
AppPublisher=Iki
DefaultDirName={localappdata}\AtlasBankDev
DefaultGroupName=Атлас Банк (разработка)
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile={#Src}\atlas.ico
UninstallDisplayIcon={app}\Atlas.exe
UninstallDisplayName={#AppName}
OutputDir={#Out}
OutputBaseFilename=Atlas-Bank-Dev-Setup-x64
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=2
CloseApplications=no
InfoBeforeFile={#Src}\РАЗРАБОТЧИКАМ.md

