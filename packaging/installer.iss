; Inno Setup script for Slide Label Renamer 3 — compiled by build_windows.ps1,
; which passes AppSource (the built app folder) and OutDir.
; Installs for the current user only, so no admin rights are needed.

#ifndef AppSource
  #define AppSource "dist\Slide Label Renamer 3"
#endif
#ifndef OutDir
  #define OutDir "dist"
#endif
#define AppName "Slide Label Renamer 3"
#define AppExe "Slide Label Renamer 3.exe"

[Setup]
AppId={{6E0C2B7A-3F4D-4C1B-9B57-5C1D2E8A9F31}
AppName={#AppName}
AppVersion=3.0
AppPublisher=Lab tools
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutDir}
OutputBaseFilename=Slide-Label-Renamer-3-Setup
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}

[Tasks]
Name: "desktopicon"; Description: "Put an icon on the desktop"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#AppSource}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start {#AppName} now"; Flags: nowait postinstall skipifsilent
