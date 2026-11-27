# wrongnumber installer for Windows. No admin rights needed.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/onetrickpony1/wrongnumber/main/install.ps1 | iex"
#
# What it does:
#   1. installs uv (https://docs.astral.sh/uv/) if missing: it manages Python for wrongnumber
#   2. installs wrongnumber in its own isolated environment, with its own Python if needed
#   3. puts the wrongnumber command on your PATH
# Run it again to update. Uninstall: uv tool uninstall wrongnumber

# "Continue": Windows PowerShell turns harmless messages from programs into errors under "Stop";
# every step checks $LASTEXITCODE instead
$ErrorActionPreference = "Continue"
$Source = if ($env:WRONGNUMBER_SOURCE) { $env:WRONGNUMBER_SOURCE } else { "wrongnumber[voice] @ https://github.com/onetrickpony1/wrongnumber/archive/refs/heads/main.zip" }
$Python = if ($env:WRONGNUMBER_PYTHON) { $env:WRONGNUMBER_PYTHON } else { "3.12" }

function Say($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
# throw, not exit: when run with "irm ... | iex", exit would close the user's PowerShell window
function Fail($msg) { Write-Host "`nwrongnumber installer: $msg" -ForegroundColor Red; throw "wrongnumber was not installed" }

Say "Installing wrongnumber"

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) { $UV = $uv.Source }
else {
    $cand = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (-not (Test-Path $cand)) {
        Say "Installing uv (Python manager, from astral.sh)"
        try { Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression }
        catch { Fail "could not download uv: $($_.Exception.Message)" }
    }
    if (Test-Path $cand) { $UV = $cand } else { Fail "uv was installed but can't be found; open a new window and run this again" }
}

Say "Installing wrongnumber and its packages (Python $Python is downloaded if needed)"
& $UV tool install --force --python $Python $Source
if ($LASTEXITCODE -ne 0) { Fail "installing wrongnumber failed (see above)" }

try { & $UV tool update-shell 2>&1 | Out-Null } catch { }
$Bin = (& $UV tool dir --bin).Trim()
$AR = Join-Path $Bin "wrongnumber.exe"
if (-not (Test-Path $AR)) { Fail "wrongnumber was installed but $AR is missing" }

Say ("Done: " + (& $AR --version))
if (-not (($env:Path -split ";") -contains $Bin)) {
    Write-Host "Open a NEW terminal window so the command is found (it is in $Bin)."
}
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Host "`nClaude Code (claude) was not found. Install it and sign in before using wrongnumber."
}
Write-Host ""
Write-Host "Next:   wrongnumber setup"
Write-Host "Guide:  https://github.com/onetrickpony1/wrongnumber/blob/main/docs/SETUP.md"
