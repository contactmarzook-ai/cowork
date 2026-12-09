"""Offline update packages (SPEC §35.3): IT imports a signed ``.sdupdate`` file; nothing is ever downloaded.

A package is a zip with ``manifest.json``, ``manifest.sig`` (Ed25519 over the manifest bytes) and the installer.
Checks: only the expected names, product, version (newer, not below min_version), every file's SHA-256 and size,
and a signature by a trusted key (bundled ``resources/update_keys/*.pub`` + policy ``UpdatePublicKeys``) unless the
policy allows checksum-only packages.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import shutil
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.errors import Conflict, ValidationFailed
from core.paths import IS_WINDOWS, data_dir, resources_dir

log = logging.getLogger(__name__)

PRODUCT = "Star Desk"
SUFFIX = ".sdupdate"
MAX_PACKAGE = 2 * 1024 ** 3
INSTALLER_EXT = (".exe", ".msi")


class UpdateRejected(ValidationFailed):
    code = "UPDATE_REJECTED"


def parse_version(v: str) -> tuple[int, ...]:
    try:
        parts = tuple(int(x) for x in str(v).strip().lstrip("v").split("."))
    except ValueError:
        raise UpdateRejected(f"'{v}' is not a version number") from None
    if not parts or len(parts) > 4:
        raise UpdateRejected(f"'{v}' is not a version number")
    return parts + (0,) * (3 - len(parts)) if len(parts) < 3 else parts


# ---------------------------------------------------------------------------
# keys
# ---------------------------------------------------------------------------
def generate_keypair() -> tuple[str, str]:
    """(private PEM, public base64) — the private key stays with IT."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    k = Ed25519PrivateKey.generate()
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return pem, base64.b64encode(pub).decode()


def sign(manifest: bytes, private_pem: str) -> bytes:
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(private_pem.encode(), password=None)
    return base64.b64encode(key.sign(manifest))  # type: ignore[union-attr]


def trusted_keys(settings: Any) -> list[str]:
    keys: list[str] = []
    folder = resources_dir() / "update_keys"
    if folder.is_dir():
        keys += [p.read_text(encoding="utf-8").strip() for p in sorted(folder.glob("*.pub"))]
    keys += [str(k).strip() for k in (settings.get("updates.public_keys") or [])]
    return [k for k in keys if k]


