# India POS - Windows lifecycle wrapper for the local LAN deployment.
#
# Windows counterpart of install-local.sh / start-local.sh / stop-local.sh /
# update-local.sh / health-check-local.sh. It drives the SAME Docker Compose
# stack (docker-compose.yml + docker-compose.local.yml); there is no Windows
# application variant.
#
# Usage (from the repository root, PowerShell 5.1+):
#   .\pos-local.ps1 install
#   .\pos-local.ps1 start | stop | status | health
#   .\pos-local.ps1 backup
#   .\pos-local.ps1 restore -Backup backups\pos_backup_2026-01-01_120000.sql
#   .\pos-local.ps1 update [-Target origin/india-pos-development]
#
# Requires: Docker Desktop (WSL2 backend) with Compose v2.24+, Python 3, Git.
# Certificates are generated with OpenSSL inside a container because Windows
# does not ship mkcert/openssl by default.

#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('install', 'start', 'stop', 'status', 'health', 'backup', 'restore', 'update')]
    [string]$Action = 'status',

    # Skip confirmation prompts (restore/update/stop).
    [switch]$Yes,

    # Update target (tag or commit SHA). Defaults to the development branch.
    [string]$Target = 'origin/india-pos-development',

    # Backup file for -Action restore.
    [string]$Backup,

    # Optional LAN IP override for certificate SANs.
    [string]$LanIp
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$ComposeSpec = @(
    'compose', '--env-file', 'config.env',
    '-f', 'docker-compose.yml', '-f', 'docker-compose.local.yml'
)

function Write-Info($Message) { Write-Host "  $Message" }
function Write-Step($Message) { Write-Host ""; Write-Host "=== $Message ===" }
function Stop-WithError($Message) { Write-Host "  ERROR: $Message" -ForegroundColor Red; exit 1 }

# `$args` (not a param block): PowerShell drops flags like `-d`/`-T`/`-U` when
# they are captured as ValueFromRemainingArguments.
function Invoke-Compose {
    & docker @ComposeSpec @args
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose $($args -join ' ') failed with exit code $LASTEXITCODE"
    }
}

function Invoke-ComposeQuiet {
    & docker @ComposeSpec @args 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
}

function Get-EnvValue([string]$Key) {
    if (-not (Test-Path config.env)) { return $null }
    foreach ($line in Get-Content config.env) {
        $trimmed = $line.Trim()
        if ($trimmed.StartsWith('#') -or -not $trimmed.Contains('=')) { continue }
        $name, $value = $trimmed.Split('=', 2)
        if ($name.Trim() -eq $Key) { return $value.Trim() }
    }
    return $null
}

function Get-PostgresSettings {
    $user = Get-EnvValue 'POSTGRES_USER'; if (-not $user) { $user = 'pos' }
    $db = Get-EnvValue 'POSTGRES_DB'; if (-not $db) { $db = 'pos' }
    return @{ User = $user; Db = $db }
}

function Assert-DockerReady {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Stop-WithError 'Docker is not installed. Install Docker Desktop for Windows and retry.'
    }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError 'Docker daemon is not running. Start Docker Desktop and retry.'
    }
    & docker compose version *> $null
    if ($LASTEXITCODE -ne 0) {
        Stop-WithError 'Docker Compose v2 is required. Update Docker Desktop.'
    }
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Stop-WithError 'Python 3 is required (secret generation). Install it from python.org or the Microsoft Store.'
    }
}

function Get-LanIp {
    if ($LanIp) { return $LanIp }
    $config = Get-NetIPConfiguration |
        Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } |
        Select-Object -First 1
    if ($config -and $config.IPv4Address) { return $config.IPv4Address.IPAddress }
    return $null
}

function Get-BackendImage {
    $images = & docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml config --images 2>$null
    $image = $images | Where-Object { $_ -match '-back$|/back$|back:' } | Select-Object -First 1
    if ($image) {
        & docker image inspect $image.Trim() *> $null
        if ($LASTEXITCODE -eq 0) { return $image.Trim() }
    }
    return 'python:3.12-slim'
}

