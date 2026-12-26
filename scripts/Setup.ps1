# 安裝到這個資料夾；Python 與套件都放在 runtime，不影響系統。
param(
    [ValidateSet('Codex','Claude','Both','None')]
    [string]$Client = 'None',
    [string]$DbPath = '',
    [switch]$SkipService
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$python = Join-Path $root 'runtime\python\python.exe'
$pythonw = Join-Path $root 'runtime\python\pythonw.exe'
$downloads = Join-Path $root 'runtime\downloads'

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program $($Arguments -join ' ') failed." }
}
function Get-VerifiedFile([string]$Url, [string]$Hash) {
    $target = Join-Path $downloads (Split-Path -Leaf $Url)
    if (-not (Test-Path -LiteralPath $target)) { Invoke-WebRequest -Uri $Url -OutFile $target -UseBasicParsing }
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $Hash) { throw "SHA256 mismatch: $target" }
    $target
}

New-Item -ItemType Directory -Force -Path $downloads | Out-Null
if (-not (Test-Path -LiteralPath $python)) {
    $zip = Get-VerifiedFile 'https://www.python.org/ftp/python/3.13.14/python-3.13.14-embed-amd64.zip' '90B4E5B9898B72D744650524BFF92377C367F44BD5FBD09E3148656C080AD907'
    Expand-Archive -LiteralPath $zip -DestinationPath (Split-Path -Parent $python) -Force
}
[IO.File]::WriteAllText((Join-Path $root 'runtime\python\python313._pth'), "python313.zip`n.`nLib/site-packages`n../../src`nimport site`n")
$pip = Get-VerifiedFile 'https://files.pythonhosted.org/packages/c9/bc/b7db44f5f39f9d0494071bddae6880eb645970366d0a200022a1a93d57f5/pip-25.0.1-py3-none-any.whl' 'C46EFD13B6AA8279F33F2864459C8CE587EA6A1A59EE20DE055868D8F7688F7F'
Invoke-Checked $python @('-m', 'zipfile', '-e', $pip, (Join-Path $root 'runtime\python\Lib\site-packages'))
Invoke-Checked $python @('-m', 'pip', 'install', '--quiet', '--no-warn-script-location', 'setuptools==84.0.0', 'wheel==0.48.0')
Invoke-Checked $python @('-m', 'pip', 'install', '--quiet', '--no-build-isolation', '--no-warn-script-location', '-r', (Join-Path $root 'requirements.txt'))

$configure = @('-X', 'utf8', (Join-Path $PSScriptRoot 'configure.py'))
if ($DbPath) { $configure += @('--db-path', $DbPath) }
Invoke-Checked $python $configure
Invoke-Checked $python @('-X', 'utf8', (Join-Path $PSScriptRoot 'verify.py'))

$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $root 'LINE 本機聊天紀錄.lnk'))
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '-X utf8 "' + (Join-Path $root 'src\desktop_viewer.py') + '"'
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = (Join-Path $root 'web\assets\icons\line-archive.ico') + ',0'
$shortcut.Save()

if (-not $SkipService) {
    & (Join-Path $PSScriptRoot 'Manage-Service.ps1') -Action Install
    & (Join-Path $PSScriptRoot 'Manage-Service.ps1') -Action Start
}

$server = @($python, '-X', 'utf8', (Join-Path $root 'src\line_mcp_server.py'))
$homes = @{
    Codex  = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
    Claude = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $HOME '.claude' }
}
foreach ($name in $(if ($Client -eq 'Both') { 'Codex', 'Claude' } elseif ($Client -ne 'None') { $Client })) {
    if ($name -eq 'Codex') { Invoke-Checked 'codex' (@('mcp', 'add', 'line-local', '--') + $server) }
    else { Invoke-Checked 'claude' (@('mcp', 'add', '--scope', 'user', 'line-local', '--') + $server) }
    $skill = Join-Path $homes[$name] 'skills\line-messages'
    New-Item -ItemType Directory -Force -Path $skill | Out-Null
    $text = [IO.File]::ReadAllText((Join-Path $root 'skills\line-messages\SKILL.md')).Replace('{{ARCHIVE_ROOT}}', $root.Replace('\', '/'))
    [IO.File]::WriteAllText((Join-Path $skill 'SKILL.md'), $text)
}
Write-Host 'Done. Open the shortcut in this folder and choose the chats to keep.'
