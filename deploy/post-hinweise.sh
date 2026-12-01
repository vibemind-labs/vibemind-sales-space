#!/usr/bin/env bash
# Hinweise auf dringende Business-Mails per Telegram an den Betreiber
# (01.12.2026). Laeuft ueber deploy/systemd/sales-post-hinweise.timer alle
# 15 Minuten. Den Text baut sales-mcp/post_hinweise.py im Container
# sales-post (dort steht POST_BESITZER): nur Business, nur Dringlichkeit
# "sofort", nur Absender und Betreff, hoechstens drei Nachrichten am Tag,
# keine zwischen 20 und 7 Uhr. Es wird keine Mail versendet oder
# weitergeleitet; privat kommt nie hierher.
#
# `--probe`: schickt einen Probesatz statt der Hinweise (Test des Wegs).
set -Eeuo pipefail
export LC_ALL=C.UTF-8

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$WURZEL"
POST_CONTAINER="${POST_CONTAINER:-sales-post}"

# Nur diese eine Zeile aus der Compose-.env (wie token-ablauf-waechter.sh).
BOT_TOKEN="$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' .env 2>/dev/null | head -1 | tr -d '\r"')"
if [ -z "$BOT_TOKEN" ] || [ -z "${TELEGRAM_CHAT_ID:-}" ]; then
  echo "FEHLER: TELEGRAM_BOT_TOKEN (.env) oder TELEGRAM_CHAT_ID fehlt." >&2
  exit 1
fi

telegram() {
  # Der Bot-Token steckt in der URL: per stdin an curl, nie als Argument.
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$BOT_TOKEN" \
    | curl -sS --max-time 15 -K - -o /dev/null -w '%{http_code}' \
        --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" \
        --data-urlencode "text=$1"
}

if [ "${1:-}" = "--probe" ]; then
  TEXT="Probe: so kommen Hinweise auf dringende Business-Mails an."
else
  # Vermerkt die Mails schon beim Lesen: geht die Zustellung schief, kommt
  # derselbe Hinweis nicht noch einmal (lieber einer zu wenig als doppelt).
  TEXT="$(timeout 60 docker exec "$POST_CONTAINER" python -m post_hinweise)" || {
    echo "FEHLER: post_hinweise im Container $POST_CONTAINER gescheitert." >&2
    exit 1
  }
fi
[ -n "$TEXT" ] || exit 0

CODE="$(telegram "$TEXT")" || CODE="000"
# Nur der Statuscode ins Log, nie Absender oder Betreff.
echo "Hinweis zugestellt: HTTP $CODE"
[ "$CODE" = "200" ]
