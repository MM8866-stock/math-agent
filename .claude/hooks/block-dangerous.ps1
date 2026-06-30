# block-dangerous.ps1 -- PreToolUse hard guardrail
#
# Invoked by .claude/settings.json PreToolUse hook. Blocks high-risk operations:
#   - Destructive Bash commands (rm -rf / git reset --hard / git clean -f /
#     push --force / alembic downgrade / SQL DROP|TRUNCATE / overwrite .env)
#   - Edit/Write touching sensitive files (.env / keys / dependency lock files)
#
# Protocol: stdin receives Claude Code PreToolUse JSON.
#   - exit 2 + stderr text = block and feed the reason back to the model.
#   - exit 0 = allow.
#
# Design: prompt rules are soft and get ignored; hooks are the hard guardrail.
# See AGENTS.md "multi-agent collaboration spec" and CLAUDE.md.
#
# NOTE: keep this script ASCII-only. Windows PowerShell 5.1 reads .ps1 as the
# system ANSI codepage; non-ASCII string literals get mangled and break parsing.

$ErrorActionPreference = 'Stop'

try {
    $raw = [Console]::In.ReadToEnd()
    if ([string]::IsNullOrWhiteSpace($raw)) { exit 0 }
    $payload = $raw | ConvertFrom-Json
} catch {
    # On parse failure, allow -- never let the guardrail itself block normal work.
    exit 0
}

$toolName = [string]$payload.tool_name
$ti = $payload.tool_input

function Deny([string]$reason) {
    [Console]::Error.WriteLine("[block-dangerous] BLOCKED: $reason")
    exit 2
}

# ---- 1. Destructive Bash commands ----
if ($toolName -eq 'Bash') {
    $cmd = [string]$ti.command
    # Strip quoted string segments before matching, so danger keywords that only
    # appear inside text (e.g. a `git commit -m "...rm -rf..."` message, an echo,
    # or a doc string) do not trigger a false block. Real destructive operations
    # (rm -rf build/, git push --force) are unquoted and still match. See L-0004.
    $scan = $cmd -replace "'[^']*'", ' ' -replace '"[^"]*"', ' '
    if (-not [string]::IsNullOrWhiteSpace($scan)) {
        $patterns = @(
            @{ rx = 'rm\s+(-[a-zA-Z]*\s+)*-?[a-zA-Z]*r[a-zA-Z]*f'; msg = 'rm -rf recursive force delete' },
            @{ rx = 'rm\s+(-[a-zA-Z]*\s+)*-?[a-zA-Z]*f[a-zA-Z]*r';  msg = 'rm -fr recursive force delete' },
            @{ rx = 'git\s+reset\s+--hard';                          msg = 'git reset --hard discards changes' },
            @{ rx = 'git\s+clean\s+-[a-zA-Z]*f';                     msg = 'git clean -f deletes untracked files' },
            @{ rx = 'git\s+push\s+.*--force(?!-with-lease)';         msg = 'git push --force overwrites remote' },
            @{ rx = 'git\s+push\s+.*-f(\s|$)';                       msg = 'git push -f overwrites remote' },
            @{ rx = 'alembic\s+downgrade';                           msg = 'alembic downgrade rolls back migration' },
            @{ rx = 'DROP\s+(TABLE|DATABASE|SCHEMA)';                msg = 'SQL DROP table/database' },
            @{ rx = 'TRUNCATE\s+TABLE';                              msg = 'SQL TRUNCATE clears table' },
            @{ rx = '>\s*\.env';                                     msg = 'redirect overwrites .env' }
        )
        foreach ($p in $patterns) {
            if ($scan -match $p.rx) {
                Deny("$($p.msg). If truly required, ask the user to authorize it explicitly in the main session. Command: $cmd")
            }
        }
    }
}

# ---- 2. Edit/Write touching sensitive files ----
if ($toolName -eq 'Edit' -or $toolName -eq 'Write' -or $toolName -eq 'MultiEdit') {
    $path = [string]$ti.file_path
    if (-not [string]::IsNullOrWhiteSpace($path)) {
        $norm = $path.Replace('\', '/')
        $sensitive = @(
            @{ rx = '(^|/)\.env(\.|$)';            msg = '.env environment/secret file' },
            @{ rx = '(^|/)\.env\.local';           msg = '.env.local' },
            @{ rx = '\.(pem|key|p12|pfx)$';        msg = 'private key / certificate file' },
            @{ rx = '(^|/)id_rsa';                 msg = 'SSH private key' },
            @{ rx = '(^|/)requirements\.txt$';     msg = 'requirements.txt dependency lock' },
            @{ rx = '(^|/)package-lock\.json$';    msg = 'package-lock.json dependency lock' },
            @{ rx = '(^|/)poetry\.lock$';          msg = 'poetry.lock dependency lock' }
        )
        foreach ($s in $sensitive) {
            if ($norm -match $s.rx) {
                Deny("write to $($s.msg) ($path). Changing secrets/locks needs explicit user authorization to avoid leakage or supply-chain risk.")
            }
        }
    }
}

exit 0
