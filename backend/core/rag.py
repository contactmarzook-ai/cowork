"""Offline folder RAG: incremental per-workspace index + semantic search (SPEC §21.2).

Embeddings come from fastembed (ONNX Runtime, BAAI/bge-small-en-v1.5) when the model files are on disk, else from
a deterministic feature-hashing embedder so search still works with no model and no network.
Vectors live in cowork.db; search is a cosine scan over the selected workspaces (fine for tens of thousands of chunks).
"""
from __future__ import annotations

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from core import lowram
from core.lazy import lazy_module

np = lazy_module("numpy")  # loaded on first index/search, not at startup (SPEC §41.4)

log = logging.getLogger(__name__)

DIM = 384
MODEL_NAME = "BAAI/bge-small-en-v1.5"
SUPPORTED = {".pdf", ".docx", ".pptx", ".txt", ".md", ".xlsx", ".xlsm"}
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_FILES = 5000
CHUNK_CHARS = 1000
SNIPPET_CHARS = 400
SKIP_DIRS = {".cowork_history", "node_modules", "__pycache__", ".git"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS rag_files (
    path TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, mtime REAL, size INTEGER, chunks INTEGER DEFAULT 0,
    embedder TEXT, indexed_at TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS rag_files_ws ON rag_files(workspace_id);
CREATE TABLE IF NOT EXISTS rag_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL, workspace_id TEXT NOT NULL, ref TEXT, text TEXT,
    vec BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS rag_chunks_path ON rag_chunks(path);
CREATE INDEX IF NOT EXISTS rag_chunks_ws ON rag_chunks(workspace_id);
"""


# ---------------------------------------------------------------------------
# embedders
# ---------------------------------------------------------------------------
_WORD = re.compile(r"[a-z0-9]+(?:[.'][a-z0-9]+)*")
_STOP = set("a an the and or of to in on for at by with from is are was were be been it this that these those as "
            "i you we they he she my your our their its not no yes do does did have has had will would can could "
            "should may might shall into than then there here what which who whom when where why how all any each "
            "about over under up down out if so such only own same too very s t just".split())


def _stem(w: str) -> str:
    """Tiny English stemmer: invoice/invoices/invoiced/invoicing → invoic; policy/policies → polic."""
    if len(w) <= 3 or w.isdigit():
        return w
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("sses"):
        w = w[:-2]
    elif w.endswith("es") and w[-3:-2] in ("s", "x", "z") or w.endswith(("ches", "shes")):
        w = w[:-2]
    elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    for suf in ("ingly", "edly", "ing", "ed"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)]
            break
    if len(w) > 4 and w.endswith("y"):
        w = w[:-1]
    if len(w) > 3 and w.endswith("e"):
        w = w[:-1]
    return w


class HashEmbedder:
    """Signed feature hashing over normalized words + bigrams (+ character trigrams of each word, lightly weighted,
    so 'invoice'/'invoices'/'invoicing' meet). Deterministic, dependency-free, matches wording rather than meaning."""

    name = "hash-v1"
    semantic = False

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(DIM, dtype=np.float32)
        words = [_stem(w) for w in _WORD.findall((text or "").lower()) if w not in _STOP]
        feats: list[tuple[str, float]] = [(w, 1.0) for w in words]
        feats += [(a + " " + b, 0.7) for a, b in zip(words, words[1:])]
        for w in words:
            if len(w) > 4:
                feats += [("#" + w[i:i + 3], 0.15) for i in range(len(w) - 2)]
        for f, wt in feats:
            h = zlib.crc32(f.encode("utf-8"))
            v[h % DIM] += wt if (h >> 16) & 1 else -wt
        n = float(np.linalg.norm(v))
        return v / n if n else v

    def embed(self, texts: list[str]) -> np.ndarray:
        return np.stack([self._vec(t) for t in texts]) if texts else np.zeros((0, DIM), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self._vec(text)


class FastEmbedder:
    """fastembed (ONNX Runtime) with a locally stored model; never downloads."""

    name = "bge-small-en-v1.5"
    semantic = True

    def __init__(self, cache_dir: Path):
        from fastembed import TextEmbedding

        self.model = TextEmbedding(model_name=MODEL_NAME, cache_dir=str(cache_dir), local_files_only=True,
                                   threads=max(1, min(4, (os.cpu_count() or 2) // 2)))

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, DIM), dtype=np.float32)
        return np.asarray(list(self.model.embed(texts, batch_size=16)), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return np.asarray(next(iter(self.model.query_embed(text))), dtype=np.float32)


def model_dirs() -> tuple[Path, Path]:
    """(user copy in %APPDATA%\\StarDesk\\embeddings, bundled copy in resources\\embeddings)."""
    from core.paths import data_dir, resources_dir

    return data_dir() / "embeddings", resources_dir() / "embeddings"


def _has_model(d: Path) -> bool:
    return d.is_dir() and any(d.rglob("*.onnx"))


def make_embedder(mode: str = "auto", dirs: tuple[Path, Path] | None = None):
    """The best embedder available offline. ``mode='hash'`` forces the fallback."""
    if mode == "hash":
        return HashEmbedder()
    user, bundled = dirs or model_dirs()
    try:
        if not _has_model(user) and _has_model(bundled):
            log.info("copying bundled embedding model to %s", user)
            shutil.copytree(bundled, user, dirs_exist_ok=True)
        if _has_model(user):
            emb = FastEmbedder(user)
            emb.embed_query("warm up")
            return emb
    except Exception as e:  # missing package, broken files, ONNX failure → still work offline
        log.warning("embedding model unavailable (%s: %s); using the hashing embedder", e.__class__.__name__, e)
    return HashEmbedder()


# ---------------------------------------------------------------------------
# text extraction → chunks [(ref, text)]
# ---------------------------------------------------------------------------
def _split(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    out, cur = [], ""
    for para in re.split(r"\n\s*\n|\n", text):
        para = para.strip()
        if not para:
            continue
        while len(para) > limit:
            cut = para.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:cut].strip())
            para = para[cut:].strip()
        if len(cur) + len(para) + 1 > limit and cur:
            out.append(cur)
            cur = para
        else:
            cur = f"{cur}\n{para}" if cur else para
    if cur:
        out.append(cur)
    return out


def _parts(ref: str, text: str) -> list[tuple[str, str]]:
    pieces = _split(text)
    if len(pieces) <= 1:
        return [(ref, p) for p in pieces]
    return [(f"{ref} (part {i + 1})", p) for i, p in enumerate(pieces)]


def _pdf(path: Path) -> list[tuple[str, str]]:
    from tools import pdfkit

    out = []
    for i, text in enumerate(pdfkit.page_texts(path)):
        out += _parts(f"page {i + 1}", text)
    return out


def _docx(path: Path) -> list[tuple[str, str]]:
    import docx

    d = docx.Document(str(path))
    items: list[str] = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            cells = []
            for c in row.cells:
                if c.text.strip() and (not cells or cells[-1] != c.text.strip()):
                    cells.append(c.text.strip())
            if cells:
                items.append(" | ".join(cells))
    out, cur, start = [], "", 1
    for n, txt in enumerate(items, 1):
        txt = txt.strip()
        if not txt:
            continue
        if cur and len(cur) + len(txt) + 1 > CHUNK_CHARS:
            out.append((f"paragraphs {start}–{n - 1}" if n - 1 > start else f"paragraph {start}", cur))
            cur, start = "", n
        if not cur:
            start = n
        cur = f"{cur}\n{txt}" if cur else txt
        if len(cur) > CHUNK_CHARS:
            for i, p in enumerate(_split(cur)):
                out.append((f"paragraph {start} (part {i + 1})", p))
            cur = ""
    if cur:
        out.append((f"paragraphs {start}–{len(items)}" if len(items) > start else f"paragraph {start}", cur))
    return out


def _pptx(path: Path) -> list[tuple[str, str]]:
    from pptx import Presentation

    out = []
    for i, slide in enumerate(Presentation(str(path)).slides, 1):
        bits = []
        for shp in slide.shapes:
            if getattr(shp, "has_text_frame", False) and shp.text_frame.text.strip():
                bits.append(shp.text_frame.text.strip())
            if getattr(shp, "has_table", False):
                for row in shp.table.rows:
                    bits.append(" | ".join(c.text.strip() for c in row.cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            bits.append("Notes: " + slide.notes_slide.notes_text_frame.text.strip())
        out += _parts(f"slide {i}", "\n".join(bits))
    return out


def _xlsx(path: Path) -> list[tuple[str, str]]:
    import openpyxl

    out = []
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = []
            for r in ws.iter_rows(max_row=31, values_only=True):
                vals = ["" if v is None else str(v) for v in r[:30]]
                if any(vals):
                    rows.append(" | ".join(vals).rstrip(" |"))
            if not rows:
                continue
            summary = (f"Sheet {ws.title}: about {ws.max_row or len(rows)} rows × {ws.max_column or 0} columns.\n"
                       f"Columns: {rows[0]}\n" + "\n".join(rows[1:]))
            out.append((f"sheet {ws.title}", summary[:CHUNK_CHARS * 2]))
    finally:
        wb.close()
    return out


def _text(path: Path) -> list[tuple[str, str]]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    out, cur, start = [], [], 1
    size = 0
    for n, ln in enumerate(lines, 1):
        if cur and size + len(ln) > CHUNK_CHARS:
            out.append((f"lines {start}–{n - 1}", "\n".join(cur)))
            cur, size, start = [], 0, n
        cur.append(ln)
        size += len(ln) + 1
    if "".join(cur).strip():
        out.append((f"lines {start}–{len(lines)}", "\n".join(cur)))
    return [(r, t[:CHUNK_CHARS * 2]) for r, t in out if t.strip()]


EXTRACTORS: dict[str, Callable[[Path], list[tuple[str, str]]]] = {
    ".pdf": _pdf, ".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx, ".xlsm": _xlsx, ".txt": _text, ".md": _text,
}


def extract_chunks(path: Path) -> list[tuple[str, str]]:
    return [(ref, txt) for ref, txt in EXTRACTORS[path.suffix.lower()](path) if txt and txt.strip()]


def iter_files(root: Path) -> Iterable[Path]:
    """Indexable files under root: no hidden folders, no backups, size-limited, capped at MAX_FILES."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS)
        for f in sorted(filenames):
            if f.startswith(("~$", ".")):
                continue
            p = Path(dirpath) / f
            if p.suffix.lower() not in SUPPORTED:
                continue
            n += 1
            if n > MAX_FILES:
                return
            yield p


# ---------------------------------------------------------------------------
# index
# ---------------------------------------------------------------------------
@dataclass
class WsStatus:
    state: str = "idle"  # idle | queued | indexing | done | error | cancelled
    files_total: int = 0
    files_done: int = 0
    current: str | None = None
    error: str | None = None
    last_indexed: str | None = None
    changed: int = 0
    removed: int = 0
    failed: list[str] = field(default_factory=list)


class RagIndex:
    def __init__(self, db, settings, embedder_factory: Callable[[], object] | None = None):
        self.db = db
        self.settings = settings
        self._factory = embedder_factory or (lambda: make_embedder(str(settings.get("rag.embedder", "auto"))))
        self._embedder = None
        self._emb_lock = threading.Lock()
        self._status: dict[str, WsStatus] = {}
        self._queue: list[str] = []
        self._qlock = threading.Condition()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._cache: dict[str, tuple[int, list[dict], np.ndarray]] = {}
        self._version = 0
        self._stopped = False
        db.script(SCHEMA)

    # ---- embedder ------------------------------------------------------
    @property
    def embedder(self):
        with self._emb_lock:
            if self._embedder is None:
                self._embedder = self._factory()
                log.info("RAG embedder: %s", self._embedder.name)
                lowram.register("embeddings", self.release_embedder)
            lowram.touch("embeddings")
            return self._embedder

    def release_embedder(self) -> bool:
        """Drop the embedding model (SPEC §27.3); it loads again on the next search or index pass."""
        with self._emb_lock:
            had, self._embedder = self._embedder is not None, None
        return had

    # ---- settings ------------------------------------------------------
    def enabled_ids(self) -> list[str]:
        return [str(x) for x in (self.settings.get("rag.workspaces", []) or [])]

    def _workspace(self, ws_id: str) -> dict | None:
        return next((w for w in self.settings.workspaces() if w["id"] == ws_id), None)

    def enable(self, ws_id: str) -> None:
        ids = self.enabled_ids()
        if ws_id not in ids:
            self.settings.update({"rag": {"workspaces": ids + [ws_id]}})
        self.queue(ws_id)

    def disable(self, ws_id: str) -> None:
        self.settings.update({"rag": {"workspaces": [i for i in self.enabled_ids() if i != ws_id]}})
        with self._qlock:
            if ws_id in self._queue:
                self._queue.remove(ws_id)
        self.db.execute("DELETE FROM rag_chunks WHERE workspace_id=?", (ws_id,))
        self.db.execute("DELETE FROM rag_files WHERE workspace_id=?", (ws_id,))
        self._status.pop(ws_id, None)
        self._bump()

    # ---- background worker ---------------------------------------------
    def queue(self, ws_id: str) -> None:
        with self._qlock:
            if ws_id not in self._queue:
                self._queue.append(ws_id)
            st = self._status.setdefault(ws_id, WsStatus())
            if st.state != "indexing":
                st.state = "queued"
            self._qlock.notify_all()
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stopped = False
        self._worker = threading.Thread(target=self._run, name="rag-indexer", daemon=True)
        self._worker.start()

    def _run(self) -> None:
        while not self._stopped:
            with self._qlock:
                if not self._queue:
                    self._qlock.wait(timeout=5)
                    if not self._queue:
                        return
                ws_id = self._queue.pop(0)
            self._cancel.clear()
            try:
                self.index_workspace(ws_id)
            except Exception as e:  # pragma: no cover - defensive
                log.exception("indexing %s failed", ws_id)
                st = self._status.setdefault(ws_id, WsStatus())
                st.state, st.error = "error", str(e)

    def refresh_enabled(self, delay: float = 20.0) -> None:
        """Startup: one incremental pass over opted-in workspaces, later, in the background."""
        ids = self.enabled_ids()
        if not ids:
            return

        def go():
            time.sleep(delay)
            for i in ids:
                if not self._stopped:
                    self.queue(i)

        threading.Thread(target=go, name="rag-refresh", daemon=True).start()

    def cancel(self) -> None:
        with self._qlock:
            self._queue.clear()
        self._cancel.set()

    def stop(self) -> None:
        self._stopped = True
        self.cancel()
        with self._qlock:
            self._qlock.notify_all()

    def wait_idle(self, timeout: float = 60.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            busy = self._queue or any(s.state in ("queued", "indexing") for s in self._status.values())
            if not busy:
                return True
            time.sleep(0.05)
        return False

    # ---- indexing ------------------------------------------------------
    def index_workspace(self, ws_id: str, progress: Callable[[WsStatus], None] | None = None) -> WsStatus:
        """Incremental: (re)index changed/new files, drop rows of files that are gone."""
        st = self._status.setdefault(ws_id, WsStatus())
        ws = self._workspace(ws_id)
        if not ws or not Path(ws["path"]).is_dir():
            st.state, st.error = "error", "This folder is no longer available"
            return st
        st.state, st.error, st.failed, st.changed, st.removed = "indexing", None, [], 0, 0
        emb = self.embedder
        root = Path(ws["path"])
        files = list(iter_files(root))
        st.files_total, st.files_done = len(files), 0
        known = {r["path"]: r for r in self.db.query("SELECT path, mtime, size, embedder FROM rag_files "
                                                     "WHERE workspace_id=?", (ws_id,))}
        seen = set()
        for p in files:
            if self._cancel.is_set():
                st.state, st.current = "cancelled", None
                self._bump()
                return st
            key = str(p)
            seen.add(key)
            try:
                stat = p.stat()
            except OSError:
                st.files_done += 1
                continue
            row = known.get(key)
            if row and row["embedder"] == emb.name and row["size"] == stat.st_size and \
                    abs((row["mtime"] or 0) - stat.st_mtime) < 1e-3:
                st.files_done += 1
                continue
            st.current = p.name
            if progress:
                progress(st)
            self._index_file(ws_id, p, stat, emb, st)
            st.files_done += 1
            st.changed += 1
        gone = [k for k in known if k not in seen]
        for k in gone:
            self.db.execute("DELETE FROM rag_chunks WHERE path=?", (k,))
            self.db.execute("DELETE FROM rag_files WHERE path=?", (k,))
        st.removed = len(gone)
        st.state, st.current = "done", None
        st.last_indexed = datetime.now().isoformat(timespec="seconds")
        self._bump()
        if progress:
            progress(st)
        return st

    def _index_file(self, ws_id: str, p: Path, stat, emb, st: WsStatus) -> None:
        key = str(p)
        err, chunks = None, []
        if stat.st_size > MAX_FILE_BYTES:
            err = "larger than 50 MB"
        else:
            try:
                chunks = extract_chunks(p)
            except Exception as e:
                err = f"{e.__class__.__name__}: {e}"[:300]
        vecs = emb.embed([f"{p.stem}: {t}" for _, t in chunks]) if chunks else np.zeros((0, DIM), np.float32)
        with self.db.transaction() as con:
            con.execute("DELETE FROM rag_chunks WHERE path=?", (key,))
            con.executemany("INSERT INTO rag_chunks(path, workspace_id, ref, text, vec) VALUES (?,?,?,?,?)",
                            [(key, ws_id, ref, txt, np.asarray(v, np.float32).tobytes())
                             for (ref, txt), v in zip(chunks, vecs)])
            con.execute("INSERT OR REPLACE INTO rag_files(path, workspace_id, mtime, size, chunks, embedder, "
                        "indexed_at, error) VALUES (?,?,?,?,?,?,?,?)",
                        (key, ws_id, stat.st_mtime, stat.st_size, len(chunks), emb.name,
                         datetime.now().isoformat(timespec="seconds"), err))
        if err:
            st.failed.append(f"{p.name}: {err}")

    # ---- search ----------------------------------------------------------
    def _bump(self) -> None:
        self._version += 1
        self._cache.clear()

    def _matrix(self, ws_id: str) -> tuple[list[dict], np.ndarray]:
        hit = self._cache.get(ws_id)
        if hit and hit[0] == self._version:
            return hit[1], hit[2]
        rows = self.db.query("SELECT path, ref, text, vec FROM rag_chunks WHERE workspace_id=?", (ws_id,))
        meta = [{"path": r["path"], "ref": r["ref"], "text": r["text"]} for r in rows]
        mat = np.stack([np.frombuffer(r["vec"], dtype=np.float32) for r in rows]) if rows else \
            np.zeros((0, DIM), np.float32)
        self._cache[ws_id] = (self._version, meta, mat)
        return meta, mat

    def search(self, query: str, top_k: int = 5, ws_ids: Iterable[str] | None = None,
               allow: Callable[[str], bool] | None = None, under: str | None = None) -> list[dict]:
        ids = list(ws_ids) if ws_ids is not None else self.enabled_ids()
        q = self.embedder.embed_query(query)
        q = q / (np.linalg.norm(q) or 1.0)
        scored: list[tuple[float, dict]] = []
        under_n = os.path.normcase(str(Path(under))) if under else None
        for ws_id in ids:
            meta, mat = self._matrix(ws_id)
            if not len(meta):
                continue
            sims = mat @ q
            for i in np.argsort(-sims)[: max(top_k * 8, 40)]:
                m = meta[int(i)]
                if under_n and not os.path.normcase(m["path"]).startswith(under_n.rstrip("\\/") + os.sep) \
                        and os.path.normcase(m["path"]) != under_n:
                    continue
                if allow and not allow(m["path"]):
                    continue
                scored.append((float(sims[int(i)]), m))
        scored.sort(key=lambda x: -x[0])
        out, per_file = [], {}
        for score, m in scored:
            if per_file.get(m["path"], 0) >= 3:  # don't let one long file crowd out the rest
                continue
            per_file[m["path"]] = per_file.get(m["path"], 0) + 1
            snippet = re.sub(r"\s+", " ", m["text"]).strip()
            out.append({"path": m["path"], "file": Path(m["path"]).name, "ref": m["ref"],
                        "snippet": snippet[:SNIPPET_CHARS] + ("…" if len(snippet) > SNIPPET_CHARS else ""),
                        "score": round(score, 3)})
            if len(out) >= top_k:
                break
        return out

    # ---- status ----------------------------------------------------------
    def status(self) -> dict:
        enabled = set(self.enabled_ids())
        counts = {r["workspace_id"]: r for r in self.db.query(
            "SELECT workspace_id, COUNT(*) AS files, COALESCE(SUM(chunks),0) AS chunks, MAX(indexed_at) AS last "
            "FROM rag_files GROUP BY workspace_id")}
        out = {}
        for w in self.settings.workspaces():
            st = self._status.get(w["id"], WsStatus())
            c = counts.get(w["id"])
            out[w["id"]] = {"enabled": w["id"] in enabled, "state": st.state, "files_total": st.files_total,
                            "files_done": st.files_done, "current": st.current, "error": st.error,
                            "failed": st.failed[:20], "files": c["files"] if c else 0,
                            "chunks": c["chunks"] if c else 0,
                            "last_indexed": st.last_indexed or (c["last"] if c else None)}
        emb = self._embedder
        return {"embedder": emb.name if emb else None, "semantic": bool(emb and emb.semantic), "workspaces": out}


# module-level handle used by the semantic_search tool (set by the API container / self-test)
_INDEX: RagIndex | None = None


def set_index(ix: RagIndex | None) -> None:
    global _INDEX
    _INDEX = ix


def get_index() -> RagIndex | None:
    return _INDEX
