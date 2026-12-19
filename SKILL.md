---
name: artec-a3d-reader
description: Read Artec Studio project files (NAME.a3d + data/ RocksDB) without Artec Studio. List scans, extract Artec Leo frame meshes, frame poses and colour photos, export PLY, register scan pieces and sessions, and build meshes with Open3D. Use when someone has an Artec Studio project folder, an .a3d file, or Leo scans they want to process, measure, mesh or export outside Artec Studio, or asks why such a project won't open. Tested on one Artec Studio 16 Leo project; other versions and scanners will need debugging.
---

# Artec project reader

The library lives next to this file: the `a3d/` package, `examples/`, `FORMAT.md` (the format notes) and
`docs/DECODING-NOTES.md` (how the format was worked out). To use this as a Claude Code skill, put this whole
repository at `~/.claude/skills/artec-a3d-reader/`.

**AGENTS.md is the full guide. Read it first.** It covers what to assume about this code (written by an AI
agent, run on one project, expect to fix things), the workflow, what to do when the reader fails on a project,
and the rules for changes. The short version:

## Set up

```
python3 -m venv venv && venv/bin/pip install rocksdict zstandard numpy open3d scipy matplotlib
```

Run commands from this folder so `import a3d` resolves (or `pip install .`).

## Workflow

1. Work on a copy of the project. A missing `MANIFEST` means it was copied while Artec Studio was open.
2. Survey: `python -m a3d info PROJECT` and `python -m a3d scans PROJECT`.
3. Export a subsampled cloud, render it, look at it.
4. Register: `examples/register_scans.py PROJECT OUT --reference "<largest session>"`.
5. Mesh: `examples/mesh_sessions.py PROJECT OUT_REG OUT_MESH --voxel 1.5 --depth 11`.
6. Pick a floor plane and an object axis for a design frame; export in millimetres and say which frame.

If a step fails, use `python -m a3d keys` and `python -m a3d raw` to see what the database holds, and follow
"When the reader fails on a project" in AGENTS.md.

## Pitfalls

- Units are millimetres. Frame matrices are 4x4 row-major doubles (frame to scan).
- PHOB flag 3 values (HD raw data) are encrypted. Leave them alone.
- Pieces of one session are only roughly aligned by the scanner. Always register them before fusing.
- When an object was scanned in several states, moved parts show up as differences after alignment. Rigid
  parts (stands, levers, lids) can be segmented in one state and moved to the others by solving the rigid
  motion between their two scans, which also gives the pivot axis.
- The scanner photos are complete BMP files. Projecting them onto the geometry needs a camera calibration
  that hasn't been decoded. They can still feed a photogrammetry tool, which solves its own poses.
- Project files can hold account names, e-mail addresses and scanner details. Don't paste dumps publicly.
