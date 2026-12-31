param(
    [string]$Python = 'python',
    [string]$OutputDirectory = (Join-Path $PSScriptRoot 'dist')
)

$ErrorActionPreference = 'Stop'
# The newest build is always dist\amp-console.exe. The one it replaces moves to dist\archive.
$ampLatest = Join-Path $OutputDirectory 'amp-console.exe'
if (Test-Path -LiteralPath $ampLatest) {
    $ampArchive = Join-Path $OutputDirectory 'archive'
    New-Item -ItemType Directory -Force -Path $ampArchive | Out-Null
    $ampStamp = (Get-Item -LiteralPath $ampLatest).LastWriteTime.ToString('yyyyMMdd-HHmmss')
    Move-Item -LiteralPath $ampLatest -Destination (Join-Path $ampArchive "amp-console-$ampStamp.exe") -Force
}
$ampBuild = Join-Path ([System.IO.Path]::GetTempPath()) 'StartWebcast-AmpConsole-build'
$ampAssets = @('index.html', 'app.js', 'device.js', 'measure.js', 'phone.js', 'phone-mic.html', 'dsp-graphs.js', 'style.css', 'amp-console.ico')

New-Item -ItemType Directory -Force -Path $ampBuild | Out-Null
$ampLicences = Join-Path $ampBuild 'THIRD-PARTY-LICENCES.txt'
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python (Join-Path $PSScriptRoot 'third_party_licences.py') $ampLicences
    if ($LASTEXITCODE -ne 0) { throw 'The licence list could not be written.' }
    $ampArguments = @(
        '--onefile', '--windowed', '--noconfirm', '--name', 'amp-console',
        '--icon', (Join-Path $PSScriptRoot 'amp-console.ico'), '--distpath', $OutputDirectory,
        '--workpath', $ampBuild, '--specpath', $ampBuild,
        '--collect-data', 'webview', '--collect-data', 'pythonnet',
        '--hidden-import', 'clr', '--hidden-import', 'webview.platforms.winforms',
        '--hidden-import', 'webview.platforms.edgechromium'
    )
    $ampArguments += @('--add-data', "${ampLicences}:.")
    foreach ($ampAsset in $ampAssets) {
        $ampArguments += @('--add-data', "$(Join-Path $PSScriptRoot $ampAsset):.")
    }
    & $Python -m PyInstaller @ampArguments (Join-Path $PSScriptRoot 'desktop_app.py')
    if ($LASTEXITCODE -ne 0) {
        throw "Amp Console build failed with exit code $LASTEXITCODE."
    }
} finally {
    Pop-Location
}
