import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { istKollege, NUR_MEINE_TEXT, sichtbareEbenen, sichtbareTermine, waehlen, wahl, zuruecksetzen } from './wer';

const termin = (ebene: string, besitzer: string) => ({ extendedProps: { ebene, besitzer } });
const speicher = (inhalt: Record<string, string> = {}) => ({
  getItem: (k: string) => inhalt[k] ?? null, setItem: (k: string, v: string) => { inhalt[k] = v; },
});

describe('wahl', () => {
  beforeEach(() => zuruecksetzen());
  afterEach(() => { vi.unstubAllGlobals(); zuruecksetzen(); });
  it('ist zuerst alle und bleibt nach neuem Laden', () => {
    vi.stubGlobal('localStorage', speicher());
    expect(wahl()).toBe('alle');
    waehlen('meine');
    zuruecksetzen();
    expect(wahl()).toBe('meine');
  });
  it('unbekannter Inhalt gilt als alle', () => {
    vi.stubGlobal('localStorage', speicher({ 'vibemind.kalender.wer': 'quatsch' }));
    expect(wahl()).toBe('alle');
  });
  it('wirkt auch bei gesperrtem Speicher', () => {
    const zu = () => { throw new Error('gesperrt'); };
    vi.stubGlobal('localStorage', { getItem: zu, setItem: zu });
    expect(wahl()).toBe('alle');
    waehlen('meine');
    expect(wahl()).toBe('meine');
  });
});

describe('meine und Kollegen', () => {
  const ebenen = [{ id: 'kunde', besitzer: 'anna' }, { id: 'eigen', besitzer: 'anna' },
    { id: 'handy', besitzer: 'anna' }, { id: 'q1', besitzer: 'anna' }, { id: 'q2', besitzer: 'ben' }];
  it('die drei festen Ebenen gehören nie einem Kollegen', () => {
    for (const id of ['kunde', 'eigen', 'handy']) expect(istKollege(id, 'anna', 'ben')).toBe(false);
  });
  it('ein verbundener Kalender ohne Besitzer gilt als meine', () => {
    for (const besitzer of ['', undefined]) expect(istKollege('q1', besitzer, 'ben')).toBe(false);
  });
  it('blendet genau die Kalender anderer Besitzer aus', () => {
    expect(sichtbareEbenen(ebenen, 'meine', 'ben').map((e) => e.id)).toEqual(['kunde', 'eigen', 'handy', 'q2']);
    expect(sichtbareEbenen(ebenen, 'alle', 'ben')).toEqual(ebenen);
    const termine = [termin('kunde', ''), termin('q1', 'anna'), termin('q2', 'ben')];
    expect(sichtbareTermine(termine, 'meine', 'ben')).toEqual([termine[0], termine[2]]);
    expect(sichtbareTermine(termine, 'alle', 'ben')).toEqual(termine);
  });
  it('nicht verknüpftes Konto: alle verbundenen Kalender sind fremd', () => {
    expect(sichtbareEbenen(ebenen, 'meine', 'neu').map((e) => e.id)).toEqual(['kunde', 'eigen', 'handy']);
  });
  it('ohne Namen wird nie etwas ausgeblendet', () => {
    expect(sichtbareEbenen(ebenen, 'meine', '')).toEqual(ebenen);
    expect(istKollege('q1', 'anna', '')).toBe(false);
  });
  it('Wortlaut', () => { expect(NUR_MEINE_TEXT).toBe('Nur meine: ohne die Kalender der Kollegen'); });
});
