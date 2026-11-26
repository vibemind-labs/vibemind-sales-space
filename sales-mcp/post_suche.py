"""Post-Assistent Stufe 2: hybride Suche (nach Bedeutung und nach Woertern).

Zwei Teilabfragen, gemischt per Reciprocal Rank Fusion (RRF, k = 60):
- Vektor: die Frage wird am PC eingebettet; je Mail zaehlt ihr bester Teil.
- Wort: Volltext (`websearch_to_tsquery('german', ...)`).

Sichtbarkeit (`post_struktur.sichtbar_sql`) und alle Filter stehen IN beiden
Teilabfragen, nie danach: sonst koennte eine fremde Mail Plaetze belegen oder ueber
ihren Rang etwas verraten. Der Agent findet eine Mail nur ueber das, was er von ihr
lesen darf (Ruling V1/P3): Teil 0 (Betreff/Von) immer, Textteile nur bei lesbaren
Mails und nur innerhalb des Pruefensters (`agent_fenster`); Woerter genauso.

KUNDENTEXT: Die Frage steht nie in Logs; geloggt werden nur Anzahlen und Typnamen.
"""
from __future__ import annotations

import logging
import uuid

import post_struktur as ps
import post_vektor

log = logging.getLogger("post_suche")

FRAGE_MAX = 500
# Fester Hinweis der Oberflaeche, wenn der PC aus ist (Plan, wortgleich).
NUR_WORTSUCHE_HINWEIS = "Suche nach Bedeutung gerade nicht möglich (PC aus) – nur Wortsuche."
RRF_K = 60
KANDIDATEN = 100                # Mails je Teilabfrage
FRAGE_ZEITGRENZE_S = 8.0        # Ruling P4: die UI wartet hoechstens so lange auf den PC
TEILE_JE_MAIL = 1 + post_vektor.MAX_TEXTTEILE
HNSW_EF_SEARCH = 200

# Der Agent: Woerter nur aus dem, was er sieht (_spalten agent): Betreff und Absender
# ganz, bei lesbaren Mails dazu die ersten PRUEF_TEXT_MAX Zeichen Text. `is true`:
# NULL in der Pruefung gilt als nicht lesbar (fail closed), wie in _spalten.
_AGENT_LESBAR = f"(({ps.AGENT_LESBAR_SQL}) is true and m.sensibel is false)"
_AGENT_WORTE = (
    f"case when {_AGENT_LESBAR} then to_tsvector('german', coalesce(m.betreff,'') "
    f"|| ' ' || coalesce(m.von,'') || ' ' || left(coalesce(m.text,''), "
    f"{int(ps.PRUEF_TEXT_MAX)})) "
    "else to_tsvector('german', coalesce(m.betreff,'') || ' ' || coalesce(m.von,'')) end")
_AGENT_TEILE = f"(v.teil = 0 or ({_AGENT_LESBAR} and v.agent_fenster))"
# Fuer alle: von sensiblen Mails zaehlt nur Teil 0 (Tiefenverteidigung; teile() und der
# Ausloeser sorgen ohnehin dafuer, dass es keine anderen gibt).
_SENSIBEL_NUR_KOPF = "(v.teil = 0 or m.sensibel is false)"


def _filter(b: ps.Betrachter, bereich: str, fach: str,
            konto_id: str, unterfach: str = "") -> tuple[str, list] | None:
    """WHERE-Fragment fuer `post_mails m` (Sichtbarkeit, nicht geloescht, Filter).
    None bei ungueltigem Filter (wie mails_suchen: leeres Ergebnis, kein Fehler)."""
    if bereich and bereich not in ps.BEREICHE:
        return None
    if fach:
        gueltig = (ps.fach_gueltig(bereich, fach) if bereich
                   else any(ps.fach_gueltig(x, fach) for x in ps.BEREICHE))
        if not gueltig:
            return None
    # Ein Unterfach gibt es nur unter einem Fach, das es kennt (wie mails_suchen).
    if unterfach and unterfach not in ps.UNTERFAECHER.get(fach, ()):
        return None
    if konto_id:
        try:
            konto_id = str(uuid.UUID(str(konto_id)))
        except ValueError:
            return None
    where, params = ps.sichtbar_sql(b)
    teile = [where, "m.status <> 'geloescht'"]
    if bereich:
        teile.append("m.bereich = %s")
        params.append(bereich)
    if fach:
        teile.append("m.fach = %s")
        params.append(fach)
    if unterfach:
        teile.append("m.unterfach = %s")
        params.append(unterfach)
    if konto_id:
        teile.append("m.konto_id = %s")
        params.append(konto_id)
    return " and ".join(teile), params


def _vektor_liste(b: ps.Betrachter, vektor: list[float], filt: tuple[str, list]) -> list:
    """Mail-Ids nach bestem Teil (kleinster Kosinus-Abstand), hoechstens KANDIDATEN Mails.

    Eigene Transaktion (Ruling P6): iterative HNSW-Suche, damit Filter hinter dem Index
    nicht zu wenige Kandidaten uebrig lassen. Innen werden bis zu KANDIDATEN * 7 Teile
    geholt (mindestens KANDIDATEN verschiedene Mails, falls es so viele gibt); aussen
    wird je Mail das Minimum genommen und neu sortiert (relaxed_order liefert innen
    nicht streng sortiert)."""
    import server
    where, params = filt
    teile = _AGENT_TEILE if b.ist_agent else "true"
    lit = post_vektor.vektor_literal(vektor)
    sql = (
        "select t.mail_id, min(t.abstand) as abstand from ("
        "select v.mail_id, v.vektor operator(public.<=>) %s::public.vector as abstand "
        "from post_vektoren v join post_mails m on m.id = v.mail_id "
        f"where {where} and {_SENSIBEL_NUR_KOPF} and {teile} "
        "order by v.vektor operator(public.<=>) %s::public.vector limit %s"
        ") t group by t.mail_id order by abstand, t.mail_id limit %s")
    with server.pool.connection() as conn:
        conn.execute("set local hnsw.iterative_scan = 'relaxed_order'")
        conn.execute(f"set local hnsw.ef_search = {int(HNSW_EF_SEARCH)}")
        zeilen = conn.execute(
            sql, [lit] + params + [lit, KANDIDATEN * TEILE_JE_MAIL, KANDIDATEN]).fetchall()
    return [z["mail_id"] for z in zeilen]