# Args are one pre-joined string: PowerShell mangles arrays handed to a native
# command here, and OpenSSL rejects a single quoted argument list.
function Invoke-OpenSsl([string]$OpenSslArgs) {
    $image = Get-BackendImage
    & docker run --rm -v "${Root}\certs:/certs:ro" --entrypoint sh $image -c "openssl $OpenSslArgs" 2>$null
}

function Test-Certificate {
    if (-not (Test-Path certs/pos.local.pem) -or -not (Test-Path certs/pos.local-key.pem)) { return $false }
    $certPub = Invoke-OpenSsl 'x509 -in /certs/pos.local.pem -noout -pubkey'
    $keyPub = Invoke-OpenSsl 'pkey -in /certs/pos.local-key.pem -pubout'
    if (-not $certPub -or -not $keyPub) { return $false }
    if (($certPub -join "`n") -ne ($keyPub -join "`n")) { return $false }

    $san = Invoke-OpenSsl 'x509 -in /certs/pos.local.pem -noout -ext subjectAltName'
    if (($san -join ' ') -notmatch 'DNS:pos\.local') { return $false }
    $ip = Get-LanIp
    if ($ip -and ($san -join ' ') -notmatch [regex]::Escape("IP Address:$ip")) { return $false }
    return $true
}

function New-CertBundle {
    if (-not (Test-Path certs/pos.local.pem) -or -not (Test-Path certs/pos.local-key.pem)) {
        Stop-WithError 'Certificate files missing; cannot build the HAProxy TLS bundle.'
    }
    $cert = [System.IO.File]::ReadAllBytes((Join-Path $Root 'certs/pos.local.pem'))
    $key = [System.IO.File]::ReadAllBytes((Join-Path $Root 'certs/pos.local-key.pem'))
    $bundle = New-Object byte[] ($cert.Length + 1 + $key.Length)
    [Array]::Copy($cert, 0, $bundle, 0, $cert.Length)
    $bundle[$cert.Length] = 10
    [Array]::Copy($key, 0, $bundle, $cert.Length + 1, $key.Length)
    [System.IO.File]::WriteAllBytes((Join-Path $Root 'certs/pos.local-bundle.pem'), $bundle)
}

function New-LocalCerts {
    $ip = Get-LanIp
    if (-not $ip) { Stop-WithError 'Could not detect the LAN IPv4 address. Connect to the restaurant LAN and retry, or pass -LanIp.' }
    Write-Info "Server LAN IP: $ip"

    New-Item -ItemType Directory -Force -Path certs | Out-Null

    $sanConfig = @"
[req]
distinguished_name = dn
prompt = no
[dn]
CN = pos.local
[v3_req]
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = @alt
[alt]
DNS.1 = pos.local
DNS.2 = *.pos.local
DNS.3 = haproxy
DNS.4 = localhost
IP.1 = 127.0.0.1
IP.2 = $ip
"@
    Set-Content -Path certs/openssl-san.cnf -Value $sanConfig -Encoding ASCII

    $script = @'
set -e
openssl req -x509 -newkey rsa:2048 -nodes -keyout ca-key.pem -out rootCA.pem -days 3650 \
    -subj "/CN=India POS Local CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl req -newkey rsa:2048 -nodes -keyout pos.local-key.pem -out pos.local.csr -subj "/CN=pos.local"
openssl x509 -req -in pos.local.csr -CA rootCA.pem -CAkey ca-key.pem -CAcreateserial \
    -out pos.local.pem -days 825 -extfile openssl-san.cnf -extensions v3_req
openssl x509 -in pos.local.pem -noout -checkhost pos.local
openssl pkey -in pos.local-key.pem -noout
rm -f pos.local.csr rootCA.srl ca.srl
'@
    # PowerShell here-strings contain CRLF; `sh -c` rejects "set -e\r".
    $script = $script -replace "`r", ''
    # Multi-line text passed through `docker -c` is mangled on Windows, so mount
    # the script read-only into the container instead.
    $scriptPath = Join-Path $Root 'tmp/gen-certs.sh'
    New-Item -ItemType Directory -Force -Path tmp | Out-Null
    [System.IO.File]::WriteAllText($scriptPath, $script.Replace("`r`n", "`n"))
    $image = Get-BackendImage
    & docker run --rm -v "${Root}\certs:/certs" -v "${scriptPath}:/gen.sh:ro" -w /certs --entrypoint sh $image /gen.sh
    Remove-Item -Force $scriptPath -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'Certificate generation failed (container image missing or OpenSSL error).' }

    # HAProxy expects certificate + matching private key in one PEM (`crt`).
    New-CertBundle

    if (-not (Test-Certificate)) { Stop-WithError 'Generated certificate failed validation.' }
    Write-Info "Certificate: certs\pos.local.pem (SAN: pos.local, *.pos.local, haproxy, $ip, 127.0.0.1, localhost)"
    Write-Info 'Keep certs\ca-key.pem private; distribute only certs\rootCA.pem to devices.'
}

