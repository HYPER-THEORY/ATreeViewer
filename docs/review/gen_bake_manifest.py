"""Write docs/review/bake_manifest.md: the in-tree fingerprint record for the four v4 bakes.

Why this file exists (round 4, S4-E1 goal 5).  The bake claims in the review docs rest on sha256
values that were produced into ``cache/w3_numbers/``, and ``cache/`` is gitignored (.gitignore line
3), so a clean checkout could not re-verify any of them from scratch.  ``docs/review/v4_truth.md``
does carry the four hashes, but only as a row in a table its own generator emits through the
project reader -- there is nothing in-tree that derives them from the file bytes alone.  The asset
bodies stay out of the repository for the same reason (they are tens of megabytes of derived data),
but a *fingerprint* is 4 lines of hex, and only the fingerprint makes a bake claimable after the
fact.  This generator is the tracked half of that pair: run it against an ``assets/`` directory and
it re-derives every number the review docs assert about the bakes, without importing the reader.

Determinism contract
--------------------
* Standard library only -- no numpy, no lz4, no ``atreeviewer/`` import.  The record is an
  independent re-derivation from the 168 byte header, so it stays readable when the reader
  itself is mid-rename.  Header offsets are transcribed from
  ``atreeviewer/core/container.py::DOCUMENTED_OFFSETS`` and re-pinned by ``assert`` here.
* Nothing time-of-run leaks into the output: no generation timestamp, no absolute path, no
  iteration over a directory.  The only wall-clock values are ``st_mtime`` of each asset, which
  is a fact about the bake, not about this run.  Two consecutive invocations therefore produce
  byte-identical files (verified; see the Rerun section of the emitted document).
* Assets are listed by the fixed ``TIER`` table below, never by a glob, so the document cannot
  gain or lose a row because an unrelated ``.atree`` appeared next to them.

Usage (from a checkout that has the assets, e.g. the main worktree)::

    py -X utf8 docs/review/gen_bake_manifest.py > docs/review/bake_manifest.md

With no argument the asset directory is probed as ``assets/yoshino_cherry_01`` relative to the
current directory, then one and two levels up, so it works from the repository root and from a
linked worktree alike; pass an explicit directory to override.  The path is echoed as the
relative form that was resolved, never as an absolute path.

There is deliberately no ``#!/usr/bin/env python3`` line: the Windows ``py`` launcher honours a
shebang and would pick an interpreter that this file does not need, matching the convention of
``docs/review/gen_v4_truth.py``.  The ``__future__`` import below is not decoration either:
``docs/CONTRACT.md`` section 7 requires it in every module and ``tools/check_py310.py`` reports a
missing one, and it is what lets the signatures below spell ``list[str]`` on the 3.10 floor.
"""

from __future__ import annotations

import datetime
import hashlib
import pathlib
import struct
import sys

#: Header layout, transcribed from ``atreeviewer/core/container.py``
#: (``HEADER_SIZE``, ``DOCUMENTED_OFFSETS``, ``ARRAY_NAMES``, ``ARRAY_ELEMENT_SIZES``).
HEADER_SIZE = 168
AT_CONTAINER = 4
AT_FORMAT = 8
AT_FLAGS = 12
AT_PAYLOAD = 16
AT_VOXEL_FIELDS = 44      # voxel_ndf, voxel_opacity
AT_QUANTUM = 56           # normal_bits, uv_bits, num_tex_coords, has_tangents, has_vertex_colors
AT_MATERIALS = 116
AT_COUNTS = 120
#: ``ARRAY_NAMES`` in payload slot order, and the ``kElementSizes`` stride of each slot.
ARRAY_NAMES = ("material_names", "instances", "nodes", "voxel_representation_indices",
               "representations", "material_ranges", "decode_infos", "mesh_positions",
               "mesh_indices", "mesh_attributes", "bricks", "voxel_attributes")
ARRAY_STRIDES = (1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)
FLAG_COMPRESSED = 1

