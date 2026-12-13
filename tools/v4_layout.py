"""Print the v4 container layout, derived from the reader rather than restated.

Owner: dev2. The tool exists so an acceptance citation can quote numbers that came
from ``atreeviewer/core/container.py`` itself: header field offsets, the twelve
array slots and, for a real file, the ``counts[i] * element_size[i]`` bookkeeping
that ``ContainerHeader.validate`` requires to add up to ``payload_size``. Nothing
here hardcodes a byte count, a field name or an array order -- reading this file
cannot drift from the reader, because every printed value is looked up in it.

The schema sections need no input file. Passing one or more ``.atree`` paths (or
``--dir``) adds one report per file. Only the first 168 bytes are read for the
accounting, so no lz4 or decode step runs: the payload sizes being checked are
the decoded sizes the header itself declares, which is the quantity the validate
rule compares against. ``--deep`` additionally opens the file through
``read_container`` and confirms the decoded payload length, for the case where a
compressed stream has to be trusted end to end.

Usage::

    py -X utf8 tools/v4_layout.py
    py -X utf8 tools/v4_layout.py ..\\..\\assets\\yoshino_cherry_01\\Tree_Yoshino_Cherry_01_A.atree
    py -X utf8 tools/v4_layout.py --dir ..\\..\\assets\\yoshino_cherry_01 --json
    py -X utf8 tools/v4_layout.py <file> --deep

Nothing is written and nothing is patched. Exit status is 0 when every printed
invariant held, 1 when a file disagrees with the reader.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atreeviewer.core import container as C  # noqa: E402


def _rule(title: str) -> None:
    print("")
    print(title)
    print("-" * len(title))


def field_dtype(name):
    # type: (str) -> Any
    """The dtype of one header field, shaped fields included.

    ``dtype.fields[name][0]`` is a bare dtype for a scalar and a ``('<f4', (3,))``
    spec for a subarray, so it is widened through ``np.dtype`` here once instead of
    at every print site -- which is also why the printed widths add up to 168: a
    naive ``itemsize`` on the raw spec would have counted ``counts`` as 4 bytes.
    """
    return np.dtype(C.HEADER_DTYPE.fields[name][0])


def _tiles_header() -> Tuple[bool, List[str]]:
    """True when the header fields tile ``0..HEADER_SIZE`` with no gap or overlap.

    The check is the one thing a field table cannot show on its own: a list of
    offsets that looks ordered can still hide a hole where numpy inserted padding,
    or a field the layout change left unplaced. ``DOCUMENTED_OFFSETS`` already pins
    every field name and ``container.py`` asserts each offset at import time, so a
    failure here means the dtype itself stopped being a packed 168 byte record.
    """
    spans = []  # type: List[Tuple[int, int, str]]
    for name in C.HEADER_DTYPE.names:
        dtype = field_dtype(name)
        offset = int(C.HEADER_DTYPE.fields[name][1])
        spans.append((offset, offset + int(dtype.itemsize), name))
    problems = []  # type: List[str]
    cursor = 0
    for start, end, name in sorted(spans):
        if start != cursor:
            problems.append(
                "%s starts at %d, previous fields end at %d" % (name, start, cursor)
            )
        cursor = max(cursor, end)
    if cursor != C.HEADER_SIZE:
        problems.append("fields end at %d, HEADER_SIZE is %d" % (cursor, C.HEADER_SIZE))
    return (not problems), problems


def print_header_table():
    # type: () -> Dict[str, Any]
    """The header fields: byte offset, width, dtype and documented offset."""
    _rule("header fields (%d bytes, little endian, packed)" % C.HEADER_SIZE)
    print("%-4s %-6s %-20s %-10s %-8s %s"
          % ("off", "bytes", "field", "dtype", "count", "documented"))
    rows = {}  # type: Dict[str, int]
    for name in C.HEADER_DTYPE.names:
        dtype = field_dtype(name)
        offset = int(C.HEADER_DTYPE.fields[name][1])
        documented = C.DOCUMENTED_OFFSETS.get(name)
        extent = np_product(dtype.shape) if dtype.shape else 1
        rows[name] = offset
        print(
            "%-4d %-6d %-20s %-10s %-8s %s"
            % (
                offset,
                dtype.itemsize,
                name,
                field_dtype(name).base.str,
                extent if dtype.shape else "-",
                "offset %d" % documented if documented is not None else "not documented",
            )
        )
    ok, problems = _tiles_header()
    print("itemsize %d == HEADER_SIZE %d: %s" % (C.HEADER_DTYPE.itemsize, C.HEADER_SIZE,
                                                "yes" if C.HEADER_DTYPE.itemsize == C.HEADER_SIZE else "NO"))
    print("fields tile the header with no gap or overlap: %s" % ("yes" if ok else "NO"))
    for line in problems:
        print("  problem: " + line)
    print("counts carries %d entries, one per array slot (MAX_ARRAYS)" % C.MAX_ARRAYS)
    return {"field_offsets": rows, "tiles": ok, "tile_problems": problems}


def np_product(shape):
    # type: (Any) -> int
    total = 1
    for extent in shape:
        total *= int(extent)
    return total


def print_array_table():
    # type: () -> Dict[str, Any]
    """The twelve payload arrays: slot, element size and dtype cross-check."""
    _rule("payload arrays (slot order is the header counts order)")
    dtypes = C.array_dtypes()
    print("%-4s %-28s %-9s %-9s %s" % ("slot", "array", "elem_bytes", "itemsize", "record layout"))
    report = {}  # type: Dict[str, Any]
    for index, name in enumerate(C.ARRAY_NAMES):
        element_size = int(C.ARRAY_ELEMENT_SIZES[index])
        dtype = dtypes[name]
        layout = record_layout(dtype)
        if not layout:
            # A scalar dtype means the stream is read as raw elements, so the
            # element size is either that scalar (a byte array) or a group of them
            # that ``array_views`` reshapes (mesh_positions is three float32).
            layout = "%s elements of %d bytes, %d per record" % (
                dtype.str, dtype.itemsize, element_size // dtype.itemsize)
        elif dtype.itemsize != element_size:
            layout += " !!element size %d" % element_size
        report[name] = {"slot": index, "element_size": element_size,
                        "itemsize": int(dtype.itemsize), "layout": layout}
        print(
            "%-4d %-28s %-9d %-9d %s"
            % (index, name, element_size, dtype.itemsize, layout)
        )
    print("sum of element sizes over one of each array: %d bytes"
          % sum(int(size) for size in C.ARRAY_ELEMENT_SIZES))
    return report


def record_layout(dtype):
    # type: (Any) -> str
    """``name@offset(total=lanesxbase)`` per field, empty for a scalar dtype.

    A subarray dtype already reports the width of the whole array, so the lanes and
    the lane width are printed as its factorisation instead of multiplying the total
    again -- which is what makes ``transform@0(48=12x4)`` readable as twelve float32.
    """
    if dtype.fields is None:
        return ""
    pieces = []  # type: List[str]
    shift = 0
    for fname in dtype.names:
        ftype = np.dtype(dtype.fields[fname][0])
        foff = int(dtype.fields[fname][1])
        width = int(ftype.itemsize)
        lanes = np_product(ftype.shape) if ftype.shape else 1
        base = int(ftype.base.itemsize)
        shape = "%d" % width if lanes == 1 else "%d=%dx%d" % (width, lanes, base)
        pieces.append("%s@%d(%s)" % (fname, foff, shape))
        shift = max(shift, foff + width)
    if shift != dtype.itemsize:
        pieces.append("!!record ends at %d of %d" % (shift, dtype.itemsize))
    return " ".join(pieces)


def read_head(path: Path) -> bytes:
    # type: (Path) -> bytes
    with path.open("rb") as handle:
        return handle.read(C.HEADER_SIZE)


def file_report(path: Path, deep: bool = False) -> Dict[str, Any]:
    """One file: header values, and the accounting that must reach ``payload_size``."""
    _rule("file %s" % path)
    size = path.stat().st_size
    header = C.parse_header(read_head(path))
    print("file bytes %d, header %d, stored payload %d"
          % (size, C.HEADER_SIZE, size - C.HEADER_SIZE))
    print("container_version %d, format_version %d, flags %d (compressed: %s)"
          % (header.container_version, header.format_version, header.flags,
             "yes" if header.compressed else "no"))
    print("payload_size (decoded) %d" % header.payload_size)
    print("normal_bits %d, uv_bits %d, num_tex_coords %d, has_tangents %d, "
          "has_vertex_colors %d, normal_precision %d"
          % (header.normal_bits, header.uv_bits, header.num_tex_coords,
             header.has_tangents, header.has_vertex_colors, header.normal_precision))
    print("num_materials %d, voxel_materials_mask %#x, instances %d, nodes %d, "
          "representations %d"
          % (header.num_materials, header.voxel_materials_mask,
             header.counts[C.ARRAY_NAMES.index("instances")],
             header.counts[C.ARRAY_NAMES.index("nodes")],
             header.counts[C.ARRAY_NAMES.index(C.REPRESENTATION_ARRAY)]))

    rows = []  # type: List[Dict[str, int]]
    total = 0
    print("tree shape printed as an observation, not a rule: a full binary tree over "
          "these instances would be %d nodes"
          % (2 * int(header.counts[C.ARRAY_NAMES.index("instances")]) - 1))
    print("")
    print("%-4s %-28s %12s %6s %14s %14s %14s"
          % ("slot", "array", "count", "elem", "count*elem", "offset", "end"))
    for span in header.spans:
        product = int(span.count) * int(span.element_size)
        total += product
        rows.append({"slot": span.index, "name": span.name, "count": span.count,
                     "element_size": span.element_size, "bytes": product,
                     "offset": span.byte_offset, "end": span.byte_end})
        print("%-4d %-28s %12d %6d %14d %14d %14d"
              % (span.index, span.name, span.count, span.element_size, product,
                 span.byte_offset, span.byte_end))
    print("%-4s %-28s %12s %6s %14d" % ("", "sum(counts*element_size)", "", "", total))

    checks = []  # type: List[Tuple[str, bool, str]]
    checks.append((
        "sum(counts*element_size) == payload_size",
        total == int(header.payload_size),
        "%d vs %d" % (total, int(header.payload_size)),
    ))
    checks.append((
        "last array ends at payload_size",
        bool(rows) and rows[-1]["end"] == int(header.payload_size),
        "end %d" % (rows[-1]["end"] if rows else -1),
    ))
    checks.append((
        "counts array is %d wide" % C.MAX_ARRAYS,
        len(header.counts) == C.MAX_ARRAYS,
        "%d entries" % len(header.counts),
    ))
    checks.append((
        "format_version in %s" % (C.SUPPORTED_FORMAT_VERSIONS,),
        int(header.format_version) in C.SUPPORTED_FORMAT_VERSIONS,
        "read %d" % int(header.format_version),
    ))
    checks.append((
        "container_version == %d" % C.CONTAINER_VERSION,
        int(header.container_version) == C.CONTAINER_VERSION,
        "read %d" % int(header.container_version),
    ))
    checks.append((
        "normal_bits in 1..8",
        1 <= int(header.normal_bits) <= C.NORMAL_BITS_STORED,
        "read %d" % int(header.normal_bits),
    ))

    # The attribute streams are counted in bytes, so their bookkeeping is a
    # divisibility statement about the stride the flags imply.
    for name, stride in (("mesh_attributes", header.mesh_attribute_stride),
                         ("voxel_attributes", header.voxel_attribute_stride)):
        count = int(header.counts[C.ARRAY_NAMES.index(name)])
        verdict = count % stride == 0 if stride else count == 0
        checks.append((
            "%s count %% stride(%d) == 0" % (name, stride),
            verdict,
            "%d bytes -> %s records" % (count, count // stride if stride else 0),
        ))
    if deep:
        try:
            parsed, payload = C.read_container(path)
            checks.append((
                "decoded payload length == payload_size",
                int(payload.nbytes) == int(parsed.payload_size),
                "%d vs %d" % (int(payload.nbytes), int(parsed.payload_size)),
            ))
        except Exception as exc:  # surfaced as a failed check, never a traceback
            checks.append(("deep read", False, "%s: %s" % (type(exc).__name__, exc)))

    print("")
    failures = 0
    for label, passed, detail in checks:
        print("[%s] %-46s %s" % ("ok" if passed else "FAIL", label, detail))
        if not passed:
            failures += 1
    return {"path": str(path), "arrays": rows, "total": total,
            "payload_size": int(header.payload_size), "checks": failures,
            "file_bytes": size}


def collect_paths(files: List[str], directory: Optional[str]) -> List[Path]:
    # type: (List[str], Optional[str]) -> List[Path]
    found = [Path(item) for item in files]
    if directory:
        found.extend(sorted(Path(directory).glob("*.atree")))
    return [item for item in found if item.exists()]


def main(argv=None) -> int:
    # type: (Optional[List[str]]) -> int
    parser = argparse.ArgumentParser(
        description="print the v4 header field table and per file array accounting")
    parser.add_argument("files", nargs="*", help="explicit .atree files to account for")
    parser.add_argument("--dir", dest="directory", help="every .atree in this directory")
    parser.add_argument("--deep", action="store_true",
                        help="also decode the payload through read_container")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="append a machine readable block for the last report")
    args = parser.parse_args(argv)

    header = print_header_table()
    arrays = print_array_table()
    paths = collect_paths(args.files, args.directory)
    if not paths:
        _rule("note")
        print("no .atree given: printed the schema only. Pass a path or --dir for "
              "the per file accounting.")
        return 0
    reports = [file_report(path, deep=args.deep) for path in paths]
    failed = sum(1 for report in reports if report["checks"])
    _rule("summary")
    print("%d files, %d with a failed check" % (len(reports), failed))
    print("header tiles: %s, array slots: %d"
          % ("yes" if header["tiles"] else "NO", len(arrays)))
    if args.as_json:
        print(json.dumps({"header": header, "arrays": arrays, "files": reports},
                         indent=1, sort_keys=True, default=str))
    return 1 if failed or not header["tiles"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
