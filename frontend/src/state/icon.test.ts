import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  STAR_COMPANION,
  STAR_EARTH,
  STAR_EARTH_EDGE,
  STAR_EARTH_GLOW,
  STAR_EDGE,
  STAR_GOLD,
  STAR_MAIN,
} from '../components/common/StarMark';

// SPEC §25: one sparkle everywhere: in-app mark, favicon, app/installer .ico and tray icons.
const root = resolve(__dirname, '..', '..');
const read = (p: string) => readFileSync(resolve(root, p));

/** PNG width/height from the IHDR chunk. */
function pngSize(b: Buffer): [number, number] {
  expect(b.subarray(1, 4).toString('latin1')).toBe('PNG');
  return [b.readUInt32BE(16), b.readUInt32BE(20)];
}

describe('Star Desk icon', () => {
  it('in-app mark uses the same paths and colours as the master SVG and favicon', () => {
    for (const f of ['build/icon.svg', 'public/favicon.svg']) {
      const svg = read(f).toString('utf8');
      expect(svg).toContain(`d="${STAR_MAIN}"`);
      expect(svg).toContain(`d="${STAR_COMPANION}"`);
      for (const [, c] of STAR_GOLD) expect(svg).toContain(c);
      expect(svg).toContain(STAR_EDGE);
      for (const [, c] of STAR_EARTH) expect(svg).toContain(c);
      expect(svg).toContain(STAR_EARTH_EDGE);
      expect(svg).toContain(STAR_EARTH_GLOW);
      // the Earth star is drawn first, behind the golden sun
      expect(svg.indexOf(`d="${STAR_COMPANION}"`)).toBeLessThan(svg.indexOf(`d="${STAR_MAIN}"`));
    }
  });

  it('keeps the gold sun in front and the Earth star glowing blue-green-violet behind it', () => {
    expect(STAR_GOLD.map(([, c]) => c)).toContain('#f7b024');
    const earth = STAR_EARTH.map(([, c]) => c);
    expect(earth).toEqual(expect.arrayContaining(['#34d399', '#3b82f6', '#7c3aed']));
  });

  it('ships a multi-size .ico for Windows (16–256, PNG-compressed)', () => {
    const b = read('build/icon.ico');
    expect(b.readUInt16LE(2)).toBe(1); // icon type
    const n = b.readUInt16LE(4);
    const sizes: number[] = [];
    for (let i = 0; i < n; i++) {
      const e = 6 + 16 * i;
      const w = b[e] || 256;
      const len = b.readUInt32LE(e + 8);
      const off = b.readUInt32LE(e + 12);
      expect(off + len).toBeLessThanOrEqual(b.length);
      expect(pngSize(b.subarray(off, off + len))).toEqual([w, w]);
      sizes.push(w);
    }
    expect(sizes).toEqual(expect.arrayContaining([16, 24, 32, 48, 256]));
  });

  it('has the large icon and both tray sizes', () => {
    expect(pngSize(read('build/icon.png'))).toEqual([512, 512]);
    expect(pngSize(read('build/tray.png'))).toEqual([16, 16]);
    expect(pngSize(read('build/tray@2x.png'))).toEqual([32, 32]);
  });

  it('is wired into packaging and every window', () => {
    const yml = read('electron-builder.yml').toString('utf8');
    expect(yml).toMatch(/win:\s*\n(?:\s*#.*\n)?\s*icon: build\/icon\.ico/);
    for (const f of ['tray.png', 'tray@2x.png', 'icon.png']) expect(yml).toContain(`from: build/${f}`);
    for (const h of ['index.html', 'quick.html', 'pill.html']) expect(read(h).toString('utf8')).toContain('href="/favicon.svg"');
    // the old ★ text glyph is gone from the app's marks
    for (const f of ['src/Pill.tsx', 'src/components/layout/Header.tsx']) expect(read(f).toString('utf8')).not.toContain('★');
  });
});
