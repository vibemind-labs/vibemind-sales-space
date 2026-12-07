-- Lesewege fuer die Abrechnung (Pipeline Teil B, Plan 2026-12-07, Aufgabe 2).
-- Die Abrechnung (vibemind-os, Rolle abrechnung_dienst) liest aus Sales nur ueber zwei
-- SECURITY-DEFINER-Funktionen, nie direkt aus Tabellen:
--
--   <schema>.lead_fuer_abrechnung(p_lead_id uuid)
--     returns table (name text, firma text, mail text, bereiche text[], stufe text)
--   <schema>.mails_fuer_abrechnung(p_lead_id uuid, p_tage integer)
--     returns table (betreff text, datum timestamp with time zone, anfang text)
--
-- Die Signaturen sind ein Vertrag mit der Abrechnung (dort Aufgabe 5): nur gemeinsam aendern.
--
-- Aufruf je Schema (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales -v besitzer=<post-besitzer> -f db/abrechnung-bruecke.sql
--
-- Reihenfolge: zuerst die Abrechnung (db/001_abrechnung.sql in vibemind-os legt die Rolle
-- abrechnung_dienst an), dann dieses Skript. Fehlt die Rolle oder `besitzer`, bricht es ab,
-- bevor es etwas anlegt. Das ganze Skript ist eine Transaktion und wiederholbar (Funktionen
-- werden ersetzt, Rechte sind idempotent). Einen eigenen Rueckweg als Datei gibt es nicht:
-- `revoke execute` auf beide Funktionen und `revoke usage on schema` von abrechnung_dienst
-- (docs/02_ARCHITECTURE.md, Lead-Fluss).
--
-- NICHT EINGESPIELT, einspielen darf es der Betreiber nach eigenem Ja.
--
-- Leseregeln der Mails wie beim Sales-Agenten (post_struktur.sichtbar_sql, AGENT_LESBAR_SQL):
-- nur eingegangene, nicht sensible Business-Mails des Post-Besitzers, nie geloeschte, Text nur,
-- wenn die Mail geprueft ist und keine Anweisung an eine KI enthaelt (oder der Besitzer sie
-- freigegeben hat). Die Mail gehoert zum Kontakt ueber die Absenderadresse = leads.email, und
-- zwar nach der STRENGEN Regel (post_erledigt.absender_streng_sql): ein unklarer Absender
-- (mehrere Adressen, eine Adresse im Anzeigenamen vor der echten, Gruppen, Kommentare) ergibt
-- NULL und gehoert zu keinem Kontakt. Die lockere Regel der Kontaktseite (absender_sql) liesse
-- sich mit einem Anzeigenamen faelschen.
-- Ein Kontakt mit Loeschantrag (enrichment._loeschantrag als Objekt) oder als privat markiert
-- (server._privat_sql, fail closed) liefert in beiden Funktionen nichts. Archivierte Kontakte
-- liefern sie weiter: ein spaeterer Kunde kann archiviert sein.
--
-- Eingaben: `schema` nur [a-z_][a-z0-9_]*, `besitzer` (ohne Leerzeichen am Rand) nur
-- [A-Za-z0-9._@+-]+. Alles andere bricht ab, bevor etwas angelegt wird.
--
-- psql ersetzt :"schema" nicht innerhalb von $$-Bloecken. Darum stehen Schemaname und Besitzer
-- in Sitzungsvariablen (set_config), Muster db/kalender-verbinden.sql.
\set ON_ERROR_STOP on

\if :{?besitzer}
\else
  \set besitzer ''
\endif

select set_config('bruecke.schema', :'schema', false);
select set_config('bruecke.besitzer', :'besitzer', false);

begin;

-- Pruefblock: bricht ab, bevor irgendetwas angelegt wird.
do $$
declare
  s text := current_setting('bruecke.schema');
  b text := btrim(current_setting('bruecke.besitzer'));
  n int;
begin
  if not exists (select 1 from pg_roles where rolname = 'abrechnung_dienst') then
    raise exception 'abrechnung-bruecke: Rolle abrechnung_dienst fehlt, zuerst die Abrechnung einspielen (db/001_abrechnung.sql).';
  end if;
  if b = '' then
    raise exception 'abrechnung-bruecke: -v besitzer=<Post-Besitzer> fehlt.';
  end if;
  if b !~ '^[A-Za-z0-9._@+-]+$' then
    raise exception 'abrechnung-bruecke: -v besitzer= enthaelt unzulaessige Zeichen (erlaubt: A-Z a-z 0-9 . _ @ + -).';
  end if;
  if s !~ '^[a-z_][a-z0-9_]*$' then
    raise exception 'abrechnung-bruecke: -v schema= ist kein zulaessiger Schemaname (erlaubt: a-z 0-9 _, nicht mit einer Ziffer vorn).';
  end if;
  if to_regclass(format('%I.leads', s)) is null then
    raise exception 'abrechnung-bruecke: %.leads fehlt, zuerst db/provision.sql einspielen.', s;
  end if;
  select count(*) into n
    from pg_attribute a
   where a.attrelid = to_regclass(format('%I.post_mails', s))
     and not a.attisdropped
     and a.attname in ('richtung', 'besitzer', 'bereich', 'sensibel', 'status', 'geprueft_am',
                       'enthaelt_anweisung', 'anweisung_entscheid');
  if n is distinct from 8 then
    raise exception 'abrechnung-bruecke: %.post_mails fehlt oder ist alt, zuerst db/post-sammelstelle.sql einspielen.', s;
  end if;
end $$;

-- Die beiden Funktionen und ihre Rechte. Alle Namen voll qualifiziert, fester search_path.
do $$
declare
  s text := current_setting('bruecke.schema');
  b text := btrim(current_setting('bruecke.besitzer'));
  f text;
  r text;
  fremd_funktion text;
  fremd_rolle text;
begin
  -- Ein Kontakt: nur diese fuenf Felder, gekuerzt. Firma aus company, sonst aus
  -- enrichment.firma.name (nur wenn firma ein Objekt ist). Bereiche nur die Texte aus
  -- enrichment.bereiche (nur wenn es ein Array ist).
  execute format($f$
    create or replace function %1$I.lead_fuer_abrechnung(p_lead_id uuid)
    returns table (name text, firma text, mail text, bereiche text[], stufe text)
    language sql stable security definer
    set search_path = pg_catalog, pg_temp
    as $g$
      select left(l.name, 200),
             left(coalesce(nullif(btrim(l.company), ''),
                           case when jsonb_typeof(l.enrichment->'firma') = 'object'
                                then nullif(btrim(l.enrichment->'firma'->>'name'), '') end,
                           ''), 200),
             left(coalesce(l.email, ''), 320),
             case when jsonb_typeof(l.enrichment->'bereiche') = 'array'
                  then array(select e.wert #>> '{}'
                               from jsonb_array_elements(l.enrichment->'bereiche')
                                    with ordinality as e(wert, nr)
                              where jsonb_typeof(e.wert) = 'string'
                              order by e.nr)
                  else '{}'::text[] end,
             l.status
      from %1$I.leads l
      where l.id = p_lead_id
        and jsonb_typeof(l.enrichment->'_loeschantrag') is distinct from 'object'
        -- privat wie server._privat_sql (fail closed: jedes Objekt, ausser privat = false)
        and not (coalesce(jsonb_typeof(l.enrichment->'_privat'), '') = 'object'
                 and coalesce(l.enrichment->'_privat'->>'privat', '') <> 'false')
    $g$
  $f$, s);

  -- Eingegangene Mails eines Kontakts: hoechstens 20, neueste zuerst, nur aus den letzten
  -- p_tage Tagen (gekappt auf 1 bis 365, NULL = 30). Der Besitzer steht als Literal im Text.
  execute format($f$
    create or replace function %1$I.mails_fuer_abrechnung(p_lead_id uuid, p_tage integer)
    returns table (betreff text, datum timestamp with time zone, anfang text)
    language sql stable security definer
    set search_path = pg_catalog, pg_temp
    as $g$
      select left(m.betreff, 300),
             coalesce(m.datum, m.gesehen_am),
             case when (m.richtung = 'eingang'
                        and m.geprueft_am is not null
                        and m.anweisung_entscheid is distinct from 'gesperrt'
                        and (m.enthaelt_anweisung is false
                             or m.anweisung_entscheid = 'freigegeben')) is true
                  then left(m.text, 500) end
      from %1$I.leads l
      join (
        -- Absender streng wie post_erledigt.absender_streng_sql('m'): Unklares ergibt NULL.
        select m.*,
               (case when m.von ~ '^[^<>]*<\s*[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\s*>\s*$'
                and coalesce(regexp_replace(substring(m.von from '^([^<>]*)<'),
                    '"([^"\\]|\\.)*"', '', 'g'), '') !~ '[@,;:()\\"]'
                then lower(substring(m.von from '<\s*([A-Za-z0-9._+-]+@[A-Za-z0-9.-]+)\s*>\s*$'))
                when btrim(m.von) ~ '^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$'
                then lower(btrim(m.von)) end) as bruecke_absender
          from %1$I.post_mails m
      ) m on m.bruecke_absender is not null and m.bruecke_absender = lower(l.email)
      where l.id = p_lead_id
        and jsonb_typeof(l.enrichment->'_loeschantrag') is distinct from 'object'
        -- privat wie server._privat_sql (fail closed: jedes Objekt, ausser privat = false)
        and not (coalesce(jsonb_typeof(l.enrichment->'_privat'), '') = 'object'
                 and coalesce(l.enrichment->'_privat'->>'privat', '') <> 'false')
        and btrim(coalesce(l.email, '')) <> ''
        and m.richtung = 'eingang'
        and m.bereich = 'business'
        and m.sensibel is false
        and m.besitzer = %2$L
        and m.status <> 'geloescht'
        and coalesce(m.datum, m.gesehen_am)
              > now() - greatest(1, least(coalesce(p_tage, 30), 365)) * interval '1 day'
      order by coalesce(m.datum, m.gesehen_am) desc, m.id
      limit 20
    $g$
  $f$, s, b);

  -- Rechte: nur abrechnung_dienst darf ausfuehren. Nicht PUBLIC, nicht die Supabase-Rollen
  -- (falls es sie in dieser Datenbank gibt - in der CI nicht).
  foreach f in array array['lead_fuer_abrechnung(uuid)', 'mails_fuer_abrechnung(uuid, integer)'] loop
    execute format('revoke all on function %I.%s from public', s, f);
    foreach r in array array['anon', 'authenticated', 'service_role'] loop
      if exists (select 1 from pg_roles where rolname = r) then
        execute format('revoke all on function %I.%s from %I', s, f, r);
      end if;
    end loop;
    execute format('grant execute on function %I.%s to abrechnung_dienst', s, f);
  end loop;
  execute format('grant usage on schema %I to abrechnung_dienst', s);

  -- Fail closed: Das revoke oben nennt nur bekannte Rollen. Ein Recht fuer eine andere Rolle
  -- (etwa aus `alter default privileges ... grant execute on functions`) bliebe sonst still
  -- stehen. Ausser dem Eigentuemer und abrechnung_dienst darf niemand eines haben; sonst
  -- bricht das Skript ab und die Transaktion nimmt alles zurueck.
  select p.oid::regprocedure::text,
         case when a.grantee = 0 then 'PUBLIC' else a.grantee::regrole::text end
    into fremd_funktion, fremd_rolle
    from pg_proc p, aclexplode(p.proacl) a
   where p.oid = any (array[format('%I.lead_fuer_abrechnung(uuid)', s)::regprocedure::oid,
                            format('%I.mails_fuer_abrechnung(uuid, integer)', s)::regprocedure::oid])
     and a.grantee not in (p.proowner, 'abrechnung_dienst'::regrole::oid)
   order by 1, 2
   limit 1;
  if fremd_rolle is not null then
    raise exception 'abrechnung-bruecke: % hat ein unerwartetes Recht fuer die Rolle % (Default-Privileges?), nichts eingespielt.', fremd_funktion, fremd_rolle;
  end if;
end $$;

commit;
