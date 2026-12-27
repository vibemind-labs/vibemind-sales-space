// Umschalter "Alle | Nur meine": eine Ansichtshilfe, kein Schutz. Der Browser hat
// weiter alle Termine, die der Server der Person zeigt.
import { FESTE_EBENEN } from './ebenen';

export type Wahl = 'alle' | 'meine';

export const NUR_MEINE_TEXT = 'Nur meine: ohne die Kalender der Kollegen';

const SCHLUESSEL = 'vibemind.kalender.wer';

// Wie in ebenen.ts: die Wahl lebt im Modul, localStorage ist nur Ablage.
let gewaehlt: Wahl | null = null;

function laden(): Wahl {
  try {
    return globalThis.localStorage.getItem(SCHLUESSEL) === 'meine' ? 'meine' : 'alle';
  } catch {
    return 'alle';
  }
}

export function wahl(): Wahl {
  if (gewaehlt === null) gewaehlt = laden();
  return gewaehlt;
}

export function waehlen(neu: Wahl): void {
  gewaehlt = neu;
  try {
    globalThis.localStorage.setItem(SCHLUESSEL, neu);
  } catch {
    /* Speicher gesperrt - die Wahl gilt dann bis zum Neuladen der Seite */
  }
}

/** Nur fuer Tests: Speicherstand verwerfen, beim naechsten Zugriff neu laden. */
export function zuruecksetzen(): void {
  gewaehlt = null;
}

/** Die eine Stelle, die entscheidet, was "meine" heisst: einem Kollegen gehoert nur ein
 *  verbundener Kalender mit fremdem Besitzer. Ohne eigenen Namen gilt nichts als fremd. */
export function istKollege(ebene: string, besitzer: string | undefined, ich: string): boolean {
  if (!ich || !besitzer || FESTE_EBENEN.includes(ebene)) return false;
  return besitzer !== ich;
}

export function sichtbareEbenen<T extends { id: string; besitzer?: string }>(ebenen: T[], w: Wahl, ich: string): T[] {
  return w === 'alle' ? ebenen : ebenen.filter((e) => !istKollege(e.id, e.besitzer, ich));
}

export function sichtbareTermine<T extends { extendedProps?: { ebene?: unknown; besitzer?: unknown } }>(
  termine: T[], w: Wahl, ich: string): T[] {
  if (w === 'alle') return termine;
  return termine.filter((t) =>
    !istKollege(String(t.extendedProps?.ebene ?? ''), String(t.extendedProps?.besitzer ?? ''), ich));
}
