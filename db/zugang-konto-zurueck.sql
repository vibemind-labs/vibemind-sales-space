-- Rueckweg zu db/zugang-konto.sql: Index und Spalte wieder weg. Aufruf je Schema (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales_test -f db/zugang-konto-zurueck.sql
--
-- Erst VIBEMIND_ZUGANG_STUFE_SALES auf `aus`, dann dieses Skript. Die Verknuepfungen sind danach
-- WEG. Automatisch angelegte Benutzer (passwort_hash 'kein-passwort') bleiben stehen; mit einem
-- Passwort kommt dort niemand hinein. Wird die Spalte spaeter wieder angelegt, belegen sie noch
-- ihren Namen: jede Person muss dann mit benutzer_verbinden.py neu zugeordnet werden. Wiederholbar.
\set ON_ERROR_STOP on

begin;

drop index if exists :"schema".benutzer_zugang_konto;
alter table :"schema".benutzer drop column if exists zugang_konto;

commit;
