"""Doctor: fast, non-destructive health checks with safe 1-click fixes (SPEC §24.3).

Every check is read-only and time-boxed; the whole run stays under ~3 s. A check that cannot finish in time
reports ``warn`` rather than holding the page. Fixes only touch Star Desk's own state (engine process,
partial downloads, interrupted runs, ctx size, old undo backups) — never the user's files.
"""
from __future__ import annotations

import concurrent.futures as cf
import logging
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx
import psutil

from core.errors import NotFound, ValidationFailed
from core.paths import IS_WINDOWS

log = logging.getLogger(__name__)

BUDGET_S = 2.6
GGUF_MAGIC = b"GGUF"
MIN_FREE_BYTES = 1024 ** 3
LOW_CTX = 4096
STUCK_SCAN_THREADS = 100
INTERRUPTED = "Interrupted: Star Desk was closed or stopped during this step."
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000

CHECKS = [  # id, name (shown in Settings → Diagnostics & Repair)
    ("llama_engine", "Local AI engine"),
    ("model_ram_fit", "Model fits in memory"),
    ("model_integrity", "Model files"),
    ("db_health", "Databases & runs"),
    ("workspaces", "Approved folders"),
    ("outlook_com", "Classic Outlook"),
    ("disk_space", "Disk space & backups"),
]
FIXES = ("restart_llama", "clean_partial_downloads", "clear_stuck_runs", "lower_ctx_size", "prune_old_backups")


def result(cid: str, status: str, message: str, fix_id: str | None = None, **details: Any) -> dict:
    name = dict(CHECKS).get(cid, cid)
    d: dict[str, Any] = {"id": cid, "name": name, "status": status, "message": message}
    if fix_id:
        d["fix_id"] = fix_id
    if details:
        d["details"] = details
    return d


def gb(n: float) -> str:
    """Bytes for people: 3.1 MB, 2.0 GB."""
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB" if n >= 1024 ** 2 else f"{max(n, 0) / 1024:.0f} KB"
    return f"{n / 1024 ** 3:.1f} GB"


