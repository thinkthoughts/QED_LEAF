"""The worker's dependency-digest stat cache (red team r23, fast path).

The cache may only return a stored digest while every file's path, size, mtime, inode and ctime are
unchanged. Size and mtime can be restored by whoever overwrote a file; on POSIX the ctime cannot, so a
same-size overwrite with a restored mtime still re-hashes there. On Windows ``st_ctime`` is the creation
time, which is why the release Gate never uses this cache (``gate.manifest.resolve_dependency`` hashes
the whole tree every run).
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from qed_leaf.worker import dependency_digest


def _tree(tmp: Path) -> Path:
    root = tmp / "dep" / ".lake" / "build" / "lib" / "lean"
    root.mkdir(parents=True)
    (root / "Dep.olean").write_bytes(b"a" * 4096)
    (root / "Dep.ilean").write_bytes(b"{}")
    (root / "Dep.olean.hash").write_text("bookkeeping, not part of the digest", encoding="utf-8")
    return root


class DependencyDigestCacheTests(unittest.TestCase):
    def test_second_call_hits_the_cache_with_the_same_digest(self):
        with tempfile.TemporaryDirectory() as t:
            root, cache = _tree(Path(t)), Path(t) / "cache"
            d1, n1, how1 = dependency_digest(root, cache)
            d2, n2, how2 = dependency_digest(root, cache)
        self.assertEqual((how1, how2), ("hashed", "stat-cache"))
        self.assertEqual((d1, n1), (d2, n2))
        self.assertEqual(n1, 2)

    def test_a_changed_size_or_mtime_re_hashes(self):
        with tempfile.TemporaryDirectory() as t:
            root, cache = _tree(Path(t)), Path(t) / "cache"
            d1, _, _ = dependency_digest(root, cache)
            (root / "Dep.olean").write_bytes(b"a" * 4097)
            d2, _, how2 = dependency_digest(root, cache)
            self.assertEqual(how2, "hashed")
            self.assertNotEqual(d1, d2)
            st = (root / "Dep.olean").stat()
            os.utime(root / "Dep.olean", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
            d3, _, how3 = dependency_digest(root, cache)
            self.assertEqual(how3, "hashed")
            self.assertEqual(d2, d3)      # same bytes: same digest, only the cache key moved

    def test_no_cache_dir_always_hashes(self):
        with tempfile.TemporaryDirectory() as t:
            root = _tree(Path(t))
            _, _, how1 = dependency_digest(root, None)
            _, _, how2 = dependency_digest(root, None)
        self.assertEqual((how1, how2), ("hashed", "hashed"))

    @unittest.skipUnless(os.name == "posix", "on Windows st_ctime is the creation time; the cache is advisory there")
    def test_same_size_overwrite_with_restored_mtime_re_hashes_on_posix(self):
        # the forger's best case: identical size, mtime put back — the kernel-maintained ctime still moves
        with tempfile.TemporaryDirectory() as t:
            root, cache = _tree(Path(t)), Path(t) / "cache"
            d1, _, _ = dependency_digest(root, cache)
            olean = root / "Dep.olean"
            st = olean.stat()
            olean.write_bytes(b"b" * 4096)
            os.utime(olean, ns=(st.st_atime_ns, st.st_mtime_ns))
            d2, _, how2 = dependency_digest(root, cache)
        self.assertEqual(how2, "hashed")
        self.assertNotEqual(d1, d2)


if __name__ == "__main__":
    unittest.main()
