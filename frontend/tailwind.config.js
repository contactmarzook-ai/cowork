/** @type {import('tailwindcss').Config} */
const names = ['slate', 'indigo', 'red', 'emerald', 'amber', 'sky'];
const shades = ['50', '100', '200', '300', '400', '500', '600', '700', '800', '900', '950'];
const v = (n, s) => `rgb(var(--c-${n}-${s}) / <alpha-value>)`;
const colors = Object.fromEntries(names.map((n) => [n, Object.fromEntries(shades.map((s) => [s, v(n, s)]))]));

// Light / dark theme: these palettes are CSS variables (src/theme.css) that `html.dark` remaps,
// so every component themes without per-class dark: variants. `surface` = cards and panels (white in light mode).
export default {
  darkMode: 'class',
  content: ['./index.html', './quick.html', './pill.html', './splash.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      fontFamily: { sans: ['"Segoe UI Variable Text"', '"Segoe UI"', 'system-ui', '-apple-system', '"Helvetica Neue"', 'Arial', 'sans-serif'] },
      colors: { ...colors, surface: 'rgb(var(--c-surface) / <alpha-value>)' },
    },
  },
  plugins: [],
};