function Test-HaproxyConfig {
    $images = & docker compose --env-file config.env -f docker-compose.yml -f docker-compose.local.yml config --images 2>$null
    $image = $images | Where-Object { $_ -match 'haproxy' } | Select-Object -First 1
    if (-not $image) { $image = 'haproxy:2.8-alpine' }
    & docker run --rm `
        --add-host pos-back:127.0.0.1 `
        --add-host pos-ws-bridge:127.0.0.1 `
        --add-host pos-front:127.0.0.1 `
        -v "${Root}\haproxy\haproxy.local.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro" `
        -v "${Root}\certs:/certs:ro" `
        $image.Trim() haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg *> $null
    return $LASTEXITCODE -eq 0
}

function Get-ConfigGenerationCommand {
    return @('back/scripts/generate_local_config.py', '--template', 'config.env.local.example', '--output', 'config.env')
}

function New-Config {
    if (Test-Path config.env) { Write-Info 'config.env already exists; keeping it.' }
    else {
        $args = Get-ConfigGenerationCommand
        & python @args
        if ($LASTEXITCODE -ne 0) { Stop-WithError 'config.env generation failed.' }
        Write-Info 'Wrote config.env with fresh secrets.'
    }
    if ((Get-EnvValue 'SECRET_KEY') -like 'CHANGE_THIS*' -or (Get-EnvValue 'POSTGRES_PASSWORD') -like 'CHANGE_THIS*') {
        Stop-WithError 'config.env still contains placeholder secrets. Delete config.env and re-run install.'
    }
}

function Set-CommitHash {
    $hash = & git rev-parse --short HEAD 2>$null
    if ($LASTEXITCODE -eq 0 -and $hash) { $env:COMMIT_HASH = $hash.Trim() }
}

function Build-Images {
    Set-CommitHash
    Write-Info 'Building images (this can take several minutes on first run)...'
    Invoke-Compose build --pull
}

function Start-DataServices {
    $pg = Get-PostgresSettings
    Invoke-Compose up -d db redis
    for ($i = 0; $i -lt 30; $i++) {
        if (Invoke-ComposeQuiet exec -T db pg_isready -U $pg.User -d $pg.Db) { return }
        Start-Sleep -Seconds 2
    }
    Stop-WithError "PostgreSQL did not become ready. Check: docker compose logs db"
}

function Invoke-Migrations {
    Write-Info 'Applying migrations...'
    Invoke-Compose run --rm --no-deps back python -m app.migrate
}

function Invoke-Curl {
    # Windows curl (schannel) does not support --cacert; use -k for local testing.
    # The CA is generated for device trust, not for curl on the host.
    # @args must be an array of individual arguments; URL is a single element.
    $base = @('-sS', '-k', '--resolve', 'pos.local:443:127.0.0.1')
    $output = & curl.exe @base @args 2>$null
    return @{ Output = ($output -join "`n"); Code = $LASTEXITCODE }
}

