# Star Desk icon upgrade (after v1.9)

Owner's request, word for word:

> After completing all tasks. Upgrade Star desk icon to similar to gemini icon but it should be golden glowish 🌟

Notes for the build session:
- Shape: a four-pointed "sparkle" star with smooth concave sides (the generic sparkle shape), drawn from scratch;
  do not copy another product's logo file, colours or proportions exactly.
- Colour: warm gold gradient (e.g. light gold centre to deep amber edges) with a soft outer glow, readable on light
  and dark backgrounds and at 16×16 (tray) as well as 256×256 (installer / taskbar).
- Replace `frontend/build/icon.png` (and generate a multi-size `.ico` if useful), the tray icon, the in-app header
  badge, the Quick-Prompt / pill ★ marks and the favicon so they all match.
- Verify: npm run build, Electron/xvfb screenshots in light and dark, tray icon renders, installer build on CI.
