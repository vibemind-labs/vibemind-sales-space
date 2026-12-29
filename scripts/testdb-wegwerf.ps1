#requires -Version 7
<#
.SYNOPSIS
  Lässt einzelne Testdateien aus sales-mcp/tests gegen eine Wegwerf-Postgres laufen.
.DESCRIPTION
  Baut die Datenbank auf wie der Job container-suite in .github/workflows/tests.yml und räumt die eigenen
  Container am Ende weg, auch nach einem Fehler. Der Port der Datenbank wird nicht veröffentlicht, .env wird nie
  gelesen. Das Test-Image sales-mcp-wegwerf bleibt für den nächsten Lauf liegen.

  Startet Docker nie. Bricht ab, wenn Docker nicht schon läuft oder in der Docker-VM weniger als 2,5 GB frei sind.
.PARAMETER Tests
  Namen der Testdateien in sales-mcp/tests.
.PARAMETER Image
  Ein vorhandenes Test-Image benutzen statt eines aus dem Arbeitsbaum zu bauen.
.PARAMETER OhneMessung
  Auch laufen, wenn sich der freie Speicher nicht messen lässt, weil kein Container läuft.
.EXAMPLE
  pwsh scripts/testdb-wegwerf.ps1
.EXAMPLE
  pwsh scripts/testdb-wegwerf.ps1 -Tests test_vibemind_benutzer.py
