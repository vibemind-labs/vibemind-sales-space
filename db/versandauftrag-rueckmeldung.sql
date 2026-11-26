-- Rueckmeldung an Marketings Versandauftraege (Betreiber-Entscheid S9, 25.11.2026): wird ein Entwurf, der aus
-- einem Versandauftrag entstand, gesendet ('sent') oder verworfen ('rejected'), steht das danach auch am
-- Auftrag in marketing.versandauftraege (Spalten versand, versand_am; Migration 102 in vibemind-os).
-- Aufruf je Schema (als supabase_admin):
--
--   psql -v ON_ERROR_STOP=1 -v schema=sales_test -f db/versandauftrag-rueckmeldung.sql
--
-- Bewusst NICHT im Schema-Loop von db/provision.sql (wie freigabe-eingang.sql). Idempotent: create or
-- replace, drop trigger if exists; ein zweiter Lauf aendert nichts.
--
-- Warum ein Trigger und kein Aufruf im Code: Entwuerfe werden an vielen Stellen auf 'sent' oder 'rejected'
-- gesetzt (jeder Versandweg, Verwerfen in Oberflaeche und Werkzeugen, Aufraeumen nach 'failed'). Der Trigger
-- erfasst alle, ohne den Versandcode zu aendern.
--
-- Der Versand haengt NIE daran:
--   * AFTER-Trigger: der Statuswechsel ist schon geschehen, die Funktion gibt NULL zurueck und aendert nichts.
--   * Gibt es marketing.versandauftrag_versand nicht (102 nicht eingespielt), passiert nichts.
--   * Jeder Fehler beim Rueckmelden wird abgefangen und nur als WARNING geloggt (ohne Inhalt).
-- SECURITY DEFINER mit festem search_path: Entwuerfe aendert je Laden eine eigene Rolle; die Funktion ruft
-- mit den Rechten ihres Besitzers genau eine Marketing-Funktion mit (Entwurfs-ID, neuer Status) und sonst
-- nichts. Gemeldet wird nur die ID, nie Text oder Empfaenger.
\set ON_ERROR_STOP on

select set_config('rueckmeldung.schema', :'schema', false);

create or replace function :"schema".versandauftrag_rueckmelden() returns trigger
language plpgsql security definer set search_path = pg_catalog, pg_temp as $$
begin
  if to_regprocedure('marketing.versandauftrag_versand(text, text)') is null then
    return null;
  end if;
  begin
    perform marketing.versandauftrag_versand(new.id::text, new.status);
  exception when others then
    raise warning 'versandauftrag_rueckmelden: Rueckmeldung fehlgeschlagen (%)', sqlstate;
  end;
  return null;
end $$;

drop trigger if exists versandauftrag_rueckmeldung on :"schema".drafts;
create trigger versandauftrag_rueckmeldung
  after update of status on :"schema".drafts
  for each row
  when (new.status in ('sent', 'rejected') and old.status is distinct from new.status)
  execute function :"schema".versandauftrag_rueckmelden();

-- Die Funktion ist nur fuer den Trigger da: niemand ruft sie direkt.
do $$
declare
  s text := current_setting('rueckmeldung.schema');
begin
  execute format('revoke all on function %I.versandauftrag_rueckmelden() from public', s);
end $$;
