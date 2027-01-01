# AI Workstation - Sync and Deploy
# Brings the workstation's repo checkout up to date, then optionally runs
# scripts/deploy-all.sh there over SSH.
#
# Deployment model (#281): the host runs from ONE git checkout,
#   /srv/src/src/beta-workstation   (= /home/kasemo/share/src/beta-workstation)
# and it is updated with `git pull` (the same as scripts/update.sh). The systemd
# units, the loadout-manager (HOST_COMPOSE_DIR) and the runbooks all use it.
# The default -Method Pull only asks that checkout to fast-forward, so push your
# commits to GitHub first.
#
# -Method Archive / Rsync copy files instead, for a target that is NOT a git
# checkout (e.g. a scratch directory given with -RemoteDir). Copying into the
# git checkout leaves it dirty and breaks the next `git pull`, so both refuse a
# target that has .git unless -Force is given.
#
# Usage (from the repo root in PowerShell):
#   $env:WORKSTATION_HOST = 'kasemo@kovati.home.arpa'   # or an ~/.ssh/config alias
#   .\sync-and-deploy.ps1                          # host: git pull --ff-only
#   .\sync-and-deploy.ps1 -DryRun                  # show what would happen, change nothing
#   .\sync-and-deploy.ps1 -Deploy                  # pull + deploy all phases
#   .\sync-and-deploy.ps1 -Deploy -From 08         # pull + deploy from phase 08
#   .\sync-and-deploy.ps1 -Deploy -Phase 13        # pull + deploy phase 13 only
#   .\sync-and-deploy.ps1 -Deploy -DryRun          # list the phases deploy-all.sh would run
#   .\sync-and-deploy.ps1 -Host adapress -RemoteDir /tmp/bw-test -Method Archive
#
# Options:
#   -RemoteHost (alias -Host)  ssh target; default $env:WORKSTATION_HOST (required)
#   -RemoteDir                 checkout on the host; default $env:WORKSTATION_REPO_DIR,
#                              else /srv/src/src/beta-workstation
#   -Method Pull|Archive|Rsync Pull (default): git pull --ff-only on the host.
#                              Archive: stream `git archive HEAD` into `tar -x` (committed
#                              files only; never ships .env or other untracked files).
#                              Rsync: the working tree, uncommitted changes included.
#   -Delete                    Rsync only: delete host files that are gone locally
#                              (excluded paths are never deleted). The target must be a
#                              directory that this script made or found empty (it has
#                              the marker .synced-copy).
#   -Force                     allow Archive/Rsync into a git checkout, and -Delete in a
#                              directory without that marker, which it then gets.

[CmdletBinding()]
param(
    [Alias('Host')]
    [string]$RemoteHost = $env:WORKSTATION_HOST,
    [string]$RemoteDir  = $(if ($env:WORKSTATION_REPO_DIR) { $env:WORKSTATION_REPO_DIR } else { '/srv/src/src/beta-workstation' }),
    [ValidateSet('Pull', 'Archive', 'Rsync')]
    [string]$Method = 'Pull',
    [switch]$Deploy,
    [switch]$SyncOnly,
    [switch]$Validate,
    [switch]$DryRun,
    [switch]$Delete,
    [switch]$Force,
    [ValidatePattern('^(\d{2})?$')]
    [string]$From  = "",
    [ValidatePattern('^(\d{2})?$')]
    [string]$To    = "",
    [ValidatePattern('^(\d{2})?$')]
    [string]$Phase = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot   # directory containing this script

# Deploy stamp: records which commit is deployed so scripts/healthcheck.sh can show
# it and warn when the host is behind. Ignored by git (.gitignore).
$StampRel = "scripts/.deployed-commit"
# Marks a target that was missing or empty before the first Archive/Rsync, so that
# everything in it is ours and -Delete is safe. Ignored by git (.gitignore).
$MarkerRel = ".synced-copy"

if (-not $RemoteHost) {
    throw ("No workstation given. Pass -Host <ssh target> or set `$env:WORKSTATION_HOST " +
           "(e.g. 'kasemo@kovati.home.arpa' or an alias from ~/.ssh/config).")
}
if ($RemoteHost -match "[\s'`"]" -or $RemoteHost.StartsWith('-')) {
    throw "Invalid -Host '$RemoteHost'."
}
if ($RemoteDir -match "['`"\r\n]" -or -not ($RemoteDir.StartsWith('/') -or $RemoteDir.StartsWith('~/'))) {
    throw "Invalid -RemoteDir '$RemoteDir': give an absolute path or ~/path without quotes."
}
if ($Delete -and $Method -ne 'Rsync') { throw "-Delete only applies to -Method Rsync." }

