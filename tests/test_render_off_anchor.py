"""The shipped picture is pinned to a number that predates this build (GUARD (c)).

docs/CONTRACT.md 10.101 rules that while the Advanced Render Pipeline is off the viewport must
not move one byte of the shipping path. Every case enforcing that rule today --
``tests/test_advrender_parity.py:841`` and ``:861``, ``tests/test_advrender_acceptance.py:608``
-- captures its "reference" frame from the **same process and the same build** as the frame under
test. That shape is right for its own question ("did arming the bypass leave a trace?") and is
structurally blind to the owner's sentence: a build whose shipped path simply draws a different
picture passes all of them, because both halves of every comparison moved together. An audit of
that gap (``GUARD.md`` sections (a), (c), (d)) proved it by shifting ``SKY_TOP`` in
``atreeviewer/render/shaders/background.wgsl`` by 3/255 -- pixel-visible, zero ARP involvement --
and watching 21 parity cases and the acceptance case stay green.

This file closes the gap with an **absolute anchor**: digests frozen in
``tests/fixtures/render_off_golden.json`` and repeated as literals below, measured on
deterministic scenes the render layer builds itself. They predate the build, so they can disagree
with it, which is the one property a within-run reference cannot have.

How the anchor resists the three ways an anchor rots:

* **Self-reference.** Every frozen number is committed twice, as fixture and as literal, and
  :class:`RenderOffGoldenFileTest` fails if the two homes disagree, so satisfying the gate takes
  an edit in two files that a reviewer sees. Nothing in ``tests/`` may re-record either: the same
  class AST-scans every test module for a write reaching the fixture, the rule that already keeps
  ``tools/pixel_baseline`` out of reach (``tests/test_static_checks.py:391``). This module imports
  nothing from ``tools`` either, which that same check enforces.
* **Neutering.** The archived desktop gate accepts ``--baseline-subset ""`` and still exits 0.
  Here the cell set is a literal dict that no name can shrink, and one case asserts the module
  reads exactly two environment variables, neither of which selects cells. The one override,
  :data:`FOREIGN_FLAG`, is refused outright when the live adapter is the adapter the golden was
  cut on, so it cannot rescue a regression on the machine the regression would be introduced on.
* **Silent emptiness.** The audit measured ``OK (skipped=5)``: real-pixel cases that skip, and
  skip, and report success. :class:`RenderOffTierProofTest` fails a run that set
  ``ATREEVIEWER_FULL=1`` and then measured nothing -- with or without an adapter answering -- and
  every skip sentence in this file has to contain the phrase that names the protection it
  withdraws, which :class:`RenderOffGoldenFileTest` checks off the syntax tree.

Byte-exact, never tolerance-based: the comparison is ``sha256(readback.tobytes())`` plus literal
per-texel byte checks plus literal empty-texel counts. One texel of one channel moves the hash, so
the counterexample cannot pass here: this file was seen red on a single 1/255 step of ``SKY_TOP``,
one tenth of the step the audit used. A changed-texel count appears in the failure text as a
diagnosis and is never compared against a limit.

No cell touches ``assets/``: every scene is ``atreeviewer/render/_fake.py`` plus deterministic
numpy placements, so a re-bake of a shipped asset cannot move a digest. That matters, because the
five archived desktop baselines look like a different bake than the file on disk
(``tools/visual_acceptance.py:432`` records 5 889 654 bytes / 167 representations against the
6 814 485 bytes / 170 representations on disk and in ``docs/CONTRACT.md:8476``).

Tiers follow the rest of the render suites: ``ATREEVIEWER_FULL=1`` plus a live adapter own the
pixel cases; the integrity and constant classes always run.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for _entry in (ROOT, HERE):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import harness  # noqa: E402
import numpy as np  # noqa: E402

#: The delivered tier runs no device probe, so the frozen pixels cost it nothing.
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: The only override this file reads. What it can do, and cannot, is :func:`anchor_disposition`.
FOREIGN_FLAG = "ATREEVIEWER_ANCHOR_FOREIGN"

#: Where the digests are frozen, and what they were frozen over.
GOLDEN_NAME = "render_off_golden.json"
GOLDEN_PATH = os.path.join(HERE, "fixtures", GOLDEN_NAME)
GOLDEN_SCHEMA = "atreeviewer-render-off-golden/1"
#: This file, by name, because three rules below read it as data.
SELF = "test_render_off_anchor.py"
WIDTH = 240
HEIGHT = 180

#: The second home of every frozen digest. A mismatch message prints these, so the number a
#: failing build is judged against is in the reviewable source and not only in a blob.
GOLDEN_SHA256 = {
    "ship-reference": "40dc09f6b4923c78cb4edda65a5be2fd07d718ab3ebb819e5bb93c551d100e38",
    "ship-background-off": "1e55876af2a373005a6cc9ab87c0837c4656a17b86a0ac8b6681769b9f2fc91a",
    "ship-voxel-brick": "e08e8bc6932e158931345902aa7900d06dd95364f34dd8236f4100ad733f388e",
    "ship-materials-unbound": "bc14fcbb7ca9826fb4b6fa648f4d6557e27e30ad6ce31a99f06536a7a37a0e40",
    "ship-leaves-146": "6eb75d1cb1c8701b5dcbaf82a581958dbc07bec23d7ba9c18ed7c823d36205a6",
    "ship-draw-all": "f166c931794dca566cc29ba9ec0a13bf28e306cd5be1d8569caddd774afd9405",
    "ship-draw-all-brick": "1d641b031ba90aa9070b1e0c3f44c2e26f790a5019ad11540314568d417a56ec",
    "ship-compute-backend": "e6e7926a3f96dc0f7b19fb57cb7b572e29851d2c812b4903409282e31f920429",
    "ship-selection-highlight": "56e54d2e99c49a144ebe2a8db94a897e5e80068e6148719cc65167167d0a7068",
}

#: Draw-set sizes and empty-texel counts per cell. A cell whose draw count moved changed its
#: *frame* even where a hash went unnoticed, and this is the evidence a cell drew anything at all:
#: ``ship-materials-unbound`` is pinned at zero draws deliberately (see :data:`CELL_NOTES`).
GOLDEN_COUNTS = {
    "ship-reference": {"items": 2, "draws": 3, "alpha_zero": 0, "rgb_zero": 0},
    "ship-background-off": {"items": 2, "draws": 3, "alpha_zero": 35693, "rgb_zero": 35693},
    "ship-voxel-brick": {"items": 2, "draws": 3, "alpha_zero": 0, "rgb_zero": 0},
    "ship-materials-unbound": {"items": 2, "draws": 0, "alpha_zero": 0, "rgb_zero": 0},
    "ship-leaves-146": {"items": 146, "draws": 146, "alpha_zero": 0, "rgb_zero": 0},
    "ship-draw-all": {"items": 292, "draws": 438, "alpha_zero": 0, "rgb_zero": 0},
    "ship-draw-all-brick": {"items": 292, "draws": 438, "alpha_zero": 0, "rgb_zero": 0},
    "ship-compute-backend": {"items": 2, "draws": 3, "alpha_zero": 0, "rgb_zero": 0},
    "ship-selection-highlight": {"items": 2, "draws": 3, "alpha_zero": 35693, "rgb_zero": 35693},
}

#: Six texels per cell as literal bytes. The hash says the frame moved; these say where, and they
#: hold the empty texels of a background-less frame at the literal ``(0, 0, 0, 0)`` -- asserted as
#: bytes, never as ``renderer.NO_BACKGROUND_CLEAR``, so the two cannot drift together.
GOLDEN_TEXELS = {
    "ship-reference": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [255, 127, 127, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-background-off": {
        "bottom_left": [0, 0, 0, 0], "bottom_right": [0, 0, 0, 0],
        "centre": [255, 127, 127, 255], "quarter": [0, 0, 0, 0],
        "top_left": [0, 0, 0, 0], "top_right": [0, 0, 0, 0]},
    "ship-voxel-brick": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [255, 127, 127, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-materials-unbound": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [84, 99, 113, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-leaves-146": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [255, 127, 127, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-draw-all": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [159, 150, 249, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-draw-all-brick": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [159, 150, 249, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-compute-backend": {
        "bottom_left": [67, 83, 99, 255], "bottom_right": [67, 83, 99, 255],
        "centre": [255, 127, 127, 255], "quarter": [100, 113, 126, 255],
        "top_left": [115, 127, 138, 255], "top_right": [114, 126, 137, 255]},
    "ship-selection-highlight": {
        "bottom_left": [0, 0, 0, 0], "bottom_right": [0, 0, 0, 0],
        "centre": [64, 203, 152, 255], "quarter": [0, 0, 0, 0],
        "top_left": [0, 0, 0, 0], "top_right": [0, 0, 0, 0]},
}

#: Which configuration axis each cell anchors, so "the matrix covers it" is readable off the file
#: instead of inferred from a loop.
CELL_NOTES = {
    "ship-reference": "the shipped frame of the parity scene: background ramp on, materials "
                      "bound, granularity voxel, hardware voxel backend",
    "ship-background-off": "the background switch down, so the empty texels are the literal "
                           "transparent black of a frame with no clear colour",
    "ship-voxel-brick": "voxel_granularity voxel_brick on the fake brick representation",
    "ship-materials-unbound": "no set_materials call, so _rebuild_draws binds no rows and the "
                              "frame is the sky pass alone: draws == 0 is asserted here rather "
                              "than assumed, because a cell that renders nothing passes any "
                              "pixel hash it is handed",
    "ship-leaves-146": "a 146 placement leaf set, the instance count of the shipped asset, "
                       "against the two items every existing identity case draws",
    "ship-draw-all": "the drawn-all analogue: 146 mesh leaves plus 146 voxel placements, 292 "
                     "items over 438 submitted draw records",
    "ship-draw-all-brick": "the same 292 item set at voxel_brick granularity",
    "ship-compute-backend": "voxel_backend compute instead of the hardware box path",
    "ship-selection-highlight": "the selection highlight baked over a background-less frame, "
                                "which is the shape ArpOffDeviceParityTest renders",
}

#: Cells whose pictures must differ, each naming the axis that owes the difference. This is the
#: non-vacuity half of GUARD (c) item 3: without it a cell that stopped drawing, or a switch that
#: went inert, leaves the digest table looking like a passing matrix.
DIFFERENCE_PAIRS = (
    ("ship-reference", "ship-background-off", "the background switch"),
    ("ship-reference", "ship-voxel-brick", "voxel_granularity voxel vs voxel_brick"),
    ("ship-reference", "ship-materials-unbound", "materials bound vs unbound"),
    ("ship-reference", "ship-leaves-146", "the node set"),
    ("ship-reference", "ship-compute-backend", "voxel_backend hardware vs compute"),
    ("ship-reference", "ship-selection-highlight", "the background switch and the highlight"),
    ("ship-leaves-146", "ship-draw-all", "mesh leaves alone vs leaves plus voxel placements"),
    ("ship-draw-all", "ship-draw-all-brick", "voxel_granularity at the large node set"),
    ("ship-background-off", "ship-selection-highlight", "the selection highlight"),
)

#: The adapter the golden was cut on. :func:`device_identity_matches` compares every field except
#: ``description`` -- a driver update on the same card is the most likely honest difference, and
#: the value is printed in full by both the mismatch note and the skip reason either way.
GOLDEN_DEVICE = {
    "adapter_type": "DiscreteGPU",
    "backend": "Vulkan",
    "description": "621.47",
    "device": "NVIDIA GeForce RTX 4070 SUPER",
    "device_features": ["primitive-index"],
    "msaa_samples": 4,
    "requested_features": ["primitive-index"],
    "summary": "NVIDIA GeForce RTX 4070 SUPER (DiscreteGPU) via Vulkan",
    "vendor": "NVIDIA",
    "wgpu": "0.33.0",
}

#: The identity fields that decide whether a mismatch is about the code or about the box.
#: ``description`` is excluded from the comparison, never from the report.
IDENTITY_FIELDS = (
    "summary", "backend", "vendor", "device", "adapter_type", "wgpu", "msaa_samples",
    "device_features", "requested_features",
)

#: The frame uniform of an untouched session, frozen as bytes rather than as a lane comparison.
GOLDEN_UNIFORM_SHA256 = "add0ba40e9b5e5a3f3707627b468a024d68ddda9eac2755718a9c8e30ec25585"
GOLDEN_UNIFORM_LANES = 56
GOLDEN_UNIFORM_BYTES = 224

#: The shipped ramp endpoints and the background-less clear, as bytes. The ramp is what the
#: counterexample mutation moved.
SKY_TOP_BYTES = (189, 195, 199)
GROUND_BOTTOM_BYTES = (44, 62, 80)
NO_BACKGROUND_CLEAR_BYTES = (0, 0, 0, 0)
NO_BACKGROUND_CLEAR_VALUES = (0.0, 0.0, 0.0, 0.0)

#: The light block of ``geometry.pack_frame_uniform``, written out rather than imported, for the
#: same reason as the clear colour: a rule that reads its own expectation from the module under
#: test is the rule that moved with the mutation.
PACKER_LIGHT_DIR = (0.466, 0.744, 0.478)
PACKER_LIGHT_COLOR = (0.82, 0.82, 0.78)
PACKER_AMBIENT = (0.28, 0.28, 0.30)

#: The variables this module is allowed to read from the environment, and no more.
ALLOWED_ENVIRONMENT = ("ATREEVIEWER_FULL", "ATREEVIEWER_ANCHOR_FOREIGN")

_STATE = {}
#: Filled by the device tier with every cell it actually rendered and hashed.
MEASURED = {}


# ---------------------------------------------------------------------------
# The anchor's rules, as functions so the default tier can test them.
# ---------------------------------------------------------------------------

def sha256_of(payload) -> str:
    """The frozen hash: sha256 over exactly these bytes, with no dtype coercion.

    No ``np.asarray(x, np.uint8)`` anywhere in this path. That cast *truncates* a float32 lane to
    its low byte, so hashing the frame uniform through it produced a 56 byte stream instead of 224
    and a digest that no reader could reproduce from the recorded hex. An anchor whose byte stream
    depends on who coerced it last is not an anchor, so the recorder and this file agree on
    ``tobytes()`` of the array as the renderer returned it.
    """
    if hasattr(payload, "tobytes"):
        return hashlib.sha256(np.ascontiguousarray(payload).tobytes()).hexdigest()
    return hashlib.sha256(bytes(payload)).hexdigest()


def device_identity_matches(live, frozen) -> bool:
    """True when ``live`` is the adapter the golden was cut on, field by field."""
    live = dict(live or {})
    frozen = dict(frozen or {})
    live["device_features"] = sorted(live.get("device_features") or [])
    frozen["device_features"] = sorted(frozen.get("device_features") or [])
    return all(live.get(field) == frozen.get(field) for field in IDENTITY_FIELDS)


def anchor_disposition(mismatch, identity_is_frozen, foreign_override) -> str:
    """What a digest mismatch means, as a decision readable without a GPU.

    * no mismatch -> ``"pass"``;
    * mismatch on the frozen adapter -> ``"fail"``, and the override cannot change that. This is
      the branch that has to be unrescuable: the same box reproduces its own pixels, so a
      difference here is a change to the shipped path and nothing else;
    * mismatch on some other adapter -> ``"fail"`` unless the operator said out loud that this is
      foreign hardware, and then ``"skip"`` with a reason naming what the run stops protecting.
    """
    if not mismatch:
        return "pass"
    if identity_is_frozen:
        return "fail"
    return "skip" if foreign_override else "fail"


def read_golden(path=None):
    """Parse the fixture, refusing a shape this file does not understand."""
    with io.open(path or GOLDEN_PATH, "r", encoding="utf-8") as handle:
        golden = json.load(handle)
    if not isinstance(golden, dict) or golden.get("schema") != GOLDEN_SCHEMA:
        harness.fail("%s is not a %s document" % (GOLDEN_NAME, GOLDEN_SCHEMA))
    return golden


# ---------------------------------------------------------------------------
# The scenes: deterministic, synthetic, no asset, and never mentioning the ARP switch.
# ---------------------------------------------------------------------------

def leaf_placements(count, spread=1.9):
    """``count`` distinct translations, derived from the index alone.

    A grid walk with a per index depth jitter, so the placement set is a pure function of
    ``count``: no random stream, no wall clock, no iteration over a set. 146 is the instance count
    of the shipped asset and the number the audit found untested -- every existing identity case
    draws two items, so a change that only shows at scale walked through all of them.
    """
    side = int(count ** 0.5) + 1
    out = []
    for index in range(int(count)):
        row = index // side
        col = index % side
        matrix = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        matrix[0, 3] = (col - side / 2.0 + 0.5) * spread / side
        matrix[1, 3] = 0.5 - (row - side / 2.0 + 0.5) * spread / side
        matrix[2, 3] = -0.15 + 0.4 * ((index % 5) / 4.0)
        out.append(matrix)
    return out


def brick_placements(count):
    """``count`` placements of one brick voxel representation, by the same index-only rule."""
    out = []
    for index in range(int(count)):
        matrix = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        matrix[0, 3] = -0.9 + 1.8 * ((index % 7) / 6.0)
        matrix[1, 3] = -0.9 + 1.8 * ((index % 5) / 4.0)
        matrix[2, 3] = 0.35 * ((index % 3) - 1)
        out.append(matrix)
    return out


def build_renderer(spec, device):
    """A ``ViewerRenderer`` on one frozen scene.

    Materials before items, for the reason ``Controller._frame`` gives and the reason
    ``ship-materials-unbound`` draws nothing: ``_rebuild_draws`` skips an item whose material bind
    group is missing. The granularity reaches the buffers through ``upload``'s ``unit``, exactly as
    ``Controller._frame`` hands it ``self._voxel_granularity`` (``cli/controller.py:4743``), and the
    renderer setter runs too so the frame reports the unit it drew -- a setter alone would leave
    the buffers built per voxel and the cell would be the voxel cell under a wrong name.
    """
    from atreeviewer.render import _fake, camera_util, offscreen
    from atreeviewer.render import geometry as geometry_module

    renderer = offscreen.make_renderer(WIDTH, HEIGHT, device=device)
    (cube, voxels), transforms, table, _flags = _fake.fake_scene()
    cache = renderer.geometry_cache
    granularity = spec.get("granularity", "voxel")
    renderer.set_voxel_backend(spec.get("backend", "hardware"))
    renderer.set_voxel_granularity(granularity)

    bounds_parts = []
    items = []
    leaves = int(spec.get("leaves", 0))
    bricks = int(spec.get("bricks", 0))
    if leaves:
        small = _fake.cube_geometry(representation_index=1, half=0.09, with_uv=1,
                                    with_colors=True)
        for index, matrix in enumerate(leaf_placements(leaves)):
            geo = cache.upload(small, matrix, granularity)
            items.append(geometry_module.RenderItem(geo=geo, node=index + 1,
                                                   representation_index=1))
            bounds_parts.append(_fake.transformed_bounds([small], [matrix]))
    else:
        cube_geo = cache.upload(cube, transforms[0], granularity)
        voxel_geo = cache.upload(voxels, transforms[1], granularity)
        items.append(geometry_module.RenderItem(geo=cube_geo, node=1,
                                               representation_index=1))
        items.append(geometry_module.RenderItem(geo=voxel_geo, node=2,
                                               representation_index=2))
        bounds_parts.append(_fake.transformed_bounds([cube, voxels], transforms))
    for index, matrix in enumerate(brick_placements(bricks)):
        geo = cache.upload(voxels, matrix, granularity)
        items.append(geometry_module.RenderItem(geo=geo, node=1000 + index,
                                               representation_index=2))
        bounds_parts.append(_fake.transformed_bounds([voxels], [matrix]))

    if spec.get("materials", True):
        renderer.set_materials(table)
    renderer.set_items(items)
    lows = np.min(np.stack([part[0] for part in bounds_parts]), axis=0)
    highs = np.max(np.stack([part[1] for part in bounds_parts]), axis=0)
    renderer.set_camera(*camera_util.fit_view(
        np.stack([lows, highs]).astype(np.float32), WIDTH / float(HEIGHT))[:3])
    renderer.set_background_enabled(bool(spec.get("background", True)))
    renderer.set_debug_layers([])
    if spec.get("highlight"):
        renderer.set_selection_highlight(True)
        renderer.set_debug_selection([1, 2])
    return renderer, len(items)


#: One entry per key of :data:`GOLDEN_SHA256`; :class:`RenderOffGoldenFileTest` refuses a cell
#: with a spec but no digest or the other way round. The axes the audit listed as unprotected are
#: named here, so the matrix and the claim about it cannot drift apart.
CELL_SPECS = {
    "ship-reference": {},
    "ship-background-off": {"background": False},
    "ship-voxel-brick": {"granularity": "voxel_brick"},
    "ship-materials-unbound": {"materials": False},
    "ship-leaves-146": {"leaves": 146},
    "ship-draw-all": {"leaves": 146, "bricks": 146},
    "ship-draw-all-brick": {"leaves": 146, "bricks": 146, "granularity": "voxel_brick"},
    "ship-compute-backend": {"backend": "compute"},
    "ship-selection-highlight": {"background": False, "highlight": True},
}


def render_cell(name, device):
    """Render one frozen cell to ``(array, meta)``: three frames, a read, one repeat read."""
    if name not in CELL_SPECS:
        harness.fail("%s is not an anchored cell" % name)
    renderer, items = build_renderer(CELL_SPECS[name], device)
    try:
        for _ in range(3):
            renderer.render()
        first = renderer.read_pixels().copy()
        renderer.render()
        again = renderer.read_pixels().copy()
        stats = renderer.stats()
    finally:
        renderer.dispose()
    meta = {
        "items": int(items),
        "draws": int(stats.get("draws", 0) or 0),
        "alpha_zero": int((first[:, :, 3] == 0).sum()),
        "rgb_zero": int(((first[:, :, 0] == 0) & (first[:, :, 1] == 0)
                         & (first[:, :, 2] == 0)).sum()),
        "size": [int(first.shape[1]), int(first.shape[0])],
        "stable": bool(first.tobytes() == again.tobytes()),
        "voxel_backend": str(stats.get("voxel_backend", "")),
        "voxel_granularity": str(stats.get("voxel_granularity", "")),
        "arp_enabled": bool((stats.get("arp") or {}).get("enabled")),
    }
    return first, meta


def texels_of(array):
    """The six sampled texels of :data:`GOLDEN_TEXELS`, as plain int lists."""
    return {
        "top_left": array[0, 0].tolist(),
        "top_right": array[0, WIDTH - 1].tolist(),
        "bottom_left": array[HEIGHT - 1, 0].tolist(),
        "bottom_right": array[HEIGHT - 1, WIDTH - 1].tolist(),
        "centre": array[HEIGHT // 2, WIDTH // 2].tolist(),
        "quarter": array[HEIGHT // 4, WIDTH // 4].tolist(),
    }


def live_device_identity():
    """The identity fields :func:`device_identity_matches` compares, read off this machine."""
    import wgpu
    from atreeviewer.render import device as device_util

    report = device_util.describe()
    _adapter, device, _queue = device_util.get_device()
    return {
        "summary": str(report.get("summary", "")),
        "backend": str(report.get("backend", "")),
        "vendor": str(report.get("vendor", "")),
        "device": str(report.get("device", "")),
        "adapter_type": str(report.get("adapter_type", "")),
        "description": str(report.get("description", "")),
        "wgpu": str(getattr(wgpu, "__version__", "")),
        "msaa_samples": int(report.get("msaa_samples", 0) or 0),
        "requested_features": sorted(report.get("requested_features") or []),
        "device_features": sorted(getattr(device, "features", []) or []),
    }


def _module_definition(tree, name):
    """The single module level ``name = ...`` target of a tree, or ``None`` when it is not unique.

    Returning ``None`` for zero *or* several is what the write scan needs: the rule tolerates exactly
    one binding of the golden path -- the definition in this file -- and reads every other shape,
    including a second assignment to the same name, as a rebinding.
    """
    found = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id == name:
                found.append(target)
    return found[0] if len(found) == 1 else None


def _decorator_name(dec):
    """The trailing attribute of a decorator call, or its bare name, without a guess.

    Both ``@unittest.skipUnless(...)`` and an unparenthesised decorator reach here, and a rule
    that only understands call decorators would read a plain one as no gate at all.
    """
    func = getattr(dec, "func", dec)
    return getattr(func, "attr", None) or getattr(func, "id", None) or ""


def _module_constants(tree):
    """``{name: value}`` for the module level string assignments of a syntax tree."""
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        value = _fold(node.value, out)
        if value is None:
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                out[target.id] = value
    return out


def _fold(node, constants=None):
    """The literal text of an expression, following module constants, ``+`` and path joins.

    Composition has to be folded because a write reached through ``os.path.join(HERE, "fixtures",
    GOLDEN_NAME)`` is the same write as one with the literal spelled out, and that is the form this
    repository actually uses for its paths.
    """
    constants = constants or {}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _fold(node.left, constants)
        right = _fold(node.right, constants)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("join", "path.join"):
        parts = [_fold(argument, constants) for argument in node.args]
        if parts and all(part is not None for part in parts):
            return "/".join(parts)
    return None


def _string_pool(node, constants=None):
    """Every string this expression contains, joined: the text a skip can produce.

    ``%`` templates, ``.join`` calls and constant folding all reach here, because the rule that
    reads this is about the sentence a user sees, not about the syntax that assembled it.
    """
    constants = constants or {}
    parts = []
    for child in ast.walk(node):
        text = _fold(child, constants)
        if text is not None:
            parts.append(text)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            parts.append(child.value)
    return " ".join(parts)


def _skip_sentences(path):
    """Every skip reason this module can produce, as ``(lineno, text)`` pairs.

    ``self.skipTest``/``cls.skipTest``, a raised ``SkipTest`` (what ``setUpClass`` uses when no
    adapter answers) and the ``message`` of ``skip``/``skipIf``/``skipUnless`` -- positional or by
    keyword, since the decorators in this file pass it positionally.
    """
    with io.open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    constants = _module_constants(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if name in ("skipTest", "SkipTest"):
            if node.args:
                found.append((node.lineno, _string_pool(node.args[0], constants)))
            else:
                found.append((node.lineno, ""))
        elif name in ("skip", "skipIf", "skipUnless"):
            message = node.args[1] if len(node.args) > 1 else None
            for keyword in node.keywords:
                if keyword.arg == "message":
                    message = keyword.value
            found.append((node.lineno,
                          _string_pool(message, constants) if message is not None else ""))
    return found


def _environment_names(path):
    """Every environment variable name a module can read, resolved through its own constants."""
    with io.open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    constants = _module_constants(tree)
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Call, ast.Subscript)):
            continue
        base = node.func if isinstance(node, ast.Call) else node.value
        dotted = ast.dump(base)
        if "environ" not in dotted and "getenv" not in getattr(base, "attr", ""):
            continue
        args = node.args if isinstance(node, ast.Call) else [node.slice]
        if args:
            text = _fold(args[0], constants)
            if text:
                names.add(text)
    return names


def _test_classes(path):
    """``{class: [test method, ...]}`` for one file's TestCase methods, off its syntax tree."""
    with io.open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue

        def derives_test_case(base):
            if isinstance(base, ast.Attribute):
                return base.attr == "TestCase"
            return isinstance(base, ast.Name) and base.id == "TestCase"

        if not any(derives_test_case(base) for base in node.bases):
            continue
        out[node.name] = sorted(child.name for child in node.body
                                if isinstance(child, ast.FunctionDef)
                                and child.name.startswith("test"))
    return out


