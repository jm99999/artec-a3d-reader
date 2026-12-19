# artec-a3d-reader

Read **Artec Studio project files** (a `NAME.a3d` file plus its `data/` folder) from an **Artec Leo** 3D scanner
without Artec Studio. List the scans, pull out every frame's mesh and pose, export point clouds and meshes,
extract the scanner's colour photos, and line up and mesh the scans with open-source tools. It also documents
the project file format ([FORMAT.md](FORMAT.md)), which as far as I can tell isn't published anywhere.

## Read this first

This is a **one-off project, published as a starting point**. I had one Artec Leo project that I needed to work
on away from the lab PC that runs Artec Studio. This is what got me from that project to usable meshes. I'm
putting it up so the next person doesn't start from nothing.

- **AI coding agents wrote it.** The code and every document here, this one included, were written by Claude
  (Anthropic's coding agent) working with me on my own scan data. Nobody has reviewed it line by line.
- **It has been run on exactly one project**: Artec Studio 16, a Leo import, 24 scans, about 11,000 frames,
  19 GB. Another Artec Studio version, another scanner, or a project holding things mine didn't (fused models,
  measurements) may not open, or may open wrongly.
- **Expect bugs.** It will probably not run cleanly on your machine and your data the first time. It should
  be close enough that a coding agent can fix what breaks in your setting. [AGENTS.md](AGENTS.md) is written
  for that agent: point your coding harness at this repository and at your project folder, and let it work
  through the errors.
- **Check the result before you rely on it.** Render a scan and look at it. A measurement taken from a mesh
  that came out of this code is only as good as that check.
- **No support.** Issues and pull requests are welcome, but I may not be able to act on them. Fork it freely
  under the licence below.

It is not affiliated with, endorsed by or supported by Artec 3D. "Artec", "Artec Leo" and "Artec Studio" are
trademarks of their owner and are used here only to say what the files are.

## What's here

| | |
|---|---|
| `a3d/` | the Python package: reader, command line, quick-look renderer |
| `examples/register_scans.py` | lines up the pieces and sessions of a scan with Open3D |
| `examples/mesh_sessions.py` | builds dense point clouds and Poisson meshes from them |
| [FORMAT.md](FORMAT.md) | the project file format as decoded so far, with what is verified and what is a guess |
| [docs/DECODING-NOTES.md](docs/DECODING-NOTES.md) | how the format was worked out, and how to do the same for a project this doesn't read |
| [AGENTS.md](AGENTS.md) | instructions for an AI coding agent (any harness) |
| [SKILL.md](SKILL.md) | the same guidance in Claude Code skill format |
| `tests/` | checks of the binary parsers against hand-built data |

## Getting the project off the scanner PC

1. In Artec Studio, save the project, then **close Artec Studio**.
2. Copy the whole project folder (`Documents\Artec Studio Projects\NAME`, holding `NAME.a3d` and `data\`), or
   zip it. A copy made while Artec Studio has the project open misses files, and the reader will tell you so.
3. Leo projects are big, about 1 GB per minute of scanning. Bring a large USB drive or SD card.

## Install

```
python3 -m venv venv
venv/bin/pip install .                 # the reader: rocksdict, zstandard, numpy
venv/bin/pip install ".[mesh]"         # plus open3d, scipy, matplotlib for the examples
```

Or skip the install and run from this folder with the packages in `requirements.txt`.

## Command line

```
python -m a3d info     PROJECT                       # application, groups, scan count
python -m a3d scans    PROJECT                       # each scan: frames, geometry frames, colour frames
python -m a3d export   PROJECT --prefix "Leo 1." -o leo1.ply --frame-step 4 --vertex-step 4
python -m a3d export   PROJECT --scan "Leo 1.1" -o leo11_mesh.ply --mesh     # raw frame meshes (large)
python -m a3d textures PROJECT --scan "Leo 1.1" -o photos/ --step 10        # 1936x1216 BMP photos + poses.json
```

`PROJECT` can be the project folder, the `.a3d` file, or the `data/` folder. Everything is opened read-only.
After `pip install .` the same commands are available as `a3d info PROJECT` and so on.

## Python

```python
from a3d import open_project
prj = open_project("myproject")
for scan in prj.scans():
    print(scan.name, len(scan.frames))
scan = prj.scan("Leo 1.1")
frame = scan.frames[0]
verts, tris = prj.frame_mesh(frame, world=True)   # mm, in the scan's coordinate system
photo_bmp = prj.frame_texture(frame)              # bytes of a BMP file, or None
```

## From scans to a mesh

An Artec Leo splits each scanning session into pieces ("Leo 1.1", "Leo 1.2", ...) whenever you pause or it
loses tracking. The pieces sit roughly in place but not exactly. The pipeline I used:

```
python examples/register_scans.py PROJECT reg/ --reference "Leo 1"   # pieces -> sessions -> reference session
python examples/mesh_sessions.py  PROJECT reg/ meshes/ --voxel 1.5   # dense clouds + Poisson meshes
```

`register_scans.py` aligns other sessions onto the reference using the object with the floor removed, so you can
scan an object in several states (a stand up and down, a lid open and shut) and get all of them in one
coordinate system. Registration residuals were around 2 mm on a motorcycle.

Coordinates are millimetres. Leo scan coordinates are roughly gravity-aligned with +Z up. The reconstruction
has been checked against the scanner's own photos: it is not mirrored.

## When it doesn't work on your project

That is the expected case for anything but an Artec Studio 16 Leo project. Two commands show what is actually
in the database, which is where I would start:

```
python -m a3d keys PROJECT --limit 50              # keys in the main column family
python -m a3d raw  PROJECT projectDesc.aspj        # how a value is wrapped, and a schema-less protobuf dump
python -m a3d raw  PROJECT "{GUID}" --depth 4      # any object from the key list
```

[docs/DECODING-NOTES.md](docs/DECODING-NOTES.md) describes how each part of the format was found and checked, so
the same steps can be repeated on a different version. If you get further, please update FORMAT.md and send it
back, or publish your fork.

## Limits

- **HD raw data** (Leo "HD mode") is encrypted, and only Artec's HD reconstruction can use it. This code does
  not try to decrypt it. The standard frames, which are always recorded alongside, are what it reads.
- Fused models made in Artec Studio, measurements and CAD objects aren't decoded. My project had none.
- The photos come out, but the camera calibration that maps them onto the geometry hasn't been found, so there
  is no coloured mesh.
- Everything comes from one project made with one version. See FORMAT.md for what was checked and what is a guess.

## Privacy

A project file can hold more than geometry: the names you gave things, the photos the scanner took of the
room, and details of the scanner and the account it was registered to. Look before you share a project, a key
listing or a `raw` dump in a public issue.

## How the format was worked out

By looking at the files of a project I made, with ordinary tools: the database is RocksDB, the values are
zstd-compressed, and almost everything inside is protobuf. No Artec software was disassembled or decompiled,
and the encrypted HD data was left alone. The purpose is interoperability: getting at my own scan data on my
own computer.

## Licence

Copyright (C) 2026 ArtecScanReader contributors.

This program is free software: you can redistribute it and/or modify it under the terms of the GNU General
Public License as published by the Free Software Foundation, either version 3 of the License, or (at your
option) any later version. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
[LICENSE](LICENSE) for the full text.