# -- Helpers -------------------------------------------------------------------

# Single-quote a path for the remote shell; a leading ~/ stays outside the quotes
# (the shell expands it, and does not split the result at spaces).
function ConvertTo-ShPath {
    param([string]$Path)
    if ($Path.StartsWith('~/')) { return '~/' + "'" + $Path.Substring(2) + "'" }
    return "'" + $Path + "'"
}
$Dir = ConvertTo-ShPath $RemoteDir

# Run a shell command on the host. Throws on a non-zero exit unless -AllowFail,
# and returns the exit code, or with -Capture the output. Remote commands must not
# contain double quotes: Windows PowerShell 5.1 mangles them for native programs.
function Invoke-Remote {
    param([string]$Command, [switch]$AllowFail, [switch]$Capture)
    if ($Command.Contains('"')) { throw "internal: remote command contains a double quote: $Command" }
    # Remote stderr (git progress, warnings) must not become a terminating error.
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($Capture) { $out = & ssh $RemoteHost $Command }
        else          { & ssh $RemoteHost $Command | Out-Host }
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $prevEap }
    if ($code -ne 0 -and -not $AllowFail) { throw "ssh $RemoteHost failed (exit $code): $Command" }
    if ($Capture) { return (@($out) -join "`n") }
    return $code
}

function Invoke-Git {
    param([string[]]$GitArgs)
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & git -C $RepoRoot @GitArgs 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return ("$out").Trim()
    } finally { $ErrorActionPreference = $prevEap }
}

function Get-DeployStampText {
    param([string]$Dirty)
    $full   = Invoke-Git @('rev-parse', 'HEAD');               if (-not $full)   { $full = 'unknown' }
    $short  = Invoke-Git @('rev-parse', '--short', 'HEAD');    if (-not $short)  { $short = 'unknown' }
    $branch = Invoke-Git @('rev-parse', '--abbrev-ref', 'HEAD'); if (-not $branch) { $branch = 'unknown' }
    if ($branch -eq 'HEAD') { $branch = '(detached)' }
    $stamp = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    return "short=$short`nfull=$full`nbranch=$branch`ntimestamp=$stamp`ndirty=$Dirty`n"
}

# Write the stamp on the host (base64 avoids every quoting problem).
function Write-RemoteStamp {
    param([string]$Text)
    $b64 = [Convert]::ToBase64String((New-Object System.Text.UTF8Encoding($false)).GetBytes($Text))
    Invoke-Remote "set -e; echo $b64 | base64 -d > $Dir/$StampRel" | Out-Null
    foreach ($l in ($Text -split "`n")) { if ($l) { Write-Host "  $l" } }
}

