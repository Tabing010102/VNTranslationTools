# Pack an executable with Enigma Virtual Box (console) and embed a list of
# files into %DEFAULT FOLDER%. The project file is written next to the output.
# EVB reads the project as windows-1252, so keep all paths ASCII.
#
# Usage:
#   pwsh -File .\misc\make_evb.ps1 -InputExe C:\x\KOISOKU1.exe -OutputExe C:\x\out\KOISOKU_EVB.exe -Files C:\x\winmm.dll,C:\x\data.pac
param(
    [Parameter(Mandatory)] [string] $InputExe,
    [Parameter(Mandatory)] [string] $OutputExe,
    [string[]] $Files = @(),
    [string] $Console = 'C:\Program Files (x86)\Enigma Virtual Box\enigmavbconsole.exe'
)
$ErrorActionPreference = 'Stop'
function Esc([string] $s) { [Security.SecurityElement]::Escape($s) }
foreach ($p in @($InputExe) + @($Files)) {
    if ($p -match '[^\x20-\x7E]') { throw "Non-ASCII path: $p" }
    if (-not (Test-Path -LiteralPath $p)) { throw "Missing: $p" }
}
$entries = foreach ($f in $Files) {
    @"
          <File>
            <Type>2</Type>
            <Name>$(Esc ([IO.Path]::GetFileName($f)))</Name>
            <File>$(Esc $f)</File>
            <ActiveX>False</ActiveX>
            <ActiveXInstall>False</ActiveXInstall>
            <Action>0</Action>
            <OverwriteDateTime>False</OverwriteDateTime>
            <OverwriteAttributes>False</OverwriteAttributes>
            <PassCommandLine>False</PassCommandLine>
            <HideFromDialogs>0</HideFromDialogs>
          </File>
"@
}
$registries = foreach ($n in 'Classes', 'User', 'Machine', 'Users', 'Config') {
    @"
      <Registry>
        <Type>1</Type>
        <Virtual>True</Virtual>
        <Name>$n</Name>
        <ValueType>0</ValueType>
        <Value/>
        <Registries/>
      </Registry>
"@
}
$xml = @"
<?xml version="1.0" encoding="windows-1252"?>
<>
  <InputFile>$(Esc $InputExe)</InputFile>
  <OutputFile>$(Esc $OutputExe)</OutputFile>
  <Files>
    <Enabled>True</Enabled>
    <DeleteExtractedOnExit>False</DeleteExtractedOnExit>
    <CompressFiles>False</CompressFiles>
    <Files>
      <File>
        <Type>3</Type>
        <Name>%DEFAULT FOLDER%</Name>
        <Action>0</Action>
        <OverwriteDateTime>False</OverwriteDateTime>
        <OverwriteAttributes>False</OverwriteAttributes>
        <HideFromDialogs>0</HideFromDialogs>
        <Files>
$($entries -join "`r`n")
        </Files>
      </File>
    </Files>
  </Files>
  <Registries>
    <Enabled>False</Enabled>
    <Registries>
$($registries -join "`r`n")
    </Registries>
  </Registries>
  <Packaging>
    <Enabled>False</Enabled>
  </Packaging>
  <Options>
    <ShareVirtualSystem>False</ShareVirtualSystem>
    <MapExecutableWithTemporaryFile>True</MapExecutableWithTemporaryFile>
    <TemporaryFileMask/>
    <AllowRunningOfVirtualExeFiles>True</AllowRunningOfVirtualExeFiles>
    <ProcessesOfAnyPlatforms>False</ProcessesOfAnyPlatforms>
  </Options>
  <Storage>
    <Files>
      <Enabled>False</Enabled>
      <Folder>%DEFAULT FOLDER%\</Folder>
      <RandomFileNames>False</RandomFileNames>
      <EncryptContent>False</EncryptContent>
    </Files>
  </Storage>
</>
"@
$outDir = Split-Path -Parent $OutputExe
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$project = [IO.Path]::ChangeExtension($OutputExe, '.evb')
[IO.File]::WriteAllText($project, ($xml -replace "(?<!`r)`n", "`r`n"), [Text.Encoding]::GetEncoding(1252))
Remove-Item -LiteralPath $OutputExe -ErrorAction SilentlyContinue
$log = & $Console $project 2>&1 | Out-String
if (-not (Test-Path -LiteralPath $OutputExe)) { throw "EVB did not create $OutputExe`n$log" }
"{0}: {1:N0} bytes, SHA-256 {2}" -f $OutputExe, (Get-Item -LiteralPath $OutputExe).Length, (Get-FileHash -LiteralPath $OutputExe).Hash
