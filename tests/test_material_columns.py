"""Cross-check of the core material columns against the renderer's element ranges.

Owner: dev1 (core layer). Run directly::

    python tests/test_material_columns.py

Contract 10.12 says ``core.model.Geometry.element_material`` is one id per triangle
for a mesh representation and one id per 4x4x4 brick for a voxel representation, while the voxel
path draws one box per occupied voxel, so a consumer must expand the column --
``np.repeat(element_material, brick_counts)`` or an index through
``voxel_brick_index`` -- and must raise when neither mapping is usable. dev2 landed
that expansion in ``render.geometry.element_ranges``. This file is the reader side
of the same rule, for the shipped assets and every representation in them -- the
delivered tier decodes tier D and ``--full`` adds tier A, which is the boundary
``SHIPPED_KEYS`` records and the reason one of the two passes skips in a default run:

* the runs ``element_ranges`` returns tile the index stream the renderer uploads,
  with no gap and no empty run;
* the column rebuilt from those runs equals the core column for a mesh representation
  (per triangle, ``per_element == 3``) and equals the per voxel expansion of the
  core column for a voxel representation (``per_element == INDICES_PER_VOXEL``);
* the two expansions of the voxel column, ``brick_counts`` and
  ``voxel_brick_index``, agree element for element with each other;
* ``representation_summary["elements"]`` names the granularity of the stored column, so a
  voxel representation reports bricks there and the box count in ``voxels``.

A disagreement is reported with the representation index, both sizes and the first
element that differs, because the failure mode this pins -- a per brick id drawn as
if it were per voxel -- is otherwise invisible in a rendered frame.

Design notes:

* This file is separate from ``tests/test_channels_synthetic.py`` on purpose. That
  suite imports nothing but ``atreeviewer.core`` and ``atreeviewer.render.channels``
  so it stays an independent oracle of the decode layer; the comparison below needs
  ``render.geometry``, which is a different dependency, so it lives here.
* ``render.geometry`` is imported read only and never modified. It needs no device:
  the module level imports numpy only (``wgpu`` appears inside a function) and
  ``element_ranges`` is pure numpy, so this file runs headless and opens no buffer,
  no Qt object and no subprocess.
* The shipped assets are resolved through ``atreeviewer._deps`` and are only read.
  Nothing is written to disk.
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from atreeviewer import _deps  # noqa: E402
from atreeviewer.core import container as core_container  # noqa: E402
from atreeviewer.core.model import Geometry  # noqa: E402
from atreeviewer.core.resource import AtreeResource  # noqa: E402
from atreeviewer.render import geometry as render_geometry  # noqa: E402
from atreeviewer.render import voxel as render_voxel  # noqa: E402

#: The two assets the project ships; B and C carry no new material layout.
FILES = {
    "A": "Tree_Yoshino_Cherry_01_A.atree",
    "D": "Tree_Yoshino_Cherry_01_D.atree",
}

#: ``tests/selftest.py`` defines the delivered tier as "synthetic assets, asset D" and gives
#: "also decode assets A, B and C" to ``--full`` (its own docstring, lines 5 and 7). The same
#: boundary is already written where the shipped containers are read:
#: ``test_cli_end_to_end.py`` refuses A/B/C outside ``--full`` with "only asset D is loaded by
#: default, pass --full for A/B/C", and its tier sweep says "the default run answers on tier D".
#: Decoding A is what this file costs: 1204.3 ms of the 1365 ms suite in the delivered run
#: recorded in ``cache/w7/after1.log``, against 156.1 ms for the tier D pass of the identical
#: ``cross_check``. CONTRACT.md 10.8 bills this suite to core (slice 4 s, measured 4.03 s) and
#: assertions, so the 75 MB container moves to the tier that is documented to decode it. No
#: comparison is dropped: every representation of A is still walked column for column under
#: ``--full`` (that is, with ``ATREEVIEWER_FULL=1``, which is also how a standalone run of this
#: file asks for it), and the rule itself stays answered on a real shipped container in the
#: delivered run by tier D.
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: Which shipped containers this run decodes. Tier D is the delivered answer, A is the larger
#: shape the ``--full`` tier exists for.
SHIPPED_KEYS = ("A", "D") if FULL else ("D",)

#: Module wall clock ceiling, asserted by ``main``. Decoding both assets is the
#: dominant term; the comparison itself is a tenth of it.
SUITE_BUDGET_SECONDS = 2.5

_STAGE = {}  # type: dict
_TIMINGS = []  # type: list


def _stage(key, label, seconds):
    # type: (str, str, float) -> None
    """Accumulate one stage so a cost increase names the layer that caused it."""
    _STAGE[(key, label)] = _STAGE.get((key, label), 0.0) + float(seconds)


def resources_ready():
    # type: () -> bool
    """True when every container this tier decodes exists, so the file can skip instead of fail.

    Read against ``SHIPPED_KEYS`` rather than ``FILES`` because that is the set the cases below
    open: tier A is a ``--full`` decode (see the note on ``SHIPPED_KEYS``), so a checkout that
    holds D must still run the delivered comparison instead of skipping the whole class.
    """
    try:
        directory = _deps.assets_dir()
    except Exception:
        return False
    return all((Path(directory) / FILES[key]).is_file() for key in SHIPPED_KEYS)


_RESOURCES = {}  # type: dict


def resource(key):
    # type: (str) -> AtreeResource
    """One shared resource per asset: the two test methods pay one load each."""
    if key not in _RESOURCES:
        start = time.perf_counter()
        _RESOURCES[key] = AtreeResource.load(str(_deps.assets_dir() / FILES[key]))
        _stage(key, "load", time.perf_counter() - start)
    return _RESOURCES[key]


def draw_shape(geo):
    # type: (Geometry) -> tuple
    """``(index_count, per_element)`` for the geometry the renderer would upload.

    A voxel representation carries no index buffer: ``render.voxel.voxel_boxes`` emits
    ``INDICES_PER_VOXEL`` indices per occupied voxel, so the expanded count is
    ``vertex_count * INDICES_PER_VOXEL`` and one element is one box. A mesh representation
    draws its own index stream, three indices per triangle.
    """
    if geo.kind == "voxel":
        per_element = int(render_voxel.INDICES_PER_VOXEL)
        return int(geo.vertex_count) * per_element, per_element
    per_element = 3
    return int(geo.indices.size), per_element


def column_from_ranges(ranges, elements, per_element):
    # type: (list, int, int) -> np.ndarray
    """Material id per drawn element, rebuilt from ``element_ranges`` output.

    ``element_ranges`` reports its runs in index units, so both offsets divide back
    to elements. A gap, an overlap or an empty run on a non-empty representation is itself
    the silent form of the 10.12 defect, so this raises instead of tolerating it.
    """
    column = np.zeros(int(elements), dtype=np.uint32)
    cursor = 0
    for row in ranges:
        first = int(row.first_element)
        count = int(row.count)
        if first != cursor:
            raise AssertionError(
                "runs do not tile the stream: expected offset %d, got %d" % (cursor, first)
            )
        if count <= 0 and elements:
            raise AssertionError("empty run at offset %d of a representation with elements" % first)
        column[first // per_element : (first + count) // per_element] = int(
            row.material_index
        )
        cursor = first + count
    if elements and cursor != int(elements) * int(per_element):
        raise AssertionError(
            "runs cover %d of %d indices" % (cursor, int(elements) * int(per_element))
        )
    return column


def report_mismatch(key, representation_index, kind, drawn, want):
    # type: (str, int, str, np.ndarray, np.ndarray) -> str
    """The loud message: sizes from every source plus the first disagreeing element."""
    if drawn.size == want.size:
        bad = int(np.flatnonzero(drawn != want)[0])
        detail = (
            "first difference at element %d: renderer draws %d, core column says %d"
            % (bad, int(drawn[bad]), int(want[bad]))
        )
    else:
        detail = "length mismatch: renderer %d, core column %d" % (drawn.size, want.size)
    return (
        "asset %s representation %d (%s): element_ranges disagrees with the core material "
        "column, the contract 10.12 collapse is back. %s" % (key, representation_index, kind, detail)
    )


@unittest.skipUnless(resources_ready(), "the shipped assets are not present")
class ElementRangesColumnTest(unittest.TestCase):
    """Every representation of both shipped assets, three columns compared."""

    def cross_check(self, key):
        # type: (str) -> dict
        res = resource(key)
        stats = {
            "representations": 0,
            "mesh": 0,
            "voxel": 0,
            "boxes": 0,
            "bricks": 0,
            "runs": 0,
            "multi_material": 0,
        }
        for representation in range(res.representation_count()):
            started = time.perf_counter()
            geo = res.geometry(representation)
            summary = res.representation_summary(representation)
            _stage(key, "core decode and summary", time.perf_counter() - started)
            index_count, per_element = draw_shape(geo)
            elements = index_count // per_element
            stored = np.asarray(geo.element_material, dtype=np.uint32).reshape(-1)
            started = time.perf_counter()
            ranges = render_geometry.element_ranges(geo, index_count)
            _stage(key, "element_ranges", time.perf_counter() - started)
            stats["representations"] += 1
            stats["runs"] += len(ranges)
            self.assertEqual(stored.size, summary["elements"], representation)
            if geo.kind == "voxel":
                stats["voxel"] += 1
                stats["boxes"] += elements
                stats["bricks"] += int(stored.size)
                # Stored granularity is a brick, drawn granularity is a box, and the
                # two must stay distinguishable or the check below proves nothing.
                self.assertEqual(stored.size, summary["bricks"], representation)
                self.assertEqual(stored.size, geo.brick_count, representation)
                self.assertEqual(elements, summary["voxels"], representation)
                self.assertGreaterEqual(elements, int(stored.size), representation)
                counts = np.asarray(geo.brick_counts, dtype=np.int64).reshape(-1)
                rows = np.asarray(geo.voxel_brick_index, dtype=np.int64).reshape(-1)
                self.assertEqual(counts.size, int(stored.size), representation)
                self.assertEqual(int(counts.sum()), elements, representation)
                self.assertEqual(rows.size, elements, representation)
                started = time.perf_counter()
                by_counts = np.repeat(stored, counts)
                by_index = stored[rows]
                self.assertTrue(
                    np.array_equal(by_counts, by_index),
                    "asset %s representation %d: np.repeat(brick_counts) and "
                    "voxel_brick_index disagree, the container describes its bricks "
                    "in two incompatible ways" % (key, representation),
                )
                _stage(key, "core expand and compare", time.perf_counter() - started)
                want = by_counts
            else:
                stats["mesh"] += 1
                self.assertEqual(stored.size, summary["triangles"], representation)
                self.assertEqual(elements, summary["triangles"], representation)
                self.assertEqual(index_count, int(stored.size) * 3, representation)
                self.assertEqual(int(geo.brick_count), 0, representation)
                started = time.perf_counter()
                want = stored
            started = time.perf_counter()
            drawn = column_from_ranges(ranges, elements, per_element)
            _stage(key, "core expand and compare", time.perf_counter() - started)
            self.assertEqual(int(drawn.size), elements, representation)
            if not np.array_equal(drawn, want):
                # Built only on failure: the message walks the column, and the
                # happy path must not pay for it once per representation.
                self.fail(report_mismatch(key, representation, geo.kind, drawn, want))
            if elements:
                self.assertEqual(
                    [int(m) for m in np.unique(drawn)],
                    summary["materials"],
                    "asset %s representation %d: the drawn ids are not the ids the summary "
                    "lists" % (key, representation),
                )
                stats["multi_material"] += 1 if len(ranges) > 1 else 0
        self.assertGreater(stats["representations"], 1, key)
        self.assertGreater(stats["mesh"], 0, "%s has no mesh representation_index to compare" % key)
        self.assertGreater(stats["voxel"], 0, "%s has no voxel representation_index to compare" % key)
        self.assertGreater(
            stats["multi_material"], 0, "%s never splits a representation_index by material" % key
        )
        return stats

    def test_the_index_count_is_the_one_the_renderer_uploads(self):
        # type: () -> None
        """``draw_shape`` must be the real stream, not a restatement of the constant.

        The smallest representation of each kind is expanded through the same
        ``build_vertex_block`` the upload uses, so the index count this file feeds
        ``element_ranges`` is the one the GPU would receive.
        """
        for key in SHIPPED_KEYS:
            res = resource(key)
            flags = np.asarray(res.hierarchy.representation_is_voxel).astype(bool)
            voxel_rows = np.flatnonzero(flags)
            mesh_rows = np.flatnonzero(~flags)
            self.assertTrue(voxel_rows.size and mesh_rows.size, key)
            small_vox = int(voxel_rows[int(np.argmin(res.representation_rows["num_voxels"][voxel_rows]))])
            small_mesh = int(mesh_rows[int(np.argmin(res.representation_rows["num_tris"][mesh_rows]))])
            for representation in (small_vox, small_mesh):
                geo = res.geometry(representation)
                _block, indices, _meta = render_geometry.build_vertex_block(geo)
                index_count, per_element = draw_shape(geo)
                self.assertEqual(
                    int(indices.size),
                    index_count,
                    "asset %s representation %d (%s): the renderer uploads %d indices, the "
                    "check assumed %d" % (key, representation, geo.kind, int(indices.size), index_count),
                )
                self.assertEqual(int(index_count) % per_element, 0, representation)

    def test_asset_A_columns_agree(self):
        # type: () -> None
        """The larger container, which the delivered tier does not decode (see ``SHIPPED_KEYS``).

        Nothing here is a weaker comparison than the tier D pass: same ``cross_check``, same
        columns, same representations. Only which container it walks changes, and the delivered
        run answers the rule on tier D while ``--full`` answers it on both.
        """
        if not FULL:
            raise unittest.SkipTest("10.8: decoding asset A costs 1.20 s and the default run answers on tier D")
        stats = self.cross_check("A")
        self.assertGreater(stats["boxes"], stats["bricks"], "A never exercises the expansion")

    def test_asset_D_columns_agree(self):
        # type: () -> None
        stats = self.cross_check("D")
        self.assertGreater(stats["boxes"], stats["bricks"], "D never exercises the expansion")


@unittest.skipUnless(resources_ready(), "the shipped assets are not present")
class AttributeStreamLawTest(unittest.TestCase):
    """The one stream these columns are read out of, measured on the shipped containers.

    Format 5 stores a single attribute array and one file-wide ``attribute_stride``, so a mesh
    vertex and a voxel are records of the same stream. That is what makes the material columns
    above comparable at all: ``element_ranges`` walks index runs of a stream that carries both
    kinds, and a second per-kind stream would let the two sides of this file disagree without
    any run going untiled.

    Every width below is derived from ``core.container.attribute_dtype`` -- the same function
    the decoder reads its records through -- rather than written as a byte literal, so a
    re-ordered record or a lane that changes width fails here with the field named instead of
    silently shrinking a check. Three claims, all measurable on a shipped bake:

    * the record is ``normal``, an optional ``tangent``, ``color``, then ``uv0..uvN``, in uniform
      slots, and the slots tile the stride with no gap and no overrun;
    * the ``color`` slot is in the record even on an asset whose ``has_vertex_colors`` is false,
      which is the "colour is present but uniform" law -- ``has_vertex_colors`` reports what
      the bytes say, not whether they exist;
    * the stream is sized by mesh vertices AND voxels together, which is only true of one
      shared array; two per-kind streams would each come out short.

    A mesh record also carries a uv lane here, because ``num_tex_coords`` is a file-level field
    and the record has no per-kind variant.
    """

    def law(self, key):
        # type: (str) -> dict
        res = resource(key)
        rows = res.representation_rows
        strides = sorted({int(value) for value in rows["attribute_stride"]})
        self.assertEqual(
            len(strides), 1,
            "asset %s has %d distinct attribute strides %s; format 5 publishes one stream and "
            "one record width for the whole file" % (key, len(strides), strides),
        )
        stride = strides[0]
        self.assertGreaterEqual(
            int(res.num_tex_coords), 1,
            "asset %s stores no uv lane, so a mesh record carries no texture set" % key,
        )
        dtype = core_container.attribute_dtype(
            stride, res.has_tangents, res.has_vertex_colors, res.num_tex_coords
        )
        want_names = (
            ["normal"]
            + (["tangent"] if res.has_tangents else [])
            + ["color"]
            + ["uv%d" % i for i in range(int(res.num_tex_coords))]
        )
        self.assertEqual(
            list(dtype.names), want_names,
            "asset %s decodes its attribute record as %s, the format 5 order is %s"
            % (key, list(dtype.names), want_names),
        )
        offsets = [int(dtype.fields[name][1]) for name in want_names]
        widths = [int(dtype.fields[name][0].itemsize) for name in want_names]
        slots = [b - a for a, b in zip(offsets, offsets[1:])] + [stride - offsets[-1]]
        self.assertTrue(all(off >= 0 for off in offsets), "asset %s has a negative field offset" % key)
        self.assertEqual(
            len(set(slots)), 1,
            "asset %s packs its record into %d slots %s; the stream is uniform, so a lane that "
            "moved changes the record for both kinds at once" % (key, len(slots), slots),
        )
        slot = slots[0]
        self.assertEqual(
            slot, max(widths),
            "asset %s has a %d byte slot holding a %d byte lane -- a field either overruns its "
            "slot or leaves bytes no field claims" % (key, slot, max(widths)),
        )
        self.assertEqual(
            stride, slot * len(want_names),
            "asset %s: stride %d is not %d records of %d byte slots; the header's own "
            "attribute_stride law is broken" % (key, stride, len(want_names), slot),
        )
        self.assertEqual(
            stride, int(res.header.attribute_stride),
            "asset %s: the header derives %d and the rows state %d"
            % (key, res.header.attribute_stride, stride),
        )
        self.assertIn(
            "color", want_names,
            "asset %s has no colour lane at all, so the shader's has_color flag and this file's "
            "colour checks have nothing to read" % key,
        )
        self.assertEqual(
            int(dtype.fields["color"][0].itemsize),
            slot,
            "asset %s: the colour lane is %d bytes in a %d byte slot even though "
            "has_vertex_colors is %s -- the lane is not the full record slot the shaders read"
            % (key, int(dtype.fields["color"][0].itemsize), slot, res.has_vertex_colors),
        )
        # One stream, sized by both kinds. This is the claim the whole file rests on.
        counts = (
            np.asarray(rows["num_verts"], dtype=np.int64)
            + np.asarray(rows["num_voxels"], dtype=np.int64)
        )
        records = int(counts.sum())
        stream_bytes = int(np.asarray(res.attributes).shape[0])
        self.assertEqual(
            records * stride,
            stream_bytes,
            "asset %s: %d mesh vertices plus %d voxels at stride %d need %d bytes, the array is "
            "%d -- a per-kind stream is back"
            % (key, int(np.asarray(rows["num_verts"]).sum()),
               int(np.asarray(rows["num_voxels"]).sum()), stride, records * stride, stream_bytes),
        )
        # The row spans do more than fit: sorted by start they TILE the stream, with no gap, no
        # overlap and no overrun. A representation that stores no records sits at the end offset
        # with a zero length span, which is why the bound is asked of each row's own count rather
        # than of a bare ``offset + stride`` -- that form reads the last proxy as an overrun.
        offsets = np.asarray(rows["attribute_offset"], dtype=np.int64)
        spans = sorted(
            (int(offsets[i]), int(offsets[i] + counts[i] * stride))
            for i in range(int(counts.shape[0])) if int(counts[i]) > 0
        )
        self.assertTrue(spans, "asset %s has no non-empty attribute span" % key)
        cursor = 0
        for start, end in spans:
            self.assertEqual(
                start, cursor,
                "asset %s: attribute spans do not tile the stream -- a span starts at %d where "
                "the previous one ended at %d" % (key, start, cursor),
            )
            cursor = end
        self.assertEqual(
            cursor, stream_bytes,
            "asset %s: the row spans cover %d of %d stream bytes" % (key, cursor, stream_bytes),
        )
        return {
            "stride": stride,
            "slot": slot,
            "lanes": len(want_names),
            "records": records,
            "rows": int(rows.shape[0]),
            "spans": len(spans),
        }

    def test_asset_D_attribute_stream_is_one_stream_with_one_law(self):
        # type: () -> None
        facts = self.law("D")
        self.assertGreater(facts["rows"], 1, "D is too small to prove the stream law")
        self.assertGreater(facts["records"], 0, "D stores no attribute records at all")
        print("  asset D stream: %d rows, %d records, stride %d = %d slots x %d lanes"
              % (facts["rows"], facts["records"], facts["stride"], facts["slot"], facts["lanes"]))

    def test_asset_A_attribute_stream_is_one_stream_with_one_law(self):
        # type: () -> None
        """The larger container, on the tier that is documented to decode it (see ``SHIPPED_KEYS``)."""
        if not FULL:
            raise unittest.SkipTest("10.8: decoding asset A costs 1.20 s and the default run answers on tier D")
        facts = self.law("A")
        self.assertGreater(facts["records"], 1000000, "A no longer carries a large shared stream")


class ColorStreamPresenceTest(unittest.TestCase):
    """``has_color`` answers whether a colour stream exists, not what it says.

    Three shader rules key off this one flag: the opacity gate, the blue lane of
    the semantic vertex-colour mode, and the reading of the voxel normal byte. The
    upload raised it from ``any(rgb != 0)`` instead, so a representation whose colour is
    legitimately black -- or a representation coloured pure white by the author but with the
    anisotropy byte only in alpha -- lost all three and rendered exactly like a
    representation with no colour stream at all. Alpha is a real lane of the stream, so
    presence is the only question the flag was ever entitled to answer.
    """

    def mesh(self, colors):
        # type: (object) -> Geometry
        return Geometry(
            representation_index=11,
            kind="mesh",
            space="local",
            lod_error=0.0,
            positions=np.zeros((4, 3), dtype=np.float32),
            indices=np.asarray([0, 1, 2, 0, 2, 3], dtype=np.uint32),
            normals=np.tile(np.asarray([0.0, 0.0, 1.0], np.float32), (4, 1)),
            colors=None if colors is None else np.asarray(colors, np.float32).reshape(-1, 4),
        )

    def colours(self, value):
        # type: (float) -> np.ndarray
        return np.tile(np.asarray([value, value, value, value], np.float32), (4, 1))

    def test_a_black_colour_stream_is_still_a_stream(self):
        # type: () -> None
        _block, _indices, meta = render_geometry.build_vertex_block(
            self.mesh(self.colours(0.0))
        )
        self.assertTrue(
            meta["has_color"],
            "a representation whose colour is black was handed to the shaders as though it "
            "had no colour stream, so its alpha lane stopped gating opacity",
        )

    def test_an_absent_colour_stream_is_reported_absent(self):
        # type: () -> None
        _block, _indices, meta = render_geometry.build_vertex_block(self.mesh(None))
        self.assertFalse(meta["has_color"], "no stream, yet the flag was raised")

    def test_a_stream_shorter_than_the_vertex_count_is_refused(self):
        # type: () -> None
        geo = self.mesh(self.colours(1.0))
        geo.colors = geo.colors[:3]
        with self.assertRaises(render_geometry.GeometryUploadError):
            render_geometry.build_vertex_block(geo)


class CollapseGuardTest(unittest.TestCase):
    """10.12's other half: an unusable column must raise, never degrade to one colour.

    These cases are built from ``core.model.Geometry`` directly, so they need no
    asset and no device and they stay executable on any machine.
    """

    def voxel(self, material, counts=None, rows=None, voxels=None):
        # type: (list, object, object, int) -> Geometry
        geo = Geometry(
            representation_index=7,
            kind="voxel",
            space="local",
            lod_error=0.1,
            positions=np.zeros((int(voxels or 0), 3), dtype=np.float32),
            element_material=np.asarray(material, dtype=np.uint32),
            brick_counts=np.zeros(0, dtype=np.int32)
            if counts is None
            else np.asarray(counts, dtype=np.int32),
            voxel_brick_index=np.zeros(0, dtype=np.int64)
            if rows is None
            else np.asarray(rows, dtype=np.int64),
        )
        return geo

    def test_a_per_brick_column_without_a_brick_map_raises(self):
        # type: () -> None
        geo = self.voxel([3, 1], voxels=8)
        with self.assertRaises(render_geometry.GeometryUploadError):
            render_geometry.element_ranges(geo, 8 * render_voxel.INDICES_PER_VOXEL)

    def test_a_size_disagreement_raises_instead_of_flattening(self):
        # type: () -> None
        geo = self.voxel([3, 1], counts=[4, 9], voxels=8)
        with self.assertRaises(render_geometry.GeometryUploadError):
            render_geometry.element_ranges(geo, 8 * render_voxel.INDICES_PER_VOXEL)

    def test_the_two_expansions_of_a_brick_column_agree_here_too(self):
        # type: () -> None
        geo = self.voxel([3, 1], counts=[3, 2], rows=[0, 0, 0, 1, 1], voxels=5)
        ranges = render_geometry.element_ranges(geo, 5 * render_voxel.INDICES_PER_VOXEL)
        drawn = column_from_ranges(ranges, 5, render_voxel.INDICES_PER_VOXEL)
        np.testing.assert_array_equal(drawn, np.asarray([3, 3, 3, 1, 1], np.uint32))

    def test_an_empty_column_is_the_one_honest_single_run(self):
        # type: () -> None
        geo = self.voxel([], voxels=4)
        ranges = render_geometry.element_ranges(geo, 4 * render_voxel.INDICES_PER_VOXEL)
        self.assertEqual(len(ranges), 1)
        self.assertEqual(int(ranges[0].first_element), 0)
        self.assertEqual(int(ranges[0].count), 4 * render_voxel.INDICES_PER_VOXEL)
        self.assertEqual(int(ranges[0].material_index), 0)

    def test_a_mesh_column_of_the_wrong_length_raises(self):
        # type: () -> None
        geo = Geometry(
            representation_index=8,
            kind="mesh",
            space="local",
            lod_error=0.0,
            positions=np.zeros((9, 3), dtype=np.float32),
            indices=np.arange(9, dtype=np.uint32),
            element_material=np.asarray([0, 1], dtype=np.uint32),
        )
        with self.assertRaises(render_geometry.GeometryUploadError):
            render_geometry.element_ranges(geo, 9)


def main():
    # type: () -> int
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    elapsed = time.perf_counter() - start
    print("")
    for (key, label), seconds in sorted(_STAGE.items()):
        print("  %-6s %-28s %8.1f ms" % (key, label, seconds * 1000.0))
    print("  %-35s %8.1f ms" % ("module total", elapsed * 1000.0))
    print(
        "SUMMARY ran=%d failures=%d errors=%d skipped=%d wall_ms=%d budget_ms=%d"
        % (
            result.testsRun,
            len(result.failures),
            len(result.errors),
            len(getattr(result, "skipped", [])),
            round(elapsed * 1000.0),
            round(SUITE_BUDGET_SECONDS * 1000.0),
        )
    )
    if elapsed > SUITE_BUDGET_SECONDS:
        print("FAIL: the module must stay under %g s" % SUITE_BUDGET_SECONDS)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