# Stream `git archive HEAD` into `ssh host tar -x` without passing the bytes through
# the PowerShell pipeline (which would re-encode them).
function Send-GitArchive {
    $git = New-Object System.Diagnostics.ProcessStartInfo
    $git.FileName = (Get-Command git).Source
    # core.autocrlf=false: ship the blobs as committed (LF), not as a Windows checkout.
    $git.Arguments = "-C `"$RepoRoot`" -c core.autocrlf=false -c core.eol=lf archive --format=tar HEAD"
    $git.UseShellExecute = $false
    $git.RedirectStandardOutput = $true

    $ssh = New-Object System.Diagnostics.ProcessStartInfo
    $ssh.FileName = (Get-Command ssh).Source
    $ssh.Arguments = "$RemoteHost `"tar -x -f - -C $Dir`""
    $ssh.UseShellExecute = $false
    $ssh.RedirectStandardInput = $true

    $gp = [System.Diagnostics.Process]::Start($git)
    $sp = [System.Diagnostics.Process]::Start($ssh)
    try {
        $gp.StandardOutput.BaseStream.CopyTo($sp.StandardInput.BaseStream)
    } finally {
        $sp.StandardInput.Close()
    }
    $gp.WaitForExit(); $sp.WaitForExit()
    if ($gp.ExitCode -ne 0) { throw "git archive failed (exit $($gp.ExitCode))" }
    if ($sp.ExitCode -ne 0) { throw "ssh tar -x failed (exit $($sp.ExitCode))" }
}

# -- Sync ----------------------------------------------------------------------
Write-Host ""
Write-Host "=== Sync to workstation ===" -ForegroundColor Blue
Write-Host "Source:      $RepoRoot"
Write-Host "Destination: ${RemoteHost}:${RemoteDir}"
Write-Host "Method:      $Method"
if ($DryRun) { Write-Host "Mode:        DRY RUN (nothing is changed)" -ForegroundColor Yellow }
Write-Host ""

$localHead = Invoke-Git @('rev-parse', 'HEAD')
$dirtyOut  = Invoke-Git @('status', '--porcelain', '--', '.', ":(exclude)$StampRel")
$localDirty = [bool]$dirtyOut

# Does the target exist, and is it a git checkout (.git is a file in a worktree or
# submodule), a copy that is all ours, or empty? A directory that cannot be listed is "dir".
$probe = Invoke-Remote -Capture "if [ -e $Dir/.git ]; then echo git; elif [ -f $Dir/$MarkerRel ]; then echo copy; elif f=`$(ls -A $Dir 2>/dev/null) && case `$f in ?*) false;; esac; then echo empty; elif [ -d $Dir ]; then echo dir; else echo none; fi"
$targetKind = ("$probe").Trim()
Write-Host "Target:      $targetKind"

# Before the copy starts, so that one that fails half-way can be repeated with -Delete.
function Initialize-RemoteCopy {
    $mark = ''
    if ($targetKind -in 'none', 'empty' -or ($targetKind -eq 'dir' -and $Delete)) { $mark = "; : > $Dir/$MarkerRel" }
    Invoke-Remote "set -e; mkdir -p $Dir$mark" | Out-Null
}