#: The four bakes the review docs cite, in tier order.  Slot 0 is the letter the team uses.
TIERS = (
    ("A", "Tree_Yoshino_Cherry_01_A.atree"),
    ("B", "Tree_Yoshino_Cherry_01_B.atree"),
    ("C", "Tree_Yoshino_Cherry_01_C.atree"),
    ("D", "Tree_Yoshino_Cherry_01_D.atree"),
)

assert AT_COUNTS + 4 * len(ARRAY_NAMES) == HEADER_SIZE, "counts must end the header"


def resolve_dir(argv: list[str]) -> pathlib.Path:
    """The asset directory, as a relative path so the output does not embed a home directory."""
    if argv:
        return pathlib.Path(argv[0])
    for cand in ("assets/yoshino_cherry_01", "../assets/yoshino_cherry_01",
                 "../../assets/yoshino_cherry_01"):
        p = pathlib.Path(cand)
        if p.is_dir():
            return p
    raise SystemExit("no assets/yoshino_cherry_01 found; pass the directory explicitly")


def digest(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_bake(path: pathlib.Path) -> dict:
    """Measure one bake: identity bytes plus the header fields the review docs assert."""
    raw = path.read_bytes()
    if len(raw) < HEADER_SIZE:
        raise SystemExit("%s is shorter than the 168 byte header" % path)
    head = raw[:HEADER_SIZE]
    if head[:4] != b"ATRE":
        raise SystemExit("%s has no ATRE magic" % path)
    counts = list(struct.unpack_from("<12I", head, AT_COUNTS))
    flags = struct.unpack_from("<I", head, AT_FLAGS)[0]
    ndf, opacity = struct.unpack_from("<II", head, AT_VOXEL_FIELDS)
    nbits, ubits, texcoords, tangents, vcol = struct.unpack_from("<IIIII", head, AT_QUANTUM)
    # container.py::ContainerHeader.voxel_attribute_stride -- a byte stride derived from
    # the header fields, not a field itself, so the derived voxel count needs it spelled out.
    stride = 4 + (4 if tangents else 0) + 4 + 4 * texcoords
    return {
        "name": path.name,
        "size": len(raw),
        "sha256": digest(path),
        "mtime": datetime.datetime.fromtimestamp(path.stat().st_mtime,
                                                 datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "container": struct.unpack_from("<I", head, AT_CONTAINER)[0],
        "format": struct.unpack_from("<I", head, AT_FORMAT)[0],
        "flags": flags,
        "payload": struct.unpack_from("<Q", head, AT_PAYLOAD)[0],
        "materials": struct.unpack_from("<I", head, AT_MATERIALS)[0],
        "ndf": ndf,
        "opacity": opacity,
        "normal_bits": nbits,
        "uv_bits": ubits,
        "texcoords": texcoords,
        "tangents": tangents,
        "vertex_colors": vcol,
        "counts": counts,
        "stride": stride,
        "raw_bytes": sum(c * s for c, s in zip(counts, ARRAY_STRIDES)),
    }


def emit(out: list[str], rel: str, bakes: list[dict]) -> None:
    w = out.append
    w("# Bake manifest -- the four v4 assets, fingerprinted")
    w("")
    w("Generated by `py -X utf8 docs/review/gen_bake_manifest.py` (source of this document:")
    w("`docs/review/gen_bake_manifest.py`).  Regenerate rather than hand-edit; a hand-edit that")
    w("disagrees with the bytes is exactly the failure this file exists to prevent.")
    w("")
    w("Asset directory as resolved here: `%s`." % rel)
    w("")
    w("The `assets/` tree is gitignored, so the bake bodies are not in the repository and")
    w("cannot be re-measured from a clean checkout alone.")
    w("What *is* in the repository is every number below, which is why the fingerprints live in")
    w("`docs/review/` and not in `cache/w3_numbers/` (also gitignored).")
    w("")
    w("Cross-check: `docs/review/v4_truth.md` (\"Which bytes these numbers came from\", generated by")
    w("`docs/review/gen_v4_truth.py`) records the same four file sizes and sha256 values, reached")
    w("through the project reader instead of this file's stdlib-only header parse, and")
    w("`docs/CONTRACT.md` section 2 (`:149-153`) states the same quantum fields and the same four")
    w("instance / node / representation triples.  Two independent derivations of one fingerprint is")
    w("the point: if they ever disagree, a generator or a ruling is wrong.")
    w("")
    w("## 1. Identity")
    w("")
    w("| tier | file | bytes | mtime (UTC) | sha256 |")
    w("| --- | --- | --- | --- | --- |")
    for (tier, _), b in zip(TIERS, bakes):
        w("| %s | `%s` | %d | %s | `%s` |" % (tier, b["name"], b["size"], b["mtime"], b["sha256"]))
    w("")
    w("`mtime` is the bake time, not the copy time: the four files were written minutes apart by")
    w("the baker, which is what lets a reviewer tell an in-place rebake from a copied file.")
    w("")
    w("## 2. Header fields")
    w("")
    w("| tier | container | format | flags | payload_size | num_materials |")
    w("| --- | --- | --- | --- | --- | --- |")
    for (tier, _), b in zip(TIERS, bakes):
        w("| %s | %d | %d | %d (%s) | %s | %d |"
          % (tier, b["container"], b["format"], b["flags"],
             "compressed" if b["flags"] & FLAG_COMPRESSED else "raw",
             format(b["payload"], ",d"), b["materials"]))
    w("")
    w("The quantum fields, which is what the record needs to make the derived count in")
    w("section 4 checkable by hand:")
    w("")
    w("| tier | voxel_ndf | voxel_opacity | normal_bits | uv_bits | UV sets | tangents | vertex colours |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for (tier, _), b in zip(TIERS, bakes):
        w("| %s | %d | %d | %d | %d | %d | %d | %d |"
          % (tier, b["ndf"], b["opacity"], b["normal_bits"], b["uv_bits"], b["texcoords"],
             b["tangents"], b["vertex_colors"]))
    w("")
    w("The four agree on every field above, and the generator enforces it: ``main`` compares each")
    w("tier's header shape against tier A's and exits non-zero on a difference, so a rebake that")
    w("changed one of them fails the run instead of quietly printing a second row.  Format 4 is")
    w("the only current fact (`README.md:64`, `atreeviewer/core/container.py:37`); no older format")
    w("is named anywhere in this record, and none is readable by this build.")
    w("")
    w("## 3. Section counts (payload slot order)")
    w("")
    w("`counts` is the `<u4[12]>` at byte 120.  Slot names are `ARRAY_NAMES` in")
    w("`atreeviewer/core/container.py`; the two representation slots carry the viewer")
    w("vocabulary, and the slot is located by position, so the words name no byte.")
    w("")
    w("| slot | section | stride | A | B | C | D |")
    w("| --- | --- | --- | --- | --- | --- | --- |")
    for i, name in enumerate(ARRAY_NAMES):
        w("| %d | `%s` | %d | %s |" % (i, name, ARRAY_STRIDES[i],
                                       " | ".join(format(b["counts"][i], ",d") for b in bakes)))
    w("")
    w("## 4. The numbers the review docs quote")
    w("")
    w("| tier | nodes | reps | vci | bricks | voxel bytes | voxels |")
    w("| --- | --- | --- | --- | --- | --- | --- |")
    for (tier, _), b in zip(TIERS, bakes):
        c = b["counts"]
        w("| %s | %s | %s | %s | %s | %s | %s |"
          % (tier, format(c[2], ",d"), format(c[4], ",d"), format(c[3], ",d"),
             format(c[10], ",d"), format(c[11], ",d"),
             format(c[11] // b["stride"], ",d")))
    w("")
    w("`reps` is slot 4, `vci` is slot 3 (the per-node voxel representation indices).  Slot 11")
    w("is a byte stream, so `voxels` divides it by the attribute stride, which is `%d` for the"
      % bakes[0]["stride"])
    w("quantum fields of section 2: 4 normal + 4 colour + 4 per UV set, no tangents.  That is")
    w("the only derived number in this document; `voxel_attribute_stride` in the reader")
    w("recomputes it from the same fields rather than reading it.")
    w("")
    w("## 5. Section bytes against the header claim")
    w("")
    w("| tier | sum(count x stride) | payload_size | agrees | file bytes | file / payload |")
    w("| --- | --- | --- | --- | --- | --- |")
    for (tier, _), b in zip(TIERS, bakes):
        w("| %s | %s | %s | %s | %s | %.3f |"
          % (tier, format(b["raw_bytes"], ",d"), format(b["payload"], ",d"),
             "yes" if b["raw_bytes"] == b["payload"] else "NO", format(b["size"], ",d"),
             b["size"] / b["payload"]))
    w("")
    w("`payload_size` is the decompressed byte total of the sections, so the third column is an")
    w("equality, not a ratio: `ContainerHeader.validate` refuses a header whose table and claim")
    w("disagree, and contract 9.1.3 pins that refusal sentence word for word.  A bake that")
    w("printed NO here would be a file the reader rejects before it is opened.")
    w("")
    w("The last column is the achieved compression: the file on disk is the 168 byte header")
    w("plus the lz4 frame, and the frame is what makes these files smaller than their payload.")
    w("")
    w("## 6. What this record deliberately does not carry")
    w("")
    w("* Mesh row indices and per-node ordering: both need the frame decoded, which pulls in")
    w("  `lz4.frame` and a layout transcription.  `docs/review/gen_v4_truth.py` is the tracked")
    w("  decoder for that and emits `docs/review/v4_truth.md`.  This file carries the")
    w("  fingerprints only, which is what `docs/review/w3_gate.md` W3-7 (the untracked assets")
    w("  make every truth number unfalsifiable) and section 5 (a re-bake moves the baselines)")
    w("  need to stay checkable after the `cache/` directory is gone.")
    w("* Tie counts.  They are reader results (`atreeviewer/core/model.py`), not file facts, and")
    w("  a fingerprint record that quotes reader output stops being an oracle.")
    w("* Anything about `tools/pixel_baseline/*.png`.  Those are shipped in the repository, so")
    w("  their hashes are already auditable without this file.")
    w("")
    w("## 7. Rerun")
    w("")
    w("```")
    w("py -X utf8 docs/review/gen_bake_manifest.py > docs/review/bake_manifest.md")
    w("```")
    w("")
    w("Two consecutive invocations into separate files were compared byte for byte and are")
    w("identical, which is the property the docstring claims.  If the output ever changes")
    w("without an asset changing, the generator is the bug.")
    w("")
    w("One line is checkout-relative on purpose: the asset directory in the preamble reads")
    w("`assets/yoshino_cherry_01` from the repository root and `../../assets/yoshino_cherry_01`")
    w("from a linked worktree.  Every number is the same from either place, which is the point")
    w("of writing the resolved form down instead of an absolute path.")


def main(argv: list[str]) -> int:
    d = resolve_dir(argv)
    bakes = []
    for tier, fname in TIERS:
        p = d / fname
        if not p.is_file():
            raise SystemExit("tier %s: %s not found under %s" % (tier, fname, d))
        bakes.append(read_bake(p))
    # Section 2 and section 4 state one shared header shape in prose, so the record may only
    # claim that when it is true; a rebake that changes a quantum field has to fail here rather
    # than emit a document whose sentences no longer match its tables.
    keys = ("container", "format", "flags", "materials", "ndf", "opacity", "normal_bits",
            "uv_bits", "texcoords", "tangents", "vertex_colors", "stride")
    head = {k: bakes[0][k] for k in keys}
    for index, (tier, _) in enumerate(TIERS[1:], start=1):
        b = bakes[index]
        for k in keys:
            if b[k] != head[k]:
                raise SystemExit("tier %s differs in %s: %r vs %r"
                                 % (tier, k, b[k], head[k]))
        if b["format"] != 4:
            raise SystemExit("tier %s is format %d, not 4" % (tier, b["format"]))
    out = []
    emit(out, d.as_posix(), bakes)
    sys.stdout.write("\n".join(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
