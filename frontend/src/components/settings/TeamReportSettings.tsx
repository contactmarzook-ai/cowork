import { useCallback, useEffect, useState } from "react";
import { api, errMsg } from "../../api/client";
import type { Settings, TeamReportState } from "../../api/types";
import { isLocked } from "../../state/enterprise";
import {
  lastDelivery,
  TEAM_SOURCES,
  webhookKindLabel,
  webhookProblem,
} from "../../state/teamReport";
import { useUi } from "../../state/ui";
import { LockNote } from "./EnterpriseSettings";

type Patch = (p: unknown, msg?: string) => Promise<void> | void;

const TONE = {
  ok: "text-emerald-700",
  bad: "text-red-600",
  idle: "text-slate-500",
} as const;

/** The notice shown wherever reporting is on (SPEC §36.3). */
export function TeamReportNotice({ on }: { on: boolean }) {
  if (!on) return null;
  return (
    <div
      className="rounded-md border border-indigo-200 bg-indigo-50 px-3 py-2 text-xs text-indigo-900"
      role="note"
    >
      📣 Job results are reported to your organisation's Teams channel. Chats
      are never reported.
    </div>
  );
}

/** Settings → Team reporting: job results (never chats) to a Teams channel (SPEC §36). */
export function TeamReportSettings({
  settings,
  patch,
}: {
  settings: Settings;
  patch: Patch;
}) {
  const toast = useUi((s) => s.toast);
  const [st, setSt] = useState<TeamReportState | null>(null);
  const [url, setUrl] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const pol = settings.policy;

  const load = useCallback(async () => {
    try {
      const s = await api.teamReport();
      setSt(s);
      setLabel(s.label ?? "");
    } catch (e) {
      toast("error", `Team reporting: ${errMsg(e)}`);
    }
  }, [toast]);
  useEffect(() => void load(), [load]);

  if (!st) return <div className="text-xs text-slate-400">Loading…</div>;

  const save = async (p: unknown, msg?: string) => {
    await patch({ team_report: p }, msg);
    await load();
  };
  const saveUrl = async () => {
    setBusy(true);
    try {
      setSt(await api.setTeamWebhook(url.trim()));
      setUrl("");
      toast("success", "Teams webhook saved (encrypted)");
    } catch (e) {
      toast("error", errMsg(e));
    } finally {
      setBusy(false);
    }
  };
  const test = async () => {
    setBusy(true);
    try {
      setSt(await api.testTeamReport());
      toast("success", "Test message sent — check the Teams channel");
    } catch (e) {
      toast("error", errMsg(e));
      await load();
    } finally {
      setBusy(false);
    }
  };

  const problem = url ? webhookProblem(url) : null;
  const delivery = lastDelivery(st);
  const enabledLocked = isLocked(pol, "team_report.enabled");

  return (
    <div className="space-y-3 text-sm" aria-label="Team reporting">
      <p className="text-xs text-slate-500">
        Each finished <b>job</b> — schedules, hot folders, email triggers, flows
        and ▶ Run of a skill — is posted to a Teams channel: the task, success
        or failure, a one-line brief and the reason it failed. Chats are never
        reported, and no file contents, email text or AI answers are sent.
      </p>
      <TeamReportNotice on={st.enabled && st.url_set} />

      <label className="flex items-center justify-between gap-3">
        <span>
          Report job results to Teams
          <span className="block text-xs text-slate-500">This PC: {st.pc}</span>
        </span>
        <span className="flex items-center gap-2">
          <LockNote show={enabledLocked} />
          <input
            type="checkbox"
            className="h-4 w-4 accent-indigo-600"
            aria-label="Report job results to Teams"
            checked={st.enabled}
            disabled={enabledLocked || (!st.url_set && !st.enabled)}
            onChange={(e) =>
              void save(
                { enabled: e.target.checked },
                e.target.checked ? "Team reporting on" : "Team reporting off",
              )
            }
          />
        </span>
      </label>

      <div>
        <div className="label flex items-center gap-2">
          Teams webhook <LockNote show={st.url_locked} />
        </div>
        {st.url_set ? (
          <div className="flex items-center justify-between gap-2 rounded-md border border-slate-200 px-2.5 py-1.5 text-xs">
            <span className="min-w-0 truncate">
              🔐 {st.host}{" "}
              <span className="text-slate-400">
                · {webhookKindLabel(st.kind)}
              </span>
            </span>
            {!st.url_locked && (
              <button
                className="btn-ghost !px-1.5 !py-0.5 text-xs text-red-600"
                onClick={async () => {
                  setSt(await api.deleteTeamWebhook());
                  toast("success", "Webhook removed");
                }}
              >
                Remove
              </button>
            )}
          </div>
        ) : (
          <div className="flex gap-2">
            <input
              className="input flex-1"
              type="url"
              placeholder="https://…logic.azure.com/workflows/… or …webhook.office.com/…"
              aria-label="Teams webhook address"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              disabled={st.url_locked}
            />
            <button
              className="btn-secondary !py-1 text-xs"
              disabled={busy || !url || !!problem}
              onClick={() => void saveUrl()}
            >
              Save
            </button>
          </div>
        )}
        {problem && <p className="mt-1 text-xs text-red-600">{problem}</p>}
        {!st.url_set && (
          <p className="mt-1 text-[11px] text-slate-400">
            In Teams: channel ⋯ → Workflows → "Post to a channel when a webhook
            request is received", then copy its URL. It is stored encrypted on
            this PC.
          </p>
        )}
      </div>

      <div className="flex items-center justify-between gap-2 text-xs">
        <span className={TONE[delivery.tone]} aria-label="Last delivery">
          {delivery.text}
        </span>
        <button
          className="btn-secondary !py-1 text-xs"
          disabled={busy || !st.url_set}
          onClick={() => void test()}
        >
          Send test message
        </button>
      </div>

      {st.enabled && (
        <div className="space-y-2 border-t border-slate-100 pt-2 text-xs text-slate-600">
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {TEAM_SOURCES.map((s) => (
              <label key={s.id} className="flex items-center gap-1.5">
                <input
                  type="checkbox"
                  className="accent-indigo-600"
                  checked={st.sources?.[s.id] !== false}
                  onChange={(e) =>
                    void save({ sources: { [s.id]: e.target.checked } })
                  }
                />
                {s.label}
              </label>
            ))}
          </div>
          <div className="grid grid-cols-[9rem_1fr] items-center gap-x-2 gap-y-1.5">
            <span>PC label</span>
            <span className="flex items-center gap-2">
              <input
                className="input !py-1 text-xs"
                placeholder="e.g. Accounts – Desk 3"
                maxLength={60}
                value={label}
                disabled={isLocked(pol, "team_report.label")}
                onChange={(e) => setLabel(e.target.value)}
                onBlur={() =>
                  label !== (st.label ?? "") &&
                  void save({ label }, "Label saved")
                }
              />
              <LockNote
                show={isLocked(pol, "team_report.label")}
                className="shrink-0"
              />
            </span>
            <span>Report waiting after</span>
            <span className="flex items-center gap-1.5">
              <input
                className="input !w-20 !py-1 text-xs"
                type="number"
                min={0}
                max={1440}
                value={st.approval_wait_minutes}
                onChange={(e) =>
                  void save({
                    approval_wait_minutes: Math.max(
                      0,
                      Math.min(1440, Number(e.target.value) || 0),
                    ),
                  })
                }
              />
              minutes waiting for an approval
            </span>
          </div>
          <label className="flex items-center gap-1.5">
            <input
              type="checkbox"
              className="accent-indigo-600"
              checked={st.hide_file_names}
              disabled={isLocked(pol, "team_report.hide_file_names")}
              onChange={(e) => void save({ hide_file_names: e.target.checked })}
            />
            Hide file names (list output files by type only){" "}
            <LockNote show={isLocked(pol, "team_report.hide_file_names")} />
          </label>
        </div>
      )}
    </div>
  );
}

/** Diagnostics: is reporting on, and did the last post reach Teams? */
export function TeamReportStatusLine() {
  const [st, setSt] = useState<TeamReportState | null>(null);
  useEffect(() => {
    api.teamReport().then(setSt, () => setSt(null));
  }, []);
  if (!st?.enabled || !st.url_set) return null;
  const d = lastDelivery(st);
  return (
    <div className="mt-3 space-y-1" aria-label="Team reporting status">
      <TeamReportNotice on />
      <div className={`text-xs ${TONE[d.tone]}`}>
        Teams ({st.host}): {d.text}
      </div>
    </div>
  );
}
