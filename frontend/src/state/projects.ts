// v2.2 Projects (SPEC §33.1): instructions, reference files and a larger memory, chosen per chat.
import { create } from 'zustand';
import { api, errMsg } from '../api/client';
import type { Project } from '../api/types';
import { useUi } from './ui';

export interface ProjectDraft {
  id?: string;
  name: string;
  instructions: string;
  memory: string;
  files: string[];
}

export const EMPTY_PROJECT: ProjectDraft = { name: '', instructions: '', memory: '', files: [] };
export const LIMITS = { instructions: 4000, memory: 16000, files: 20 };

/** What is wrong with a draft (shown under the form), or null. */
export function projectProblem(d: ProjectDraft): string | null {
  if (!d.name.trim()) return 'Give the project a name.';
  if (d.name.trim().length > 80) return 'Use a shorter name (80 characters at most).';
  if (d.instructions.length > LIMITS.instructions) return `Instructions are limited to ${LIMITS.instructions.toLocaleString()} characters.`;
  if (d.memory.length > LIMITS.memory) return `Memory is limited to ${LIMITS.memory.toLocaleString()} characters.`;
  if (d.files.length > LIMITS.files) return `Up to ${LIMITS.files} reference files.`;
  return null;
}

/** Non-empty memory lines without their "- " bullet. */
export function memoryLines(memory: string): string[] {
  return memory
    .split('\n')
    .map((l) => l.replace(/^\s*[-*•]\s*/, '').trim())
    .filter(Boolean);
}

/** Add paths to a list, keeping order and dropping duplicates (case-insensitive, like Windows paths). */
export function addFiles(list: string[], more: string[]): string[] {
  const seen = new Set(list.map((p) => p.toLowerCase()));
  const out = [...list];
  for (const p of more) {
    if (p && !seen.has(p.toLowerCase())) {
      seen.add(p.toLowerCase());
      out.push(p);
    }
  }
  return out;
}

export function draftFrom(p: Project): ProjectDraft {
  return { id: p.id, name: p.name, instructions: p.instructions, memory: p.memory, files: p.files.map((f) => f.path) };
}

interface ProjectsState {
  list: Project[];
  loaded: boolean;
  editing: ProjectDraft | null;
  refresh(): Promise<void>;
  openEditor(d: ProjectDraft): void;
  closeEditor(): void;
  save(d: ProjectDraft): Promise<Project | null>;
  remove(id: string): Promise<void>;
}

export const useProjects = create<ProjectsState>((set, get) => ({
  list: [],
  loaded: false,
  editing: null,
  async refresh() {
    try {
      set({ list: await api.projects(), loaded: true });
    } catch {
      set({ loaded: true });
    }
  },
  openEditor: (d) => set({ editing: d }),
  closeEditor: () => set({ editing: null }),
  async save(d) {
    const body = { name: d.name.trim(), instructions: d.instructions, memory: d.memory, files: d.files };
    try {
      const p = d.id ? await api.updateProject(d.id, body) : await api.createProject(body);
      set({ editing: null });
      await get().refresh();
      useUi.getState().toast('success', d.id ? 'Project saved' : `Project “${p.name}” created`);
      return p;
    } catch (e) {
      useUi.getState().toast('error', errMsg(e));
      return null;
    }
  },
  async remove(id) {
    try {
      await api.deleteProject(id);
      set({ editing: null });
      await get().refresh();
      useUi.getState().toast('info', 'Project deleted — its chats are kept');
    } catch (e) {
      useUi.getState().toast('error', errMsg(e));
    }
  },
}));
