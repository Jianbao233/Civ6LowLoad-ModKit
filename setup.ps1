[CmdletBinding()]
param([string]$Python, [string]$GameRoot)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$probe = 'import sys; sys.getwindowsversion(); sys.exit(int(not (sys.maxsize>2**32 and (3,11)<=sys.version_info[:2]<=(3,13))))'
$venv = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $venv -PathType Leaf)) {
    $flags = @()
    if (!$Python) {
        if (Get-Command py.exe -ErrorAction SilentlyContinue) {
            foreach ($v in @('-3.12','-3.11','-3.13')) {
                try { & py.exe $v -c $probe 2>$null } catch { continue }
                if (!$LASTEXITCODE) { $Python = 'py.exe'; $flags = @($v); break }
            }
        }
        if (!$Python) { $Python = 'python.exe' }
    }
    & $Python @flags -c $probe
    if ($LASTEXITCODE) { throw 'Provide Python x64 3.11-3.13 with -Python PATH.' }
    & $Python @flags -m venv .venv
    if ($LASTEXITCODE) { throw 'Failed to create the project virtual environment.' }
}
& $venv -c $probe
if ($LASTEXITCODE) { throw 'Invalid project virtual environment.' }
& $venv -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.txt
if ($LASTEXITCODE) { throw 'Could not install Python dependencies.' }
$opts = @()
if ($GameRoot) { $opts = @('--game-root',$GameRoot) }
& $venv -B -X utf8 community.py doctor --build @opts
if ($LASTEXITCODE) { throw 'Preflight failed. Read AGENTS.md before proceeding.' }