function Test-ApiHealth {
    $result = Invoke-Curl 'https://pos.local/api/health'
    return ($result.Code -eq 0 -and $result.Output -match '"status"\s*:\s*"ok"')
}

function Test-Frontend {
    # Frontend health endpoint (nginx returns 200 on /health, root returns 302 locale redirect)
    $result = Invoke-Curl 'https://pos.local/health'
    return ($result.Code -eq 0 -and $result.Output.Trim() -eq 'healthy')
}

function Wait-ForHealthy {
    for ($i = 0; $i -lt 20; $i++) {
        if (Test-ApiHealth) { return $true }
        Start-Sleep -Seconds 3
    }
    return $false
}

function Show-RecoveryNotes($PreviousCommit, $MigrationState, $BackupFile) {
    Write-Host ''
    Write-Host 'Recovery procedure'
    Write-Host '------------------'
    Write-Host "1. Code has been returned to: $PreviousCommit"
    switch ($MigrationState) {
        'completed' {
            Write-Host "2. Database migrations COMPLETED. They are NOT automatically reverted."
            Write-Host '   The previous code may not run on the new schema.'
        }
        'attempted' {
            Write-Host '2. Migration execution was interrupted. The database MAY be partially changed.'
        }
        default { Write-Host '2. No migration was started; the database is unchanged.' }
    }
    if ($BackupFile) {
        Write-Host "3. Pre-update backup: $BackupFile"
        Write-Host '   Restore with: .\pos-local.ps1 restore -Backup <backup file>'
    }
    Write-Host '4. Restoring replaces current data. Take a fresh backup first if it changed.'
}

function New-DatabaseBackup {
    $pg = Get-PostgresSettings
    New-Item -ItemType Directory -Force -Path backups | Out-Null
    $stamp = Get-Date -Format 'yyyy-MM-dd_HHmmss'
    $name = "pos_backup_$stamp.sql"
    $hostPath = Join-Path $Root "backups/$name"
    $containerPath = "/tmp/$name"

    Write-Info "Dumping database to backups\$name ..."
    Invoke-Compose exec -T db pg_dump -U $pg.User -d $pg.Db --no-owner --clean --if-exists --file=$containerPath
    Invoke-Compose cp "db:$containerPath" "backups/$name"
    Invoke-ComposeQuiet exec -T db rm -f $containerPath | Out-Null
    if (-not (Test-Path $hostPath) -or (Get-Item $hostPath).Length -eq 0) {
        Stop-WithError 'Database backup is empty or missing.'
    }
    Write-Info "Backup: backups\$name"
    Write-Info 'Backups are UNENCRYPTED. Copy offsite and protect the backups folder.'
    return "backups/$name"
}

function Show-Status {
    Assert-DockerReady
    Invoke-Compose ps
    Write-Host ''
    Write-Host 'URL: https://pos.local (and https://<LAN IP> on the restaurant network)'
}

