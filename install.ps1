# wrong-number installer for Windows. No admin rights needed.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/onetrickpony1/wrong-number/main/install.ps1 | iex"
#
# What it does:
#   1. installs uv (https://docs.astral.sh/uv/) if missing: it manages Python for wrong-number
#   2. installs the latest wrong-number release in its own isolated environment, with voice
#      messages if your computer can run them, and its own Python if needed
#   3. puts the wrong-number command on your PATH
# Run it again to update: stop wrong-number first if it is running, and start it again after.
# Uninstall: follow "Uninstall" in https://github.com/onetrickpony1/wrong-number/blob/main/docs/SETUP.md
# (uv tool uninstall wrong-number removes only the program: not its task, sign-in or settings)

# "Continue": Windows PowerShell turns harmless messages from programs into errors under "Stop";
# every step checks $LASTEXITCODE instead
$ErrorActionPreference = "Continue"
$Version = "0.3.0"
$Wheel = "https://github.com/onetrickpony1/wrong-number/releases/download/v$Version/wrong_number-$Version-py3-none-any.whl"
$Python = if ($env:WRONG_NUMBER_PYTHON) { $env:WRONG_NUMBER_PYTHON } else { "3.12" }

function Say($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
# throw, not exit: when run with "irm ... | iex", exit would close the user's PowerShell window
function Fail($msg) { Write-Host "`nwrong-number installer: $msg" -ForegroundColor Red; throw "wrong-number was not installed" }

Say "Installing wrong-number $Version"
if ($env:WRONG_NUMBER_SOURCE) { Say "Using WRONG_NUMBER_SOURCE from your environment: $env:WRONG_NUMBER_SOURCE" }
if ($env:WRONG_NUMBER_PYTHON) { Say "Using WRONG_NUMBER_PYTHON from your environment: $env:WRONG_NUMBER_PYTHON" }

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) { $UV = $uv.Source }
else {
    $cands = @()
    if ($env:UV_INSTALL_DIR) { $cands += (Join-Path $env:UV_INSTALL_DIR "uv.exe"); $cands += (Join-Path $env:UV_INSTALL_DIR "bin\uv.exe") }
    $cands += (Join-Path $env:USERPROFILE ".local\bin\uv.exe")
    $UV = $cands | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $UV) {
        Say "Installing uv (Python manager, from astral.sh)"
        try { Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression }
        catch { Fail "could not download uv: $($_.Exception.Message)" }
        $UV = $cands | Where-Object { Test-Path $_ } | Select-Object -First 1
    }
    if (-not $UV) { Fail "uv was installed but can't be found; open a new window and run this again" }
}

# Before 0.1.1 it was called wrongnumber: remove that copy (settings are kept and moved over)
try { & $UV tool uninstall wrongnumber 2>&1 | Out-Null } catch { }

Say "Installing wrong-number and its packages (Python $Python is downloaded if needed)"
if ($env:WRONG_NUMBER_SOURCE) {
    & $UV tool install --force --python $Python $env:WRONG_NUMBER_SOURCE
    if ($LASTEXITCODE -ne 0) { Fail "installing wrong-number failed (see above)" }
} else {
    # Whether the wrong-number that is installed now has the packages for voice messages
    $Tools = "$(& $UV tool dir)".Trim()
    $HadVoice = $Tools -and (Test-Path (Join-Path $Tools "wrong-number\Lib\site-packages\faster_whisper"))
    & $UV tool install --force --python $Python "wrong-number[voice] @ $Wheel"
    if ($LASTEXITCODE -ne 0) {
        Say "That failed; trying once more"
        & $UV tool install --force --python $Python "wrong-number[voice] @ $Wheel"
    }
    if ($LASTEXITCODE -ne 0) {
        # Installing without voice messages takes them away, so never do that to an install that has them
        if ($HadVoice) { Fail "the update was stopped to keep the voice messages you have, because installing it with them failed (see above). Stop wrong-number if it is running, check your connection and free disk space, then run this again. To go on without voice messages, run '$UV tool uninstall wrong-number' first (your settings stay)." }
        # They need packages that aren't built for every computer (Windows on ARM)
        Say "Installing with voice messages failed (see above): a download failed, or they aren't made for this computer. Installing without them; run this again to retry."
        & $UV tool install --force --python $Python "wrong-number @ $Wheel"
        if ($LASTEXITCODE -ne 0) { Fail "installing wrong-number failed (see above)" }
    }
}

try { & $UV tool update-shell 2>&1 | Out-Null } catch { }
$Bin = (& $UV tool dir --bin).Trim()
$AR = Join-Path $Bin "wrong-number.exe"
if (-not (Test-Path $AR)) { Fail "wrong-number was installed but $AR is missing" }

Say ("Done: " + (& $AR --version))
if (-not (($env:Path -split ";") -contains $Bin)) {
    Write-Host "Open a NEW terminal window so the command is found (it is in $Bin)."
}
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Host "`nClaude Code (claude) was not found. Install it and sign in before using wrong-number."
}
Write-Host "`nIf wrong-number is already running, stop it and start it again to use this version."
Write-Host ""
Write-Host "Next:   wrong-number setup"
# The guide of the installed version: the one on main can describe what isn't in a release yet
$Docs = if ($env:WRONG_NUMBER_SOURCE) { "main" } else { "v$Version" }
Write-Host "Guide:  https://github.com/onetrickpony1/wrong-number/blob/$Docs/docs/SETUP.md"
