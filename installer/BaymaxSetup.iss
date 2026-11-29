; ============================================================
;  Installer di Baymax (Inno Setup 6)
;  Per ricrearlo: apri questo file con Inno Setup e premi Compile,
;  oppure da terminale:  ISCC.exe BaymaxSetup.iss
;  Il risultato finisce in  installer\Output\BaymaxSetup.exe
; ============================================================

#define AppName "Baymax"
#define AppVersion "1.0.0"
#define AppPublisher "Progetto scolastico"
#define AppExe "Baymax.exe"
#define Src "..\app"

[Setup]
AppId={{ADB7CC9B-93C5-4F41-B2AF-FD83DA5C675C}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
; Installazione nella cartella dell'utente: non servono permessi da amministratore
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
SetupIconFile={#Src}\logo.ico
OutputDir=Output
OutputBaseFilename=BaymaxSetup
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "italian"; MessagesFile: "compiler:Languages\Italian.isl"

[Tasks]
Name: "desktopicon"; Description: "Crea un'icona sul desktop"; GroupDescription: "Icone aggiuntive:"

[Files]
; Solo il programma e l'icona. Il file .env con la chiave NON viene incluso:
; lo crea l'installer con la chiave che inserisce chi installa.
Source: "{#Src}\dist\{#AppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Src}\logo.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\logo.ico"
Name: "{group}\Disinstalla {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\logo.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Avvia Baymax"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{app}\.env"

[Code]
var
  KeyPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  KeyPage := CreateInputQueryPage(wpSelectTasks,
    'Chiave di Google Gemini',
    'Baymax usa Gemini per parlare con te.',
    'Incolla qui la tua chiave API di Gemini (la trovi gratis su aistudio.google.com).' + #13#10 +
    'Puoi anche lasciarla vuota e aggiungerla più tardi nel file .env della cartella di installazione.');
  KeyPage.Add('Chiave API:', True);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Key, EnvFile: String;
begin
  if CurStep = ssPostInstall then
  begin
    Key := Trim(KeyPage.Values[0]);
    EnvFile := ExpandConstant('{app}\.env');
    if Key <> '' then
      SaveStringToFile(EnvFile, 'GEMINI_API_KEY=' + Key + #13#10, False)
    else if not FileExists(EnvFile) then
      SaveStringToFile(EnvFile, 'GEMINI_API_KEY=incolla-qui-la-tua-chiave' + #13#10, False);
  end;
end;

