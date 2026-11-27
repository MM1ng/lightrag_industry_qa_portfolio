param(
    [Parameter(Mandatory)][string]$SourceRepo,
    [Parameter(Mandatory)][string]$StateDirectory,
    [Parameter(Mandatory)][string]$RehearsalEnv
)

$ErrorActionPreference = 'Stop'
$SourceRepo = (Resolve-Path -LiteralPath $SourceRepo).Path
$StateDirectory = (Resolve-Path -LiteralPath $StateDirectory).Path
$RehearsalEnv = (Resolve-Path -LiteralPath $RehearsalEnv).Path
$deploy = $PSScriptRoot
$finalEnv = Join-Path $StateDirectory 'final.env'
$backup = Join-Path $StateDirectory ('final-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$sourceRoot = 'D:/ira_demo_data'
$uploads = Join-Path $sourceRoot 'c6e9f2fb47e54ab9b55891da2b3658c9/uploads'
$legacyHistory = Join-Path (Split-Path -Parent $SourceRepo) 'lightrag_industry_qa_portfolio-retrieval-foundation-upgrade'
$python = Join-Path $SourceRepo '.venv/Scripts/python.exe'
$worktree = Split-Path -Parent (Split-Path -Parent $deploy)
$env:PYTHONPATH = Join-Path $worktree 'src'
$env:PYTHONIOENCODING = 'utf-8'
$old = @('compose', '--project-directory', $SourceRepo, '-p', 'industrial-rag')
$next = @('compose', '-f', (Join-Path $deploy 'compose.yml'), '--env-file', $finalEnv, '-p', 'ira-mig-final')
$rehearsal = @('compose', '-f', (Join-Path $deploy 'compose.yml'), '--env-file', $RehearsalEnv, '-p', 'ira-mig-rehearsal')
$sourceQdrantVolume = 'ira-qdrant-16333-serving-20261119'

function Invoke-Docker {
    param([Parameter(Mandatory)][string[]]$DockerArgs, [string]$StandardInput)
    if ($PSBoundParameters.ContainsKey('StandardInput')) {
        $StandardInput | docker @DockerArgs
    } else {
        docker @DockerArgs
    }
    if ($LASTEXITCODE -ne 0) { throw "Docker exited with code $LASTEXITCODE for $($DockerArgs[0])" }
}

$live = Invoke-Docker -DockerArgs @('inspect', 'ira-backend', 'ira-qdrant', '--format', '{{.Name}} {{.State.Health.Status}}')
if (@($live).Count -ne 2 -or @($live | Where-Object { $_ -notmatch ' healthy$' }).Count) { throw 'Original application or Qdrant is unhealthy' }
$activeVolume = Invoke-Docker -DockerArgs @('inspect', 'ira-qdrant', '--format', '{{range .Mounts}}{{if eq .Destination "/qdrant/storage"}}{{.Name}}{{end}}{{end}}')
if ($activeVolume -ne $sourceQdrantVolume) { throw 'Original Qdrant storage does not match the approved source volume' }
if (Get-NetTCPConnection -LocalPort 5181 -State Listen -ErrorAction SilentlyContinue) { throw 'Final frontend port 5181 is already in use' }
$volumes = Invoke-Docker -DockerArgs @('volume', 'ls', '--format', '{{.Name}}')
if ($volumes -match '^ira-mig-final-(qdrant|db|kb|artifacts|lightrag)$') { throw 'Final data volumes already exist' }
if ((Get-PSDrive -Name C).Free -lt 12GB -or (Get-PSDrive -Name D).Free -lt 12GB) { throw 'Insufficient free space for final restore' }
$config = (Get-Content -LiteralPath $RehearsalEnv) -replace '^IRA_WEB_PORT=.*$', 'IRA_WEB_PORT=5181' -replace '^IRA_VOLUME_PREFIX=.*$', 'IRA_VOLUME_PREFIX=ira-mig-final'
if (Test-Path -LiteralPath $finalEnv) {
    if (Compare-Object -ReferenceObject $config -DifferenceObject (Get-Content -LiteralPath $finalEnv) -SyncWindow 0) {
        throw 'A different final configuration already exists'
    }
} else {
    $config | Set-Content -LiteralPath $finalEnv -Encoding utf8
}
Invoke-Docker -DockerArgs ($next + @('config', '--services')) | Out-Null
New-Item -ItemType Directory -Path $backup | Out-Null

$workCheck = @'
import json
import sqlite3

with sqlite3.connect("file:/app/data/db/industrial_rag.db?mode=ro", uri=True) as db:
    counts = {
        "update_jobs": db.execute(
            "select count(*) from update_jobs where execution_status in ('PENDING','RUNNING') "
            "or (execution_status is null and status in ('pending','claimed','running','validating')) "
            "or (status='recovery_required' and attempt<max_attempts)"
        ).fetchone()[0],
        "lifecycle_tasks": db.execute(
            "select count(*) from lifecycle_tasks where status in ('pending','running','queued','processing')"
        ).fetchone()[0],
    }
    exhausted = db.execute(
        "select id from update_jobs where status='recovery_required' and attempt>=max_attempts order by id"
    ).fetchall()
    print(json.dumps({**counts, "exhausted_recovery_jobs": [row[0] for row in exhausted]}))
    if any(counts.values()):
        raise SystemExit("Recoverable or in-progress jobs exist; maintenance aborted")
'@
$checkArgs = @('run', '--rm', '-i', '--network', 'none', '--volumes-from', 'ira-backend:ro', '--entrypoint', 'python', 'industrial-rag-backend:latest', '-')
Invoke-Docker -StandardInput $workCheck -DockerArgs $checkArgs | Set-Content -LiteralPath (Join-Path $backup 'preflight-jobs.json') -Encoding utf8
Invoke-Docker -DockerArgs ($rehearsal + @('stop', '-t', '90'))
$stopping = $false

try {
    Write-Output "Final maintenance started. Backup: $backup"
    $stopping = $true
    Invoke-Docker -DockerArgs ($old + @('stop', '-t', '200', 'backend'))
    $exitCode = Invoke-Docker -DockerArgs @('inspect', 'ira-backend', '--format', '{{.State.Running}} {{.State.ExitCode}}')
    if ($exitCode -notin @('false 0', 'false 143')) { throw "Original backend stop was unclean: $exitCode" }
    Invoke-Docker -StandardInput $workCheck -DockerArgs $checkArgs | Set-Content -LiteralPath (Join-Path $backup 'frozen-jobs.json') -Encoding utf8

    $inventory = Get-Content -LiteralPath (Join-Path $deploy 'inventory.py') -Raw
    $before = Invoke-Docker -StandardInput $inventory -DockerArgs @('run', '--rm', '-i', '--network', 'industrial-rag_default',
        '--volumes-from', 'ira-backend:ro', '-e', 'QDRANT_URL=http://qdrant:6333',
        '--entrypoint', 'python', 'industrial-rag-backend:latest', '-')
    $before | Set-Content -LiteralPath (Join-Path $backup 'source-inventory.json') -Encoding utf8
    Invoke-Docker -DockerArgs ($old + @('stop', '-t', '90', 'qdrant'))
    $exitCode = Invoke-Docker -DockerArgs @('inspect', 'ira-qdrant', '--format', '{{.State.Running}} {{.State.ExitCode}}')
    if ($exitCode -notin @('false 0', 'false 143')) { throw "Original Qdrant stop was unclean: $exitCode" }

    $appBackup = @'
set -eu
python -c 'import sqlite3; src=sqlite3.connect("file:/app/data/db/industrial_rag.db?mode=ro",uri=True); dst=sqlite3.connect("/backup/industrial_rag.db"); src.backup(dst); assert dst.execute("pragma quick_check").fetchone()[0]=="ok"; dst.close(); src.close()'
tar --sparse -C /data/kb -czf /backup/kb.tar.gz .
tar --sparse -C /app/artifacts -czf /backup/artifacts.tar.gz .
tar --sparse -C /app/lightrag_storage -czf /backup/lightrag_storage.tar.gz .
'@
    Invoke-Docker -DockerArgs @('run', '--rm', '--network', 'none', '--volumes-from', 'ira-backend:ro',
        '--mount', "type=bind,source=$backup,target=/backup", '--entrypoint', 'sh', 'industrial-rag-backend:latest', '-c', ($appBackup.Replace([string][char]13, '')))
    Invoke-Docker -DockerArgs @('run', '--rm', '--network', 'none',
        '--mount', "type=volume,source=$sourceQdrantVolume,target=/qdrant,readonly",
        '--mount', "type=bind,source=$backup,target=/backup", '--entrypoint', 'sh', 'ubuntu:24.04', '-c',
        'set -eu; tar --sparse --hole-detection=raw -I "gzip -1" -C /qdrant -cf /backup/qdrant.tar.gz .')

    $parts = @('industrial_rag.db', 'kb.tar.gz', 'artifacts.tar.gz', 'lightrag_storage.tar.gz', 'qdrant.tar.gz')
    @($parts | ForEach-Object {
        $file = Get-Item -LiteralPath (Join-Path $backup $_)
        @{ File = $_; Bytes = $file.Length; SHA256 = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
    }) | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $backup 'sha256.json') -Encoding utf8

    $history = Join-Path $backup 'historical-files'
    $historyScript = Join-Path $deploy 'historical-files.py'
    & $python $historyScript capture --database (Join-Path $backup 'industrial_rag.db') --package $history --mounted-kb $sourceRoot --host-artifacts (Join-Path $SourceRepo 'artifacts') --source-root $SourceRepo --source-root $legacyHistory --source-root $sourceRoot
    if ($LASTEXITCODE -ne 0) { throw 'Historical file staging failed' }

    Write-Output 'Frozen backups complete. Restoring into independent named volumes.'
    & (Join-Path $deploy 'restore-backup.ps1') -BackupDirectory $backup -VolumePrefix 'ira-mig-final'
    $imageTag = (Get-Content -LiteralPath $finalEnv | Where-Object { $_ -like 'IRA_IMAGE_TAG=*' }).Split('=', 2)[1]
    Invoke-Docker -DockerArgs @('run', '--rm', '--network', 'none',
        '--mount', "type=bind,source=$history,target=/history,readonly",
        '--mount', "type=bind,source=$historyScript,target=/historical-files.py,readonly",
        '--mount', 'type=volume,source=ira-mig-final-kb,target=/data/kb',
        '--mount', 'type=volume,source=ira-mig-final-artifacts,target=/app/artifacts',
        '--entrypoint', 'python', "ira-container-backend:$imageTag", '/historical-files.py', 'restore',
        '--package', '/history', '--mounted-kb', '/data/kb', '--host-artifacts', '/app/artifacts')

    Invoke-Docker -DockerArgs ($next + @('up', '-d', '--no-build', '--wait', '--wait-timeout', '310', 'qdrant', 'backend'))
    $after = Invoke-Docker -StandardInput $inventory -DockerArgs @('exec', '-i', 'ira-mig-final-backend-1', 'python', '-')
    $after | Set-Content -LiteralPath (Join-Path $backup 'restored-inventory.json') -Encoding utf8
    if (($after -join '') -cne ($before -join '')) { throw 'Frozen and restored SQLite/Qdrant inventories differ' }
    Write-Output 'Frozen SQLite and Qdrant inventories match exactly.'

    Invoke-Docker -DockerArgs ($next + @('up', '-d', '--no-build', '--wait', '--wait-timeout', '60', 'frontend'))
    & $python (Join-Path $deploy 'smoke.py') --origin http://127.0.0.1:5181 --env-file (Join-Path $SourceRepo '.env.docker') --reference-uploads $uploads --query --receipt (Join-Path $backup 'final-smoke.json')
    if ($LASTEXITCODE -ne 0) { throw 'Final end-to-end smoke failed' }
    $current = Invoke-Docker -DockerArgs ($next + @('ps', '--format', 'json'))
    $current | Set-Content -LiteralPath (Join-Path $backup 'serving-containers.jsonl') -Encoding utf8
    $backup | Set-Content -LiteralPath (Join-Path $StateDirectory 'current-final-backup.txt') -Encoding utf8
    Write-Output 'CUTOVER_PASS http://127.0.0.1:5181/chat'
} catch {
    $reason = $_
    if ($stopping) {
        Write-Warning 'Cutover did not pass. Stopping the candidate before restarting the original.'
        Invoke-Docker -DockerArgs ($next + @('stop', '-t', '90'))
        Invoke-Docker -DockerArgs ($old + @('up', '-d', '--no-build', '--wait', '--wait-timeout', '310', 'qdrant', 'backend'))
        $oldReadiness = Invoke-RestMethod -Uri 'http://127.0.0.1:5173/readyz' -TimeoutSec 20
        if ($oldReadiness.status -ne 'ready') { throw 'Original frontend route did not recover' }
        Write-Output 'ROLLBACK_PASS http://127.0.0.1:5173/chat'
    }
    throw $reason
}