function Show-Health {
    Assert-DockerReady
    $pg = Get-PostgresSettings
    $failed = $false
    function Pass($m) { Write-Host "  OK   $m" }
    function Bad($m) { Write-Host "  FAIL $m" -ForegroundColor Red; $script:failed = $true }
    function Warn($m) { Write-Host "  WARN $m" -ForegroundColor Yellow }

    Write-Step 'Service status'
    Invoke-Compose ps

    Write-Step 'API'
    if (Test-ApiHealth) { Pass 'API health' } else { Bad 'API health' }

    Write-Step 'Frontend'
    if (Test-Frontend) { Pass 'Frontend HTTP 200' } else { Bad 'Frontend HTTP status' }

    Write-Step 'Database'
    if (Invoke-ComposeQuiet exec -T db pg_isready -U $pg.User -d $pg.Db) { Pass 'PostgreSQL accepting connections' } else { Bad 'PostgreSQL not ready' }
    $dbSize = (& docker @ComposeSpec exec -T db psql -U $pg.User -d $pg.Db -t -A -c "SELECT pg_size_pretty(pg_database_size(current_database()));" 2>$null) -join ''
    Write-Info "Database size: $($dbSize.Trim())"

    Write-Step 'Redis'
    $pong = (& docker @ComposeSpec exec -T redis redis-cli ping 2>$null) -join ''
    if ($pong.Trim() -eq 'PONG') { Pass 'Redis ping' } else { Bad 'Redis ping' }

    Write-Step 'Port exposure'
    $port80 = (& docker @ComposeSpec port haproxy 80 2>$null) -join ''
    $port443 = (& docker @ComposeSpec port haproxy 443 2>$null) -join ''
    Write-Info "HAProxy 80 : $($port80.Trim())"
    Write-Info "HAProxy 443: $($port443.Trim())"
    if ($port443.Trim()) { Pass 'HAProxy publishes 443' } else { Bad 'HAProxy does not publish 443' }
    if (-not ((& docker @ComposeSpec port db 5432 2>$null) -join '').Trim()) { Pass 'PostgreSQL not published' } else { Bad 'PostgreSQL is published outside Docker' }
    if (-not ((& docker @ComposeSpec port redis 6379 2>$null) -join '').Trim()) { Pass 'Redis not published' } else { Bad 'Redis is published outside Docker' }

    Write-Step 'TLS'
    if ((Test-Path certs/pos.local.pem) -and (Test-Path certs/pos.local-key.pem) -and (Test-Path certs/pos.local-bundle.pem)) {
        if (Test-Certificate) { Pass 'Certificate matches key and covers pos.local' } else { Bad 'Certificate invalid; re-run .\pos-local.ps1 install' }
    } else { Bad 'Certificate files missing; re-run .\pos-local.ps1 install' }

    Write-Step 'Print agent'
    $token = Get-EnvValue 'PRINT_AGENT_TOKEN'
    if (-not $token) {
        Warn 'PRINT_AGENT_TOKEN not configured (Settings -> Printing)'
    } else {
        $running = (& docker @ComposeSpec ps --status running --services 2>$null) -contains 'print-agent'
        if ($running) { Pass 'print-agent container running' } else { Bad 'print-agent container not running' }
        $online = (& docker @ComposeSpec exec -T db psql -U $pg.User -d $pg.Db -t -A -c "SELECT count(*) FROM print_agent WHERE revoked_at IS NULL AND last_seen_at > now() - interval '60 seconds';" 2>$null) -join ''
        if ($online.Trim() -match '^\d+$' -and [int]$online.Trim() -gt 0) { Pass 'agent authenticated (heartbeat within 60s)' } else { Bad 'no authenticated agent heartbeat in the last 60s' }
    }

    Write-Host ''
    if ($failed) { Write-Host 'One or more critical checks failed.'; exit 1 }
    Write-Host 'All critical checks passed.'
}

