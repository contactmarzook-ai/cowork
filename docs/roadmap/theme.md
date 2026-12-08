# Minimalist app theme (after the splash screen)

Owner's request, word for word:

> Ok move screenshot task at the end and schedule entire app theme similar to claude chatgpt like minimalist and keeps other things same as current. Just update font style formatting look etc as required to meet. All other Functions features remain same

Notes for the build session:
- Restyle the whole app (main window, settings, dialogs, Quick-Prompt bar, pill, onboarding, splash) toward a calm,
  minimalist chat-app look: neutral warm-grey/white surfaces (deep neutral greys in dark mode), generous whitespace,
  a centred readable chat column, a quiet sidebar, soft borders instead of heavy boxes, one restrained accent,
  refined typography (a clean sans for UI, comfortable line height, clear type scale) and simple message styling.
  Keep it original: no other product's logos, names, fonts or exact layouts.
- Visual only: every function, feature, shortcut, setting, API, test id and label behaviour stays the same.
  Keep the golden sparkle icon. Light and dark themes both get the new look.
- Verify: all existing tests unchanged and passing, npm build, Electron/xvfb screenshots of the main screens in light
  and dark, no page errors, CI green.
