import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { Skill } from '../api/types';
import { useUi } from './ui';

export interface SkillDraft {
  /** id of the skill being edited; null for a new one */
  id: string | null;
  /** suggested id for a new skill (from "Save as skill") */
  suggestedId?: string;
  text: string;
  builtin: boolean;
}

interface SkillsState {
  skills: Skill[];
  loaded: boolean;
  running: Skill | null;
  editing: SkillDraft | null;
  refresh(): Promise<void>;
  openRun(s: Skill): void;
  closeRun(): void;
  openEditor(d: SkillDraft): void;
  closeEditor(): void;
  edit(id: string): Promise<void>;
}

export const NEW_SKILL_TEMPLATE = `---
name: My new skill
description: What this playbook does, in one line
triggers: [my trigger phrase]
inputs:
  - name: folder
    prompt: Which folder?
    default: Downloads
steps:
  - List the files in {{folder}}
  - Summarise what you found in a short table
---

Extra guidance for the assistant (optional).
`;

export const useSkills = create<SkillsState>((set, get) => ({
  skills: [],
  loaded: false,
  running: null,
  editing: null,
  async refresh() {
    try {
      set({ skills: await api.skills(), loaded: true });
    } catch (e) {
      set({ loaded: true });
      useUi.getState().toast('error', `Skills: ${errMsg(e)}`);
    }
  },
  openRun: (s) => set({ running: s }),
  closeRun: () => set({ running: null }),
  openEditor: (d) => set({ editing: d }),
  closeEditor: () => set({ editing: null }),
  async edit(id) {
    try {
      const s = await api.skill(id);
      get().openEditor({ id, text: s.text ?? '', builtin: s.builtin });
    } catch (e) {
      useUi.getState().toast('error', errMsg(e));
    }
  },
}));

/** Skills whose trigger phrases appear in what the user is typing (best match first). */
export function matchSkills(text: string, skills: Skill[], max = 2): Skill[] {
  const t = text.toLowerCase().replace(/\s+/g, ' ').trim();
  if (t.length < 4) return [];
  const scored: [number, Skill][] = [];
  for (const s of skills) {
    if (s.error) continue;
    let best = 0;
    for (const trig of s.triggers) {
      const g = trig.toLowerCase().trim();
      if (g.length >= 3 && t.includes(g)) best = Math.max(best, g.length);
    }
    if (best) scored.push([best, s]);
  }
  return scored.sort((a, b) => b[0] - a[0]).slice(0, max).map(([, s]) => s);
}

/** Initial values for a skill's input form (defaults filled in). */
export function initialInputs(s: Skill): Record<string, string> {
  return Object.fromEntries(s.inputs.map((i) => [i.name, i.default ?? '']));
}
