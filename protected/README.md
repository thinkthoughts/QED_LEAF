# Protected store

Everything in this directory is outside the candidate workspace and is
read-only to candidate builds:

- `index.json` — the profile ids and digests that are in force.
- `profiles/` — pinned assurance profiles (never edited in place; `qed-leaf profile pin` writes a new version).
- `specs/<name>/` — protected specifications: the trusted `lakefile.toml`, the pinned `lean-toolchain`, and the protected modules whose statements are the release targets.
- `policy/` — reviewer decisions (added in later milestones).

Edits here are governance actions, not candidate submissions. The Gate verifies the digest of every profile against `index.json` and the digest of every spec tree against the profile before it runs anything.
