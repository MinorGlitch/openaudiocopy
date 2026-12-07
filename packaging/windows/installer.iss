; AppVersion, AppNumber (its numeric part), AppArch (x86_64 or arm64), SourceDir
; and OutputDir are supplied by build_installers.py. The arm64 installer needs
; ARM Windows; the x86_64 one also installs there, under emulation.
[Setup]
AppId={{A4F6FD11-127F-49C7-8466-564EC94668F4}
AppName=OpenAudioCopy
AppVersion={#AppVersion}
VersionInfoVersion={#AppNumber}
AppPublisher=Alex Stoyanov
DefaultDirName={localappdata}\Programs\OpenAudioCopy
DefaultGroupName=OpenAudioCopy
PrivilegesRequired=lowest
#if AppArch == "arm64"
ArchitecturesAllowed=arm64
ArchitecturesInstallIn64BitMode=arm64
#else
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#endif
UninstallDisplayIcon={app}\openaudiocopy.exe
SetupIconFile=..\..\assets\branding\openaudiocopy.ico
LicenseFile=..\..\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=OpenAudioCopy-{#AppVersion}-windows-{#AppArch}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\OpenAudioCopy"; Filename: "{app}\openaudiocopy.exe"
Name: "{group}\Uninstall OpenAudioCopy"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\openaudiocopy.exe"; Description: "Launch OpenAudioCopy"; Flags: nowait postinstall skipifsilent
