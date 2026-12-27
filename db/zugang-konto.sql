-- Benutzer mit dem VibeMind-Konto verknuepfen (27.12.2026): Spalte benutzer.zugang_konto.
-- Sie traegt die Konto-Kennung des Zugangsdienstes. Leer heisst: nur die eigene Anmeldung von Sales.
--
-- Aufruf je Schema (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales_test -f db/zugang-konto.sql
--
-- NICHT EINGESPIELT, einspielen darf der Betreiber nach eigenem Ja.
--
-- Bewusst NICHT im Schema-Loop von db/provision.sql (wie video-uebergabe.sql). Idempotent: ein
-- zweiter Lauf aendert nichts. Keine eigenen Rechte: sales_app hat select, insert und update auf
-- die ganze Tabelle benutzer, das gilt auch fuer neue Spalten. Rueckweg: db/zugang-konto-zurueck.sql.
\set ON_ERROR_STOP on

begin;

alter table :"schema".benutzer add column if not exists zugang_konto uuid;

-- Ein Konto gehoert hoechstens einem Benutzer.
create unique index if not exists benutzer_zugang_konto
  on :"schema".benutzer (zugang_konto) where zugang_konto is not null;

commit;
