# quality-gate.ps1 — deterministic quality gate for Codex roles
#
# Purpose: run this after edits (Trellis Phase 2.2 quality check) to execute the
#   right gates based on which files changed (kept in sync with .github/workflows/ci.yml).
# This is the "final consistency by engineering facts" check from AGENTS.md:
#   gates are facts, not agent opinions.
#
# Usage (from repo root):
#   pwsh -File .codex/hooks/quality-gate.ps1
#
# ASCII-only on purpose: Windows PowerShell 5.1 reads .ps1 with the system ANSI
#   code page, which corrupts non-ASCII source. See lesson ledger L-0003.
#
# Exit 0 = all selected gates passed. Non-zero = a gate failed (fix before delivering).

$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel) 2>$null
if (-not $repo) { $repo = (Get-Location).Path }

# Changed files vs HEAD (staged + unstaged + untracked).
$changed = @()
$changed += git diff --name-only HEAD 2>$null
$changed += git ls-files --others --exclude-standard 2>$null
$changed = $changed | Where-Object { $_ } | Sort-Object -Unique

if (-not $changed) {
    Write-Host "[quality-gate] no changed files; nothing to check."
    exit 0
}

$touchBackend  = $changed | Where-Object { $_ -like 'backend/*' }
$touchFrontend = $changed | Where-Object { $_ -like 'frontend/*' }
$touchMigration = $changed | Where-Object { $_ -like 'backend/app/models/*' -or $_ -like 'backend/alembic/*' }

$failed = $false

function Run-Gate([string]$label, [string]$dir, [string]$cmd) {
    Write-Host "[quality-gate] $label : $cmd"
    Push-Location (Join-Path $repo $dir)
    try {
        Invoke-Expression $cmd
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[quality-gate] FAILED: $label (exit $LASTEXITCODE)"
            $script:failed = $true
        }
    } finally {
        Pop-Location
    }
}

if ($touchBackend) {
    Run-Gate "backend lint"  "backend" "ruff check app/"
    Run-Gate "backend tests" "backend" "python -m pytest tests/ -q"
    if ($touchMigration) {
        Run-Gate "alembic upgrade" "backend" "alembic upgrade head"
    }
}

if ($touchFrontend) {
    Run-Gate "frontend lint"  "frontend" "npm run lint"
    Run-Gate "frontend tests" "frontend" "npm test"
    Run-Gate "frontend build" "frontend" "npm run build"
}

if ($failed) {
    Write-Host "[quality-gate] RESULT: FAILED - fix before delivering to Supervisor."
    exit 1
}
Write-Host "[quality-gate] RESULT: PASS"
exit 0
