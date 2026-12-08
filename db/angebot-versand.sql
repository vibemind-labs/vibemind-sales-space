-- Angebots-Mails (Pipeline Teil E, Plan 2026-12-07, Aufgabe 4, 08.12.2026).
-- Eine Zeile je E-Mail-Entwurf, der aus "Angebot per Mail" entstand: welches Angebot, welche
-- Nummer, welches PDF. sales-mail prueft vor dem Versand dagegen, dass das Angebots-PDF zu genau
-- diesem Entwurf gehoert (medien.pruefe_anhang(..., angebot_erlaubt=...)), und setzt dann die
-- Message-ID des Angebotsfadens. `drafts` bleibt unberuehrt (Entscheidung 5).
--
-- Aufruf je Schema (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales_test -f db/angebot-versand.sql
--
-- NICHT EINGESPIELT, einspielen darf der Betreiber nach eigenem Ja.
--
-- Bewusst NICHT im Schema-Loop von db/provision.sql (wie video-uebergabe.sql). Idempotent:
-- `create table if not exists`, `create index if not exists`, Rechte sind wiederholbar; ein
-- zweiter Lauf aendert nichts. psql ersetzt :"schema" nicht in $$-Bloecken, darum steht der
-- Schemaname fuer den Rechte-Block in einer Sitzungsvariable.
--
-- Rechte: sales_app liest und legt an, sonst nichts. Eine Zuordnung wird nie umgebogen oder
-- geloescht; in sales_test zusaetzlich truncate (die Testsuite leert per `truncate drafts cascade`).
--
-- Fremdschluessel: lead_id mit `on delete cascade` wie jeder FK auf leads (DSGVO-Loeschantrag,
-- docs/06_DSGVO.md Schritt 2: `delete from leads` muss durchgehen; ohne Kontakt ist die Zuordnung
-- sinnlos). draft_id ohne Regel: Entwuerfe werden nie geloescht (drafts.lead_id ist `set null`).
--
-- Alles in EINER Transaktion: bricht ein Teil ab (etwa der Rechte-Block, weil sales_app fehlt),
-- bleibt nichts Halbes stehen - keine Tabelle, die sales_app nicht lesen darf.
\set ON_ERROR_STOP on

begin;

select set_config('angebot_versand.schema', :'schema', true);

create table if not exists :"schema".angebot_mails (
  draft_id uuid primary key references :"schema".drafts(id),
  lead_id uuid not null references :"schema".leads(id) on delete cascade,
  angebot_id text not null check (angebot_id ~ '^[0-9a-f]{32}$'),
  angebotsnummer text not null check (angebotsnummer ~ '^AN-[0-9]{4}-[0-9]{4,9}$'),
  datei text not null check (datei ~ '^Angebot-AN-[0-9]{4}-[0-9]{4,9}(-[0-9]{1,3})?\.pdf$'),
  erstellt_am timestamptz not null default now()
);

create index if not exists angebot_mails_lead_nummer
  on :"schema".angebot_mails (lead_id, angebotsnummer);
create index if not exists angebot_mails_angebot
  on :"schema".angebot_mails (angebot_id);

do $$
declare
  s text := current_setting('angebot_versand.schema');
  rechte text := 'select, insert';
begin
  if s = 'sales_test' then
    rechte := 'select, insert, truncate';
  end if;
  -- Erst alles weg, dann genau diese Rechte: auch ein frueher (von Hand) erteiltes update oder
  -- delete bleibt so nicht stehen.
  execute format('revoke all on %I.angebot_mails from sales_app', s);
  execute format('grant %s on %I.angebot_mails to sales_app', rechte, s);
end $$;

commit;
