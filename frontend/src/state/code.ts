/** v2.1 code runner helpers (SPEC §32.1): how a run_python step and its limits are shown. */
export interface CodeRunnerSettings {
  enabled: boolean;
  timeout_seconds: number;
  memory_mb: number;
}

export const CODE_RUNNER_DEFAULTS: CodeRunnerSettings = { enabled: true, timeout_seconds: 120, memory_mb: 2048 };

/** Split a step's arguments into the code (shown as a code block) and the other arguments. */
export function splitStepArgs(tool: string | undefined, args: Record<string, unknown> | undefined): { code: string | null; rest: Record<string, unknown> } {
  const a = { ...(args ?? {}) };
  if (tool === 'run_python' && typeof a.code === 'string') {
    const code = a.code as string;
    delete a.code;
    return { code, rest: a };
  }
  return { code: null, rest: a };
}

/** Validate the limits the user typed; returns an error message or null. */
export function codeLimitError(field: 'timeout_seconds' | 'memory_mb', value: number): string | null {
  const [lo, hi, unit] = field === 'timeout_seconds' ? [5, 1800, 'seconds'] : [256, 16384, 'MB'];
  if (!Number.isInteger(value) || value < lo || value > hi) return `Use a whole number from ${lo} to ${hi} ${unit}.`;
  return null;
}
