-- Vorbereitete Video-Uebergaben aus Rowboat (Konzept-Flaeche, Spec 14, 14.11.2026).
-- Rowboat legt nur eine Uebergabe an; der Auftrag entsteht erst, wenn der Betreiber auf der
-- Werkbank-Seite "Ja, uebergeben" drueckt. Aufruf je Schema (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales_test -f db/video-uebergabe.sql
--
-- Bewusst NICHT im Schema-Loop von db/provision.sql (wie freigabe-eingang.sql). Idempotent:
-- `create table if not exists`, `create index if not exists`, Rechte sind wiederholbar; ein zweiter
-- Lauf aendert nichts. psql ersetzt :"schema" nicht in $$-Bloecken, darum steht der Schemaname fuer
-- den Rechte-Block in einer Sitzungsvariable.
\set ON_ERROR_STOP on

select set_config('uebergabe.schema', :'schema', false);

create table if not exists :"schema".video_uebergabe (
  id uuid primary key default gen_random_uuid(),
  konzept jsonb not null,
  konzept_sha text not null,
  status text not null default 'offen' check (status in
    ('offen','wird_uebergeben','bestaetigt','verworfen','abgelaufen')),
  fehler text,
  auftrag_id uuid,
  erstellt_am timestamptz not null default now(),
  entschieden_am timestamptz,
  entschieden_von text
);

-- Dasselbe Konzept (gleicher Hash) nie zweimal gleichzeitig offen.
create unique index if not exists video_uebergabe_offen_je_hash
  on :"schema".video_uebergabe (konzept_sha) where status in ('offen','wird_uebergeben');
create index if not exists video_uebergabe_status_erstellt
  on :"schema".video_uebergabe (status, erstellt_am);

-- Rechte: sales_app liest, legt an und aendert, loescht nie. In sales_test zusaetzlich truncate.
do $$
declare
  s text := current_setting('uebergabe.schema');
  rechte text := 'select, insert, update';
begin
  if s = 'sales_test' then
    rechte := 'select, insert, update, truncate';
  end if;
  execute format('grant %s on %I.video_uebergabe to sales_app', rechte, s);
end $$;

-- ---------------------------------------------------------------------------
-- Lesefunktion fuer den Marketing-Reiter (Plan 2026-12-04-werkbank-uebergaben-marketing,
-- Entscheid 04.12.2026). Marketing SIEHT die offenen Uebergaben, entscheidet aber nie: das Ja
-- kostet Geld und bleibt in Sales (/freigaben, Anmeldung + CSRF + gleiche Herkunft).
--
-- Nur Anzeigefelder, je hoechstens 300 Zeichen; kein konzept_sha, kein Dateipfad, kein
-- entschieden_von, nie das ganze Konzept. Nur offen und juenger als 24 Stunden (wie
-- video_uebergabe.offene); den Status 'abgelaufen' setzt weiter nur anlegen() - diese Funktion
-- aendert nichts (stable). Zeilen einer anderen Firma fehlen ganz; Zeilen OHNE Firmenangabe
-- kommen mit firma_fehlt = true und ohne Text (Marketing zaehlt sie nur).
--
-- SECURITY DEFINER mit festem search_path, alle Namen voll qualifiziert. Ausfuehren darf sie nur
-- die Rolle `marketing` (falls es sie in dieser Datenbank gibt - in der CI nicht), nicht PUBLIC.
-- Wiederholbar: create or replace, Rechte idempotent.
do $$
declare
  s text := current_setting('uebergabe.schema');
begin
  execute format($f$
    create or replace function %1$I.video_uebergaben_fuer_marketing(p_firma text)
    returns table (id uuid, erstellt_am timestamptz, alter_s integer, thema text, minuten text,
                   stufen integer, szenen integer, zielgruppe text, hook text, kernaussage text,
                   abschluss text, fehler text, schon_uebergeben boolean, firma_fehlt boolean)
    language sql stable security definer
    set search_path = pg_catalog, pg_temp
    as $g$
      with offen as (
        select u.*, nullif(btrim(coalesce(u.konzept->>'firma', '')), '') as firma,
               case when jsonb_typeof(u.konzept->'stufen') = 'array' then u.konzept->'stufen'
                    else '[]'::jsonb end as stufen_roh
        from %1$I.video_uebergabe u
        where u.status = 'offen' and u.erstellt_am > now() - interval '24 hours'
      )
      select o.id, o.erstellt_am, extract(epoch from (now() - o.erstellt_am))::integer,
             case when o.firma is null then null else left(coalesce(o.konzept->>'thema', ''), 300) end,
             case when o.firma is null then null else left(coalesce(o.konzept->>'minuten', ''), 10) end,
             (select count(*) from jsonb_array_elements(o.stufen_roh) st
               where jsonb_typeof(st) = 'object')::integer,
             (select count(*) from jsonb_array_elements(o.stufen_roh) st,
                     jsonb_array_elements(case when jsonb_typeof(st->'szenen') = 'array' then st->'szenen'
                                               else '[]'::jsonb end) sz
               where jsonb_typeof(st) = 'object' and jsonb_typeof(sz) = 'object')::integer,
             case when o.firma is null then null else left(coalesce(o.konzept->>'zielgruppe', ''), 300) end,
             case when o.firma is null then null else left(coalesce(o.konzept->>'hook', ''), 300) end,
             case when o.firma is null then null else left(coalesce(o.konzept->>'kernaussage', ''), 300) end,
             case when o.firma is null then null else left(coalesce(o.konzept->>'abschluss', ''), 300) end,
             case when o.firma is null then null else left(o.fehler, 300) end,
             exists (select 1 from %1$I.video_uebergabe b
                      where b.konzept_sha = o.konzept_sha and b.status = 'bestaetigt'),
             o.firma is null
      from offen o
      where o.firma is null or o.firma = btrim(p_firma)
      order by o.erstellt_am
      limit 5
    $g$
  $f$, s);
  execute format('revoke all on function %I.video_uebergaben_fuer_marketing(text) from public', s);
  if exists (select 1 from pg_roles where rolname = 'marketing') then
    execute format('grant usage on schema %I to marketing', s);
    execute format('grant execute on function %I.video_uebergaben_fuer_marketing(text) to marketing', s);
  else
    raise notice 'Rolle marketing fehlt: video_uebergaben_fuer_marketing ohne Grant (nur der Eigentuemer ruft sie)';
  end if;
end $$;