# ---------------------------------------------------------------------------
# Default tier: the integrity of the anchor, no device.
# ---------------------------------------------------------------------------


class RenderOffGoldenFileTest(unittest.TestCase):
    """The frozen numbers are frozen, twice, and nothing in tests/ can re-record them."""

    @classmethod
    def setUpClass(cls):
        cls.golden = read_golden()

    def test_the_two_homes_of_the_anchor_are_one_number(self):
        """Fixture and literals must agree, cell for cell, texel for texel and count for count.

        This is what turns a re-record into an edit in two files: a case that compared only against
        the fixture could be satisfied by regenerating the fixture, and the scan below is what stops
        the regeneration. The cell set itself is checked three ways so a cell cannot exist as a
        digest with no scene, or as a scene with no digest.
        """
        cells = self.golden.get("cells") or {}
        self.assertEqual(sorted(cells), sorted(GOLDEN_SHA256),
                         "the fixture and this file anchor different cell sets")
        self.assertEqual(sorted(CELL_SPECS), sorted(GOLDEN_SHA256),
                         "a cell has a renderer spec without a frozen digest, or the reverse")
        self.assertEqual(sorted(CELL_NOTES), sorted(GOLDEN_SHA256),
                         "a cell ships without a statement of which axis it anchors")
        self.assertEqual(sorted(GOLDEN_TEXELS), sorted(GOLDEN_SHA256),
                         "a cell has a digest without sampled texels")
        wrong = []
        for name, entry in sorted(cells.items()):
            if entry.get("sha256") != GOLDEN_SHA256[name]:
                wrong.append("%s: fixture %s, literal %s"
                             % (name, entry.get("sha256"), GOLDEN_SHA256[name]))
            if dict(entry.get("texels") or {}) != dict(GOLDEN_TEXELS[name]):
                wrong.append("%s: the fixture texels are not the texels of this file" % name)
            for field, value in sorted(GOLDEN_COUNTS[name].items()):
                if entry.get(field) != value:
                    wrong.append("%s: %s is %r in the fixture and %r here"
                                 % (name, field, entry.get(field), value))
            if list(entry.get("size") or []) != [WIDTH, HEIGHT]:
                wrong.append("%s: sized %s in the fixture, anchored %s"
                             % (name, entry.get("size"), [WIDTH, HEIGHT]))
            if len(str(entry.get("sha256", ""))) != 64:
                wrong.append("%s: digest is not 64 hex characters" % name)
        self.assertEqual([], wrong, "the two homes of the anchor disagree:"
                         + os.linesep + os.linesep.join(wrong))
        self.assertEqual(GOLDEN_DEVICE, dict(self.golden.get("device") or {}),
                         "the device the golden was cut on differs between its two homes")
        uniform = self.golden.get("uniform") or {}
        self.assertEqual(GOLDEN_UNIFORM_SHA256, uniform.get("sha256"),
                         "the frame uniform digest differs between its two homes")
        self.assertEqual(GOLDEN_UNIFORM_SHA256,
                         sha256_of(bytes.fromhex(str(uniform.get("hex", "")))),
                         "the fixture's own hex block does not hash to the fixture's digest, so "
                         "neither number describes those bytes and the anchor is decoration")

    def test_no_test_module_writes_the_frozen_golden(self):
        """A gate that can refresh its own reference is not a gate.

        The rule that already keeps ``tools/pixel_baseline`` out of the suite's reach
        (``tests/test_static_checks.py:391``, which fails a module under ``tests/`` that imports
        ``tools`` or spawns the desktop tool) extended to the file *this* suite anchors on. Modules
        are walked as syntax trees, not grepped, so a write reached through ``json.dump``,
        ``shutil``, ``os.replace`` or a computed path is an offender and a docstring that merely
        names the fixture is not. Three shapes are refused: an unambiguous writer that references
        the golden at all, an ``open`` of the golden in a mode that can store, and a rebinding of
        ``GOLDEN_PATH`` -- the indirect route where a test leaves the file alone but points the
        constant somewhere else. There is no ``--update-golden`` anywhere in the repository: a
        re-record is a hand edit to the fixture and to the dict above, which is the point.
        """
        writers = ("dump", "dumps", "remove", "unlink", "replace", "rename", "write_text",
                   "write_bytes", "copy", "copyfile", "copy2", "move", "rmtree", "mkdir")
        offenders = []
        scanned = 0
        for entry in sorted(os.listdir(HERE)):
            if not entry.startswith("test_") or not entry.endswith(".py"):
                continue
            path = os.path.join(HERE, entry)
            with io.open(path, "r", encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=entry)
            scanned += 1
            constants = _module_constants(tree)
            defining = _module_definition(tree, "GOLDEN_PATH") if entry == SELF else None
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "GOLDEN_PATH" \
                        and isinstance(node.ctx, ast.Store) and node is not defining:
                    offenders.append("%s:%d rebinds GOLDEN_PATH" % (entry, node.lineno))
                if not isinstance(node, ast.Call):
                    continue
                called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                texts = []
                for child in ast.walk(node):
                    if isinstance(child, ast.Name) and child.id in ("GOLDEN_PATH", "GOLDEN_NAME"):
                        texts.append("<golden constant>")
                    else:
                        text = _fold(child, constants)
                        if text:
                            texts.append(text)
                refers = any("render_off_golden" in text or text == "<golden constant>"
                             for text in texts)
                if not refers:
                    continue
                if called in writers:
                    offenders.append("%s:%d calls %s(...) on the frozen golden"
                                     % (entry, node.lineno, called))
                if called != "open":
                    continue
                mode = None
                if len(node.args) > 1:
                    mode = _fold(node.args[1], constants)
                for keyword in node.keywords:
                    if keyword.arg == "mode":
                        mode = _fold(keyword.value, constants)
                if mode is None and (len(node.args) > 1 or any(
                        keyword.arg == "mode" for keyword in node.keywords)):
                    offenders.append("%s:%d opens the golden through a mode this rule cannot read"
                                     % (entry, node.lineno))
                elif mode and any(flag in mode for flag in ("w", "a", "+", "x")):
                    offenders.append("%s:%d opens the golden with mode %r"
                                     % (entry, node.lineno, mode))
        self.assertGreater(scanned, 45,
                           "this rule has to read the whole test tree; it read %d modules"
                           % scanned)
        self.assertEqual([], offenders,
                         "a test module reaches the frozen golden as a destination:"
                         + os.linesep + os.linesep.join(sorted(set(offenders))))

    def test_no_update_path_and_no_selector_narrow_the_anchor(self):
        """The two ways the archived gate gets neutered, refused here by construction.

        ``tools/visual_acceptance.py`` takes ``--baseline-subset ""``, drops every picture from the
        run, and still exits 0 -- the audit counted this as one of three weaknesses. Here the cell
        set is a literal dict that no argument can shrink, and the only thing that can change what a
        run protects is the tier flag. The enforceable form of that claim is an AST walk: every
        environment read of every module under ``tests/`` is resolved to its name, and a name in this
        anchor's own namespace that is not the two this file declares is an offender. Walking beats
        grepping for the same reason the write scan does -- it survives a computed or aliased name --
        and it does not have to exclude the file that lists the forbidden spellings.
        """
        namespace = re.compile(r"ANCHOR|GOLDEN|BASELINE")
        allowed = set(ALLOWED_ENVIRONMENT)
        hits = []
        for entry in sorted(os.listdir(HERE)):
            if not entry.endswith(".py"):
                continue
            read = _environment_names(os.path.join(HERE, entry))
            for variable in sorted(read):
                if not namespace.search(variable):
                    continue
                if entry == SELF and variable in allowed:
                    continue
                hits.append("tests/%s reads %s" % (entry, variable))
        self.assertEqual([], hits,
                         "an anchor a name can shrink is an anchor only while nobody types it:"
                         + os.linesep + os.linesep.join(hits))
        mine = _environment_names(os.path.join(HERE, SELF))
        self.assertEqual(allowed, mine,
                         "this gate now reads an environment variable outside the tier flag and the "
                         "foreign-adapter override, so which cells it protects depends on how it was "
                         "invoked: %s" % sorted(mine))
        self.assertEqual(9, len(GOLDEN_SHA256),
                         "the cell count is quoted in the pixel tier's own assertion text, so a "
                         "cell has to be added on purpose and not by accident")
        for entry in sorted(os.listdir(os.path.join(ROOT, "tools"))):
            if not entry.endswith(".py"):
                continue
            with io.open(os.path.join(ROOT, "tools", entry), "r", encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn(GOLDEN_NAME, text,
                             "tools/%s touches the frozen golden, so the anchor has a writer and the "
                             "refusal above is decoration" % entry)

    def test_every_skip_in_this_file_says_what_it_stops_protecting(self):
        """A skip that reads as a pass is the hole this file exists to close.

        The audit measured ``OK (skipped=5)`` on the delivered tier: five real-pixel identity cases
        that withheld their guarantee without saying so. The rule runs on this module's own skip
        sentences, off the syntax tree, with the ``%`` templates and the module constants folded
        back into the text a reader would actually see.
        """
        sentences = _skip_sentences(os.path.join(HERE, SELF))
        self.assertGreaterEqual(len(sentences), 4,
                                "this file gates a device tier, so it has to have skip sentences "
                                "to read; found %d" % len(sentences))
        bare = [lineno for lineno, text in sentences if "stops protecting" not in text]
        self.assertEqual([], bare,
                         "the skip reasons at lines %s do not name the protection they withdraw, "
                         "so a green run could be hiding an unanchored picture" % (bare,))

    def test_the_anchor_classes_are_all_present_and_the_pixel_tier_is_gated(self):
        """The five remediation items, checked as structure rather than as good intentions.

        Three of the classes need an adapter and are therefore gated on the tier; the integrity and
        constant classes are the ones that must always run, because a guard that only fires in the
        tier that needs a GPU is the guard the audit found already absent.
        """
        classes = _test_classes(os.path.join(HERE, SELF))
        for name in ("RenderOffGoldenFileTest", "RenderOffConstantTest",
                     "RenderOffPixelAnchorTest", "RenderOffExternalProofTest",
                     "RenderOffTierProofTest"):
            self.assertIn(name, classes, "a class of this guard is gone: %s" % name)
            self.assertGreaterEqual(len(classes[name]), 1, "%s has no test methods" % name)
        with io.open(os.path.join(HERE, SELF), "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        gated = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and any(
                    _decorator_name(dec) == "skipUnless" for dec in node.decorator_list):
                gated.add(node.name)
        for name in ("RenderOffPixelAnchorTest", "RenderOffExternalProofTest"):
            self.assertIn(name, gated, "%s lost the tier gate that keeps it off the delivered run, "
                                       "where no adapter is probed" % name)
        for name in ("RenderOffGoldenFileTest", "RenderOffConstantTest",
                     "RenderOffTierProofTest"):
            self.assertNotIn(name, gated,
                             "%s is gated as a whole now, and it carries a case that has to run "
                             "without an adapter: the delivered tier would stop reading it entirely"
                             % name)
        methods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and any(
                    _decorator_name(dec) == "skipUnless" for dec in node.decorator_list):
                methods.add(node.name)
        self.assertIn("test_the_full_tier_measured_every_anchored_cell", methods,
                      "the ledger case lost its own gate, so it would report a failure on the "
                      "delivered tier, where measuring nothing is the intended behaviour")


class RenderOffConstantTest(unittest.TestCase):
    """Shipped-path bytes, asserted against literals and never against the constants.

    ``tests/test_render_msaa.py`` builds its clear-colour expectation from ``NO_BACKGROUND_CLEAR``
    itself, which is why it moved with the audit's clear mutation instead of catching it. Nothing
    in this class imports the value it checks, so a constant and a test cannot be changed together
    and still read as a pass.
    """

    def test_the_shipped_sky_ramp_endpoints_are_the_literal_bytes(self):
        """The counterexample mutation was one line of ``background.wgsl``; this reads that line.

        No adapter needed, so it runs in the delivered tier. It is a stricter shape than a pixel
        comparison in one way and weaker in another: it names the constant and its value, which no
        amount of re-baking can blur, and it cannot see a mutation that lands somewhere else in the
        shader -- that half is what :class:`RenderOffPixelAnchorTest` is for. The numbers are parsed
        out of the source, and a form this rule does not understand is a failure rather than a skip,
        so rewriting ``vec3<f32>(189.0 / 255.0, ...)`` as an expression is a visible edit.
        """
        path = os.path.join(ROOT, "atreeviewer", "render", "shaders", "background.wgsl")
        with io.open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        found = {}
        for name in ("SKY_TOP", "GROUND_BOTTOM"):
            match = re.search(
                r"const\s+" + name + r"\s*:\s*vec3<f32>\s*=\s*vec3<f32>\s*\(([^)]*)\)\s*;",
                source)
            self.assertIsNotNone(
                match, "const %s is no longer a vec3<f32> literal of three x/255 terms in "
                "atreeviewer/render/shaders/background.wgsl, so this anchor no longer reads the "
                "colour it was cut over" % name)
            parts = [part.strip() for part in match.group(1).split(",")]
            self.assertEqual(3, len(parts), "%s: %r" % (name, match.group(1)))
            lanes = []
            for part in parts:
                fraction = re.match(r"^(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)$", part)
                self.assertIsNotNone(fraction, "cannot read %r as a byte/255 literal" % part)
                numerator = float(fraction.group(1))
                self.assertEqual(255.0, float(fraction.group(2)),
                                 "%s is no longer expressed over 255: %r" % (name, part))
                self.assertEqual(0.0, numerator % 1.0,
                                 "%s carries a non integer byte value: %r" % (name, part))
                lanes.append(int(numerator))
            found[name] = tuple(lanes)
        self.assertEqual(SKY_TOP_BYTES, found["SKY_TOP"],
                         "the shipped zenith colour moved: the frozen frame hashed over %s and the "
                         "shader now says %s, which is the exact shape of the mutation this guard "
                         "was written for" % (SKY_TOP_BYTES, found["SKY_TOP"]))
        self.assertEqual(GROUND_BOTTOM_BYTES, found["GROUND_BOTTOM"],
                         "the shipped nadir colour moved: frozen over %s, now %s"
                         % (GROUND_BOTTOM_BYTES, found["GROUND_BOTTOM"]))

    def test_the_background_less_clear_is_literal_transparent_black(self):
        """``NO_BACKGROUND_CLEAR`` as source text, never as the imported tuple.

        The measured half of this rule is
        :meth:`RenderOffPixelAnchorTest.test_the_frozen_texels_and_empty_texel_counts_hold`, which
        needs an adapter; this half holds the line in the delivered tier and pins the definition
        site as a plain literal tuple, because a clear that became a computation would let the
        pixel pin be moved by arithmetic instead of by an edit.
        """
        path = os.path.join(ROOT, "atreeviewer", "render", "renderer.py")
        with io.open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
        match = re.search(r"NO_BACKGROUND_CLEAR[^=]*=\s*\(([^)]*)\)", source)
        self.assertIsNotNone(match, "NO_BACKGROUND_CLEAR is no longer assigned a literal tuple")
        values = tuple(float(part.strip()) for part in match.group(1).split(","))
        self.assertEqual(NO_BACKGROUND_CLEAR_VALUES, values,
                         "the clear of a frame with no background moved off %s and is now %s: "
                         "every empty texel of every shipped frame moves with it, including the "
                         "two background-less cells whose digests are frozen below"
                         % (NO_BACKGROUND_CLEAR_VALUES, values))
        self.assertEqual(NO_BACKGROUND_CLEAR_BYTES,
                         tuple(int(round(value * 255.0)) for value in values))
        tree = ast.parse(source)
        sites = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = node.targets
                value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target]
                value = node.value
            else:
                continue
            if any(isinstance(target, ast.Name) and target.id == "NO_BACKGROUND_CLEAR"
                   for target in targets):
                sites.append((node.lineno, value))
        self.assertEqual(1, len(sites),
                         "the clear is assigned %d times, so which one the shipped path reads is no "
                         "longer a fact of this file" % len(sites))
        lineno, value = sites[0]
        self.assertIsInstance(value, ast.Tuple,
                              "the clear is no longer a plain literal tuple at line %d, so the pin "
                              "above would be reading an expression" % lineno)

    def test_the_untouched_frame_uniform_hashes_to_the_frozen_digest(self):
        """224 bytes of the shipped frame, pinned to a number from before this build.

        ``pack_frame_uniform`` is the one shipped-path byte stream reachable without an adapter, and
        the light sits in its reserved lanes 36..47. Three claims: the block hashes to the frozen
        digest, the block has the shape that makes the hash mean something (56 float32 lanes, 224
        bytes), and the block *can* be moved at all -- a deliberately moved light key changes the
        hash. Without the last one the digest could be a constant nobody can perturb.
        """
        from atreeviewer.render import geometry as geometry_module

        common = dict(
            view=np.eye(4, dtype=np.float32),
            proj=np.eye(4, dtype=np.float32),
            eye=np.array([0.5, -1.5, 3.0], dtype=np.float32),
            channel=0,
            srgb_target=0,
            alpha_clip=0.5,
        )
        block = geometry_module.pack_frame_uniform(**common)
        self.assertEqual((GOLDEN_UNIFORM_LANES,), tuple(block.shape), block.shape)
        self.assertEqual(np.dtype(np.float32), block.dtype)
        self.assertEqual(GOLDEN_UNIFORM_BYTES, block.nbytes)
        packed = sha256_of(block)
        self.assertEqual(
            GOLDEN_UNIFORM_SHA256, packed,
            "the frame uniform an untouched session uploads is not the frozen one: the anchor says "
            "%s and this build packs %s, over the lanes %s"
            % (GOLDEN_UNIFORM_SHA256, packed, np.asarray(block).round(6).tolist()))
        self.assertEqual(str(self.golden_uniform_hex()), block.tobytes().hex(),
                         "the recorded byte stream and the packed byte stream disagree even though "
                         "the digest above matched, which cannot happen; one of the two is not "
                         "hashing what it claims")
        moved = geometry_module.pack_frame_uniform(light_dir=(0.0, 1.0, 0.0), **common)
        self.assertNotEqual(packed, sha256_of(moved),
                            "a moved light key did not reach the block, so the frozen hash above is "
                            "a constant that cannot be moved and proves nothing")
        explicit = geometry_module.pack_frame_uniform(
            light_dir=PACKER_LIGHT_DIR, light_color=PACKER_LIGHT_COLOR,
            ambient=PACKER_AMBIENT, **common)
        self.assertEqual(packed, sha256_of(explicit),
                         "the packer's own light defaults are no longer %s / %s / %s, so a session "
                         "that never touched a light key now uploads a different frame than the one "
                         "frozen above" % (PACKER_LIGHT_DIR, PACKER_LIGHT_COLOR, PACKER_AMBIENT))

    def golden_uniform_hex(self):
        """The hex block the fixture records for the same call."""
        return read_golden()["uniform"]["hex"]

    def test_the_foreign_adapter_override_cannot_rescue_the_frozen_box(self):
        """The whole truth table of :func:`anchor_disposition`, which needs no adapter.

        The interesting row is the sixth: on the machine the golden was cut on, a mismatch fails
        *even when the operator has asked for the foreign skip*. That row is what keeps this gate
        from being the neutered one the audit described, and it is the reason the override is worth
        having at all -- it can only ever help a machine that was never going to reproduce the
        pixels anyway.
        """
        self.assertEqual("pass", anchor_disposition(False, True, False))
        self.assertEqual("pass", anchor_disposition(False, True, True))
        self.assertEqual("pass", anchor_disposition(False, False, True))
        self.assertEqual("fail", anchor_disposition(True, True, False))
        self.assertEqual(
            "fail", anchor_disposition(True, True, True),
            "the override rescued a mismatch on the very adapter the golden was cut on, which is "
            "the shape of an empty --baseline-subset: a flag that turns a shipped-path regression "
            "into a green run on the machine that has to catch it")
        self.assertEqual("fail", anchor_disposition(True, False, False))
        self.assertEqual("skip", anchor_disposition(True, False, True))
        frozen = dict(GOLDEN_DEVICE)
        self.assertTrue(device_identity_matches(frozen, frozen))
        self.assertFalse(device_identity_matches(dict(frozen, device_features=[]), frozen),
                         "a device that lost the primitive-index grant reads as the frozen one, and "
                         "docs/CONTRACT.md 10.110 makes that grant a precondition of the promise")
        self.assertFalse(device_identity_matches(dict(frozen, backend="D3D12"), frozen))
        self.assertFalse(device_identity_matches(dict(frozen, wgpu="0.34.0"), frozen))
        self.assertFalse(device_identity_matches(dict(frozen, msaa_samples=1), frozen))
        self.assertTrue(device_identity_matches(dict(frozen, description="999.99"), frozen),
                        "a driver build is excluded from the identity fields on purpose; both the "
                        "failure note and the skip reason print it so the reader can see which case "
                        "they are in")


