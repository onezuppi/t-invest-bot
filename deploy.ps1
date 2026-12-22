<#
.SYNOPSIS
Build and verify t-invest-bot locally in Docker, then ship the prebuilt image to a VPS.
#>
param(
    [string]$Server = $env:DEPLOY_SERVER,
    [string]$RemoteDir = "/opt/t-invest-bot"
)

if (-not $Server) {
    throw "Specify -Server user@host or set DEPLOY_SERVER environment variable."
}

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $RepoDir

try {
    if (-not (Test-Path "certs\russian_trusted_root_ca.pem")) {
        throw "Missing certs\russian_trusted_root_ca.pem required by Dockerfile."
    }
    if (-not (Test-Path ".env")) {
        throw "Missing .env file. Copy .env.example to .env and populate TINVEST_TOKEN before deploying."
    }
    $envMap = @{}
    foreach ($line in Get-Content ".env") {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') { $envMap[$matches[1]] = $matches[2].Trim() }
    }
    if (-not $envMap["TINVEST_TOKEN"] -or -not $envMap["TINVEST_MODE"]) {
        throw ".env must define non-empty TINVEST_TOKEN and TINVEST_MODE."
    }
    if ($envMap["TINVEST_MODE"] -eq "live") {
        if ($envMap["TINVEST_CONFIRM_LIVE"] -ne "true" -or -not $envMap["TINVEST_ACCOUNT_ID"] -or -not $envMap["TINVEST_CLASS_CODE"] -or $envMap["TINVEST_STATE_DIR"] -ne "/app/state" -or -not $envMap["TINVEST_TICKER"] -or -not $envMap["TINVEST_STRATEGY"]) {
            throw "Live mode .env requires TINVEST_CONFIRM_LIVE=true, TINVEST_ACCOUNT_ID, TINVEST_TICKER, TINVEST_STRATEGY, TINVEST_CLASS_CODE, and TINVEST_STATE_DIR=/app/state."
        }
        if ($envMap["TINVEST_CLASS_CODE"].ToUpper().EndsWith("FUT") -and $envMap["TINVEST_CONFIRM_MARGIN_TRADE"] -ne "true") {
            throw "Live futures mode requires TINVEST_CONFIRM_MARGIN_TRADE=true."
        }
    }

    Write-Host "[1/4] Building t-invest-bot:latest locally..."
    docker build -t t-invest-bot:latest .
    if ($LASTEXITCODE -ne 0) { throw "docker build failed" }

    Write-Host "[2/4] Verifying container, SDK import, and paper --once locally..."
    docker run --rm --entrypoint python t-invest-bot:latest -c "import t_tech.invest; import zoneinfo; zoneinfo.ZoneInfo('Europe/Moscow')"
    if ($LASTEXITCODE -ne 0) { throw "SDK/tzdata check failed" }

    docker run --rm --memory=256m `
        -e TINVEST_MODE=paper `
        -e TINVEST_STRATEGY=stub `
        -e TINVEST_TICKER=SBER `
        -e TINVEST_CLASS_CODE=TQBR `
        -e TINVEST_NO_SCHEDULE_GUARD=true `
        -e TINVEST_LOOP=false `
        t-invest-bot:latest --once
    if ($LASTEXITCODE -ne 0) { throw "local container smoke test failed" }

    Write-Host "[3/4] Saving and uploading image to $Server..."
    $imgTarRaw = Join-Path $env:TEMP "t_invest_bot_image.tar"
    $imgTar = "$imgTarRaw.gz"
    Remove-Item $imgTarRaw, $imgTar -Force -ErrorAction SilentlyContinue
    docker save -o $imgTarRaw t-invest-bot:latest
    if ($LASTEXITCODE -ne 0) { throw "docker save failed" }
    gzip -f $imgTarRaw
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $imgTar)) { throw "gzip failed" }

    ssh -o BatchMode=yes $Server "mkdir -p $RemoteDir/state && chown -R 10001:10001 $RemoteDir/state"
    if ($LASTEXITCODE -ne 0) { throw "remote state dir setup failed" }
    scp -q $imgTar "${Server}:/tmp/t_invest_bot_image.tar.gz"
    if ($LASTEXITCODE -ne 0) { throw "scp image failed" }
    scp -q docker-compose.yml "${Server}:${RemoteDir}/docker-compose.yml"
    if ($LASTEXITCODE -ne 0) { throw "scp docker-compose.yml failed" }
    scp -q .env "${Server}:${RemoteDir}/.env"
    if ($LASTEXITCODE -ne 0) { throw "scp .env failed" }
    ssh -o BatchMode=yes $Server "chmod 600 $RemoteDir/.env"
    if ($LASTEXITCODE -ne 0) { throw "chmod 600 .env failed" }
    Remove-Item $imgTar -Force

    Write-Host "[4/4] Loading image, bootstrapping missing live state if needed, and starting compose on $Server..."
    $safeStrat = $envMap["TINVEST_STRATEGY"] -replace '[^A-Za-z0-9._-]', '_'
    $safeTick = $envMap["TINVEST_TICKER"] -replace '[^A-Za-z0-9._-]', '_'
    $safeCc = $envMap["TINVEST_CLASS_CODE"] -replace '[^A-Za-z0-9._-]', '_'
    $stateFile = "$RemoteDir/state/${safeStrat}_${safeTick}_${safeCc}.json"
    $bootstrapCmd = if ($envMap["TINVEST_MODE"] -eq "live") { "if [ ! -f `"$stateFile`" ]; then docker run --rm --env-file $RemoteDir/.env -v $RemoteDir/state:/app/state t-invest-bot:latest --init-state; fi && " } else { "" }
    ssh -o BatchMode=yes $Server "test -s /tmp/t_invest_bot_image.tar.gz && docker load -i /tmp/t_invest_bot_image.tar.gz && rm -f /tmp/t_invest_bot_image.tar.gz && cd $RemoteDir && ${bootstrapCmd}if docker compose version >/dev/null 2>&1; then docker compose up -d --no-build && docker compose ps; else docker-compose up -d --no-build && docker-compose ps; fi"
    if ($LASTEXITCODE -ne 0) { throw "remote docker load/up failed" }
} finally {
    Pop-Location
}
