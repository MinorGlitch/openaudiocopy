; AppVersion, SourceDir and OutputDir are supplied by build_installers.py.
[Setup]
AppId={{A4F6FD11-127F-49C7-8466-564EC94668F4}
AppName=OpenAudioCopy
AppVersion={#AppVersion}
AppPublisher=Alex Stoyanov
DefaultDirName={localappdata}\Programs\OpenAudioCopy
DefaultGroupName=OpenAudioCopy
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\openaudiocopy.exe
SetupIconFile=..\..\assets\branding\openaudiocopy.ico
LicenseFile=..\..\LICENSE
OutputDir={#OutputDir}
OutputBaseFilename=OpenAudioCopy-{#AppVersion}-windows-x86_64-setup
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
