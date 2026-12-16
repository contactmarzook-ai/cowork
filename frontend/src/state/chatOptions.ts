/** v2.8 (SPEC §39): the chat box's 🌐 Web toggle and answer length, remembered on this PC.
 *  v2.10 (SPEC §42): the Visual toggle — on screen (browser / app) instead of in the background, per message. */
import { create } from 'zustand';

export type AnswerStyle = 'short' | 'normal' | 'deep';
export const ANSWER_STYLES: { id: AnswerStyle; label: string; hint: string }[] = [
  { id: 'short', label: 'Short', hint: 'Concise: the answer in a few lines' },
  { id: 'normal', label: 'Normal', hint: 'Medium length (default)' },
  { id: 'deep', label: 'Deep dive', hint: 'Detailed and precise: sources, figures and reasoning' },
];

const ls = typeof localStorage !== 'undefined' ? localStorage : null;

export function readStyle(v: string | null | undefined): AnswerStyle {
  return v === 'short' || v === 'deep' ? v : 'normal';
}

/** Shown once Visual mode is switched on (chat box or a flow). */
export const VISUAL_BANNER =
  'Visual mode controls your mouse and browser on screen. On 8 GB local PCs it runs slower than Background Flows and may pause on unexpected popups. Best used for repeatable tasks saved as a Flow. Press Esc twice anytime to stop.';

interface ChatOptions {
  web: boolean;
  style: AnswerStyle;
  /** not remembered: Visual is a per-task choice, off again after a restart */
  visual: boolean;
  setWeb: (v: boolean) => void;
  setStyle: (v: AnswerStyle) => void;
  setVisual: (v: boolean) => void;
}

export const useChatOptions = create<ChatOptions>((set) => ({
  web: ls?.getItem('stardesk.web') === '1',
  style: readStyle(ls?.getItem('stardesk.answerStyle')),
  visual: false,
  setVisual: (v) => set({ visual: v }),
  setWeb: (v) => {
    ls?.setItem('stardesk.web', v ? '1' : '0');
    set({ web: v });
  },
  setStyle: (v) => {
    ls?.setItem('stardesk.answerStyle', v);
    set({ style: v });
  },
}));

/** What goes with each chat request: web tools only when the toggle is on (and web access is set up); the visual
 *  browser / app tools only when Visual is on. */
export function requestOptions(
  o: { web: boolean; style: AnswerStyle; visual?: boolean },
  webAvailable: boolean,
  visualAvailable = true,
): { web: boolean; answer_style: AnswerStyle; visual?: true } {
  return { web: o.web && webAvailable, answer_style: o.style, ...(o.visual && visualAvailable ? { visual: true as const } : {}) };
}

/** "run the Vendor upload flow", "replay GST filing" — worth asking the backend whether a saved flow matches. */
export function looksLikeRunCommand(text: string): boolean {
  return /^\s*(please\s+)?(run|replay|start|play|execute|launch)\s+\S/i.test(text) && text.length <= 200;
}
