# Instructions for AI coding agents

You are probably here because someone has an Artec Studio project (a folder with `NAME.a3d` and `data/`, usually
from an Artec Leo) and wants its scans out without Artec Studio. This repository is a working starting point for
that, not a finished product. Read this file, then `README.md`, then `FORMAT.md` before changing the reader.

## What to assume about this code

- It was written by an AI coding agent and run against **one** project: Artec Studio 16, Leo import, 24 scans,
  about 11,000 frames. Treat every claim in FORMAT.md as "true for that project".
- It will likely fail somewhere on a different project or machine. That is expected. Your job is to find out
  why and fix it for your user's setting, not to conclude the approach is wrong.
- Nothing here has had human code review. Read a function before you trust it.

## Set up

```
python3 -m venv venv && venv/bin/pip install ".[mesh]"     # or: pip install rocksdict zstandard numpy open3d scipy matplotlib
venv/bin/python tests/test_parsers.py                      # parsers against hand-built data; needs no project
```

`rocksdict` ships wheels for common platforms. If it has none for yours, any RocksDB binding that can open a
database read-only with column families `default`, `attrs` and `header` will do; only `Project.__init__` and the
three raw-access methods touch it.

## Workflow that worked

1. **Work on a copy.** The reader opens the database read-only, but copy the project off removable media first.
   If `open_project` reports a missing `MANIFEST`, the copy was made while Artec Studio had the project open.
   Ask for a new copy made with Artec Studio closed, or a zip made after closing it.
2. **Survey:** `python -m a3d info PROJECT`, then `python -m a3d scans PROJECT`. Scans named "Leo N.k" are
   pieces of session N. Each also appears as a "Raw data scan" (encrypted HD data; ignore it).
3. **Look before you trust.** Export a subsampled cloud (`export --frame-step 4 --vertex-step 4`), render it
   (`a3d.render.shaded_view`, or any viewer) and look at the picture. Tell the user what you saw.
4. **Register:** `examples/register_scans.py PROJECT OUT --reference "<largest session>"`. It registers the
   pieces within a session, then each other session onto the reference using the object without the floor.
   Report the fitness and rmse it prints. For a Leo, rmse about 2 mm and fitness above 0.7 were good.
5. **Mesh:** `examples/mesh_sessions.py PROJECT OUT_REG OUT_MESH --voxel 1.5 --depth 11` gives dense oriented
   clouds and Poisson meshes per session, in the reference session's coordinates.
6. **Design frame:** for CAD, pick a floor plane (RANSAC restricted to near-horizontal planes, since Leo +Z is
   roughly up) and an object-aligned axis, and export in millimetres. Say which frame you used.

## When the reader fails on a project

Work from the outside in. Each step has a command.

1. Does the database open? `python -m a3d keys PROJECT --limit 20`. If not, check for the incomplete-copy case,
   then check the RocksDB version in `data/OPTIONS-*` and the column family names.
2. Is the wrapping the same? `python -m a3d raw PROJECT projectDesc.aspj`. Expect "Artec phobos project" in the
   dump. A different magic or flag value means the 17-byte header changed.
3. Is the scene object found? `Project._scene_object()` looks for an object with many field-1 entries and an
   "Artec Studio" string in field 8. If the application string differs, that test is the first thing to relax.
4. Are frames found, with matrices and references? Print `prj.scans()` and one frame's `matrix` and `refs`.
   The matrix is located by a byte marker and the references by a fixed record layout; both are the most
   likely things to have moved in another version.
5. Does geometry decode? `parse_geometry` raises if the counts overrun the blob. Compare its counts with the
   resource's attrs (fields 2 and 3), which is how the count encoding was established.

`docs/DECODING-NOTES.md` explains how each of these was worked out and which checks proved it. Use the same
checks on anything new you decode:

- counts read from a blob must equal the counts stored in its attrs;
- consecutive frames placed with their matrices must agree to a few millimetres;
- a frame's geometry projected into its own photo must match the photo (this is the handedness check);
- floor points must come out as a plane, with the normal close to +Z for a Leo.

## Rules for changes

- Keep `FORMAT.md` true. When you learn something, write it there, and say whether it was verified and on
  what. Mark guesses as guesses.
- Do not try to decrypt PHOB flag 3 values (HD raw data).
- Units are millimetres. Frame matrices are 4x4 row-major doubles, frame to scan. Don't mirror anything
  without redoing the photo check.
- Pieces of one session are only roughly aligned by the scanner. Register before fusing.
- Dense meshing of 10,000 frames takes minutes and several GB of RAM. Tell the user before starting it.
- Project files can contain personal details: account names and e-mail addresses, scanner details, photos of
  the room. Don't paste raw dumps or photos into issues, commits or logs.
- Add a test in `tests/` for any parser you change. The tests build their data by hand from FORMAT.md, so they
  also document the layout.

## Licence

GPL-3.0-or-later. Keep the SPDX header on source files, and keep changes you publish under the same licence.
