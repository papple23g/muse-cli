# Install the Windows review client from this checkout into an existing venv.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Python
)

$ErrorActionPreference = 'Stop'
if (-not $PSScriptRoot -or -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'src/muse_cli/review.py'))) {
    throw 'Run install.ps1 from a pinned checkout of the Windows review edition.'
}
$interpreter = (Get-Item -LiteralPath $Python -ErrorAction Stop).FullName
& $interpreter -c "import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 1)"
if ($LASTEXITCODE -ne 0) { throw 'Select python.exe from a dedicated virtual environment.' }

& $interpreter -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('pip') else 1)"
if ($LASTEXITCODE -eq 0) {
    & $interpreter -m pip install $PSScriptRoot
} else {
    $uv = Get-Command uv -CommandType Application -ErrorAction Stop | Select-Object -First 1
    & $uv.Source pip install --reinstall-package muse-cli --python $interpreter $PSScriptRoot
}
if ($LASTEXITCODE -ne 0) { throw 'The Windows review package could not be installed.' }
$review = Join-Path (Split-Path -Parent $interpreter) 'muse-review.exe'
& $review --version
if ($LASTEXITCODE -ne 0) { throw 'The installed review client did not start.' }
