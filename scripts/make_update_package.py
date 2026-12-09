"""Build a signed Star Desk offline update package (SPEC §35.3).

    python scripts/make_update_package.py --keygen keys/stardesk-update        # once: .pem (keep secret) + .pub
    python scripts/make_update_package.py --installer release/StarDesk-2.4.1.msi --version 2.4.1 \
        --key keys/stardesk-update.pem --notes "Fixes …" --out StarDesk-2.4.1.sdupdate

Give the .pub text to the PCs by Group Policy (UpdatePublicKeys) or bundle it in resources/update_keys/.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from core import updates  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keygen", metavar="PREFIX", help="write PREFIX.pem (private) and PREFIX.pub (public)")
    ap.add_argument("--installer", type=Path)
    ap.add_argument("--version")
    ap.add_argument("--min-version", default="0.0.0")
    ap.add_argument("--key", type=Path, help="private key (.pem); without it the package is unsigned")
    ap.add_argument("--notes", default="")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    if a.keygen:
        pem, pub = updates.generate_keypair()
        Path(a.keygen).parent.mkdir(parents=True, exist_ok=True)
        Path(a.keygen + ".pem").write_text(pem, encoding="utf-8")
        Path(a.keygen + ".pub").write_text(pub + "\n", encoding="utf-8")
        print(f"Wrote {a.keygen}.pem (keep it secret) and {a.keygen}.pub:\n{pub}")
        return 0
    if not (a.installer and a.version):
        ap.error("--installer and --version are required")
    out = a.out or Path(f"StarDesk-{a.version}{updates.SUFFIX}")
    pem = a.key.read_text(encoding="utf-8") if a.key else None
    updates.build_package(a.installer, a.version, out, pem, a.notes, a.min_version)
    print(f"Wrote {out} ({'signed' if pem else 'UNSIGNED'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
