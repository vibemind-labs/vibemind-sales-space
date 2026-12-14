# Ollama am PC (11.11.2026) - einziger KI-Endpunkt fuer Briefings und
# Mitschrift-Auswertungen von sales-claw (Meeting-Mittelpunkt).
#
# Regel des Betreibers: keine Modelle auf dem Mini-PC und kein Kundentext an
# fremde KI-Dienste. Ollama laeuft deshalb hier; die VM (sales-mcp) erreicht es
# ueber das Tailnet (tailscale serve --tcp 11434) mit OLLAMA_URL.
#
# Idempotent: antwortet /api/tags schon mit 200, endet das Skript sofort. Die
# Aufgabe "VibeMind Ollama" ruft es bei Anmeldung und alle 5 Minuten - das ist
# zugleich der Waechter. Ollama bindet nur 127.0.0.1; erreichbar wird es nur
# ueber das Tailnet.
param(
    [string]$ModellOrdner = 'E:\ollama\models',
    [string]$LogOrdner = (Join-Path $env:LOCALAPPDATA 'VibeMind\logs\ollama'),
    [int]$Port = 11434,
    # Haenger-Erkennung: erst ab diesem Alter des Prozesses und nach einer zweiten, laengeren Anfrage.
    [int]$MindestAlterSek = 120,
    [int]$NachfrageSek = 30,
    # Nur melden, was beendet wuerde (zum Pruefen).
    [switch]$Trocken
)
$ErrorActionPreference = 'Stop'

# Tailnet-Freigabe: laeuft bei JEDEM Aufruf (idempotent), auch wenn Ollama schon
# antwortet - sonst fehlt der Weg, falls Ollama anderweitig gestartet wurde.
function Stelle-TailscaleWegHer {
    tailscale serve --bg --tcp $Port "tcp://127.0.0.1:$Port"
    if ($LASTEXITCODE -ne 0) { throw "tailscale serve scheiterte (Exit-Code $LASTEXITCODE)" }
}

# Lebt er? Per Anfrage pruefen (nicht per Prozess- oder Portliste), sonst
# startet das Skript alle 5 Minuten eine weitere Kopie. Die Portliste dient nur
# der Haenger-Erkennung darunter.
# Hinweis: Ein von der Tray-App gestartetes Ollama bekommt OLLAMA_MODELS und
# OLLAMA_HOST NICHT von diesem Skript (die Variablen gelten nur fuer den hier
# gestarteten Kindprozess).
function Antwortet([int]$Sekunden) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/tags" -TimeoutSec $Sekunden -UseBasicParsing
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}
function Schreibe-Waechterlog([string]$Text) {
    New-Item -ItemType Directory -Force -Path $LogOrdner | Out-Null
    Add-Content -Path (Join-Path $LogOrdner 'waechter.log') -Value "$(Get-Date -Format s) $Text" -Encoding UTF8
}
if (Antwortet 5) { Stelle-TailscaleWegHer; exit 0 }

# Haengt er? (04.12.2026: Port offen, keine Antwort in 90 s, 704 Threads.) Ein zweites 'ollama serve'
# scheitert dann am belegten Port, der Waechter heilte das nie. Lauscht auf dem Port ein ollama, das
# aelter als $MindestAlterSek ist und auch nach $NachfrageSek nicht antwortet, wird es samt seiner
# Modell-Laeufer ('ollama runner') beendet. Ein anderer Prozess auf dem Port wird nie beendet.
$besitzer = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1 -ExpandProperty OwningProcess
if ($besitzer) {
    $p = Get-Process -Id $besitzer -ErrorAction SilentlyContinue
    if (-not $p -or $p.ProcessName -ne 'ollama') {
        Schreibe-Waechterlog "Port $Port belegt von '$($p.ProcessName)' (PID $besitzer), antwortet nicht - nichts beendet."
        throw "Port $Port gehoert nicht ollama (PID $besitzer) - nichts beendet."
    }
    if (((Get-Date) - $p.StartTime).TotalSeconds -lt $MindestAlterSek) { exit 0 }  # startet vielleicht noch
    if (Antwortet $NachfrageSek) { Stelle-TailscaleWegHer; exit 0 }
    # Nur die Laeufer dieses serve und verwaiste (Eltern beendet), nie die eines anderen ollama.
    $laeufer = @(Get-CimInstance Win32_Process -Filter "Name='ollama.exe'" |
        Where-Object { $_.CommandLine -match '\srunner(\s|$)' -and
            ($_.ParentProcessId -eq $besitzer -or -not (Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue)) } |
        Select-Object -ExpandProperty ProcessId)
    Schreibe-Waechterlog "ollama haengt (PID $besitzer, seit $($p.StartTime)) - beende serve und $($laeufer.Count) Laeufer."
    if ($Trocken) { 'Trocken: wuerde beenden.'; exit 0 }
    Stop-Process -Id $besitzer -Force -ErrorAction SilentlyContinue
    foreach ($id in $laeufer) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 10 -and (Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue); $i++) {
        Start-Sleep -Seconds 1
    }
}

$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) { throw "ollama fehlt im PATH - bitte installieren." }

New-Item -ItemType Directory -Force -Path $LogOrdner | Out-Null
# Nur fuer den Kindprozess: Start-Process erbt die Umgebung dieses Prozesses.
$env:OLLAMA_MODELS = $ModellOrdner
$env:OLLAMA_HOST = "127.0.0.1:$Port"
Start-Process -FilePath $ollama.Source -ArgumentList 'serve' -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogOrdner 'ollama.log') `
    -RedirectStandardError (Join-Path $LogOrdner 'ollama.err.log')

# Dienst vor dem Freigeben im Tailnet kurz abwarten.
$bereit = $false
for ($i = 0; $i -lt 20 -and -not $bereit; $i++) {
    Start-Sleep -Seconds 1
    try {
        $bereit = (Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/tags" -TimeoutSec 2 -UseBasicParsing).StatusCode -eq 200
    } catch { }
}
if (-not $bereit) { throw "ollama antwortet nach 20 s nicht auf 127.0.0.1:$Port" }

Stelle-TailscaleWegHer
