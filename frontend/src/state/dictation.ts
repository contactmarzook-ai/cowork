// v2.2 voice dictation (SPEC §33.2): push-to-talk → local Whisper → text in the box.

/** The best recording format this browser supports (Chromium: webm/opus). */
export function recorderMime(isSupported: (t: string) => boolean): string {
  for (const t of ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4']) {
    if (isSupported(t)) return t;
  }
  return '';
}

/** Put dictated text into the box: after what is there, separated by one space. */
export function mergeDictation(current: string, spoken: string): string {
  const s = spoken.trim();
  if (!s) return current;
  if (!current.trim()) return s;
  return /\s$/.test(current) ? current + s : `${current} ${s}`;
}

/** Recording shorter than this is treated as an accidental tap. */
export const MIN_RECORD_MS = 400;

export function fmtSeconds(ms: number): string {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
