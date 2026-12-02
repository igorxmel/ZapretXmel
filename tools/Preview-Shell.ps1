# Запуск локальной оболочки в ZapretXmel с поддержкой --preview-shell.
param(
    [Parameter(Mandatory)]
    [string]$App,
    [Parameter(Mandatory)]
    [string]$Shell
)

$ErrorActionPreference = 'Stop'
$exe = Get-Item -LiteralPath $App
$folder = Get-Item -LiteralPath $Shell
if ($exe.PSIsContainer -or $exe.Extension -ne '.exe') {
    throw 'В -App укажите путь к ZapretXmel.exe.'
}
if (-not $folder.PSIsContainer -or
    -not (Test-Path -LiteralPath (Join-Path $folder.FullName 'manifest.json') -PathType Leaf)) {
    throw 'В -Shell укажите папку оболочки с manifest.json.'
}
& $exe.FullName "--preview-shell=$($folder.FullName)"
