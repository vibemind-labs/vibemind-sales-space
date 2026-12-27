import { describe, expect, it } from 'vitest';
import { type Feld, listeAnwenden } from './listen';

const feld = (dataset: Record<string, string> = {}, hidden = false): Feld => ({ dataset, hidden, textContent: '' });
const teile = (meine: string) => ({
  titel: feld({ alle: '3', meine }), tabelle: feld(), leer: feld({}, true),
  zeilen: [feld({ wer: 'kollege' }), feld({ wer: 'meine' }), feld({ wer: 'meine', weiter: '' }, true)],
});

describe('listeAnwenden', () => {
  it('Nur meine und zurück', () => {
    const t = teile('2');
    listeAnwenden(t, true);
    expect(t.zeilen.map((z) => z.hidden)).toEqual([true, false, false]);
    expect(t.titel.textContent).toBe('Kalender (2)');
    listeAnwenden(t, false);
    expect(t.zeilen.map((z) => z.hidden)).toEqual([false, false, true]);
    expect(t.titel.textContent).toBe('Kalender (3)');
    expect([t.tabelle.hidden, t.leer.hidden]).toEqual([false, true]);
  });
  it('nichts Eigenes: Satz statt leerer Tabelle', () => {
    const t = teile('0');
    listeAnwenden(t, true);
    expect([t.tabelle.hidden, t.leer.hidden]).toEqual([true, false]);
  });
  it('Seite ohne Liste', () => {
    expect(() => listeAnwenden({ titel: null, tabelle: null, leer: null, zeilen: [] }, true)).not.toThrow();
  });
});