switch ($Method) {
    'Pull' {
        if ($targetKind -ne 'git') {
            throw "$RemoteDir on $RemoteHost is not a git checkout; see scripts/README.md (Deployment model)."
        }
        if ($localDirty) {
            Write-Host "WARNING: local uncommitted changes are NOT deployed by -Method Pull" -ForegroundColor Yellow
        }
        $g = "git -C $Dir"
        if ((Invoke-Remote -AllowFail "$g rev-parse --git-dir >/dev/null") -ne 0) {
            throw ("git cannot use $RemoteDir as this ssh user (see the error above). " +
                   "Connect as the checkout's owner, e.g. -Host kasemo@<workstation>.")
        }
        Write-Host "Host checkout:"
        Invoke-Remote "$g status -sb | head -n 20" | Out-Null
        if ($DryRun) {
            Write-Host ""
            Write-Host "[dry-run] Would run on host: git -C $RemoteDir pull --ff-only"
            Invoke-Remote ("$g fetch --dry-run; " +
                "if $g rev-parse @{u} >/dev/null 2>&1; then echo '  incoming commits (as of the last fetch on the host):'; $g log --oneline HEAD..@{u} | head -n 30; " +
                "else echo '  no upstream branch: git pull would fail (see scripts/host-consolidate-checkouts.sh)'; fi") -AllowFail | Out-Null
        } else {
            Write-Host ""
            Write-Host "git pull --ff-only on host..."
            Invoke-Remote "set -e; $g pull --ff-only" | Out-Null
            $remoteHead = ("$(Invoke-Remote -Capture "$g rev-parse HEAD")").Trim()
            Write-Host "Host HEAD:   $remoteHead"
            if ($localHead -and $remoteHead -ne $localHead) {
                Write-Host "NOTE: host HEAD differs from local HEAD ($localHead). Push your commits, or check the host's branch." -ForegroundColor Yellow
            }
            Write-Host "Deploy stamp ($StampRel):"
            Invoke-Remote ("set -e; cd $Dir; " +
                "printf 'short=%s\nfull=%s\nbranch=%s\ntimestamp=%s\ndirty=%s\n' " +
                "`$(git rev-parse --short HEAD) `$(git rev-parse HEAD) `$(git rev-parse --abbrev-ref HEAD) " +
                "`$(date -u +%Y-%m-%dT%H:%M:%SZ) `$(if git diff --quiet HEAD; then echo false; else echo true; fi) " +
                "> $StampRel; sed 's/^/  /' $StampRel") | Out-Null
        }
    }

    'Archive' {
        if ($targetKind -eq 'git' -and -not $Force) {
            throw "$RemoteDir is a git checkout: unpack an archive into it only with -Force (it will leave it dirty for git pull)."
        }
        if ($localDirty) {
            Write-Host "NOTE: only committed files (HEAD $localHead) are sent; uncommitted changes are not." -ForegroundColor Yellow
        }
        if ($DryRun) {
            Write-Host "[dry-run] Would run: git archive --format=tar HEAD | ssh $RemoteHost tar -x -f - -C $RemoteDir"
            $n = (& git -C $RepoRoot ls-tree -r --name-only HEAD | Measure-Object).Count
            Write-Host "[dry-run] $n tracked files at HEAD; untracked and ignored files (docker/.env, init.sql, ...) are never sent."
        } else {
            Initialize-RemoteCopy
            Write-Host "Streaming git archive HEAD..."
            Send-GitArchive
            Write-Host "Deploy stamp ($StampRel):"
            Write-RemoteStamp (Get-DeployStampText -Dirty 'false')
        }
    }

    'Rsync' {
        if ($targetKind -eq 'git' -and -not $Force) {
            throw "$RemoteDir is a git checkout: rsync into it only with -Force (it will leave it dirty for git pull)."
        }
        # Without the marker this can be any directory, a home directory included.
        if ($Delete -and $targetKind -eq 'dir') {
            if ($DryRun) {
                Write-Host "NOTE: $RemoteDir has no $MarkerRel; without -DryRun, -Delete needs -Force here." -ForegroundColor Yellow
            } elseif (-not $Force) {
                throw "$RemoteDir held files before this script copied to it, or was copied to by an older version (no $MarkerRel): -Delete would remove everything else in it. Check with -DryRun, then use -Force."
            }
        }
        $rsyncCmd = Get-Command rsync -ErrorAction SilentlyContinue
        if (-not $rsyncCmd) { throw "rsync not found; use -Method Pull (default) or -Method Archive." }

        $rsyncArgs = @(
            "-rlptvz", "--chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r",
            # Never send or delete what git ignores (.env files, build output, caches).
            "--filter=:- .gitignore",
            "--exclude=.git",
            "--exclude=*.pyc",
            "--exclude=__pycache__/",
            "--include=.env.example",
            # Any name with ".env" in it: .env.old, ".env - Copy", prod.env, .env2, .ENV
            "--exclude=*.[eE][nN][vV]*",
            "--exclude=*.bak-*",
            "--exclude=plan/",
            "--exclude=distro/",
            "--exclude=node_modules/",
            "--exclude=.pytest_cache/",
            "--exclude=*.egg-info/",
            "--exclude=.playwright-mcp/",
            "--exclude=.copilot-bridge/",
            "--exclude=.claude/",
            # Rendered or built on the host; never overwrite (or delete) the host's copy.
            "--exclude=/configs/postgres/init.sql",
            "--exclude=/configs/searxng/settings.yml",
            "--exclude=/configs/sso-ca/caddy-root.crt",
            "--exclude=/loadout-manager/static/",
            "--exclude=/.synced-copy",
            "--exclude=/scripts/.deployed-commit",
            "--exclude=/scripts/.last-applied-commit",
            "--exclude=/scripts/.last-applied-commit.running*",
            "--exclude=/scripts/.resume-loadout",
            "--exclude=/scripts/.data-disk",
            "--exclude=/scripts/.data-disk.*"
        )
        if ($Delete) { $rsyncArgs += "--delete" }
        if ($DryRun) { $rsyncArgs += "--dry-run" }
        # A relative source: a Windows path such as D:\... would be read as host:path.
        $rsyncArgs += @("./", "${RemoteHost}:${RemoteDir}/")

        if (-not $DryRun) { Initialize-RemoteCopy }
        Push-Location $RepoRoot
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $rsyncCmd.Source @rsyncArgs
            $code = $LASTEXITCODE
        } finally { $ErrorActionPreference = $prevEap; Pop-Location }
        if ($code -ne 0) { throw "rsync failed (exit $code)" }

        if (-not $DryRun) {
            # Windows has no exec bit; git archive and git pull keep it, rsync does not.
            Write-Host "Setting exec bits on scripts..."
            Invoke-Remote "set -e; cd $Dir; chmod +x scripts/*.sh scripts/*.py" | Out-Null
            Write-Host "Deploy stamp ($StampRel):"
            Write-RemoteStamp (Get-DeployStampText -Dirty $(if ($localDirty) { 'true' } else { 'false' }))
            if ($localDirty) { Write-Host "  WARNING: uncommitted changes were deployed" -ForegroundColor Yellow }
        }
    }
}