def _wort_liste(b: ps.Betrachter, frage: str, filt: tuple[str, list]) -> list:
    """Mail-Ids mit Worttreffer, beste zuerst, hoechstens KANDIDATEN.
    Besitzer: `suchtext` (Ruling V2). Agent: nur, was er lesen darf (Ruling P3)."""
    import server
    where, params = filt
    worte = f"({_AGENT_WORTE})" if b.ist_agent else "m.suchtext"
    zeilen = server._q(
        "select m.id from post_mails m "
        "cross join websearch_to_tsquery('german', %s) q "
        f"cross join lateral (select {worte} as tv) w "
        f"where {where} and w.tv @@ q "
        "order by ts_rank(w.tv, q) desc, m.datum desc nulls last, m.id "
        "limit %s", [frage] + params + [KANDIDATEN])
    return [z["id"] for z in zeilen]


def _kuerzen(frage: str | None) -> str:
    """NUL-Zeichen raus (Postgres nimmt sie in Text nicht an), Rand-Leerraum weg, dann
    auf FRAGE_MAX Zeichen kuerzen - an einer Wortgrenze: ein angeschnittenes letztes
    Wort faellt weg (websearch verknuepft alle Woerter mit UND, ein Bruchstueck wuerde
    jeden Worttreffer verhindern). Ohne Leerraum in den ersten FRAGE_MAX Zeichen bleibt
    der harte Schnitt."""
    roh = (frage or "").replace("\x00", "").strip()
    kurz = roh[:FRAGE_MAX]
    if (len(roh) > FRAGE_MAX and not roh[FRAGE_MAX].isspace()
            and not kurz[-1].isspace()):
        kopf = kurz.rsplit(None, 1)
        if len(kopf) == 2:
            kurz = kopf[0]
    return kurz.rstrip()


def suchen(b: ps.Betrachter, frage: str, bereich: str = "", fach: str = "",
           konto_id: str = "", grenze: int = 50, versatz: int = 0,
           unterfach: str = "") -> dict:
    """Hybride Suche ueber die Mails, die `b` sehen darf (beide Richtungen, nie geloeschte).

    Gibt {"treffer": [...], "nur_wortsuche": bool}. Felder je Treffer wie bei
    `mails_suchen` (`_spalten(agent=b.ist_agent)`) plus `unterhaltung`. Leere Frage:
    keine Suche. Ist der PC aus oder seine Antwort unbrauchbar, wird nur nach Woertern
    gesucht (`nur_wortsuche: true`). Reihenfolge: RRF-Summe absteigend, bei Gleichstand
    neueste zuerst, dann Id.

    Datenbankfehler werden hier NICHT abgefangen: der Aufrufer (Werkzeug/UI) faengt sie
    und meldet einen festen Text (Fehlermeldungen enthalten die Frage nicht)."""
    import server
    leer = {"treffer": [], "nur_wortsuche": False}
    frage = _kuerzen(frage)
    if not frage:
        return leer
    filt = _filter(b, bereich, fach, konto_id, unterfach)
    if filt is None:
        return leer

    try:
        vektoren = post_vektor.einbetten([frage], frage=True, zeitgrenze_s=FRAGE_ZEITGRENZE_S)
    except post_vektor.Unbrauchbar as e:
        log.warning("suchen: Fragevektor unbrauchbar (%s), nur Wortsuche", type(e).__name__)
        vektoren = None
    nur_wortsuche = not vektoren

    listen = [_wort_liste(b, frage, filt)]
    if not nur_wortsuche:
        listen.append(_vektor_liste(b, vektoren[0], filt))
    punkte: dict = {}
    for liste in listen:
        for rang, mid in enumerate(liste, start=1):
            punkte[mid] = punkte.get(mid, 0.0) + 1.0 / (RRF_K + rang)
    log.info("suchen: %d Wort-, %s Vektorkandidaten",
             len(listen[0]), len(listen[1]) if len(listen) > 1 else "keine")
    if not punkte:
        return {"treffer": [], "nur_wortsuche": nur_wortsuche}

    # Tiefenverteidigung: die Zeilen selbst noch einmal mit Sichtbarkeit und Status.
    where, params = ps.sichtbar_sql(b)
    if unterfach:
        where, params = where + " and m.unterfach = %s", params + [unterfach]
    zeilen = server._q(
        f"select {ps._spalten(agent=b.ist_agent)}, m.unterhaltung from post_mails m "
        f"where m.id = any(%s) and {where} and m.status <> 'geloescht'",
        [list(punkte)] + params)

    def reihe(z: dict):
        d = z["datum"]
        return (-punkte[z["id"]], d is None, -d.timestamp() if d else 0.0, str(z["id"]))

    zeilen.sort(key=reihe)
    von = max(0, int(versatz))
    return {"treffer": zeilen[von:von + max(1, min(int(grenze), 200))],
            "nur_wortsuche": nur_wortsuche}
