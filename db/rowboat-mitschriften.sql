-- Fertig ausgewertete Mitschriften fuer Rowboat (29.12.2026).
-- Eine Zeile je freigegebener Mitschrift: Titel, Beginn, Art und die Auswertung ohne Wortlaut.
-- Der Taktgeber sales-termine fuehrt sie (sales-mcp/rowboat_mitschriften.py, Schalter
-- ROWBOAT_MITSCHRIFTEN), Rowboat liest nur. Mit der Mitschrift geht die Zeile (Kaskade).
--
-- rowboat_mitschriften_aus: Mitschriften, die nie (wieder) bereitstehen, weil der eingetragene
-- Lernende einen Loeschantrag stellte. Der Antrag loest ihn von der Mitschrift, danach waere der
-- Grund sonst nirgends mehr zu sehen. Nur Kennung und Zeit; auch dieser Vermerk geht mit der Mitschrift.
--
-- Nur fuer den Basis-Laden: jedes andere Schema als sales und sales_test bricht ab.
-- Aufruf (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales_test -f db/rowboat-mitschriften.sql
--
-- NICHT EINGESPIELT, einspielen darf der Betreiber nach eigenem Ja.
--
-- Bewusst NICHT im Schema-Loop von db/provision.sql (wie angebot-versand.sql). Idempotent:
-- `create table if not exists`, Rechte sind wiederholbar; ein zweiter Lauf aendert nichts. psql
-- ersetzt :"schema" nicht in $$-Bloecken, darum steht der Schemaname in einer Sitzungsvariable.
--
-- Das Leserecht fuer Rowboat vergibt nicht dieses Skript; ein erneuter Lauf nimmt es auch nicht weg.
--
-- Alles in EINER Transaktion: bricht ein Teil ab, bleibt nichts Halbes stehen.
\set ON_ERROR_STOP on

begin;

select set_config('rowboat_mitschriften.schema', :'schema', true);

do $$
begin
  if current_setting('rowboat_mitschriften.schema') not in ('sales', 'sales_test') then
    raise exception 'rowboat-mitschriften.sql: nur fuer die Schemas sales und sales_test';
  end if;
end $$;

create table if not exists :"schema".rowboat_mitschriften (
  mitschrift_id uuid primary key references :"schema".termin_mitschriften(id) on delete cascade,
  titel text not null,
  beginn timestamptz not null,
  art text not null,
  inhalt jsonb not null,
  handbuch boolean not null default false,
  stand text not null,
  aktualisiert_am timestamptz not null default now()
);

create table if not exists :"schema".rowboat_mitschriften_aus (
  mitschrift_id uuid primary key references :"schema".termin_mitschriften(id) on delete cascade,
  seit timestamptz not null default now()
);

do $$
declare
  s text := current_setting('rowboat_mitschriften.schema');
begin
  execute format('revoke all on %I.rowboat_mitschriften, %I.rowboat_mitschriften_aus from sales_app', s, s);
  execute format('grant select, insert, update, delete on %I.rowboat_mitschriften to sales_app', s);
  execute format('grant select, insert on %I.rowboat_mitschriften_aus to sales_app', s);
  if s = 'sales_test' then              -- die Testsuite leert per `truncate termin_akten cascade`
    execute format('grant truncate on %I.rowboat_mitschriften, %I.rowboat_mitschriften_aus to sales_app', s, s);
  end if;
end $$;

commit;
