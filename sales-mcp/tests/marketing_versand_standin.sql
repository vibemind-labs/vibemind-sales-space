-- Minimaler Ersatz fuer die Versandauftraege von Marketing (Schema `marketing`), NUR fuer
-- test_kanal_uebernahme_sql.py. Namen, Signaturen und Verhalten wie Marketing-Migration 043 (Auszug):
-- Tabelle marketing.versandauftraege und die beiden SECURITY-DEFINER-Funktionen
--   marketing.versandauftraege_offen(p_limit)  - nur 'offen', aelteste zuerst, innen hoechstens 100
--   marketing.versandauftrag_erledigen(p_id, p_status, p_draft_id, p_grund) - nur aus 'offen', -> boolean
-- NICHT enthalten: die Rechte fuer sales_app (der Test laeuft als Besitzer der Test-DB) und die uebrigen Spalten
-- und Pruefungen der echten Tabelle. Die Datei wird nur ausgefuehrt, wenn das Schema `marketing` NICHT existiert
-- (oder diese Marke traegt); ein echtes Marketing-Schema wird nie angefasst. Der Test legt das Schema an und wirft
-- es am Ende wieder weg (auch bei einem Fehler); er laeuft nur mit SALES_TEST_AUFTRAG_STANDIN=1, das nur der
-- CI-Workflow setzt.
create schema marketing;
comment on schema marketing is 'TEST-STANDIN fuer kanal_uebernahme (kein echtes Marketing)';

create table marketing.versandauftraege (
  id uuid primary key default gen_random_uuid(),
  kanal text not null,
  empfaenger text not null default '',
  betreff text not null default '',
  nachricht text not null,
  medien_datei text not null default '',
  kampagne text not null default '',
  quelle text not null default '',
  status text not null default 'offen' check (status in ('offen', 'angenommen', 'abgelehnt')),
  draft_id text,
  grund text not null default '',
  created_at timestamptz not null default now(),
  erledigt_am timestamptz
);

create function marketing.versandauftraege_offen(p_limit int default 20)
returns table (id uuid, kanal text, empfaenger text, betreff text, nachricht text, medien_datei text,
               kampagne text, quelle text, seit timestamptz)
language sql security definer set search_path = marketing, pg_temp as $$
    select id, kanal, empfaenger, betreff, nachricht, medien_datei, kampagne, quelle, created_at
    from marketing.versandauftraege
    where status = 'offen'
    order by created_at asc
    limit greatest(1, least(coalesce(p_limit, 20), 100));
$$;

create function marketing.versandauftrag_erledigen(p_id uuid, p_status text, p_draft_id text, p_grund text)
returns boolean
language plpgsql security definer set search_path = marketing, pg_temp as $$
declare v_n int;
begin
    if p_status not in ('angenommen', 'abgelehnt') then
        raise exception 'versandauftrag_erledigen: status muss angenommen oder abgelehnt sein';
    end if;
    if p_status = 'abgelehnt' and length(btrim(coalesce(p_grund, ''))) = 0 then
        raise exception 'versandauftrag_erledigen: abgelehnt braucht einen grund';
    end if;
    if p_status = 'angenommen' and length(btrim(coalesce(p_draft_id, ''))) = 0 then
        raise exception 'versandauftrag_erledigen: angenommen braucht eine draft_id';
    end if;
    update marketing.versandauftraege
       set status = p_status, draft_id = nullif(btrim(coalesce(p_draft_id, '')), ''),
           grund = coalesce(p_grund, ''), erledigt_am = now()
     where id = p_id and status = 'offen';
    get diagnostics v_n = row_count;
    return v_n = 1;
end $$;
