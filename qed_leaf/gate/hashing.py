"""Content addressing for profiles, sources, artifacts and evidence.

Everything the Gate signs or compares is reduced to SHA-256 over canonical
JSON (sorted keys, no whitespace) or over raw file bytes. Directory digests
are Merkle-style: a canonical JSON object mapping relative POSIX paths to
file digests, then hashed again.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

# Every build file Lean can *load* from a dependency tree. Lean 4.33's module system writes, besides
# `.olean`, the `.olean.private` / `.olean.server` variants and `.ir` compiled code that `import` and the
# interpreter read; a digest that skipped them would let those be altered undetected. Lake bookkeeping
# (`*.hash`, `*.trace`, `.ir.sig`) is never loaded by Lean and is excluded.
DEPENDENCY_ARTIFACT_SUFFIXES = (".olean", ".olean.private", ".olean.server", ".ilean", ".ir")


def is_dependency_artifact(rel: str) -> bool:
    return rel.endswith(DEPENDENCY_ARTIFACT_SUFFIXES)


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest_json(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            block = stream.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def digest_tree(root: Path, include: "callable | None" = None) -> tuple[str, dict[str, str]]:
    """Digest every regular file under ``root`` (symlinks are refused).

    Returns ``(tree_digest, {relative_posix_path: file_digest})``. ``include``
    may filter relative paths; by default every file is included.
    """
    root = root.resolve()
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink refused in digested tree: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if include is not None and not include(relative):
            continue
        files[relative] = digest_file(path)
    return digest_json(files), files