# ---------------------------------------------------------------------------
# The device tier: the frozen pixels themselves.
# ---------------------------------------------------------------------------

_NO_DEVICE = ("ATREEVIEWER_FULL=1 and a live adapter own the frozen pixels, so this tier stops "
              "protecting the one claim the within-run parity cases cannot make: that the shipped "
              "picture is the picture this repository recorded, byte for byte")


def setUpModule():
    if not FULL:
        return
    from atreeviewer.render import device as device_util
    from atreeviewer.render import renderer as renderer_module

    try:
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # noqa: BLE001 - the environment decides this branch
        _STATE["skip"] = renderer_module.sanitize(str(exc))[:240]
        return
    _STATE["skip"] = None
    _STATE["device"] = device


def tearDownModule():
    _STATE.clear()
    MEASURED.clear()


@unittest.skipUnless(FULL, _NO_DEVICE)
class RenderOffPixelAnchorTest(unittest.TestCase):
    """The frozen digests, measured on this machine, against the numbers that predate it.

    One render pass over all cells in ``setUpClass``: the cells share an adapter and a scene
    builder, and a case that re-rendered everything would say nothing new. Every case below reads
    :attr:`frames`, so a failure names the cell and the axis instead of the harness.
    """

    @classmethod
    def setUpClass(cls):
        if _STATE.get("skip"):
            raise unittest.SkipTest(
                "no wgpu device: %s. This tier stops protecting every pixel claim in this file, "
                "which leaves the shipped picture unanchored on a machine that can draw it"
                % (_STATE["skip"],))
        cls.device = _STATE["device"]
        cls.frames = {}
        cls.meta = {}
        cls.mismatches = []
        cls.identity = live_device_identity()
        cls.identity_is_frozen = device_identity_matches(cls.identity, GOLDEN_DEVICE)
        cls.foreign = os.environ.get(FOREIGN_FLAG, "") == "1"
        for name in sorted(CELL_SPECS):
            array, meta = render_cell(name, cls.device)
            cls.frames[name] = array
            cls.meta[name] = meta
            packed = sha256_of(array)
            MEASURED[name] = packed
            if packed != GOLDEN_SHA256[name]:
                cls.mismatches.append(
                    "%s draws %s, the anchor says %s (%d of the 6 sampled texels differ; %s)"
                    % (name, packed, GOLDEN_SHA256[name], _sampled_deltas(array, name),
                       CELL_NOTES[name]))
        if cls.mismatches and anchor_disposition(True, cls.identity_is_frozen,
                                                 cls.foreign) == "skip":
            raise unittest.SkipTest(
                "the frozen digests did not reproduce on %s (driver %s, wgpu %s), which is not the "
                "adapter %s was cut on, and %s=1 was set. This run stops protecting the shipped "
                "picture for every cell it was supposed to anchor: %s"
                % (cls.identity["summary"], cls.identity["description"], cls.identity["wgpu"],
                   GOLDEN_NAME, FOREIGN_FLAG, sorted(cls.frames)))

    def test_the_shipped_pixels_hash_to_the_frozen_digests(self):
        """The absolute anchor: 9 shipped cells, each against a number recorded before this build.

        This is the case the counterexample cannot pass. Moving ``SKY_TOP`` by one LSB of one lane
        shifts the ramp in every cell that draws a background, so seven of the nine digests move and
        the run is red -- measured, in the demonstration this file was written to require. No
        tolerance, no second build, no reference captured in the same process, and no ARP
        involvement anywhere in the chain.
        """
        self.assertEqual(len(GOLDEN_SHA256), len(self.frames), sorted(self.frames))
        for name in sorted(self.frames):
            array = self.frames[name]
            self.assertEqual((HEIGHT, WIDTH, 4), tuple(array.shape),
                             "%s read back as %s, which is not the anchored frame geometry"
                             % (name, tuple(array.shape)))
            self.assertEqual(np.dtype(np.uint8), array.dtype, name)
        self.assertEqual(
            [], self.mismatches,
            "the shipped path draws a picture other than the one %s records, so the promise of "
            "docs/CONTRACT.md 10.101 is now about a frame nobody agreed to:%s%s%s"
            % (GOLDEN_NAME, os.linesep, os.linesep.join(self.mismatches),
               _identity_note(self.identity, self.identity_is_frozen)))

    def test_the_same_state_draws_the_same_bytes_and_the_null_is_proved(self):
        """Determinism before comparison, in the order the audit demands.

        A cell whose second read differs from its first is a cell whose digest measures frame phase,
        and then nothing downstream means anything. With the ARP switch never mentioned there is no
        accumulation to converge, so one more frame of the identical state has to return the
        identical bytes. A second renderer on the reference cell is the null: same machine, same
        build, same scene, no shared session state, so a difference is per-renderer leakage and not
        luck.
        """
        unstable = [name for name, meta in sorted(self.meta.items()) if not meta["stable"]]
        self.assertEqual(
            [], unstable,
            "these cells answered two different byte streams to one state, so their digests "
            "describe a frame index rather than a pipeline: %s" % (unstable,))
        for name in sorted(CELL_SPECS):
            self.assertFalse(self.meta[name]["arp_enabled"],
                             "%s reports an armed ARP session, so its picture is not the shipped "
                             "one this file claims to anchor" % name)
        array, meta = render_cell("ship-reference", self.device)
        self.assertTrue(meta["stable"], "a fresh renderer on the reference cell was unstable")
        second = sha256_of(array)
        self.assertEqual(
            sha256_of(self.frames["ship-reference"]), second,
            "a second renderer in this process drew a different reference frame than the first, so "
            "the anchor is describing a session and not a build")
        self.assertEqual(
            GOLDEN_SHA256["ship-reference"], second,
            "the fresh renderer agreed with the first one but not with the frozen number, so the "
            "session is stable and the shipped path moved away from the agreed frame")

    def test_the_cells_that_must_differ_do_differ(self):
        """Non-vacuity for the matrix, because a table of digests can all be the same picture.

        Each pair owes its difference to an axis the audit listed as unprotected. If a switch goes
        inert, or a cell silently stops drawing, this is the case that says so -- and it is what
        keeps ``ship-materials-unbound``, whose frame *is* the sky alone, from reading as a
        configuration nobody can break.
        """
        wrong = []
        for left, right, axis in DIFFERENCE_PAIRS:
            if sha256_of(self.frames[left]) == sha256_of(self.frames[right]):
                wrong.append("%s == %s, so %s moved nothing in the picture" % (left, right, axis))
        self.assertEqual([], wrong, "the anchor matrix is no longer a matrix:" + os.linesep
                         + os.linesep.join(wrong))
        bound = self.meta["ship-reference"]
        unbound = self.meta["ship-materials-unbound"]
        self.assertEqual(0, unbound["draws"],
                         "the unbound cell is supposed to draw nothing and submitted %d records, so "
                         "its frozen digest no longer means sky pass only" % unbound["draws"])
        self.assertLess(0, bound["draws"],
                        "the reference cell draws nothing, so no comparison above is about a "
                        "picture at all")

    def test_the_frozen_texels_and_empty_texel_counts_hold(self):
        """Where a hash moved, in bytes -- and the literal ``(0, 0, 0, 0)`` of a clear-less frame.

        Six sampled texels per cell against literals, plus the count of fully empty texels, which is
        what pins the background-less clear on measured pixels without naming the constant. A clear
        that drifted to opaque black keeps its RGB lanes and loses the alpha count, so the two
        counters are checked separately rather than as one hash.
        """
        wrong = []
        for name in sorted(CELL_SPECS):
            array = self.frames[name]
            sample = texels_of(array)
            for slot, expected in sorted(GOLDEN_TEXELS[name].items()):
                if sample[slot] != expected:
                    wrong.append("%s texel %s is %s, anchored %s"
                                 % (name, slot, sample[slot], expected))
            counts = GOLDEN_COUNTS[name]
            for field in ("alpha_zero", "rgb_zero"):
                if self.meta[name][field] != counts[field]:
                    wrong.append("%s has %d %s texels, anchored %d"
                                 % (name, self.meta[name][field], field, counts[field]))
            if not bool(CELL_SPECS[name].get("background", True)):
                for slot, value in sorted(sample.items()):
                    if value != list(NO_BACKGROUND_CLEAR_BYTES) and slot != "centre":
                        wrong.append("%s drew with no background and texel %s is %s: not the "
                                     "literal %s and not geometry, so the empty window is no "
                                     "longer transparent black"
                                     % (name, slot, value, list(NO_BACKGROUND_CLEAR_BYTES)))
        self.assertEqual([], wrong, "the sampled bytes of the shipped frame moved:" + os.linesep
                         + os.linesep.join(wrong))

    def test_the_draw_sets_are_the_sizes_the_anchor_records(self):
        """The configuration axes as submitted records and not only as pixels.

        146 leaves and 292 drawn-all items are the two node-set cells; 438 draw records at the
        larger one is what a per-instance index or a range table overflows on first, and it usually
        moves the count before it moves a pixel a hash would catch.
        """
        wrong = []
        for name in sorted(CELL_SPECS):
            for field in ("items", "draws"):
                if self.meta[name][field] != GOLDEN_COUNTS[name][field]:
                    wrong.append("%s submitted %s=%s, anchored %s"
                                 % (name, field, self.meta[name][field],
                                    GOLDEN_COUNTS[name][field]))
            if self.meta[name]["size"] != [WIDTH, HEIGHT]:
                wrong.append("%s read back %s, anchored %s"
                             % (name, self.meta[name]["size"], [WIDTH, HEIGHT]))
        self.assertEqual([], wrong,
                         "the frozen frame is being built out of a different draw set:"
                         + os.linesep + os.linesep.join(wrong))
        self.assertEqual("voxel_brick", self.meta["ship-voxel-brick"]["voxel_granularity"],
                         "the granularity setter was refused, so the brick cell is the voxel cell "
                         "under a misleading name")
        self.assertEqual("compute", self.meta["ship-compute-backend"]["voxel_backend"],
                         "the compute voxel backend was refused rather than used, so that cell no "
                         "longer anchors the backend axis at all")


