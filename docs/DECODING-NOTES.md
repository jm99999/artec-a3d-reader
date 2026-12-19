# How the format was worked out

Notes from the session that produced [FORMAT.md](../FORMAT.md), written so that someone with a project this
reader doesn't handle (another Artec Studio version, another scanner) can repeat the steps. Like everything in
this repository they were written by an AI coding agent. They describe one project: Artec Studio 16, a Leo
import, 24 scans, about 11,000 frames, 19 GB.

The work took one evening with a coding agent that could run commands on a Linux machine holding a copy of the
project. No Artec software was involved after the project was saved.

## Layer by layer

**1. The container.** `NAME.a3d` is 44 bytes and only points at `data/`. Inside `data/` the file names
(`CURRENT`, `MANIFEST-nnnnnn`, `OPTIONS-nnnnnn`, `*.sst`, `LOG`) are those of a RocksDB database, and the
`OPTIONS` file states the RocksDB version (6.19.3) and the column families. Any RocksDB binding can then open
it read-only. The command-line tools that ship with RocksDB (`ldb list_column_families`, `ldb scan`,
`sst_dump`) are an alternative if no binding is at hand.

The first copy of the project would not open: `CURRENT` named a `MANIFEST` file that wasn't there. The folder
had been copied in Windows Explorer while Artec Studio still had the project open, and the files it held open
were skipped without an error. A zip made after closing Artec Studio was complete.

**2. The keys.** Listing keys showed three kinds in the default column family: `projectDesc.aspj`, `{GUID}`
and `{GUID}.res`. The `attrs` and `header` column families repeat the same keys with `:attrs` and `:header`
appended. (`python -m a3d keys PROJECT` now prints them.)

**3. Value wrapping.** Most values start with the ASCII letters `PHOB` followed by 13 more bytes, and what
comes after often starts with `28 B5 2F FD`, the magic number of a zstd frame. Reading the 13 bytes as
`u32, u64, u8` gave a small flag and a number that matched the decompressed length, which settled the header.
A one-shot `decompress()` failed with "could not determine content size" because the frames don't record it;
a streaming decompressor works. Values with flag 3 are high-entropy and never decompress: they are the HD
raw data, and they stayed closed.

**4. Protobuf without a schema.** Decompressed objects parse cleanly as protobuf wire format: field
numbers are small, lengths add up, and nested messages parse again. That is the whole test; there is no
schema. `protoc --decode_raw` or the `blackboxprotobuf` Python package will show the structure, and
`python -m a3d raw PROJECT KEY` does the same with this reader's own parser. Strings such as "Artec phobos
project", "Artec Studio 16" and "Import Leo project" identify which object is which.

**5. The scene tree.** One object is far bigger than the rest and holds tens of thousands of repeated
field-1 entries. Each entry carries two small integers and a 16-byte node id. Grouping the entries by that
integer pair showed that each pair is one kind of property: one pair holds readable names ("Leo 1.1"), one
holds a type number that matches the type table in `projectDesc.aspj`, and one occurs once per frame. Names
are not protobuf strings but a length-prefixed layout inside a bytes field, found by searching for the
visible text and looking at the bytes in front of it.

**6. Frame poses.** Each per-frame entry contains 128 bytes that read as 16 doubles forming a 4x4 matrix with
`0 0 0 1` in the last row, always right after the same nine bytes. The resource attributes hold another pose
(a 3x4 float matrix in attrs field 13), and that one was tried first. It was wrong: frames placed with it
don't line up. Frames placed with the 4x4 matrix from the scene tree agree with their neighbours to 2 to 4 mm,
which is how the right one was confirmed.

**7. Which resource belongs to which frame.** The per-frame entry also holds a list of typed references,
each with a 16-byte GUID. The first version of the parser read only the first reference of each frame and
got no geometry at all, because the first one is not always the geometry. Reading the whole list and looking
each GUID up in the "Import Leo project" object gives the `{GUID}.res` key. The types were named by what the
resources turned out to contain: a blob that parses as vertices and triangles, a file starting with `BM`
(a BMP photo), one starting with `DDS `, a protobuf list of 2D points, and the encrypted flag-3 values.
The GUID bytes are in Windows order, so `uuid.UUID(bytes_le=...)` is needed to match the text keys.

**8. Geometry.** The attrs of a geometry resource give its vertex and triangle counts in plain protobuf
fields. With the counts known, the body's layout follows from its length: 13 bytes per vertex (a flag byte
and three floats) and 13 per triangle (a flag byte and three 32-bit indices). The only puzzle was the count
in front of each list, a variable-length number that is not a protobuf varint. Its three forms were worked
out by comparing the leading bytes with the known counts across many frames, then checked on all of them.

**9. Sanity checks on the result.** Three checks were made before trusting any mesh:

- *Scale and units.* Vertex z values are a few hundred to a thousand, which fits millimetres at Leo working
  distance, and the object's known dimensions come out right.
- *Handedness.* A frame's vertices, projected with x to the right and y down, match that frame's own photo,
  and every frame matrix has determinant +1. So nothing is mirrored. A mirrored reconstruction looks
  plausible in a render, so this check is worth doing explicitly.
- *Up.* Floor points fit a plane whose normal is within a few degrees of +Z in scan coordinates.

## Things that went wrong along the way

- Trusting the device pose in the attrs instead of the scene-tree matrix (step 6).
- Parsing only the first typed reference (step 7).
- Fitting the floor with an unconstrained plane search, which sometimes picked a wall. Restricting the search
  to near-horizontal planes fixed it.
- One session's floor was split across pieces that the scanner had only roughly aligned. Registering the
  pieces to each other first made the floor one plane.

## What is still open

See the last section of FORMAT.md. The most useful missing piece is the texture camera calibration, which
would allow coloured meshes. The (1,7), (2,2) and (2,5) properties, the type-10 channel and anything about
fused models, measurements and CAD objects are untouched.

## If you have a different version

Start with `python -m a3d keys` and `python -m a3d raw PROJECT projectDesc.aspj`. If those work, the container
and the wrapping are unchanged and the differences are inside the scene object. Steps 5 to 8 above are then
the path: find the per-frame entries, find the matrix by looking for 16 doubles with `0 0 0 1` at the end,
find the references by their 16-byte GUIDs, and confirm geometry by matching counts against attrs. Write down
what you find in FORMAT.md with the version it applies to.