def _verify_sig(manifest: bytes, sig_b64: bytes, keys: list[str]) -> str | None:
    """The fingerprint of the key that signed it, or None."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        sig = base64.b64decode(sig_b64.strip(), validate=True)
    except ValueError:
        return None
    for k in keys:
        try:
            raw = base64.b64decode(k, validate=True)
            Ed25519PublicKey.from_public_bytes(raw).verify(sig, manifest)
            return hashlib.sha256(raw).hexdigest()[:16]
        except (InvalidSignature, ValueError):
            continue
    return None


# ---------------------------------------------------------------------------
# building (scripts/make_update_package.py and tests)
# ---------------------------------------------------------------------------
def build_package(installer: Path, version: str, out: Path, private_pem: str | None, notes: str = "",
                  min_version: str = "0.0.0") -> Path:
    installer = Path(installer)
    if installer.suffix.lower() not in INSTALLER_EXT:
        raise ValidationFailed("The installer must be an .exe or .msi")
    parse_version(version)
    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    from security.backup import now_iso

    manifest = {"product": PRODUCT, "version": version, "min_version": min_version, "created": now_iso(),
                "notes": notes, "installer": installer.name,
                "files": [{"name": installer.name, "sha256": digest, "size": installer.stat().st_size}]}
    mbytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
    out = Path(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", mbytes)
        if private_pem:
            z.writestr("manifest.sig", sign(mbytes, private_pem))
        z.write(installer, installer.name)
    return out


# ---------------------------------------------------------------------------
# checking
# ---------------------------------------------------------------------------
@dataclass
class Checked:
    manifest: dict
    signed_by: str | None
    path: Path

    def public(self) -> dict:
        m = self.manifest
        return {"version": m["version"], "notes": m.get("notes", ""), "created": m.get("created"),
                "installer": m["installer"], "signed": self.signed_by is not None, "signed_by": self.signed_by,
                "path": str(self.path), "size": sum(f["size"] for f in m["files"])}


def check(path: Path, settings: Any, current_version: str) -> Checked:
    path = Path(path)
    if not path.is_file():
        raise UpdateRejected(f"No such file: {path}")
    if path.stat().st_size > MAX_PACKAGE:
        raise UpdateRejected("The package is larger than 2 GB")
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise UpdateRejected("This is not a Star Desk update package (not a zip file)") from None
    with z:
        names = z.namelist()
        if "manifest.json" not in names:
            raise UpdateRejected("The package has no manifest.json")
        mbytes = z.read("manifest.json")
        try:
            m = json.loads(mbytes)
        except ValueError:
            raise UpdateRejected("manifest.json is not valid JSON") from None
        if not isinstance(m, dict) or m.get("product") != PRODUCT:
            raise UpdateRejected("The package is not for Star Desk")
        files = m.get("files")
        inst = m.get("installer")
        if not isinstance(files, list) or not files or not isinstance(inst, str):
            raise UpdateRejected("manifest.json lists no files")
        listed = {f.get("name") for f in files if isinstance(f, dict)}
        allowed = listed | {"manifest.json", "manifest.sig"}
        for n in names:
            if n not in allowed or "/" in n or "\\" in n or n.startswith(".") or ".." in n:
                raise UpdateRejected(f"Unexpected file in the package: {n}")
        if inst not in listed or Path(inst).suffix.lower() not in INSTALLER_EXT:
            raise UpdateRejected("The package has no .exe or .msi installer")
        new, cur = parse_version(m.get("version", "")), parse_version(current_version)
        if new <= cur:
            raise UpdateRejected(f"Version {m['version']} is not newer than the installed {current_version}")
        if cur < parse_version(m.get("min_version") or "0.0.0"):
            raise UpdateRejected(f"This update needs version {m['min_version']} or later installed first")
        for f in files:
            name = f.get("name")
            if name not in names:
                raise UpdateRejected(f"{name} is listed but missing")
            h = hashlib.sha256()
            size = 0
            with z.open(name) as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
                    size += len(chunk)
            if h.hexdigest() != f.get("sha256") or size != f.get("size"):
                raise UpdateRejected(f"{name} does not match its checksum: the package was changed or damaged")
        signed_by = None
        if "manifest.sig" in names:
            signed_by = _verify_sig(mbytes, z.read("manifest.sig"), trusted_keys(settings))
            if signed_by is None:
                raise UpdateRejected("The signature is not from a trusted key")
        elif not settings.get("updates.allow_unsigned", False):
            raise UpdateRejected("The package is not signed. Your organisation must sign update packages "
                                 "(or allow unsigned packages by policy in a test lab).")
    return Checked(m, signed_by, path)


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------
def store_dir() -> Path:
    d = data_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def import_package(path: Path, settings: Any, current_version: str) -> dict:
    c = check(path, settings, current_version)
    dest = store_dir() / f"StarDesk-{c.manifest['version']}{SUFFIX}"
    if Path(path).resolve() != dest.resolve():
        shutil.copyfile(path, dest)
    c.path = dest
    return c.public()


def listing(settings: Any, current_version: str) -> dict:
    imported, offered, problems = [], [], []
    for p in sorted(store_dir().glob(f"*{SUFFIX}")):
        try:
            imported.append(check(p, settings, current_version).public())
        except UpdateRejected as e:
            if "not newer" in e.message:
                p.unlink(missing_ok=True)  # already installed: tidy up
            else:
                problems.append({"path": str(p), "error": e.message})
    folder = settings.get("updates.folder")
    if folder:
        try:
            for p in sorted(Path(folder).glob(f"*{SUFFIX}")):
                try:
                    offered.append(check(p, settings, current_version).public())
                except UpdateRejected as e:
                    if "not newer" not in e.message:
                        problems.append({"path": str(p), "error": e.message})
        except OSError as e:
            problems.append({"path": folder, "error": f"The update folder cannot be read: {e}"})
    best = max(imported + offered, key=lambda x: parse_version(x["version"]), default=None)
    return {"current": current_version, "folder": folder, "imported": imported, "offered": offered,
            "problems": problems, "available": best}


def install_command(installer: Path) -> list[str]:
    if installer.suffix.lower() == ".msi":
        return ["msiexec", "/i", str(installer), "/qn", "/norestart"]
    return [str(installer), "/S"]


def install(version: str, settings: Any, current_version: str, *, launch: bool = True) -> dict:
    pkg = store_dir() / f"StarDesk-{version}{SUFFIX}"
    if not pkg.exists():
        folder = settings.get("updates.folder")
        cand = Path(folder) / pkg.name if folder else None
        if cand and cand.exists():
            pkg = Path(import_package(cand, settings, current_version)["path"])
        else:
            raise UpdateRejected(f"No imported package for version {version}")
    c = check(pkg, settings, current_version)  # check again right before running anything
    if not IS_WINDOWS and launch:
        raise Conflict("Updates can be installed only on Windows")
    work = store_dir() / f"install-{c.manifest['version']}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    with zipfile.ZipFile(pkg) as z:
        target = work / c.manifest["installer"]
        with z.open(c.manifest["installer"]) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
    want = next(f["sha256"] for f in c.manifest["files"] if f["name"] == c.manifest["installer"])
    if hashlib.sha256(target.read_bytes()).hexdigest() != want:
        raise UpdateRejected("The installer changed while it was unpacked")
    cmd = install_command(target)
    if launch:  # pragma: no cover - windows only
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: survives our exit
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    log.info("update %s: %s", c.manifest["version"], cmd)
    return {"version": c.manifest["version"], "command": cmd, "launched": launch}
