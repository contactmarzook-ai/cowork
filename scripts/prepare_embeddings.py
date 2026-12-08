"""Build-time helper: download the offline embedding model and make it installer-friendly (SPEC §21.2).

The Hugging Face cache stores files as symlinks (snapshots/<rev>/x -> ../../blobs/<sha>), which electron-builder's
7-Zip cannot pack. This replaces every symlink with a real copy and drops the then-unused blobs/ folders, keeping
the snapshots/refs layout that fastembed's offline loader (local_files_only=True) expects.

  python scripts/prepare_embeddings.py <dest_dir> [model_name]
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path


def flatten(root: Path) -> int:
    n = 0
    for p in sorted(root.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        if p.is_symlink():
            target = p.resolve()
            p.unlink()
            if target.is_dir():
                shutil.copytree(target, p)
            else:
                shutil.copy2(target, p)
            n += 1
    for blobs in root.rglob("blobs"):
        if blobs.is_dir():
            shutil.rmtree(blobs)
    return n


def main() -> int:
    dest = Path(sys.argv[1]).resolve()
    model = sys.argv[2] if len(sys.argv) > 2 else "BAAI/bge-small-en-v1.5"
    dest.mkdir(parents=True, exist_ok=True)
    if not any(dest.rglob("*.onnx")):
        from fastembed import TextEmbedding

        TextEmbedding(model, cache_dir=str(dest))
    n = flatten(dest)
    onnx = [p for p in dest.rglob("*.onnx") if p.is_file() and not p.is_symlink()]
    if not onnx or onnx[0].stat().st_size < 1_000_000:
        print(f"embedding model missing or empty in {dest}", file=sys.stderr)
        return 1
    # prove the flattened copy still loads offline
    from fastembed import TextEmbedding

    TextEmbedding(model, cache_dir=str(dest), local_files_only=True)
    print(f"embedding model ready: {onnx[0]} ({onnx[0].stat().st_size / 1e6:.1f} MB, {n} symlink(s) replaced)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
