; Установщик ZapretXmel — Inno Setup 6.
;
; Собирается из `tools/build_release.py`, который передаёт сюда версию и пути:
;   ISCC /DAppVersion=0.4.0 /DFileVersion=0.4.0.0 /DSourceDir=... /DOutputDir=... /DRoot=...
;
; Ставит сборку папкой (PyInstaller --onedir): она запускается вдвое быстрее
; однофайловой — ей не нужно при каждом запуске распаковывать полсотни мегабайт
; во временную папку под проверкой антивируса.
;
; Программа обновляет себя через этот же установщик: скачивает новый, запускает
; его в тихом режиме и закрывается. Поэтому установщик ждёт её выхода, а не
; спрашивает, и сам запускает новую версию, если его попросили (/LAUNCH=1).

#ifndef AppVersion
  #error Версию передаёт tools/build_release.py: /DAppVersion=...
#endif

#define AppName "ZapretXmel"
#define AppExe "ZapretXmel.exe"
#define StatusExe "ZapretXmelStatusService.exe"
; Тот же мьютекс, что занимает запущенная программа (app/core/singleton.py).
#define AppMutex "Local\ZapretXmel.SingleInstance"

[Setup]
; Идентификатор менять нельзя: по нему новая версия находит старую и ставится
; поверх, а не рядом.
AppId={{C36BF218-56AE-471C-BE5A-FBCAF3AB3348}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=igorxmel
AppPublisherURL=https://github.com/igorxmel/ZapretXmel
AppSupportURL=https://github.com/igorxmel/ZapretXmel/issues
AppUpdatesURL=https://github.com/igorxmel/ZapretXmel/releases
VersionInfoVersion={#FileVersion}
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
; Программа без прав администратора не работает: служба, драйвер WinDivert.
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=ZapretXmel-Windows-Setup
SetupIconFile={#Root}\assets\logo.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Закрытие программы установщик не берёт на себя: она закрывается сама и
; гасит прокси и обход, а снятая насильно оставила бы их сиротами.
CloseApplications=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Ярлык на рабочем столе"

[InstallDelete]
; Библиотеки прошлой версии убираем целиком: иначе от неё оставались бы
; файлы, которых в новой уже нет, и Python мог бы подхватить старые модули.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

; SCM запускает бинарник из защищённого каталога Windows, даже если
; пользователь выбрал для GUI другую папку.
Source: "{#StatusHelper}"; DestDir: "{sys}"; DestName: "{#StatusExe}"; Flags: ignoreversion

[INI]
Filename: "{app}\protected-core.ini"; Section: "Layout"; Key: "Core"; String: "protected"; Check: UsesProtectedCore; Flags: uninsdeletesection

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Обновление из самой программы: она закрылась и просит запустить новую версию
; с теми же флагами — остаться в трее, поднять обход и прокси.
Filename: "{app}\{#AppExe}"; Parameters: "{param:LAUNCHARGS|}"; Flags: nowait; Check: RelaunchAfterUpdate
Filename: "{app}\{#AppExe}"; Description: "Запустить {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Первым делом — то, что программа принесла в систему сама: служба zapret,
; драйвер, автозапуск, прокси, ядро и настройки. Установщик о них не знает, а
; служба без этого продолжала бы работать с удалёнными файлами.
Filename: "{app}\{#AppExe}"; Parameters: "--uninstall"; Flags: runhidden waituntilterminated; RunOnceId: "ZapretXmelCleanup"

[UninstallDelete]
Type: files; Name: "{app}\protected-core.ini"
Type: dirifempty; Name: "{app}"

[Code]
function UsesProtectedCore(): Boolean;
begin
  Result := (CompareText(ExpandConstant('{app}'),
                         ExpandConstant('{commonpf64}\{#AppName}')) = 0) and
            not FileExists(ExpandConstant('{app}\location.txt'));
end;

function AppRunning(): Boolean;
begin
  Result := CheckForMutexes('{#AppMutex}');
end;

{ Ждёт, пока программа закроется. True — закрылась. }
function WaitForExit(Seconds: Integer): Boolean;
var
  Tick: Integer;
begin
  Tick := 0;
  while AppRunning() and (Tick < Seconds * 2) do
  begin
    Sleep(500);
    Tick := Tick + 1;
  end;
  Result := not AppRunning();
end;

{ Тихий режим — это обновление из самой программы: она уже закрывается, ждём.
  Обычная установка — человек запустил установщик сам: просим закрыть. }
function ProgramClosed(): Boolean;
begin
  if WizardSilent() then
  begin
    Result := WaitForExit(60);
    Exit;
  end;

  Result := True;
  while AppRunning() do
    if MsgBox('ZapretXmel сейчас запущен. Закройте его — в том числе из значка в трее — ' +
              'и нажмите «Повтор».', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
end;

function StatusHelper(Args: String): Boolean;
var
  Exe: String;
  ExitCode: Integer;
begin
  Exe := ExpandConstant('{sys}\{#StatusExe}');
#if VER >= EncodeVer(7, 0, 0)
  if not FileExists(ApplyPathRedirRulesForCurrentProcess(True, Exe)) then
#else
  if not FileExists(Exe) then
#endif
  begin
    Log(Format('Фоновая служба: отсутствует %s', [Exe]));
    Result := Args <> '--install';
    Exit;
  end;
#if VER >= EncodeVer(7, 0, 0)
  Result := ExecWithNativeSysDir(Exe, Args, ExpandConstant('{win}'), SW_HIDE,
                                ewWaitUntilTerminated, ExitCode) and (ExitCode = 0);
#else
  Result := Exec(Exe, Args, ExpandConstant('{win}'), SW_HIDE,
                 ewWaitUntilTerminated, ExitCode) and (ExitCode = 0);
#endif
  if not Result then
    Log(Format('Фоновая служба: %s завершилось с кодом %d', [Args, ExitCode]));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not StatusHelper('--stop-installed') then
    Result := 'Не удалось остановить фоновую службу ZapretXmel для обновления.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssPostInstall then
    Exit;
  if not StatusHelper('--install') then
    RaiseException('Не удалось установить фоновую службу ZapretXmel.');
  if UsesProtectedCore() and FileExists(ExpandConstant('{app}\core\bin\winws2.exe')) then
    StatusHelper('--approve-core');
end;

function InitializeSetup(): Boolean;
begin
  Result := ProgramClosed();
end;

function InitializeUninstall(): Boolean;
begin
  Result := True;
  while AppRunning() do
    if MsgBox('ZapretXmel сейчас запущен. Закройте его — в том числе из значка в трее — ' +
              'и нажмите «Повтор».', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  Result := StatusHelper('--remove');
  if not Result then
    MsgBox('Не удалось удалить фоновую службу ZapretXmel.', mbError, MB_OK);
end;

function RelaunchAfterUpdate(): Boolean;
begin
  Result := WizardSilent() and (ExpandConstant('{param:LAUNCH|0}') = '1');
end;
