import { useId } from 'react';

/**
 * The Star Desk mark (SPEC §25): a golden "sun" sparkle in front and, behind it, a smaller sparkle that glows blue,
 * violet and green like the Earth seen from space.
 * Same paths and colours as build/icon.svg, which frontend/scripts/make_icons.py renders into every app, installer,
 * tray and favicon size; a test keeps the two in step. Marks of 32 px and less use the small layout (stars further
 * apart, Earth star larger), like the 16–32 px icons, so both stars stay readable.
 */
export const STAR_MAIN =
  'M47.00 11.50C50.44 36.70 60.78 49.30 81.44 53.50C60.78 57.70 50.44 70.30 47.00 95.50C43.56 70.30 33.22 57.70 12.56 53.50C33.22 49.30 43.56 36.70 47.00 11.50Z';
export const STAR_COMPANION =
  'M83.00 2.50C84.11 10.60 87.43 14.65 94.07 16.00C87.43 17.35 84.11 21.40 83.00 29.50C81.89 21.40 78.57 17.35 71.93 16.00C78.57 14.65 81.89 10.60 83.00 2.50Z';
export const STAR_MAIN_SMALL =
  'M42.50 15.50C45.94 35.66 60.41 53.30 76.94 57.50C60.41 61.70 45.94 79.34 42.50 99.50C39.06 79.34 24.59 61.70 8.06 57.50C24.59 53.30 39.06 35.66 42.50 15.50Z';
export const STAR_COMPANION_SMALL =
  'M79.00 0.50C80.68 10.34 87.74 18.95 95.81 21.00C87.74 23.05 80.68 31.66 79.00 41.50C77.32 31.66 70.26 23.05 62.19 21.00C70.26 18.95 77.32 10.34 79.00 0.50Z';
export const STAR_GOLD: [number, string][] = [
  [0, '#fff9de'],
  [0.28, '#ffde73'],
  [0.62, '#f7b024'],
  [1, '#c4700a'],
];
export const STAR_EDGE = '#965206';
/** Earth from space: bright atmosphere → green land → ocean blue → indigo → violet edge */
export const STAR_EARTH: [number, string][] = [
  [0, '#ecfff7'],
  [0.18, '#86efc4'],
  [0.4, '#34d399'],
  [0.62, '#3b82f6'],
  [0.84, '#6366f1'],
  [1, '#7c3aed'],
];
export const STAR_EARTH_EDGE = '#4338ca';
export const STAR_EARTH_GLOW = '#60a5fa';

const LARGE = { main: STAR_MAIN, comp: STAR_COMPANION, g: [47, 53.5, 39.9], c: [83, 16, 12.82] };
const SMALL = { main: STAR_MAIN_SMALL, comp: STAR_COMPANION_SMALL, g: [42.5, 57.5, 39.9], c: [79, 21, 19.48] };

export function StarMark({
  size = 24,
  glow = true,
  companion = true,
  className = '',
  title,
}: {
  size?: number;
  /** soft halo: golden around the sun, blue around the Earth star */
  glow?: boolean;
  /** the Earth sparkle behind the sun */
  companion?: boolean;
  className?: string;
  title?: string;
}) {
  const id = useId().replace(/:/g, '');
  const L = size <= 32 ? SMALL : LARGE;
  const stops = (p: [number, string][]) => p.map(([o, c]) => <stop key={o} offset={o} stopColor={c} />);
  const sw = size < 20 ? 2.2 : 0.9;
  const blur = size <= 20 ? 0 : 3.5;
  return (
    <svg
      viewBox="0 0 100 100"
      width={size}
      height={size}
      overflow="visible"
      className={`shrink-0 ${className}`}
      role={title ? 'img' : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      data-testid="star-mark"
    >
      <defs>
        <radialGradient id={`${id}g`} gradientUnits="userSpaceOnUse" cx={L.g[0]} cy={L.g[1]} r={L.g[2]}>
          {stops(STAR_GOLD)}
        </radialGradient>
        <radialGradient id={`${id}e`} gradientUnits="userSpaceOnUse" cx={L.c[0]} cy={L.c[1]} r={L.c[2]}>
          {stops(STAR_EARTH)}
        </radialGradient>
        {glow && blur > 0 && (
          <filter id={`${id}b`} x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur stdDeviation={blur} />
          </filter>
        )}
      </defs>
      {companion && (
        <>
          {glow && blur > 0 && <path filter={`url(#${id}b)`} fill={STAR_EARTH_GLOW} opacity={0.75} d={L.comp} />}
          <path fill={`url(#${id}e)`} stroke={STAR_EARTH_EDGE} strokeOpacity={0.8} strokeWidth={sw} strokeLinejoin="round" d={L.comp} />
        </>
      )}
      {glow && blur > 0 && <path filter={`url(#${id}b)`} fill="#ffc43c" opacity={0.7} d={L.main} />}
      <path fill={`url(#${id}g)`} stroke={STAR_EDGE} strokeOpacity={0.8} strokeWidth={sw} strokeLinejoin="round" d={L.main} />
    </svg>
  );
}