function Invoke-Install {
    Assert-DockerReady
    New-Config
    New-Item -ItemType Directory -Force -Path back/uploads, tmp/print-agent | Out-Null

    Write-Step 'Building images'
    Build-Images

    Write-Step 'Setting up local TLS certificates'
    if (Test-Certificate) {
        Write-Info 'Certificate already exists and matches this host; keeping it.'
        if (-not (Test-Path certs/pos.local-bundle.pem)) { New-CertBundle }
    }
    else { New-LocalCerts }

    if (-not (Test-HaproxyConfig)) { Stop-WithError 'HAProxy rejected the configuration or the TLS bundle.' }

    Write-Step 'Starting database and cache'
    Start-DataServices

    Write-Step 'Applying migrations'
    Invoke-Migrations

    Write-Step 'Starting services'
    Invoke-Compose up -d

    Write-Step 'Verifying installation'
    if (-not (Wait-ForHealthy)) { Write-Info 'FAIL API health'; Stop-WithError 'API did not become healthy. Check: docker compose logs back' }
    Write-Info 'OK  API health'
    if (Test-Frontend) { Write-Info 'OK  Frontend' } else { Stop-WithError 'Frontend check failed. Check: docker compose logs front' }
    Write-Info 'OK  Database'

    $ip = Get-LanIp
    Write-Step 'Installation complete'
    Write-Host "  POS URL      : https://pos.local"
    Write-Host "  LAN URL      : https://$ip"
    Write-Host ''
    Write-Host '  1. Allow inbound TCP 80/443 on the Private network profile (once, elevated PowerShell):'
    Write-Host '     New-NetFirewallRule -DisplayName "India POS" -Direction Inbound -Protocol TCP -LocalPort 80,443 -Action Allow -Profile Private'
    Write-Host '  2. On each tablet/terminal, install certs\rootCA.pem as a trusted root CA.'
    Write-Host '  3. Open https://pos.local/register and create the first owner account.'
    Write-Host '  4. Settings -> Printing -> Create Agent; put the token in config.env (PRINT_AGENT_TOKEN) and restart print-agent.'
    Write-Host ''
    Write-Host '  Health: .\pos-local.ps1 health'
    Write-Host '  Stop  : .\pos-local.ps1 stop'
    Write-Host '  Update: .\pos-local.ps1 update'
}

function Invoke-Start {
    Assert-DockerReady
    if (-not (Test-Path config.env)) { Stop-WithError 'config.env not found. Run .\pos-local.ps1 install first.' }
    if (-not (Test-Path certs/pos.local-bundle.pem)) { Stop-WithError 'TLS certificates missing. Run .\pos-local.ps1 install first.' }

    Write-Step 'Starting database and cache'
    Start-DataServices
    Invoke-Migrations
    Write-Step 'Starting services'
    Invoke-Compose up -d
    Write-Step 'Verifying'
    if (-not (Wait-ForHealthy)) { Stop-WithError 'API health check failed. Check: docker compose logs back' }
    Write-Info 'OK  API healthy'
    if (Test-Frontend) { Write-Info 'OK  Frontend' } else { Stop-WithError 'Frontend check failed. Check: docker compose logs front' }
    Write-Host ''
    Write-Host '=== India POS is running: https://pos.local ==='
}

function Invoke-Stop {
    Assert-DockerReady
    if (-not $Yes) {
        $answer = Read-Host 'Stop the POS? Data volumes are preserved. (y/N)'
        if ($answer -notmatch '^[Yy]') { Write-Host 'Cancelled.'; return }
    }
    Invoke-Compose down --timeout 60
    Write-Host 'Services stopped. Database volume preserved.'
    Write-Host 'Start again: .\pos-local.ps1 start'
}

function Invoke-Backup {
    Assert-DockerReady
    if (-not (Test-Path config.env)) { Stop-WithError 'config.env not found. Run install first.' }
    New-DatabaseBackup | Out-Null
}

function Invoke-Restore {
    Assert-DockerReady
    if (-not $Backup) { Stop-WithError 'Pass -Backup <file> (see the backups\ folder).' }
    if (-not (Test-Path $Backup)) { Stop-WithError "Backup file not found: $Backup" }
    $pg = Get-PostgresSettings

    if (-not $Yes) {
        Write-Host "Restoring $Backup REPLACES current database data."
        $answer = Read-Host 'Continue? (y/N)'
        if ($answer -notmatch '^[Yy]') { Write-Host 'Cancelled.'; return }
    }
    Write-Step 'Restoring database'
    Invoke-Compose up -d db
    Start-DataServices
    $containerPath = '/tmp/pos_restore.sql'
    Invoke-Compose cp $Backup "db:$containerPath"
    Invoke-Compose exec -T db psql -U $pg.User -d $pg.Db -v ON_ERROR_STOP=1 -f $containerPath
    Invoke-ComposeQuiet exec -T db rm -f $containerPath | Out-Null
    Write-Info 'Restarting services...'
    Invoke-Compose up -d
    if (Wait-ForHealthy) { Write-Info 'OK  API healthy after restore' } else { Stop-WithError 'API unhealthy after restore. Check logs.' }
}

