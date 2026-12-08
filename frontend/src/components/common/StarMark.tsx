import { useId } from 'react';

/**
 * The Star Desk mark (SPEC §25): a golden four-pointed sparkle with a small companion sparkle.
 * Same paths and colours as build/icon.svg, which frontend/scripts/make_icons.py renders into every
 * app, installer, tray and favicon size; a test keeps the two in step.
 */
export const STAR_MAIN =
  'M47.00 11.50C50.44 36.70 60.78 49.30 81.44 53.50C60.78 57.70 50.44 70.30 47.00 95.50C43.56 70.30 33.22 57.70 12.56 53.50C33.22 49.30 43.56 36.70 47.00 11.50Z';
export const STAR_COMPANION =
  'M83.00 2.50C84.11 10.60 87.43 14.65 94.07 16.00C87.43 17.35 84.11 21.40 83.00 29.50C81.89 21.40 78.57 17.35 71.93 16.00C78.57 14.65 81.89 10.60 83.00 2.50Z';
export const STAR_GOLD: [number, string][] = [
  [0, '#fff9de'],
  [0.28, '#ffde73'],
  [0.62, '#f7b024'],
  [1, '#c4700a'],
];
export const STAR_EDGE = '#965206';

export function StarMark({
  size = 24,
  glow = true,
  companion = true,
  className = '',
  title,
}: {
  size?: number;
  /** soft golden halo (CSS drop-shadow, so it is never clipped by the viewBox) */
  glow?: boolean;
  /** the small sparkle at the upper right; off for very small marks */
  companion?: boolean;
  className?: string;
  title?: string;
}) {
  const id = useId().replace(/:/g, '');
  const stops = STAR_GOLD.map(([o, c]) => <stop key={o} offset={o} stopColor={c} />);
  const halo = Math.max(1.5, size / 9);
  return (
    <svg
      viewBox="0 0 100 100"
      width={size}
      height={size}
      className={`shrink-0 ${className}`}
      style={glow ? { filter: `drop-shadow(0 0 ${halo}px rgba(255, 190, 50, 0.65))` } : undefined}
      role={title ? 'img' : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
      data-testid="star-mark"
    >
      <defs>
        <radialGradient id={`${id}g`} gradientUnits="userSpaceOnUse" cx="47" cy="53.5" r="39.9">
          {stops}
        </radialGradient>
        <radialGradient id={`${id}c`} gradientUnits="userSpaceOnUse" cx="83" cy="16" r="12.82">
          {stops}
        </radialGradient>
      </defs>
      <g stroke={STAR_EDGE} strokeOpacity={0.8} strokeWidth={size < 20 ? 2.2 : 0.9} strokeLinejoin="round">
        <path fill={`url(#${id}g)`} d={STAR_MAIN} />
        {companion && <path fill={`url(#${id}c)`} d={STAR_COMPANION} />}
      </g>
    </svg>
  );
}