@unittest.skipUnless(FULL, _NO_DEVICE)
class RenderOffExternalProofTest(unittest.TestCase):
    """An anchor is only absolute if it survives leaving the process that read it."""

    def test_a_fresh_process_draws_the_frozen_frame_too(self):
        """The reference cell, rebuilt in a child, hashing to the committed literal.

        Every identity case this file replaces captured its reference in the same process as the
        frame under test, which is exactly why a shipped-path change is invisible to them. A child
        that never met the parent has nothing to compare against but the number in this repository,
        so a green here is evidence that the digest describes a *picture* and not a session.
        """
        code = (
            "import sys\n"
            "sys.path.insert(0, %r)\n"
            "import test_render_off_anchor as anchor\n"
            "from atreeviewer.render import device as device_util\n"
            "_a, device, _q = device_util.get_device()\n"
            "array, meta = anchor.render_cell('ship-reference', device)\n"
            "print(meta['stable'], anchor.sha256_of(array))\n"
        ) % (HERE,)
        result = harness.run_python_code(code, timeout=180.0)
        self.assertEqual(0, result.returncode, result.stderr[-1200:])
        lines = [line.strip() for line in result.stdout.strip().splitlines() if line.strip()]
        self.assertTrue(lines, "the child printed nothing: %r" % (result.stdout[-400:],))
        stable, packed = lines[-1].split()
        self.assertEqual("True", stable, lines[-1])
        self.assertEqual(
            GOLDEN_SHA256["ship-reference"], packed,
            "a process that never saw this one drew %s where the anchor says %s: either the shipped "
            "path is not reproducible across sessions or it moved since the golden was cut, and "
            "either way the frozen number is no longer a reference a build can be held to"
            % (packed, GOLDEN_SHA256["ship-reference"]))


