// Merkt sich, ob die zuletzt geladenen Termine noch gelten: ein Schalter darf nur dann
// aus dem Speicher filtern, wenn die neueste Anfrage fertig und gelungen ist.

export class Abruf {
  private neueste = 0;
  private gueltig = false;

  /** -> Nummer dieser Anfrage; ab jetzt gelten die gemerkten Termine nicht mehr. */
  beginnt(): number {
    this.gueltig = false;
    this.neueste += 1;
    return this.neueste;
  }

  /** -> true, wenn es die neueste Anfrage war; eine ueberholte Antwort aendert nichts. */
  fertig(nummer: number, ok: boolean): boolean {
    if (nummer !== this.neueste) return false;
    this.gueltig = ok;
    return true;
  }

  /** -> true, wenn die gemerkten Termine gelten. */
  ausSpeicher(): boolean {
    return this.gueltig;
  }
}
