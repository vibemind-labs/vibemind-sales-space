import { expect, it } from 'vitest';
import { Abruf } from './abruf';

it('der Speicher gilt erst nach einer gelungenen Anfrage und nie während einer', () => {
  const a = new Abruf();
  expect(a.ausSpeicher()).toBe(false);
  const erste = a.beginnt();
  expect(a.ausSpeicher()).toBe(false);
  expect(a.fertig(erste, true)).toBe(true);
  expect(a.ausSpeicher()).toBe(true);
  expect(a.fertig(a.beginnt(), false)).toBe(true);
  expect(a.ausSpeicher()).toBe(false);
});
it('eine überholte Antwort zählt nicht', () => {
  const a = new Abruf();
  const alt = a.beginnt();
  const neu = a.beginnt();
  expect(a.fertig(alt, true)).toBe(false);
  expect(a.ausSpeicher()).toBe(false);
  expect(a.fertig(neu, true)).toBe(true);
  expect(a.ausSpeicher()).toBe(true);
});