@dataclass
class Doctor:
    """``c`` is the app Container (settings, db, llama, models, agent, backup, scheduler, hot, data_path)."""
    c: Any

    # ------------------------------------------------------------------
    # running the checks
    # ------------------------------------------------------------------
    def run(self, only: list[str] | None = None, budget_s: float = BUDGET_S) -> dict:
        t0 = time.perf_counter()
        fns: dict[str, Callable[[], dict]] = {cid: getattr(self, f"check_{cid}") for cid, _ in CHECKS
                                             if not only or cid in only}
        out: dict[str, dict] = {}
        pool = cf.ThreadPoolExecutor(max_workers=len(fns) or 1, thread_name_prefix="doctor")
        futs = {pool.submit(self._safe, cid, fn): cid for cid, fn in fns.items()}
        try:
            for f in cf.as_completed(futs, timeout=budget_s):
                out[futs[f]] = f.result()
        except cf.TimeoutError:
            pass
        pool.shutdown(wait=False, cancel_futures=True)
        for cid in fns:
            if cid not in out:
                out[cid] = result(cid, "warn", "This check took too long and was skipped. Try again in a moment.")
        checks = [out[cid] for cid, _ in CHECKS if cid in out]
        worst = "fail" if any(x["status"] == "fail" for x in checks) else \
            "warn" if any(x["status"] == "warn" for x in checks) else "ok"
        return {"status": worst, "checks": checks, "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}

    @staticmethod
    def _safe(cid: str, fn: Callable[[], dict]) -> dict:
        try:
            return fn()
        except Exception as e:
            log.exception("doctor check %s failed", cid)
            return result(cid, "warn", f"Could not run this check: {e.__class__.__name__}: {e}")

    # ------------------------------------------------------------------
    # 1. llama engine
    # ------------------------------------------------------------------
    def _pid_file(self) -> Path:
        return Path(self.c.data_path) / "llama.pid"

    def stale_pid(self) -> int | None:
        """PID in llama.pid that is not the engine this backend runs (a leftover from a crash)."""
        pf = self._pid_file()
        if not pf.exists():
            return None
        try:
            pid = int(pf.read_text().partition("\n")[0])
        except (OSError, ValueError):
            return -1
        own = self.c.llama.proc.pid if self.c.llama.proc else None
        return None if pid == own else pid

    def check_llama_engine(self) -> dict:
        from llm.llama_manager import find_binary

        st = self.c.llama
        local = self.c.settings.get("llm.mode") == "local"
        binary = find_binary()
        stale = self.stale_pid()
        if not local:
            msg = "Online mode is on — the local engine is not needed."
            if stale:
                return result("llama_engine", "warn", msg + " A leftover engine process from an earlier session is "
                              "still registered.", "restart_llama", stale_pid=stale)
            return result("llama_engine", "ok", msg)
        if binary is None:
            return result("llama_engine", "fail", "llama-server was not found in the app folder. Reinstall Star Desk "
                          "to restore the local AI engine.")
        if stale:
            return result("llama_engine", "warn", "A leftover engine process from an earlier session is registered "
                          "(llama.pid). Restart the engine to clean it up.", "restart_llama", stale_pid=stale)
        if st.state == "no_model":
            return result("llama_engine", "warn", "No local model is installed yet (Settings → Local models).")
        if st.state == "error":
            return result("llama_engine", "fail", f"The engine stopped with an error: {(st.error or '')[:300]}",
                          "restart_llama")
        if st.state in ("starting",):
            return result("llama_engine", "ok", "The engine is starting…")
        if st.state == "sleeping":
            return result("llama_engine", "ok", "The engine is asleep to save memory and wakes on the next request.")
        if st.state == "mock":
            return result("llama_engine", "ok", "Demo mode (no engine binary).")
        if st.state != "ready" or not st.port:
            return result("llama_engine", "warn", f"The engine is {st.state}.", "restart_llama")
        try:
            r = httpx.get(f"http://127.0.0.1:{st.port}/health", timeout=1.0, trust_env=False)
            ok = r.status_code == 200
        except httpx.HTTPError as e:
            return result("llama_engine", "fail", f"The engine does not answer its health check ({e.__class__.__name__}).",
                          "restart_llama")
        if not ok:
            return result("llama_engine", "fail", f"The engine health check returned HTTP {r.status_code}.",
                          "restart_llama")
        return result("llama_engine", "ok", f"Running {st.model_file} on port {st.port}.")

    # ------------------------------------------------------------------
    # 2. model vs RAM
    # ------------------------------------------------------------------
    def _active_model(self) -> Path | None:
        f = self.c.settings.get("llm.local.model_file")
        p = self.c.settings.models_dir() / f if f else None
        return p if p and p.is_file() else None

    def check_model_ram_fit(self, ram_bytes: int | None = None) -> dict:
        if self.c.settings.get("llm.mode") != "local":
            return result("model_ram_fit", "ok", "Online mode — no local model in memory.")
        m = self._active_model()
        if m is None:
            return result("model_ram_fit", "ok", "No local model selected.")
        ram = ram_bytes or psutil.virtual_memory().total
        size = m.stat().st_size
        ctx = int(self.c.settings.get("llm.local.ctx_size") or 16384)
        # KV cache grows with the context: ~1 GB per 16K tokens for a 7B model, less for smaller ones
        kv = int(ctx / 16384 * (1.0 if size >= 3.5 * 1024 ** 3 else 0.5) * 1024 ** 3)
        need = int(size * 1.15) + kv
        fix = "lower_ctx_size" if ctx > LOW_CTX else None
        detail = {"model_bytes": size, "ram_bytes": ram, "ctx_size": ctx, "estimated_need_bytes": need}
        if need > ram * 0.9:
            return result("model_ram_fit", "fail", f"{m.name} needs about {gb(need)} but this PC has {gb(ram)} of RAM. "
                          "Pick a smaller model" + (" or lower the context size." if fix else "."), fix, **detail)
        seven_b_on_8gb = size >= 3.5 * 1024 ** 3 and ram <= 8.6 * 1024 ** 3
        if seven_b_on_8gb or need > ram * 0.6:
            why = "A 7B-class model on an 8 GB PC" if seven_b_on_8gb else f"{m.name} (~{gb(need)})"
            return result("model_ram_fit", "warn", f"{why} leaves little memory for Office and Windows; expect slow "
                          "answers. A 3B model or a smaller context helps.", fix, **detail)
        return result("model_ram_fit", "ok", f"{m.name} uses about {gb(need)} of {gb(ram)}.", **detail)

    # ------------------------------------------------------------------
    # 3. model files
    # ------------------------------------------------------------------
    def _active_part_files(self) -> set[str]:
        out: set[str] = set()
        for d in list(getattr(self.c.models, "downloads", {}).values()):
            if d.get("state") in ("downloading", "verifying"):
                out.add(str(d.get("file") or ""))
        return out

    def partial_downloads(self) -> list[Path]:
        root = self.c.settings.models_dir()
        active = self._active_part_files()
        found = []
        for p in root.rglob("*.part"):
            name = p.name[:-5]
            rel = p.relative_to(root).parts
            if name in active or (rel and rel[0] == "whisper" and len(rel) > 1 and rel[1] in active):
                continue
            found.append(p)
        return found

    def check_model_integrity(self, deep: bool = False) -> dict:
        root = self.c.settings.models_dir()
        parts = self.partial_downloads()
        bad = []
        for g in sorted(root.glob("*.gguf")):
            try:
                with open(g, "rb") as f:
                    if f.read(4) != GGUF_MAGIC:
                        bad.append(g.name)
            except OSError:
                bad.append(g.name)
        sha_note = ""
        if deep and not bad:
            sha_note = self._verify_active_sha()
        if bad:
            return result("model_integrity", "fail", f"Not a valid GGUF model: {', '.join(bad)}. Delete and download "
                          "it again (Settings → Local models).", None, bad=bad)
        if parts:
            total = sum(p.stat().st_size for p in parts if p.exists())
            return result("model_integrity", "warn", f"{len(parts)} unfinished download(s) use {gb(total)}.",
                          "clean_partial_downloads", partial=[p.name for p in parts])
        n = len(list(root.glob("*.gguf")))
        return result("model_integrity", "ok", f"{n} model file(s) look valid.{sha_note}")

    def _verify_active_sha(self) -> str:
        import hashlib

        from llm.models import load_catalog

        m = self._active_model()
        entry = next((e for e in load_catalog() if m and e["file"] == m.name), None)
        if not m or not entry or not entry.get("sha256"):
            return ""
        h = hashlib.sha256()
        with open(m, "rb") as f:
            for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
                h.update(chunk)
        return " SHA-256 verified." if h.hexdigest() == entry["sha256"] else " SHA-256 does NOT match the catalog."

    # ------------------------------------------------------------------
    # 4. databases & stuck runs
    # ------------------------------------------------------------------
    @staticmethod
    def _integrity(path: Path) -> str:
        if not path.exists():
            return "ok"
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute("PRAGMA integrity_check").fetchall()
            return "ok" if rows and rows[0][0] == "ok" else "; ".join(str(r[0]) for r in rows[:3])
        finally:
            con.close()

    def stuck_runs(self) -> dict:
        """Threads whose last run stopped mid-step (not waiting for approval and not running now), and schedules /
        hot folders still marked running although nothing runs them."""
        from agent.graph import GATED

        agent = self.c.agent
        graph = agent._graph()
        threads = []
        rows = self.c.db.query("SELECT thread_id FROM threads ORDER BY updated_at DESC LIMIT ?", (STUCK_SCAN_THREADS,))
        for r in rows:
            tid = r["thread_id"]
            if tid in agent.active:
                continue
            try:
                st = graph.get_state(agent._config(tid))
            except Exception:
                continue
            if st.next and GATED not in st.next:
                threads.append(tid)
        sch_running = getattr(getattr(self.c, "scheduler", None), "running", set())
        hot_running = getattr(getattr(self.c, "hot", None), "running", set())
        schedules = [r["id"] for r in self.c.db.query("SELECT id FROM schedules WHERE last_status='running'")
                     if r["id"] not in sch_running]
        hot = []
        try:
            hot = [r["id"] for r in self.c.db.query("SELECT id FROM hot_folders WHERE last_status='running'")
                   if r["id"] not in hot_running]
        except sqlite3.OperationalError:
            pass
        mail_running = getattr(getattr(self.c, "email", None), "running", set())
        mail = []
        try:
            mail = [r["id"] for r in self.c.db.query("SELECT id FROM email_triggers WHERE last_status='running'")
                    if r["id"] not in mail_running]
        except sqlite3.OperationalError:
            pass
        return {"threads": threads, "schedules": schedules, "hot_folders": hot, "email_triggers": mail}

    def check_db_health(self) -> dict:
        d = Path(self.c.data_path)
        problems = []
        for name in ("cowork.db", "checkpoints.db"):
            res = self._integrity(d / name)
            if res != "ok":
                problems.append(f"{name}: {res}")
        if problems:
            return result("db_health", "fail", "Database damage found — " + " | ".join(problems) +
                          ". Export a support bundle and contact support.")
        stuck = self.stuck_runs()
        n = sum(len(v) for v in stuck.values())
        if n:
            return result("db_health", "warn", f"{n} run(s) were interrupted mid-step and still look busy.",
                          "clear_stuck_runs", **{k: len(v) for k, v in stuck.items()})
        return result("db_health", "ok", "Both databases passed the integrity check; no stuck runs.")

    # ------------------------------------------------------------------
    # 5. workspaces
    # ------------------------------------------------------------------
    @staticmethod
    def _online_only(root: Path, limit: int = 300) -> int:
        if not IS_WINDOWS:
            return 0
        n = seen = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [x for x in dirnames if not x.startswith(".")]
            for f in filenames:
                seen += 1
                try:
                    attrs = getattr(os.stat(os.path.join(dirpath, f)), "st_file_attributes", 0)
                except OSError:
                    continue
                if attrs & (FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_OFFLINE):
                    n += 1
                if seen >= limit:
                    return n
        return n

    def check_workspaces(self) -> dict:
        ws = self.c.settings.workspaces()
        if not ws:
            return result("workspaces", "warn", "No approved folders yet — add one in Settings → Approved folders.")
        missing = [w["label"] for w in ws if not Path(w["path"]).is_dir()]
        if missing:
            return result("workspaces", "fail", f"Folder not found: {', '.join(missing)}. Reconnect the drive or "
                          "remove it in Settings → Approved folders.", None, missing=missing)
        cloud = []
        for w in ws:
            if w.get("kind") == "onedrive" or "onedrive" in w["path"].lower():
                k = self._online_only(Path(w["path"]))
                if k:
                    cloud.append(f"{w['label']} ({k}+ online-only files)")
        if cloud:
            return result("workspaces", "warn", "OneDrive files that are online-only must download before Star Desk "
                          f"can read them: {', '.join(cloud)}. Right-click the folder → Always keep on this device.")
        return result("workspaces", "ok", f"{len(ws)} approved folder(s) reachable.")

    # ------------------------------------------------------------------
    # 6. Outlook
    # ------------------------------------------------------------------
    def check_outlook_com(self) -> dict:
        from tools import outlook as outlook_mod

        if self.c.settings.get("outlook_choice") == "skipped" or not self.c.settings.get("outlook.enabled", True):
            return result("outlook_com", "ok", "Email features are turned off.")
        if not IS_WINDOWS and not outlook_mod.BRIDGE._dispatcher:
            return result("outlook_com", "ok", "Classic Outlook is only used on Windows.")
        st = outlook_mod.BRIDGE.status()
        if st.get("available"):
            return result("outlook_com", "ok", f"Connected to Classic Outlook (profile {st.get('profile') or 'default'}).")
        return result("outlook_com", "warn", st.get("reason") or "Classic Outlook is not reachable.")

    # ------------------------------------------------------------------
    # 7. disk
    # ------------------------------------------------------------------
    @staticmethod
    def _dir_size(p: Path, deadline: float) -> tuple[int, bool]:
        total, complete = 0, True
        for dirpath, _, files in os.walk(p):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(dirpath, f))
                except OSError:
                    pass
            if time.perf_counter() > deadline:
                complete = False
                break
        return total, complete

    def check_disk_space(self, free_bytes: int | None = None) -> dict:
        from security.backup import MAX_HISTORY_BYTES, RETENTION_DAYS

        d = Path(self.c.data_path)
        free = free_bytes if free_bytes is not None else shutil.disk_usage(d).free
        hist = Path(getattr(self.c.backup, "history_root", None) or d / "history")
        size, _ = self._dir_size(hist, time.perf_counter() + 1.0) if hist.exists() else (0, True)
        from datetime import datetime, timedelta, timezone

        cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
        old = self.c.db.one("SELECT count(*) AS n FROM operations WHERE created_at < ?", (cutoff,))["n"]
        details = {"free_bytes": free, "backup_bytes": size, "old_backups": old}
        if free < MIN_FREE_BYTES:
            return result("disk_space", "fail", f"Only {gb(free)} free on the Star Desk drive. Free up space — "
                          "Star Desk needs room for backups and models.", "prune_old_backups" if old or size else None,
                          **details)
        if size > MAX_HISTORY_BYTES:
            return result("disk_space", "warn", f"Undo backups use {gb(size)} (cap {gb(MAX_HISTORY_BYTES)}).",
                          "prune_old_backups", **details)
        if old:
            return result("disk_space", "warn", f"{old} undo backup(s) are older than {RETENTION_DAYS} days.",
                          "prune_old_backups", **details)
        return result("disk_space", "ok", f"{gb(free)} free; undo backups use {gb(size)}.", **details)

    # ------------------------------------------------------------------
    # fixes
    # ------------------------------------------------------------------
    def fix(self, fix_id: str) -> dict:
        if fix_id not in FIXES:
            raise NotFound(f"Unknown fix '{fix_id}'")
        msg = getattr(self, f"fix_{fix_id}")()
        log.info("doctor fix %s: %s", fix_id, msg)
        return {"fix_id": fix_id, "ok": True, "message": msg}

    def fix_restart_llama(self) -> str:
        pid = self.stale_pid()
        killed = False
        if pid and pid > 0:
            try:
                p = psutil.Process(pid)
                if "llama-server" in p.name().lower():
                    p.kill()
                    killed = True
            except (psutil.Error, OSError):
                pass
        self._pid_file().unlink(missing_ok=True)
        if self.c.settings.get("llm.mode") == "local":
            self.c.llama.restart_async()
            return ("Stopped a leftover engine process and restarting" if killed else "Restarting") + " the local engine."
        return "Removed the stale engine record." + (" Stopped a leftover engine process." if killed else "")

    def fix_clean_partial_downloads(self) -> str:
        n = size = 0
        for p in self.partial_downloads():
            try:
                size += p.stat().st_size
                p.unlink()
                n += 1
            except OSError:
                continue
        return f"Removed {n} unfinished download(s), freeing {gb(size)}."

    def fix_clear_stuck_runs(self) -> str:
        stuck = self.stuck_runs()
        agent = self.c.agent
        graph = agent._graph()
        done = 0
        for tid in stuck["threads"]:
            try:
                agent._repair(graph, agent._config(tid), INTERRUPTED)
                st = graph.get_state(agent._config(tid))
                if st.next and "agent" in st.next:
                    # the model's turn was cut off: close it with a plain note so the chat accepts new messages
                    from langchain_core.messages import AIMessage

                    graph.update_state(agent._config(tid), {"messages": [AIMessage(content=INTERRUPTED)]},
                                       as_node="agent")
                done += 1
            except Exception:
                log.exception("could not clear stuck thread %s", tid)
        for sid in stuck["schedules"]:
            self.c.db.execute("UPDATE schedules SET last_status=? WHERE id=?", ("failed: interrupted", sid))
        for hid in stuck["hot_folders"]:
            self.c.db.execute("UPDATE hot_folders SET last_status=? WHERE id=?", ("failed: interrupted", hid))
        for eid in stuck.get("email_triggers", []):
            self.c.db.execute("UPDATE email_triggers SET last_status=? WHERE id=?", ("failed: interrupted", eid))
        n = done + len(stuck["schedules"]) + len(stuck["hot_folders"]) + len(stuck.get("email_triggers", []))
        return f"Cleared {n} interrupted run(s)." if n else "Nothing was stuck."

    def fix_lower_ctx_size(self) -> str:
        ctx = int(self.c.settings.get("llm.local.ctx_size") or 16384)
        if ctx <= LOW_CTX:
            return f"The context size is already {ctx}."
        self.c.settings.update({"llm": {"local": {"ctx_size": LOW_CTX}}})
        if self.c.settings.get("llm.mode") == "local" and self.c.llama.state not in ("mock", "no_model", "stopped", "sleeping"):
            self.c.llama.restart_async()
        return f"Context size lowered from {ctx} to {LOW_CTX} tokens; the engine restarts with less memory."

    def fix_prune_old_backups(self) -> str:
        n = self.c.backup.prune()
        return f"Removed {n} old undo backup file(s)." if n else "No backups were old enough to remove."


def validate_fix(fix_id: str) -> None:
    if fix_id not in FIXES:
        raise ValidationFailed(f"Unknown fix '{fix_id}'")