class RenderOffTierProofTest(unittest.TestCase):
    """Green must not mean empty: a run has to say which of its anchors actually executed."""

    def test_the_within_run_device_tier_is_still_gated_and_still_explains_itself(self):
        """GUARD (c) item 4, the half that needs no adapter and no verdict from another module.

        ``ArpOffDeviceParityTest`` is where the five within-run device cases live; the audit's
        complaint was that a FULL run with no adapter lets all five report a skip and still return
        success. Running them from here would make this anchor's outcome depend on somebody else's
        GPU work, so the structural half is pinned instead, off the file's syntax tree: the class is
        still there, it still carries at least five cases, it is still gated on the tier, and its
        skip sentence still names "no wgpu device" rather than swallowing the reason. Deleting or
        silencing that tier is then visible in the delivered run, and the behavioural half -- whether
        a pixel anchor actually got measured -- is answered by
        :meth:`test_the_full_tier_measured_every_anchored_cell` for the cells this file owns.
        """
        path = os.path.join(HERE, "test_advrender_parity.py")
        self.assertTrue(os.path.isfile(path), "the within-run parity suite is gone: %s" % path)
        with io.open(path, "r", encoding="utf-8") as handle:
            source = handle.read()
            tree = ast.parse(source)
        classes = _test_classes(path)
        self.assertIn("ArpOffDeviceParityTest", classes,
                      "the device tier that the absolute anchor is a companion to has been renamed "
                      "or removed, so nothing in the tree compares an off frame to its own build "
                      "any more")
        self.assertGreaterEqual(len(classes["ArpOffDeviceParityTest"]), 5,
                                "the parity device tier now has %d cases, and the audit counted it "
                                "at five: a case deleted quietly is the same hole with less coverage"
                                % len(classes["ArpOffDeviceParityTest"]))
        self.assertIn("no wgpu device", source,
                      "the parity device tier no longer says what a skip means, so a green run there "
                      "cannot be read")
        gated = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and any(
                    _decorator_name(dec) == "skipUnless" for dec in node.decorator_list):
                gated.add(node.name)
        self.assertIn("ArpOffDeviceParityTest", gated,
                      "the parity device tier lost its tier gate, so the delivered self test would "
                      "try to open an adapter inside contract 10.8's budget")

    @unittest.skipUnless(FULL, _NO_DEVICE)
    def test_the_full_tier_measured_every_anchored_cell(self):
        """The cheapest change GUARD (c) item 4 asked for, applied to this gate.

        ``ATREEVIEWER_FULL=1`` is the operator saying this machine runs the pixel tiers. If it is
        set and no adapter answers, nothing was anchored and the honest verdict is red, not a skip
        that reads as a pass -- the audit measured exactly that distinction as ``OK (skipped=5)``.
        A machine without a GPU leaves the flag alone and gets the skipped tier it expects.

        The ledger is the array of digests the render loop recorded, one line per cell, and this
        case compares those to the literals above instead of reading the ``mismatches`` list
        ``setUpClass`` assembles. That is deliberate duplication: a run that neutered the comparison
        in that loop -- by making its ``if`` a no-op, say -- would still fail here, because this
        case does not trust the collection it also reports on.
        """
        if _STATE.get("skip"):
            self.fail(
                "ATREEVIEWER_FULL=1 was set and no adapter answered (%s), so this run measured none "
                "of the %d frozen cells and the shipped picture is unanchored here. Every pixel "
                "claim in this file stopped protecting on this machine; only the constant and "
                "integrity pins above ran" % (_STATE["skip"], len(GOLDEN_SHA256)))
        self.assertIsNotNone(_STATE.get("device"),
                            "FULL was set, the probe reported no failure, but the tier recorded no "
                            "device, so an empty ledger would read as a pass")
        self.assertEqual(
            sorted(GOLDEN_SHA256), sorted(MEASURED),
            "the device tier reported no measurement for %s, so this run anchored no picture even "
            "though it was green" % (sorted(set(GOLDEN_SHA256) - set(MEASURED)),))
        for name in sorted(GOLDEN_SHA256):
            self.assertRegex(MEASURED[name], r"^[0-9a-f]{64}$", name)
            self.assertEqual(GOLDEN_SHA256[name], MEASURED[name], name)


