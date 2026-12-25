param(
    [string]$GameDir = "C:\Program Files (x86)\Steam\steamapps\common\Against the Storm"
)

$ErrorActionPreference = "Stop"
$Managed = Join-Path $GameDir "Against the Storm_Data\Managed"
$Csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$OutDll = Join-Path $PSScriptRoot "AtsLiveBridge.dll"
$Src = Join-Path $PSScriptRoot "AtsLiveBridge.cs"

if (-not (Test-Path $Csc)) { throw "csc.exe not found at $Csc" }
if (-not (Test-Path $Managed)) { throw "Managed folder not found at $Managed" }

$Refs = @(
    "mscorlib.dll",
    "netstandard.dll",
    "System.dll",
    "System.Core.dll",
    "Assembly-CSharp.dll",
    "Assembly-CSharp-firstpass.dll",
    "Newtonsoft.Json.dll",
    "Sirenix.Serialization.dll",
    "Sirenix.OdinInspector.Attributes.dll",
    "UniRx.dll",
    "UniTask.dll",
    "UnityEngine.CoreModule.dll",
    "UnityEngine.ImageConversionModule.dll",
    "UnityEngine.PhysicsModule.dll",
    "UnityEngine.dll"
) | ForEach-Object {
    $p = Join-Path $Managed $_
    if (Test-Path $p) { "/reference:`"$p`"" }
}

$args = @(
    "/target:library",
    "/optimize+",
    "/nostdlib+",
    "/noconfig",
    "/out:`"$OutDll`""
) + $Refs + @("`"$Src`"")

Write-Host "Compiling AtsLiveBridge.cs -> $OutDll ..."
& $Csc @args
if ($LASTEXITCODE -ne 0) { throw "Compilation failed with exit code $LASTEXITCODE" }
Get-Item $OutDll | Select-Object Name, Length, LastWriteTime
