// Die vom Server gebaute Liste unter dem Kalender folgt dem Umschalter. Der Server
// markiert jede Zeile (data-wer) und liefert beide Anzahlen am Titel mit.

export type Feld = Pick<HTMLElement, 'hidden' | 'dataset' | 'textContent'>;

export interface ListenTeile {
  titel: Feld | null;
  tabelle: Feld | null;
  leer: Feld | null;
  zeilen: Feld[];
}

export function listeAnwenden(teile: ListenTeile, nurMeine: boolean): void {
  const { titel, tabelle, leer, zeilen } = teile;
  for (const zeile of zeilen) {
    // data-weiter: eigene Eintraege hinter den ersten 100, nur bei "Nur meine" zu sehen.
    zeile.hidden = nurMeine ? zeile.dataset.wer === 'kollege' : zeile.dataset.weiter !== undefined;
  }
  const anzahl = nurMeine ? titel?.dataset.meine : titel?.dataset.alle;
  if (titel && anzahl !== undefined) titel.textContent = `Kalender (${anzahl})`;
  const nichtsEigenes = nurMeine && anzahl === '0';
  if (tabelle) tabelle.hidden = nichtsEigenes;
  if (leer) leer.hidden = !nichtsEigenes;
}
