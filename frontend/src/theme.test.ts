import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

// SPEC §29: the minimalist theme is pure CSS variables. Both themes must define the same colours,
// and the main text/background pairs must stay readable (WCAG AA, 4.5:1).
const css = readFileSync(join(__dirname, 'theme.css'), 'utf8');

function block(selector: string): Record<string, number[]> {
  const start = css.indexOf(`${selector} {`);
  expect(start).toBeGreaterThanOrEqual(0);
  const body = css.slice(start, css.indexOf('}', start));
  const vars: Record<string, number[]> = {};
  for (const m of body.matchAll(/--c-([\w-]+):\s*(\d+) (\d+) (\d+);/g)) vars[m[1]] = [+m[2], +m[3], +m[4]];
  return vars;
}

function luminance([r, g, b]: number[]): number {
  const lin = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrast(a: number[], b: number[]): number {
  const [l1, l2] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (l1 + 0.05) / (l2 + 0.05);
}

const light = block(':root');
const dark = block('html.dark');

describe('theme palette', () => {
  it('defines the same colours in light and dark', () => {
    expect(Object.keys(light).length).toBeGreaterThan(60);
    expect(Object.keys(dark).sort()).toEqual(Object.keys(light).sort());
  });

  it('uses neutral greys and one accent', () => {
    for (const t of [light, dark]) {
      for (const shade of ['100', '500', '900']) {
        const [r, g, b] = t[`slate-${shade}`];
        expect(Math.max(r, g, b) - Math.min(r, g, b)).toBeLessThanOrEqual(12); // near-neutral
      }
      const [r, , b] = t['indigo-600'];
      expect(r).toBeGreaterThan(b); // warm bronze-gold accent, not blue
    }
    expect(light.surface).not.toEqual(dark.surface);
  });

  it('keeps body and secondary text readable', () => {
    for (const t of [light, dark]) {
      expect(contrast(t['slate-900'], t.surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrast(t['slate-800'], t.surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrast(t['slate-600'], t.surface)).toBeGreaterThanOrEqual(4.5);
      expect(contrast(t['slate-500'], t['slate-50'])).toBeGreaterThanOrEqual(3);
    }
  });
});
