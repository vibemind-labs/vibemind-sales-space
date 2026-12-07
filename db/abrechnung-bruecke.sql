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
-- freigegeben hat). Die Mail gehoert zum Kontakt ueber die Absenderadresse = leads.email
-- (post_erledigt.absender_sql, wie die Kontaktseite). Ein Kontakt mit Loeschantrag
-- (enrichment._loeschantrag als Objekt) liefert in beiden Funktionen nichts.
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
  b text := current_setting('bruecke.besitzer');
  n int;
begin
  if not exists (select 1 from pg_roles where rolname = 'abrechnung_dienst') then
    raise exception 'abrechnung-bruecke: Rolle abrechnung_dienst fehlt, zuerst die Abrechnung einspielen (db/001_abrechnung.sql).';
  end if;
  if btrim(b) = '' then
    raise exception 'abrechnung-bruecke: -v besitzer=<Post-Besitzer> fehlt.';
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
  b text := current_setting('bruecke.besitzer');
  f text;
  r text;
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
      join %1$I.post_mails m
        on lower(coalesce(substring(m.von from '<([^>]+)>'), trim(m.von))) = lower(l.email)
      where l.id = p_lead_id
        and jsonb_typeof(l.enrichment->'_loeschantrag') is distinct from 'object'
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
end $$;

commit;