#>
[CmdletBinding()]
param(
    [ValidatePattern('^test_[a-z0-9_]+\.py$')]
    [string[]]$Tests = @('test_vibemind_benutzer.py', 'test_login.py'),
    [string]$Image = '',
    [switch]$OhneMessung
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false     # Exitcodes prüft Invoke-Docker
$MinFreiMb = 2560
$wurzel = Split-Path -Parent $PSScriptRoot

function Invoke-Docker {
    param([string]$Schritt, [string[]]$Argumente)
    & docker @Argumente | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$Schritt fehlgeschlagen (Exitcode $LASTEXITCODE)." }
}

# Verfügbarer Speicher der Docker-VM in MB, gemessen in einem laufenden Container; $null, wenn keiner antwortet.
function Get-DockerSpeicherMb {
    foreach ($id in @(& docker ps -q)) {
        $zeile = @(& docker exec $id free -m 2>$null) | Where-Object { $_ -match '^Mem:' } | Select-Object -First 1
        $werte = "$zeile" -split '\s+'
        if ($werte.Count -ge 7) { return [int]$werte[6] }          # Spalte "available"
    }
    return $null
}

foreach ($datei in $Tests) {
    if (-not (Test-Path -LiteralPath (Join-Path $wurzel "sales-mcp/tests/$datei"))) {
        throw "Testdatei fehlt: $datei"
    }
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'docker ist nicht installiert.' }
& docker info *> $null
if ($LASTEXITCODE -ne 0) { throw 'Docker läuft nicht. Dieses Skript startet es nicht, das macht der Betreiber.' }

$freiMb = Get-DockerSpeicherMb
if ($null -ne $freiMb) {
    Write-Host "Frei in der Docker-VM: $freiMb MB"
    if ($freiMb -lt $MinFreiMb) { throw "Zu wenig Speicher in der Docker-VM: $freiMb MB frei, nötig sind $MinFreiMb MB." }
} elseif ($OhneMessung) {
    Write-Warning 'Freier Speicher nicht messbar, weiter wegen -OhneMessung.'
} else {
    throw 'Freier Speicher nicht messbar: es läuft kein Container, in dem free -m antwortet. Trotzdem laufen: -OhneMessung.'
}

$kennung = [guid]::NewGuid().ToString('N').Substring(0, 12)
$passwort = [guid]::NewGuid().ToString('N')                         # gilt nur für diese Datenbank
$db = "sales-wegwerf-db-$kennung"
$lauf = "sales-wegwerf-test-$kennung"
$testExit = 1

function Invoke-Psql {
    param([string]$Schritt, [string[]]$Argumente)
    Invoke-Docker $Schritt (@('exec', $db, 'psql', '-q', '-U', 'postgres', '-v', 'ON_ERROR_STOP=1') + $Argumente)
}

function Invoke-SqlDatei {
    param([string]$Datei, [string[]]$Variablen = @())
    $v = @($Variablen | ForEach-Object { '-v', $_ })
    Invoke-Psql $Datei ($v + @('-f', "/db/$Datei"))
}

try {
    if (-not $Image) {
        $Image = 'sales-mcp-wegwerf'
        Invoke-Docker 'Image bauen' @('build', '-t', $Image, (Join-Path $wurzel 'sales-mcp'))
    }

    Invoke-Docker 'Datenbank starten' @('run', '-d', '--name', $db, '-e', "POSTGRES_PASSWORD=$passwort",
        '-v', "$(Join-Path $wurzel 'db'):/db:ro", 'pgvector/pgvector:pg16')
    # Über TCP fragen: beim ersten Start läuft kurz eine Vorstufe, die nur am Socket antwortet.
    $bereit = $false
    foreach ($versuch in 1..60) {
        & docker exec $db pg_isready -q -h 127.0.0.1 -U postgres 2>$null
        if ($LASTEXITCODE -eq 0) { $bereit = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $bereit) { throw 'Die Datenbank wurde in 60 s nicht bereit.' }

    # Reihenfolge und Variablen wie in tests.yml (Vergleich: tests/test_vibemind_rollen.py).
    $besitzer = [regex]::Match((Get-Content -Raw -LiteralPath (Join-Path $wurzel '.github/workflows/tests.yml')), 'besitzer=\w+').Value
    if (-not $besitzer) { throw 'tests.yml nennt keinen besitzer= für die Testdaten.' }
    Invoke-Psql 'Erweiterungen' @('-c', ('create schema if not exists extensions; ' +
        'create extension if not exists vector; ' +
        'create extension if not exists pgcrypto with schema extensions; ' +
        'create extension if not exists pg_trgm with schema extensions;'))
    Invoke-SqlDatei 'provision.sql'
    Invoke-SqlDatei 'compliance-test.sql'
    Invoke-SqlDatei 'kalender-verbinden.sql' @('schema=sales_test', $besitzer)
    Invoke-SqlDatei 'post-sammelstelle.sql' @('schema=sales_test')
    Invoke-SqlDatei 'freigabe-eingang.sql' @('schema=sales_test')
    foreach ($mal in 1..2) { Invoke-SqlDatei 'video-uebergabe.sql' @('schema=sales_test') }
    Invoke-Psql 'Rolle abrechnung_dienst' @('-c', 'create role abrechnung_dienst nologin;')
    foreach ($mal in 1..2) { Invoke-SqlDatei 'abrechnung-bruecke.sql' @('schema=sales_test', $besitzer) }
    foreach ($mal in 1..2) { Invoke-SqlDatei 'angebot-versand.sql' @('schema=sales_test') }
    foreach ($mal in 1..2) { Invoke-SqlDatei 'zugang-konto.sql' @('schema=sales_test') }
    foreach ($mal in 1..2) { Invoke-SqlDatei 'rowboat-mitschriften.sql' @('schema=sales_test') }

    & docker run --rm --name $lauf --network "container:$db" -v "${wurzel}:/repo:ro" -w /repo/sales-mcp `
        -e PYTHONDONTWRITEBYTECODE=1 -e SALES_DB_SCHEMA=sales_test -e SALES_TEST_WEGWERF_DB=1 `
        -e "SALES_DB_URL=postgresql://postgres:${passwort}@127.0.0.1:5432/postgres" `
        $Image python -m pytest @($Tests | ForEach-Object { "tests/$_" }) -q --tb=short -rs -p no:cacheprovider
    $testExit = $LASTEXITCODE
}
finally {
    & docker rm -f -v $lauf $db *> $null
    $rest = @(& docker ps -aq --filter "name=$kennung")
    if ($rest.Count -gt 0) { Write-Warning "Container blieben stehen: $($rest -join ', ')" }
}
exit $testExit
