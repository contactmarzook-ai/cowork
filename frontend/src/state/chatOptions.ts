/** v2.8 (SPEC §39): the chat box's 🌐 Web toggle and answer length, remembered on this PC. */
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

interface ChatOptions {
  web: boolean;
  style: AnswerStyle;
  setWeb: (v: boolean) => void;
  setStyle: (v: AnswerStyle) => void;
}

export const useChatOptions = create<ChatOptions>((set) => ({
  web: ls?.getItem('stardesk.web') === '1',
  style: readStyle(ls?.getItem('stardesk.answerStyle')),
  setWeb: (v) => {
    ls?.setItem('stardesk.web', v ? '1' : '0');
    set({ web: v });
  },
  setStyle: (v) => {
    ls?.setItem('stardesk.answerStyle', v);
    set({ style: v });
  },
}));

/** What goes with each chat request: web tools only when the toggle is on (and web access is set up). */
export function requestOptions(o: { web: boolean; style: AnswerStyle }, webAvailable: boolean): { web: boolean; answer_style: AnswerStyle } {
  return { web: o.web && webAvailable, answer_style: o.style };
}