Write-Host ""
if ($DryRun) { Write-Host "Sync dry run complete." -ForegroundColor Green }
else         { Write-Host "Sync complete." -ForegroundColor Green }

# -- Deploy (optional) ---------------------------------------------------------
$deployArgs = ""
if ($Phase -ne "") { $deployArgs += " --phase $Phase" }
else {
    if ($From -ne "") { $deployArgs += " --from $From" }
    if ($To   -ne "") { $deployArgs += " --to $To" }
}
if ($Validate) { $deployArgs += " --validate" }

if (-not $Deploy -or $SyncOnly) {
    Write-Host ""
    Write-Host "To deploy:"
    Write-Host "  .\sync-and-deploy.ps1 -Deploy [-From 08] [-Phase 13] [-Validate]"
    Write-Host "  ssh $RemoteHost 'cd $RemoteDir && bash scripts/deploy-all.sh'"
    Write-Host ""
    exit 0
}

if ($DryRun) {
    Write-Host ""
    Write-Host "=== Remote deploy (dry run) ===" -ForegroundColor Blue
    Write-Host "[dry-run] Would run on host: cd $RemoteDir && bash scripts/deploy-all.sh$deployArgs"
    Write-Host "[dry-run] Phases (deploy-all.sh --dry-run, executes nothing):"
    $code = Invoke-Remote "cd $Dir && bash scripts/deploy-all.sh$deployArgs --dry-run" -AllowFail
    exit $code
}

$remoteCmd = "cd $Dir && bash scripts/deploy-all.sh$deployArgs"
Write-Host ""
Write-Host "=== Remote deploy ===" -ForegroundColor Blue
Write-Host "Running on workstation: $remoteCmd"
Write-Host ""

# Not through Invoke-Remote: ssh -t needs the console, not a pipe.
$ErrorActionPreference = "Continue"
& ssh -t $RemoteHost $remoteCmd
$code = $LASTEXITCODE
if ($code -ne 0) {
    Write-Host ""
    Write-Host "Deployment finished with errors (exit $code). Check output above." -ForegroundColor Red
    exit $code
}

Write-Host ""
Write-Host "=== All done ===" -ForegroundColor Green