function Invoke-Update {
    Assert-DockerReady
    if (-not (Test-Path config.env)) { Stop-WithError 'config.env not found. Run install first.' }
    if ((& git status --porcelain)) { Stop-WithError 'working tree has uncommitted changes. Commit or stash them before updating.' }

    $current = (& git rev-parse HEAD).Trim()
    Write-Info "Current commit: $current"

    & git fetch origin --tags
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'git fetch failed.' }
    $targetCommit = (& git rev-parse "$Target^{commit}" 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $targetCommit) { Stop-WithError "'$Target' is not a known commit. Fetch the tag or check the SHA." }
    $targetCommit = $targetCommit.Trim()
    Write-Info "Target commit : $targetCommit"
    if ($current -eq $targetCommit) { Write-Info 'Already deployed at that commit; nothing to do.'; return }

    if (-not $Yes) {
        $answer = Read-Host "Update $($current.Substring(0,12)) -> $($targetCommit.Substring(0,12))? (y/N)"
        if ($answer -notmatch '^[Yy]') { Write-Host 'Cancelled.'; return }
    }

    $backupFile = New-DatabaseBackup
    Write-Info "Checking out $targetCommit..."
    & git checkout --detach $targetCommit
    if ($LASTEXITCODE -ne 0) { Stop-WithError 'git checkout failed; code was not changed.' }

    $migrationState = 'none'
    $rollback = {
        param($Stage)
        Write-Host ''
        Write-Host '=== Update FAILED ==='
        Write-Host "Failed stage: $Stage"
        Write-Host "Rolling code back to $current (database is NOT rolled back automatically)."
        & git checkout --detach $current
        Build-Images
        Invoke-Compose up -d
        if (Wait-ForHealthy) { Write-Info 'Code rollback successful; services healthy.' }
        else { Write-Info 'Code rollback did not restore health; manual intervention required.' }
        Show-RecoveryNotes $current $migrationState $backupFile
        exit 1
    }

    try { Build-Images } catch { & $rollback 'image build' }
    try {
        Invoke-Compose up -d db redis
        $pg = Get-PostgresSettings
        for ($i = 0; $i -lt 30; $i++) {
            if (Invoke-ComposeQuiet exec -T db pg_isready -U $pg.User -d $pg.Db) { break }
            Start-Sleep -Seconds 2
        }
        if (-not (Invoke-ComposeQuiet exec -T db pg_isready -U $pg.User -d $pg.Db)) { throw 'database not ready' }
    } catch { & $rollback 'database readiness (migrations NOT started)' }

    $migrationState = 'attempted'
    try { Invoke-Migrations } catch { & $rollback 'migration execution' }
    $migrationState = 'completed'

    try { Invoke-Compose up -d } catch { & $rollback 'service startup' }
    if (-not (Wait-ForHealthy)) { & $rollback 'final health verification' }

    New-Item -ItemType Directory -Force -Path backups | Out-Null
    @(
        "timestamp=$(Get-Date -Format o)"
        "previous_commit=$current"
        "deployed_commit=$targetCommit"
        'database_migrated=True'
        "backup=$backupFile"
    ) | Set-Content backups/last-deploy.txt

    Write-Host ''
    Write-Host '=== Update complete ==='
    Write-Host "Previous : $current"
    Write-Host "Deployed : $targetCommit"
    Write-Host "Backup   : $backupFile"
}

switch ($Action) {
    'install' { Invoke-Install }
    'start' { Invoke-Start }
    'stop' { Invoke-Stop }
    'status' { Show-Status }
    'health' { Show-Health }
    'backup' { Invoke-Backup }
    'restore' { Invoke-Restore }
    'update' { Invoke-Update }
}