def _sampled_deltas(array, name):
    """How many of the six sampled texels differ -- a diagnosis in the failure text.

    Never a threshold. The desktop gate's tolerances (``mean_abs 0.5``, ``shift_ratio 0.002``,
    ``channel_span 32``) are how a 3/255 sky shift walked through it; here one texel of one channel
    is the whole failure, and this count only tells a reader how far it went.
    """
    sample = texels_of(array)
    return sum(1 for slot, expected in sorted(GOLDEN_TEXELS[name].items())
               if sample[slot] != expected)


def _identity_note(identity, is_frozen):
    """Say which kind of mismatch this is, inside the failure, so the reader does not guess."""
    return ("%sfrozen: %s driver %s wgpu %s msaa %s%s"
            "live:   %s driver %s wgpu %s msaa %s%s"
            "the live adapter %s the one this golden was cut on, so this is %s"
            % (os.linesep, GOLDEN_DEVICE["summary"], GOLDEN_DEVICE["description"],
               GOLDEN_DEVICE["wgpu"], GOLDEN_DEVICE["msaa_samples"], os.linesep,
               identity["summary"], identity["description"], identity["wgpu"],
               identity["msaa_samples"], os.linesep,
               "is" if is_frozen else "is not",
               "a change to the shipped path, not a difference in hardware, and no override "
               "applies" if is_frozen else
               "possibly a hardware difference; %s=1 turns this into a skip that says what it "
               "stops protecting" % FOREIGN_FLAG))
