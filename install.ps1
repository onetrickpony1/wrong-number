# agentroom installer for Windows. No admin rights needed.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/onetrickpony1/agentroom/main/install.ps1 | iex"
#
# What it does:
#   1. installs uv (https://docs.astral.sh/uv/) if missing: it manages Python for agentroom
#   2. installs agentroom in its own isolated environment, with its own Python if needed
#   3. puts the agentroom command on your PATH
# Run it again to update. Uninstall: uv tool uninstall agentroom

# "Continue": Windows PowerShell turns harmless messages from programs into errors under "Stop";
# every step checks $LASTEXITCODE instead
$ErrorActionPreference = "Continue"
$Source = if ($env:AGENTROOM_SOURCE) { $env:AGENTROOM_SOURCE } else { "agentroom @ https://github.com/onetrickpony1/agentroom/archive/refs/heads/main.zip" }
$Python = if ($env:AGENTROOM_PYTHON) { $env:AGENTROOM_PYTHON } else { "3.12" }

function Say($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
# throw, not exit: when run with "irm ... | iex", exit would close the user's PowerShell window
function Fail($msg) { Write-Host "`nagentroom installer: $msg" -ForegroundColor Red; throw "agentroom was not installed" }

Say "Installing agentroom"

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

Say "Installing agentroom and its packages (Python $Python is downloaded if needed)"
& $UV tool install --force --python $Python $Source
if ($LASTEXITCODE -ne 0) { Fail "installing agentroom failed (see above)" }

try { & $UV tool update-shell 2>&1 | Out-Null } catch { }
$Bin = (& $UV tool dir --bin).Trim()
$AR = Join-Path $Bin "agentroom.exe"
if (-not (Test-Path $AR)) { Fail "agentroom was installed but $AR is missing" }

Say ("Done: " + (& $AR --version))
if (-not (($env:Path -split ";") -contains $Bin)) {
    Write-Host "Open a NEW terminal window so the command is found (it is in $Bin)."
}
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Host "`nClaude Code (claude) was not found. Install it and sign in before using agentroom."
}
Write-Host ""
Write-Host "Next:   agentroom setup"
Write-Host "Guide:  https://github.com/onetrickpony1/agentroom/blob/main/docs/SETUP.md"
