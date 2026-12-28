r"""Measure real GPU frame time for ATreeViewer with wgpu timestamp queries.

Why this tool exists
--------------------
The owner demands a hard ceiling: drawing the whole shipped tier D tree must cost
strictly under 5 ms of *GPU execution time* per frame. ``ViewerRenderer.render()``
cannot answer that question -- it returns CPU wall milliseconds, and the product
says so out loud (``atreeviewer/render/renderer.py`` "Timing": "both are CPU side
because wgpu-py has no timestamp query wrapper here").

That claim is false on the installed stack, and this tool is the proof. wgpu-py
0.33.0 on the wgpu-native backend exposes the whole timestamp path:

* ``GPUDevice.create_query_set(type=wgpu.QueryType.timestamp, count=N)``
* ``begin_render_pass(timestamp_writes=...)`` / ``begin_compute_pass(...)``
* ``GPUCommandEncoder.resolve_query_set(query_set, first, count, buffer, offset)``
* ``GPUCommandEncoder._write_timestamp(query_set, index)`` (private, and it works)

The adapter advertises ``timestamp-query``, ``timestamp-query-inside-encoders`` and
``timestamp-query-inside-passes``, and :func:`atreeviewer.render.device.get_device`
honours ``required_features``, so the features can actually be enabled on a device.
Nothing in the product was changed to get them: this tool builds its own device and
its own renderer, and borrows the controller only to name the nodes and build items.

What the numbers mean (read this before quoting one)
----------------------------------------------------
``gpu_ms``        The GPU span of the frame's single command buffer, measured by two
                  ``_write_timestamp`` queries bracketing everything the renderer
                  recorded between encoder creation and ``finish()``. It INCLUDES the
                  geometry pass, the MSAA resolve, the post-resolve pass, the voxel
                  compute passes, the target clears and any copy the frame itself
                  recorded. It EXCLUDES CPU encode time (recording commands is host
                  work that happens before the GPU reaches them), ``queue.submit``
                  host cost, the pixel readback (the renderer opens a second encoder for
                  it after the probe is disarmed, so it is not timed at all and only
                  shows up inside ``wait_ms``), presentation, and the ``map_sync`` wait.
``pass_ms``       Per-pass GPU spans from ``timestamp_writes`` on each pass. The pass
                  spans sum to slightly less than ``gpu_ms`` because wgpu runs the
                  inter-pass work (resolves, copies) between them; both are reported
                  so neither is mistaken for the other.
``cpu_render_ms`` ``ViewerRenderer.last_frame_ms`` -- the CPU wall clock the app spent
                  producing the frame. NOT a GPU number. Reported to show the gap.
``wait_ms``       Host wall clock from just after ``submit`` until the timestamp
                  buffer mapped, i.e. how long the GPU really took from the host's
                  point of view. Always >= ``gpu_ms``.
``wall_ms_per_frame``
                  The same scene measured with NO timestamp query: ``--samples`` frames
                  submitted back to back and drained by one readback barrier, divided by
                  the count. It carries host encode work, so it is an upper bound on the
                  GPU span, and it is the cross-check that says the bracketing queries are
                  not themselves manufacturing the time they report.

Statistics are the median over ``--samples`` timed frames after ``--warmup`` untimed
frames, plus min and max, because clock and driver noise on a shared desktop moves
individual frames by tens of microseconds.

Each cell also samples the card (``nvidia-smi`` utilization, memory, SM clock) before and
after its timed frames, because a span measured while another process holds the GPU is a
property of that queue, not of the frame. On a busy card the median overstates the frame
and the min column is the only defensible lower bound; the tool prints a warning when the
card reported work other than this frame's. ``--repeat N`` draws the same set N times in
one frame, which turns a per instance cost that sits under the fixed frame floor into a
measurable slope without changing the resolution or the asset.

The 5 ms ceiling and where it is enforced
-----------------------------------------
The ceiling applies to ``gpu_ms`` -- the GPU execution time of one frame that draws
the named node set at the named resolution -- for each requested arm. It is checked
by this tool's exit code and by nothing else; ``tests/test_gpu_frame_time.py``
deliberately does not assert it, so a slower machine cannot turn the suite red.

Recorded baseline machine (see ``tools/gpu_frame_time_baseline.json``):
NVIDIA GeForce RTX 4070 SUPER, DiscreteGPU, backend Vulkan, adapter
"b" power preference, wgpu-py 0.33.0, Windows 10 (build 22631). That record also
carries the verdict the tool reached here -- the 146 leaf nodes in their mesh representation
inside the ceiling at every resolution, the same set in voxel LOD0 outside it -- and the
card state each number was taken in, because this box shares its GPU with other processes.

Material binding, and why a number is worthless without it
----------------------------------------------------------
The ``.atree`` container stores material NAMES only (``atreeviewer/core/materials.py``,
``MaterialTable.from_resource``). The textures live in sidecar files beside the bake, in
``<asset dir>/Material/``, and nothing in the loader reaches for them. A harness that never
binds them therefore measures a frame the shipped viewer never draws: no base colour map,
no normal map, no alpha clip against a leaf atlas, and a materially different cost. That was
this tool's original blind spot -- ``grep -n material`` in its first version returned
nothing -- and every texture-less number it produced is a floor for a different workload.

Three ways to bind, in this order of precedence:

* ``--materials INDEX=PATH`` -- explicit, repeatable and/or comma separated. This is the
  mapping the owner verified for tier D: row 0 (``TwoSided_Material``, double sided,
  alpha clip 0.3333) takes ``MI_Yoshino_Cherry_01_Foliage.T3D``, row 1
  (``Tileable_Material``) takes ``MI_Yoshino_Cherry_01_Bark.T3D``.
* No flag at all: :func:`default_materials` reads the asset's own ``Material/`` folder and
  matches each ``.T3D`` to a row by SURFACE ROLE (leaf words vs bark words, with a double
  sided declaration as the fallback hint for a row whose name says nothing). It prints every
  pairing it made and every file or row it could not match. It refuses to guess when a role
  is ambiguous or two files claim one role.
* ``--allow-untextured`` -- the old behaviour, on purpose, loudly.

Do NOT bind by filename order. Alphabetically ``MI_Yoshino_Cherry_01_Bark`` sorts before
``MI_Yoshino_Cherry_01_Foliage``, which hangs bark on the leaf row and is visible in the
render as brown twigs flowering in bark texture. There is also no name based auto match to
save it: the ``.T3D``'s own internal name is ``MI_Yoshino_Cherry_01_Foliage`` while the
baked row is called ``TwoSided_Material``, so the index is the only thing that ties them.

Because the whole tier D argument is argued over pictures, a run that binds nothing is
refused by default (exit code 5) rather than allowed to hand back texture-less PNGs that
look like acceptance evidence. ``materials_bound`` and ``acceptance_picture`` ride in the
JSON, every timing carries the texture count the render layer really held, and an
untextured run writes its PNGs with ``_UNTEXTURED`` in the file name.

Binding the table is only half of it. ``atreeviewer/render/channels.DEFAULT_CHANNEL`` is
``vertex_normal``: the shipped viewer's default frame packs normals into RGB, every material
looks like blue-green static, and a swapped foliage/bark pairing is invisible in it. So this
tool also sets a channel, by default ``base_color`` (:data:`PICTURE_CHANNEL`), and a frame
only counts as an acceptance picture when it has materials bound AND is drawn under that
channel. ``--channel`` overrides it when the question is about a different pass. The channel
is READ BACK after the frames (:func:`channel_state`) rather than trusted from the request:
``set_channel`` answers ``applied: False, pending: True`` on a session that has not rendered
yet, which is normal and proves nothing, so ``renderer.channel()`` is the evidence and a
mismatch withdraws the picture claim.

Usage
-----
    py -3.11 tools/gpu_frame_time.py --node-set leaves --sizes 640x360,1280x720,1920x1080
    py -3.11 tools/gpu_frame_time.py --node-set all --samples 15 --json tools/gpu_frame_time_baseline.json
    py -3.11 tools/gpu_frame_time.py --arm mesh --asset path/to/tree.atree --repeat 8
    py -3.11 tools/gpu_frame_time.py --materials 0=/abs/MI_Yoshino_Cherry_01_Foliage.T3D,1=/abs/MI_Yoshino_Cherry_01_Bark.T3D
    py -3.11 tools/gpu_frame_time.py --list-node-sets
    py -3.11 tools/gpu_frame_time.py --allow-untextured

Both arms (``mesh`` and ``voxel0``) run unless ``--arm`` names one. No path to the shipped
asset is written into this file: ``tests.harness.assets_dir`` walks up from the checkout
and honours ``ATREEVIEWER_ASSETS``, the same discovery the GPU suites use.

``--asset`` takes a short tier name (A/B/C/D, resolved through
``tests.harness.asset_file`` so no absolute path is baked in) or a real ``.atree``
path. ``--node-set`` takes ``leaves`` (the nodes that store no children -- tier D's
146, which is the set the owner's "all 146 child nodes" names) or ``all``
(``HeadlessController.draw_all()`', every node whose row stores something -- tier D's
296). ``--ceiling`` sets the ms the exit code checks, default 5.0.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
for _entry in (REPO_ROOT, HERE):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import wgpu  # noqa: E402

from tests import harness  # noqa: E402

#: Features this tool asks the device for. The first is what makes pass timestamps
#: legal; the second is what makes the encoder level ``_write_timestamp`` door legal,
#: and it is the one that yields the whole-frame GPU span.
TIMESTAMP_FEATURES = (
    "timestamp-query",
    "timestamp-query-inside-encoders",
)

#: Query budget for one armed frame. Every command encoder the renderer creates while
#: the probe is armed takes a bracketing pair, and every pass inside one takes a pair of
#: its own. ``resolve_query_set`` needs its destination offset aligned to 256 bytes, so
#: the resolve buffer is the next 256 multiple above the query bytes.
MAX_TIMED_ENCODERS = 4
MAX_TIMED_PASSES = 20
QUERY_COUNT = 2 * (MAX_TIMED_ENCODERS + MAX_TIMED_PASSES)
RESOLVE_BYTES = ((QUERY_COUNT * 8 + 255) // 256) * 256
NS_PER_MS = 1.0e6

#: The label the product gives the encoder that holds a frame. A frame is exactly one
#: submission of it (``renderer.py`` builds ``atree-frame``, submits it, and opens the
#: separate ``atree-readback`` only later), so the ceiling is checked on this one.
FRAME_ENCODER = "atree-frame"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_OVER_CEILING = 3
EXIT_NO_ROOM = 4
#: Nothing was textured, so nothing here could be the picture the owner is owed. Distinct
#: from EXIT_USAGE because the arguments can be perfectly well formed and the asset can
#: simply have no sidecar materials beside it.
EXIT_NO_MATERIALS = 5


class ProbeError(RuntimeError):
    """A single line reason why nothing could be measured."""


# -----------------------------------------------------------------------------
# the instrument
# -----------------------------------------------------------------------------


class FrameProbe:
    """Stamp real GPU timestamps onto the encoders and passes of one frame.

    Installed by replacing ``device.create_command_encoder`` with
    :meth:`create_command_encoder` between :meth:`begin` and :meth:`disarm`, which the
    caller holds around exactly one ``renderer.render()``. Every encoder created in that
    window is bracketed and every pass inside one is bracketed, so a frame that ever
    grows a second submission is still measured instead of silently half measured. The
    pixel readback opens its encoder after :meth:`disarm`, so it never leaks in.
    """

    def __init__(self, device: Any) -> None:
        self._device = device
        missing = [f for f in TIMESTAMP_FEATURES if str(f) not in
                   set(str(x) for x in device.features)]
        if missing:
            raise ProbeError(
                "device lacks %s, so GPU timestamps cannot be read" % ", ".join(missing)
            )
        self._query_set = device.create_query_set(
            label="atree-gpu-time", type=wgpu.QueryType.timestamp, count=QUERY_COUNT
        )
        self._resolve = device.create_buffer(
            label="atree-gpu-time-resolve", size=RESOLVE_BYTES,
            usage=wgpu.BufferUsage.QUERY_RESOLVE | wgpu.BufferUsage.COPY_SRC,
        )
        self._readback = device.create_buffer(
            label="atree-gpu-time-read", size=RESOLVE_BYTES,
            usage=wgpu.BufferUsage.MAP_READ | wgpu.BufferUsage.COPY_DST,
        )
        # Bound BEFORE :meth:`install` shadows the attribute: calling
        # ``self._device.create_command_encoder`` after that would re-enter the probe
        # and recurse until the interpreter gives up.
        self._create_encoder = device.create_command_encoder
        self._ticks: Optional[np.ndarray] = None
        self._encoders: List[Tuple[str, int, int]] = []
        self._passes: List[Tuple[str, int, int]] = []
        self._next = 0
        self._armed = False
        self._written = 0

    # -- installation -------------------------------------------------------

    def install(self) -> None:
        """Route this device's encoder creation through the probe."""
        self._device.create_command_encoder = self.create_command_encoder

    def uninstall(self) -> None:
        self._device.create_command_encoder = self._create_encoder

    # -- arming -------------------------------------------------------------

    def begin(self) -> None:
        """Start taking encoders. Call immediately before ``render()``."""
        self._ticks = None
        self._encoders = []
        self._passes = []
        self._next = 0
        self._written = 0
        self._armed = True

    def disarm(self) -> None:
        """Stop taking encoders. Call immediately after ``render()`` returns."""
        self._armed = False

    def create_command_encoder(self, **kwargs: Any) -> Any:
        encoder = self._create_encoder(**kwargs)
        if not self._armed:
            return encoder
        pair = self._alloc("encoder", str(kwargs.get("label") or ""))
        if pair is None:
            return encoder
        encoder._write_timestamp(self._query_set, pair[0])
        return _ProbedEncoder(self, encoder)

    # -- recording ----------------------------------------------------------

    def _alloc(self, kind: str, label: str) -> Optional[Tuple[int, int]]:
        """Take the next two query slots for ``kind``, or refuse if the set is full."""
        used = len(self._encoders) if kind == "encoder" else len(self._passes)
        limit = MAX_TIMED_ENCODERS if kind == "encoder" else MAX_TIMED_PASSES
        if self._next + 2 > QUERY_COUNT or used >= limit:
            return None
        name = label or ("%s_%d" % (kind, used))
        while any(existing == name for existing, _, _ in
                  (self._encoders if kind == "encoder" else self._passes)):
            name = name + "+"
        pair = (self._next, self._next + 1)
        self._next += 2
        (self._encoders if kind == "encoder" else self._passes).append(
            (name, pair[0], pair[1]))
        return pair

    def _take_pass_pair(self, label: str) -> Optional[Tuple[int, int]]:
        return self._alloc("pass", label)

    def close_encoder(self, encoder: Any, pair: Tuple[int, int]) -> None:
        """Stamp the end of one encoder and resolve everything written so far."""
        encoder._write_timestamp(self._query_set, pair[1])
        # ``written`` is the high water mark of allocated slots, and every allocated pair
        # is closed by the time the last encoder finishes. wgpu refuses to resolve a range
        # that still holds a query nothing ever wrote -- it loses the device outright -- so
        # an unwritten tail is the one thing this must never do.
        if self._next > self._written:
            self._written = self._next
        encoder.resolve_query_set(self._query_set, 0, self._written, self._resolve, 0)
        encoder.copy_buffer_to_buffer(self._resolve, 0, self._readback, 0,
                                      self._written * 8)

    # -- reading ------------------------------------------------------------

    def collect(self) -> Dict[str, Any]:
        """Map the timestamps and return this frame's GPU measurements."""
        if not self._encoders:
            raise ProbeError("the renderer recorded no command encoder while armed")
        if self._ticks is None:
            self._readback.map_sync(wgpu.MapMode.READ)
            try:
                raw = np.frombuffer(self._readback.read_mapped(), dtype=np.uint8)
                self._ticks = raw.view(np.uint64)[:QUERY_COUNT].copy()
            finally:
                self._readback.unmap()
        ticks = self._ticks
        spans: Dict[str, float] = {}
        begins: List[int] = []
        ends: List[int] = []
        for label, begin_index, end_index in self._encoders:
            begin, end = int(ticks[begin_index]), int(ticks[end_index])
            if not begin or not end:
                continue
            begins.append(begin)
            ends.append(end)
            spans[label] = float(end - begin) / NS_PER_MS
        if not spans:
            raise ProbeError("every encoder timestamp came back zero, so this driver "
                            "did not time the frame")
        passes: Dict[str, float] = {}
        for label, begin_index, end_index in self._passes:
            begin, end = int(ticks[begin_index]), int(ticks[end_index])
            if not begin or not end:
                continue
            passes[label] = float(end - begin) / NS_PER_MS
        return {
            "gpu_ms": spans.get(FRAME_ENCODER, max(spans.values())),
            "encoder_ms": spans,
            "submission_span_ms": (max(ends) - min(begins)) / NS_PER_MS,
            "pass_ms": passes,
        }


class _ProbedEncoder:
    """Forwarding wrapper that brackets one encoder and stamps each of its passes."""

    def __init__(self, probe: FrameProbe, real: Any) -> None:
        self._probe = probe
        self._real = real
        self._pair = probe._encoders[-1][1:]

    def _stamp(self, kwargs: Dict[str, Any], label: str) -> Dict[str, Any]:
        if kwargs.get("timestamp_writes") is not None:
            # The frame already stamps this pass itself, so taking a second pair would
            # leave it unwritten -- and an unwritten query in the resolved range is the
            # validation error :meth:`FrameProbe.close_encoder` exists to avoid.
            return kwargs
        pair = self._probe._take_pass_pair(label)
        if pair is None:
            return kwargs
        out = dict(kwargs)
        out["timestamp_writes"] = {
            "query_set": self._probe._query_set,
            "beginning_of_pass_write_index": pair[0],
            "end_of_pass_write_index": pair[1],
        }
        return out

    def begin_render_pass(self, *args: Any, **kwargs: Any) -> Any:
        return self._real.begin_render_pass(
            *args, **self._stamp(kwargs, str(kwargs.get("label") or "")))

    def begin_compute_pass(self, *args: Any, **kwargs: Any) -> Any:
        return self._real.begin_compute_pass(
            *args, **self._stamp(kwargs, str(kwargs.get("label") or "")))

    def finish(self, *args: Any, **kwargs: Any) -> Any:
        self._probe.close_encoder(self._real, self._pair)
        return self._real.finish(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def timestamped_device() -> Tuple[Any, Any, Any]:
    """A device that can answer timestamp questions, plus its adapter and queue."""
    try:
        adapter, device, queue = harness_require_device()
    except ProbeError:
        raise
    except Exception as exc:
        raise ProbeError("could not create a timestamp-capable device: %s: %s"
                         % (type(exc).__name__, exc))
    return adapter, device, queue


def harness_require_device() -> Tuple[Any, Any, Any]:
    from atreeviewer.render.device import get_device

    return get_device(required_features=TIMESTAMP_FEATURES)


#: What the card was doing between two frames is part of what a frame cost, so the tool
#: asks the vendor tool. Absent (AMD, Intel, no driver in the path) simply means no
#: answer, and the measurement stays unqualified rather than being thrown away.
GPU_LOAD_QUERY = ("nvidia-smi", "--query-gpu=utilization.gpu,memory.used,clocks.sm",
                  "--format=csv,noheader,nounits")

#: Utilization at which a quoted median belongs to the queue and not to the frame.
BUSY_UTILIZATION_PERCENT = 20


def gpu_load() -> Dict[str, Any]:
    """``{utilization_percent, memory_used_mib, sm_clock_mhz}``, or ``{}`` if unanswerable."""
    try:
        raw = subprocess.check_output(list(GPU_LOAD_QUERY), timeout=5.0,
                                      stderr=subprocess.DEVNULL)
    except Exception:
        return {}
    line = raw.decode("utf-8", "replace").strip().splitlines()
    if not line:
        return {}
    fields = [chunk.strip() for chunk in line[0].split(",")]
    out: Dict[str, Any] = {}
    for key, value in zip(("utilization_percent", "memory_used_mib", "sm_clock_mhz"), fields):
        try:
            out[key] = int(float(value))
        except ValueError:
            continue
    return out


# -----------------------------------------------------------------------------
# the scene under test
# -----------------------------------------------------------------------------


def resolve_asset(spec: str, allow_replica: bool = False) -> Tuple[str, str]:
    """(path, origin) for a short tier name or an explicit ``.atree`` path.

    ``origin`` is ``"shipped"`` or ``"replica"`` and belongs in every record, because the
    ``assets/`` directory is gitignored and the shipped bakes can be absent from a checkout.
    With ``--allow-replica`` an absent tier is rebuilt by the repo's own bake writer
    (``tests/fixtures/synth_assets.bake_evidence_kwargs``), which is the same shape replica
    ``tests/test_fixture_shape.py`` compares against the real file: tier D's replica lands on
    146 leaf nodes and 3 mesh rows, but it is NOT the shipped bake and its payload differs,
    so a number taken from one must never be quoted as the other's.
    """
    tier = spec.upper()
    if tier in ("A", "B", "C", "D"):
        if harness.has_asset(tier):
            return harness.asset_file(tier), "shipped"
        if not allow_replica:
            raise ProbeError(
                "shipped tier %s is not checked out (assets/ is gitignored); pass "
                "--allow-replica to measure the shape replica instead" % tier)
        return build_replica(tier), "replica"
    if os.path.isfile(spec):
        return os.path.abspath(spec), "explicit"
    raise ProbeError("asset '%s' is neither a shipped tier (A/B/C/D) nor a readable file"
                     % spec)


def build_replica(tier: str) -> str:
    """Write (or reuse) the shape replica of ``tier`` under the harness cache."""
    sys.path.insert(0, os.path.join(REPO_ROOT, "tests", "fixtures"))
    import synth_assets

    path = harness.unique_path("gpu_frame_time_replica_%s.atree" % tier, "gpu_frame_time")
    if not os.path.isfile(path):
        synth_assets.write_bake_asset(path, compress=False,
                                      **synth_assets.bake_evidence_kwargs(tier))
    return path


def arp_switch(controller: Any, renderer: Any) -> Optional[Tuple[Any, Any]]:
    """The owner of ``set_arp_enabled`` in this tree, or ``None`` when there is none.

    The task this tool was written for asks for both ARP modes. ``set_arp_enabled`` exists
    on the branch that landed the advanced renderer, not on every checkout, so the tool
    asks the objects instead of assuming either way and says which it found.
    """
    for owner in (renderer, controller):
        setter = getattr(owner, "set_arp_enabled", None)
        if callable(setter):
            return (owner, setter)
    return None


def leaf_nodes(controller: Any) -> List[int]:
    """Nodes that store no children: ``child0`` is the invalid index.

    Same predicate ``core.model.HierarchyIndex.leaf_mask`` and
    ``core.container`` use, so "the 146" here is the 146 the shape suite counts.
    """
    from atreeviewer.core.container import K_INVALID_INDEX

    resource = controller.resource
    child0 = np.asarray(resource.nodes["child0"])
    return [int(i) for i in range(controller.node_count())
            if int(child0[int(i)]) == int(K_INVALID_INDEX)]


def storing_nodes(controller: Any) -> List[int]:
    """Exactly the set ``HeadlessController.draw_all()`` names."""
    return [int(node) for node in range(controller.node_count())
            if controller._row_stores_geometry(int(node))]


def arm_rows(controller: Any, nodes: Sequence[int], arm: str) -> Tuple[Dict[int, int], List[int]]:
    """node -> representation index for ``arm``, plus the nodes the arm cannot name.

    ``mesh`` takes the node's mesh row. ``voxel0`` takes the node's FIRST voxel row:
    ``atreeviewer/cli/protocol.py`` states the container stores voxel levels finest
    first, and ``core/container.py`` refuses a span that is not fine to coarse, so the
    first voxel row of the stored order is LOD0. Neither arm guesses from an end of the
    list, and neither re-sorts by ``lod_error``, which ties are common in.
    """
    chosen: Dict[int, int] = {}
    skipped: List[int] = []
    for node in nodes:
        rows = controller.representations(int(node))
        pick = None
        for row in rows:
            if arm == "mesh":
                if str(row.get("kind")) == "mesh":
                    pick = row
                    break
            else:
                if bool(row.get("is_voxel")):
                    pick = row
                    break
        if pick is None:
            skipped.append(int(node))
            continue
        chosen[int(node)] = int(pick["representation_index"])
    return chosen, skipped


def scene_rows(resource: Any, rep_ids: Sequence[int]) -> Dict[str, int]:
    """Triangle and voxel totals over the distinct rows a frame actually draws."""
    tris = 0
    voxels = 0
    verts = 0
    for rep in sorted(set(int(x) for x in rep_ids)):
        record = resource.representation(int(rep))
        tris += int(record["num_tris"])
        voxels += int(record["num_voxels"])
        verts += int(record["num_verts"])
    return {"distinct_rows": len(set(int(x) for x in rep_ids)),
            "triangles_shared_rows": tris, "voxels_shared_rows": voxels,
            "vertices_shared_rows": verts}


def instanced_totals(controller: Any, chosen: Dict[int, int]) -> Dict[str, int]:
    """Triangles / voxels the GPU is asked to draw, counting every instance."""
    resource = controller.resource
    tris = 0
    voxels = 0
    verts = 0
    for node, rep in chosen.items():
        record = resource.representation(int(rep))
        tris += int(record["num_tris"])
        voxels += int(record["num_voxels"])
        verts += int(record["num_verts"])
    return {"triangles": tris, "voxels": voxels, "vertices": verts}


# -----------------------------------------------------------------------------
# material binding
# -----------------------------------------------------------------------------

#: The subfolder of the asset's own directory that holds the sidecar materials. The
#: ``.atree`` container stores material NAMES only (``core/materials.py``,
#: ``MaterialTable.from_resource``), so a frame drawn without this folder is a frame drawn
#: with no texture at all -- and texture sampling changes what a frame costs.
MATERIAL_SUBDIR = "Material"

#: The surface roles the default heuristic recognises, and the words that claim one.
#: Two roles because tier D has two materials: the leaf surface and the bark surface.
#: "tileable" reads as bark because a tiled surface is the continuous trunk/branch skin;
#: a leaf surface is atlased, not tiled.
ROLE_WORDS = (
    ("foliage", ("foliage", "leaf", "leaves", "frond", "canopy", "needle")),
    ("bark", ("bark", "trunk", "branch", "twig", "wood", "stem", "tileable")),
)

#: What a row's shading says when its name claims no word of its own. A row that declares
#: itself double sided draws a surface with two faces, which is a leaf.
DOUBLE_SIDED_ROLE = "foliage"

#: The channel a frame must be drawn under to be judgeable as a picture.
#: ``atreeviewer/render/channels.DEFAULT_CHANNEL`` is ``vertex_normal`` -- normals packed
#: into RGB, in which every material looks like a blue-green static field and a swapped
#: foliage/bark binding is simply not visible. ``base_color`` is the channel that puts the
#: bound textures on screen, so it is what this harness renders by default.
PICTURE_CHANNEL = "base_color"


def role_of(label: str) -> Optional[str]:
    """The surface role ``label`` claims, or ``None`` when it claims none or claims both.

    Ambiguity is REFUSED rather than guessed: a name that carries a leaf word and a bark
    word has no honest reading, and picking one is how a tree ends up wearing bark as
    leaves. An ambiguous file is reported as unmatched instead of bound.
    """
    lowered = str(label or "").lower()
    claimed = [role for role, words in ROLE_WORDS
               if any(word in lowered for word in words)]
    if len(claimed) == 1:
        return claimed[0]
    return None


def material_files(asset_path: str) -> List[str]:
    """The ``.T3D`` files in the asset's own ``Material/`` folder, sorted for printing.

    Sorted so the OUTPUT is stable and nothing else. Binding by position in this list is
    wrong for tier D: alphabetical order puts ``MI_Yoshino_Cherry_01_Bark`` first, which
    would hang bark on row 0 (the double sided leaf material) and foliage on row 1.
    """
    folder = os.path.join(os.path.dirname(os.path.abspath(asset_path)), MATERIAL_SUBDIR)
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.abspath(os.path.join(folder, name))
                  for name in os.listdir(folder)
                  if name.lower().endswith(".t3d")
                  and os.path.isfile(os.path.join(folder, name)))


def row_roles(controller: Any) -> Dict[int, Dict[str, Any]]:
    """``index -> {name, role, ...}`` for every material row the asset declares."""
    out: Dict[int, Dict[str, Any]] = {}
    for item in controller.material_list().get("items") or []:
        index = int(item["index"])
        name = str(item.get("short_name") or item.get("name") or "")
        role = role_of(name)
        basis = "name"
        if role is None and bool(item.get("double_sided")):
            role = DOUBLE_SIDED_ROLE
            basis = "double_sided declaration"
        out[index] = {"name": name, "role": role, "role_basis": basis,
                      "double_sided": bool(item.get("double_sided"))}
    return out


def default_materials(controller: Any,
                      asset_path: str) -> Tuple[Dict[int, str], List[str]]:
    """Match the asset's ``Material/`` folder to its rows by surface role, and say how.

    Returns ``(index -> .T3D path, notes)``. A file or row whose role cannot be read, and a
    role two files both claim, are LEFT UNBOUND and named in ``notes``; this never guesses a
    row into a texture it did not ask for.
    """
    notes: List[str] = []
    files = material_files(asset_path)
    if not files:
        notes.append("no %s folder beside the asset, so nothing could be bound"
                     % MATERIAL_SUBDIR)
        return {}, notes

    by_role: Dict[str, List[str]] = {}
    for path in files:
        role = role_of(os.path.splitext(os.path.basename(path))[0])
        if role is None:
            notes.append("unmatched file %s: its name claims no leaf or bark role"
                         % os.path.basename(path))
            continue
        by_role.setdefault(role, []).append(path)

    roles = row_roles(controller)
    mapping: Dict[int, str] = {}
    for role, candidates in sorted(by_role.items()):
        if len(candidates) > 1:
            notes.append("unmatched files %s: %d of them claim the %s role, so the tool "
                         "will not pick one"
                         % (", ".join(os.path.basename(c) for c in candidates),
                            len(candidates), role))
            continue
        wanted = sorted(i for i, row in roles.items() if row["role"] == role)
        if not wanted:
            notes.append("unmatched file %s: no material row reads as %s"
                         % (os.path.basename(candidates[0]), role))
            continue
        mapping[wanted[0]] = candidates[0]
        notes.append("row %d (%s) <- %s: both read as %s, row role from its %s"
                     % (wanted[0], roles[wanted[0]]["name"], os.path.basename(candidates[0]),
                        role, roles[wanted[0]]["role_basis"]))
        for extra in wanted[1:]:
            notes.append("row %d (%s) left unbound: only one %s material file exists"
                         % (extra, roles[extra]["name"], role))
    for index, row in sorted(roles.items()):
        if index in mapping:
            continue
        if row["role"] is None:
            notes.append("row %d (%s) left unbound: neither its name nor its shading "
                         "declares a leaf or bark role" % (index, row["name"]))
        elif not by_role.get(row["role"]):
            notes.append("row %d (%s) left unbound: no %s file in %s/"
                         % (index, row["name"], row["role"], MATERIAL_SUBDIR))
    return mapping, notes


def parse_material_specs(specs: Sequence[str]) -> Dict[int, str]:
    """``--materials`` values to ``{index: path}``; repeatable and/or comma separated.

    These pairs are the owner's verified mapping and always win over :func:`default_materials`.
    For tier D that is ``0=<...>MI_Yoshino_Cherry_01_Foliage.T3D`` and
    ``1=<...>MI_Yoshino_Cherry_01_Bark.T3D``. Row 0 is ``TwoSided_Material`` and row 1 is
    ``Tileable_Material``; the names the ``.T3D`` files carry do not match the rows' names,
    so there is no name based auto match to lean on and the INDEX is the only thing that
    decides which row wears which skin. Swapping the two indices puts bark on the leaves.
    """
    out: Dict[int, str] = {}
    for chunk in specs:
        for piece in str(chunk).split(","):
            piece = piece.strip()
            if not piece:
                continue
            if "=" not in piece:
                raise ProbeError("bad --materials '%s', expected INDEX=PATH" % piece)
            head, _sep, tail = piece.partition("=")
            try:
                index = int(head.strip())
            except ValueError:
                raise ProbeError("bad --materials '%s': index '%s' is not an integer"
                                 % (piece, head.strip()))
            if index < 0:
                raise ProbeError("bad --materials '%s': index must not be negative" % piece)
            if not tail.strip():
                raise ProbeError("bad --materials '%s': no path after the '='" % piece)
            path = os.path.abspath(tail.strip())
            if index in out and out[index] != path:
                raise ProbeError("material row %d named twice with different files" % index)
            out[index] = path
    return out


def bind_materials(controller: Any, asset_path: str,
                   explicit: Optional[Dict[int, str]] = None) -> Dict[str, Any]:
    """Apply ``.T3D`` materials to the controller's rows and report exactly what landed.

    This record is what lets a measured frame be quoted as a textured one. ``bound`` names
    each row, the file applied, the name that file carries internally, the shading model it
    selected, and which map paths the table resolved to. A row that could not be matched is
    LISTED rather than skipped in silence, because a texture-less frame costs a different
    amount than a textured one.
    """
    roles = row_roles(controller)
    if explicit is not None:
        mapping = dict(explicit)
        how = "explicit --materials"
        notes: List[str] = []
    else:
        mapping, notes = default_materials(controller, asset_path)
        how = "Material/ role heuristic" if mapping else "no binding found"

    bound: List[Dict[str, Any]] = []
    errors: List[str] = []
    for index in sorted(mapping):
        path = mapping[index]
        if not os.path.isfile(path):
            errors.append("row %d: no such material file %s"
                          % (index, path.replace("\\", "/")))
            continue
        try:
            reply = controller.load_material(int(index), path)
        except Exception as exc:
            errors.append("row %d: %s" % (index, " ".join(str(exc).split())[:200]))
            continue
        maps = dict(reply.get("maps") or {})
        resolved = {slot: str(maps.get(slot) or "") for slot in ("base_color", "normal")}
        after = {int(item["index"]): item
                 for item in controller.material_list().get("items") or []}
        bound.append({
            "index": int(index),
            "row_name": roles.get(int(index), {}).get("name", ""),
            "source": path.replace("\\", "/"),
            "t3d_name": str(reply.get("material") or ""),
            "model": str(reply.get("model") or ""),
            "maps": resolved,
            "maps_resolved": sum(1 for one in resolved.values()
                                 if one and os.path.isfile(one)),
            "ignored": [str(word) for word in reply.get("ignored") or []],
            "double_sided": bool(after.get(int(index), {}).get("double_sided")),
        })
    covered = set(int(row["index"]) for row in bound)
    return {
        "how": how,
        "sidecar_folder": bool(material_files(asset_path)),
        "rows_total": len(roles),
        "materials_bound": len(bound),
        "bound": bound,
        "unbound_rows": [{"index": i, "name": roles[i]["name"], "role": roles[i]["role"]}
                         for i in sorted(roles) if i not in covered],
        "errors": errors,
        "notes": notes,
        # A frame is the acceptance picture only if it wore the asset's materials.
        "acceptance_picture": len(bound) > 0,
    }


def texture_state(renderer: Any) -> Dict[str, Any]:
    """What the render layer actually holds, read off its material library.

    ``materials_bound`` alone only proves the table was TOLD about a ``.T3D``. The GPU side
    is the one that decides the frame's cost, and ``cached_textures`` counts the decoded
    textures the library is really holding. A bound table with zero cached textures is a
    frame drawn with the material's scalars and no pixels, and may not be sold as textured.
    """
    try:
        library = getattr(renderer, "material_library", None)
        stats = library.stats() if library is not None else {}
    except Exception as exc:
        return {"readable": False, "reason": " ".join(str(exc).split())[:160]}
    keep = ("materials", "cached_textures", "texture_bytes", "decodes", "two_sided_declared")
    out = {key: stats.get(key) for key in keep if key in stats}
    out["readable"] = True
    return out


def channel_state(controller: Any, renderer: Any) -> Dict[str, Any]:
    """Which channel the frame is really drawn under, read back from the two modules that decide it.

    ``set_channel`` answers with ``applied: False, pending: True`` on a session that has not
    rendered since the request, which is normal and not a refusal: the renderer consumes the
    option on its next frame. That makes the reply useless as evidence, and the evidence
    matters in one specific way -- ``channels.DEFAULT_CHANNEL`` is ``vertex_normal``, a view
    where material colour is invisible. Textures bound but drawn as packed normals is a
    picture no human can judge, so the tool reads the channel back AFTER the frames and
    refuses to call the result an acceptance picture unless it comes back ``base_color``.
    """
    out: Dict[str, Any] = {}
    for label, owner in (("controller", controller), ("renderer", renderer)):
        try:
            getter = getattr(owner, "channel", None)
            out[label] = None if getter is None else str(getter if not callable(getter)
                                                          else getter())
        except Exception as exc:
            # ``channel`` is a property on some renderers, so reading it can be the failure.
            out[label] = "unreadable: %s" % " ".join(str(exc).split())[:80]
    real = [v for v in (out.get("renderer"), out.get("controller"))
            if v and not str(v).startswith("unreadable")]
    out["drawn_as"] = real[0] if real else None
    return out


def material_lines(report: Dict[str, Any]) -> str:
    """The printed account of which row got which file, which maps resolved, which did not."""
    lines = ["materials: %d of %d rows bound (%s)"
             % (report["materials_bound"], report["rows_total"], report["how"])]
    for row in report["bound"]:
        maps = ", ".join(
            "%s=%s" % (slot, os.path.basename(path) if path else "none")
            for slot, path in sorted(row["maps"].items()))
        lines.append("  row %d (%s) <- %s [t3d name %s, model %s, double_sided %s, "
                     "maps resolved %d: %s]"
                     % (row["index"], row["row_name"], os.path.basename(row["source"]),
                        row["t3d_name"], row["model"], row["double_sided"],
                        row["maps_resolved"], maps))
        if row["ignored"]:
            lines.append("    params the viewer has no math for, dropped: %s"
                         % ", ".join(row["ignored"]))
    for row in report["unbound_rows"]:
        lines.append("  row %d (%s) NOT BOUND -- no .T3D matched it"
                     % (row["index"], row["name"]))
    for note in report["notes"]:
        lines.append("  note: %s" % note)
    for error in report["errors"]:
        lines.append("  FAILED: %s" % error)
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# timing
# -----------------------------------------------------------------------------


def wall_ms_per_frame(renderer: Any, samples: int, warmup: int) -> float:
    """ms per frame with NO timestamp query at all -- the instrument's second opinion.

    This is the fallback the brief asked for if timestamps were unreachable: K back to
    back submits drained by one completion barrier (the renderer's own readback, whose
    ``map_sync`` cannot return before the queue finished), divided by K. It is an UPPER
    bound on GPU time for one frame because it also carries the host encode work, and it
    is only a lower bound when the queue stays saturated. If ``gpu_ms`` and this disagree
    by a lot, one of the two is not measuring what it claims.
    """
    for _ in range(warmup):
        renderer.render()
    renderer.read_pixels()
    started = time.perf_counter()
    for _ in range(samples):
        renderer.render()
    renderer.read_pixels()
    return (time.perf_counter() - started) * 1000.0 / max(1, int(samples))


def plain_control_renderer(width: int, height: int) -> Optional[Any]:
    """A renderer on a device that never asked for timestamp features, or ``None``.

    This is the control that separates "this frame is expensive" from "instrumenting the
    frame made it expensive". ``atreeviewer.render.device.get_device`` caches per feature
    set, so asking for nothing returns a different device on the same adapter, and its
    wall clock comes from the same ``wall_ms_per_frame`` loop the timestamped device's
    cross-check uses. The only difference between the two numbers is the feature request.
    """
    from atreeviewer.render.device import get_device
    from atreeviewer.render.offscreen import make_renderer

    try:
        _adapter, device, _queue = get_device()
        if "timestamp-query" in [str(f) for f in device.features]:
            return None
        return make_renderer(width, height, device=device)
    except Exception:
        return None


def time_frames(controller: Any, renderer: Any, width: int, height: int,
                samples: int, warmup: int, png_dir: Optional[str],
                stem: str, repeat: int = 1, control: Any = None,
                materials: Optional[Dict[str, Any]] = None,
                channel: Optional[str] = None) -> Dict[str, Any]:
    """Render ``samples`` timed frames and return their GPU time statistics.

    ``materials`` is the record :func:`bind_materials` produced, carried into every timing so
    a quoted millisecond figure can always be traced to the material state that produced it.
    The renderer's own texture count is read AFTER the frames, because the library decodes a
    texture the first time a pass binds it; read before, it would say zero for a frame that
    did sample images.

    ``repeat`` pushes the same draw set ``repeat`` times in one frame. This is the
    instrument's lever for an asset whose per instance cost sits under the fixed
    submission floor: the geometry upload is deduplicated by the renderer's geometry
    cache, so only the drawn instances multiply and the slope of ``gpu_ms`` against
    ``repeat`` is the cost of one instance. The baseline grid runs with ``repeat`` 1.
    """
    items = controller.render_items()
    if repeat > 1:
        items = list(items) * int(repeat)
    controller._push_to_renderer(renderer, items, width, height)
    load_before = gpu_load()
    probe = FrameProbe(renderer._device)
    probe.install()
    rows: List[Dict[str, Any]] = []
    try:
        for index in range(samples + warmup):
            probe.begin()
            started = time.perf_counter()
            renderer.render()
            # Disarmed before anything else can open an encoder, so the pixel download
            # below is a separate submission and stays out of ``gpu_ms``.
            probe.disarm()
            submitted = time.perf_counter()
            try:
                frame = probe.collect()
            finally:
                waited = time.perf_counter()
            if index < warmup:
                continue
            row = {
                "gpu_ms": round(frame["gpu_ms"], 6),
                "encoder_ms": {k: round(v, 6) for k, v in frame["encoder_ms"].items()},
                "submission_span_ms": round(frame["submission_span_ms"], 6),
                "pass_ms": {k: round(v, 6) for k, v in frame["pass_ms"].items()},
                "cpu_render_ms": round(float(_cpu_ms(renderer)), 3),
                "submit_host_ms": round((submitted - started) * 1000.0, 3),
                "wait_ms": round((waited - submitted) * 1000.0, 3),
            }
            if png_dir is not None:
                pixels = renderer.read_pixels()
                path = os.path.join(png_dir, "%s_f%02d_%dx%d.png" % (stem, index - warmup,
                                                                     width, height))
                harness_save(pixels, path)
                row["png"] = path.replace("\\", "/")
            rows.append(row)
    finally:
        probe.uninstall()
    wall_ms = wall_ms_per_frame(renderer, samples, warmup)
    wall_plain = None
    if control is not None:
        control.resize(width, height)
        controller._push_to_renderer(control, list(items), width, height)
        wall_plain = round(wall_ms_per_frame(control, samples, warmup), 4)
    load_after = gpu_load()
    textures = texture_state(renderer) if materials is not None else {}
    drawn = channel_state(controller, renderer) if channel else {}
    drawn_as = drawn.get("drawn_as")
    # A requested channel is a request; the read-back is the fact. Only a module that answers
    # with a name can contradict it, so an unreadable channel disqualifies nothing.
    channel_ok = (not channel) or (drawn.get("drawn_as") in (None, channel))
    if not rows:
        raise ProbeError("no timed frames were produced")
    values = [float(r["gpu_ms"]) for r in rows]
    per_pass: Dict[str, List[float]] = {}
    for row in rows:
        for name, ms in row["pass_ms"].items():
            per_pass.setdefault(name, []).append(ms)
    return {
        "width": width,
        "height": height,
        "repeat": int(repeat),
        "samples": len(rows),
        "gpu_load_before": load_before,
        "gpu_load_after": load_after,
        "gpu_ms_median": round(statistics.median(values), 4),
        "gpu_ms_min": round(min(values), 4),
        "gpu_ms_max": round(max(values), 4),
        "gpu_ms_p95": round(float(np.percentile(np.asarray(values), 95)), 4),
        "cpu_render_ms_median": round(statistics.median(
            [float(r["cpu_render_ms"]) for r in rows]), 3),
        "wall_ms_per_frame": round(wall_ms, 4),
        "wall_ms_plain_device": wall_plain,
        "materials_bound": (int(materials["materials_bound"]) if materials else 0),
        "material_rows": (int(materials["rows_total"]) if materials else 0),
        "acceptance_picture": bool(materials and materials.get("acceptance_picture")
                                   and channel_ok),
        "channel_requested": channel,
        "channel_drawn": drawn or None,
        "channel_ok": bool(channel_ok),
        "gpu_textures": textures.get("cached_textures"),
        "gpu_texture_bytes": textures.get("texture_bytes"),
        "texture_state": textures,
        "pass_ms_median": {name: round(statistics.median(vals), 4)
                           for name, vals in sorted(per_pass.items())},
        "frames": rows,
    }


def _cpu_ms(renderer: Any) -> float:
    """``last_frame_ms`` whichever shape this renderer exposes (method or property)."""
    value = getattr(renderer, "last_frame_ms", 0.0)
    return float(value() if callable(value) else value)


def harness_save(pixels: np.ndarray, path: str) -> str:
    from atreeviewer.render.offscreen import save_png

    return save_png(pixels, path)


# -----------------------------------------------------------------------------
# reporting
# -----------------------------------------------------------------------------

TABLE_HEADERS = ("arm", "arp", "node set", "drawn", "rows", "tris", "voxels", "size",
                 "tex", "gpu ms", "p95", "min", "max", "wall ms", "cpu ms", "under 5ms")


def _size_cell(timing: Dict[str, Any]) -> str:
    """Resolution, plus ``xN`` when the frame drew the set more than once."""
    cell = "%dx%d" % (timing["width"], timing["height"])
    repeat = int(timing.get("repeat") or 1)
    return cell if repeat <= 1 else "%s x%d" % (cell, repeat)


def _tex_cell(timing: Dict[str, Any]) -> str:
    """Material account for the row: bound rows / declared rows, plus GPU texture count.

    ``2/2+4`` means both material rows wore a ``.T3D`` and the render layer was holding four
    decoded textures when the frame was timed. ``0/2`` means the frame was texture-less and
    its milliseconds describe a different frame than the shipped one draws.
    """
    bound = timing.get("materials_bound")
    rows = timing.get("material_rows")
    if bound is None or rows is None:
        return "unrecorded"
    cell = "%d/%d" % (int(bound), int(rows))
    textures = timing.get("gpu_textures")
    if textures is not None:
        cell += "+%d" % int(textures)
    return cell


def format_table(records: Sequence[Dict[str, Any]], ceiling: float) -> str:
    lines = ["what each column is: drawn = nodes the frame held, rows = distinct "
             "representation records in the draw table,",
             "tex = material rows wearing a .T3D / rows the asset declares, plus the number "
             "of decoded textures the",
             "render layer held while the frame was timed (a bare 0/N cell means the frame "
             "was texture-less),",
             "gpu ms = GPU span of the frame command buffer (host encode, submit, "
             "readback and present are excluded),",
             "cpu ms = ViewerRenderer.last_frame_ms, a host wall clock number, not a "
             "GPU number. ceiling = %.3f ms." % ceiling,
             "wall ms = ms per frame with no timestamp query at all (K back to back "
             "submits drained by one barrier, / K); an upper bound that carries encode,",
             "a size ending in xN drew the same set N times in that frame (--repeat), so "
             "'drawn' still counts nodes and the GPU counted N times that many instances."]
    widths = [len(h) for h in TABLE_HEADERS]
    body = []
    for rec in records:
        for timing in rec["timings"]:
            ok = "yes" if timing["gpu_ms_median"] < ceiling else "NO"
            cells = (rec["arm"], rec.get("arp", "none"), rec["node_set"], str(rec["items"]),
                     str(rec["rows"]), str(rec["triangles"]), str(rec["voxels"]),
                     _size_cell(timing), _tex_cell(timing),
                     "%.3f" % timing["gpu_ms_median"], "%.3f" % timing["gpu_ms_p95"],
                     "%.3f" % timing["gpu_ms_min"], "%.3f" % timing["gpu_ms_max"],
                     "%.1f" % timing.get("wall_ms_per_frame", 0.0),
                     "%.1f" % timing["cpu_render_ms_median"], ok)
            body.append(cells)
            widths = [max(w, len(str(c))) for w, c in zip(widths, cells)]
    fmt = "  ".join("%%-%ds" % w for w in widths)
    lines.append(fmt % TABLE_HEADERS)
    lines.append(fmt % tuple("-" * w for w in widths))
    for cells in body:
        lines.append(fmt % cells)
    return "\n".join(lines)


def pass_breakdown(records: Sequence[Dict[str, Any]]) -> str:
    lines = ["", "per pass GPU milliseconds (median), in the order the encoder recorded them:"]
    for rec in records:
        for timing in rec["timings"]:
            parts = ", ".join("%s=%.3f" % (name, ms)
                              for name, ms in timing["pass_ms_median"].items())
            lines.append("  %s arp=%s %s %s frame=%.3f  [%s]" % (
                rec["arm"], rec.get("arp", "none"), rec["node_set"], _size_cell(timing),
                timing["gpu_ms_median"], parts or "no pass timestamps recorded"))
    return "\n".join(lines)


def card_state_lines(records: Sequence[Dict[str, Any]]) -> str:
    """What the card said it was doing around each cell, and whether that disqualifies it."""
    lines = ["", "card state sampled around the timed frames (not inside the bracket):"]
    busiest = -1
    for rec in records:
        for timing in rec["timings"]:
            before = timing.get("gpu_load_before") or {}
            after = timing.get("gpu_load_after") or {}
            util = max(int(before.get("utilization_percent") or 0),
                       int(after.get("utilization_percent") or 0))
            busiest = max(busiest, util)
            lines.append("  %s %s %s: util %d%% mem %s MiB clock %s MHz (after: %d%%)" % (
                rec["arm"], rec["node_set"], _size_cell(timing), util,
                before.get("memory_used_mib", "?"), before.get("sm_clock_mhz", "?"),
                int(after.get("utilization_percent") or 0)))
    if busiest < 0:
        return "\n".join(lines + ["  no vendor tool answered, so the numbers are unqualified"])
    if busiest >= BUSY_UTILIZATION_PERCENT:
        lines.append("WARNING: the card reported %d%% utilization around these cells, so "
                     "another process held the GPU; the medians include its work and only "
                     "the min column is a lower bound for this frame alone." % busiest)
    else:
        lines.append("the card reported itself idle apart from this frame's work "
                     "(peak %d%%), so the medians are quotable." % busiest)
    return "\n".join(lines)


def control_lines(records: Sequence[Dict[str, Any]]) -> str:
    """Timestamped wall ms against the plain device's wall ms, per cell."""
    rows = []
    for rec in records:
        for timing in rec["timings"]:
            plain = timing.get("wall_ms_plain_device")
            if plain is None:
                continue
            mine = float(timing["wall_ms_per_frame"])
            rows.append("  %s %s %s: this device %.2f ms/frame, plain device with no "
                        "timestamp features %.2f ms/frame" % (
                            rec["arm"], rec["node_set"], _size_cell(timing), mine, plain))
    if not rows:
        return ""
    return "\n".join(["", "control: the same scene on a device that never asked for the "
                          "timestamp features (ms per frame, host wall):"] + rows)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--asset", default="D", help="tier letter or .atree path")
    parser.add_argument("--arm", action="append", choices=("mesh", "voxel0"),
                        help="repeatable; default both")
    parser.add_argument("--node-set", dest="node_set", default="leaves",
                        choices=("leaves", "all"))
    parser.add_argument("--arp", default="auto", choices=("auto", "off", "on", "both"),
                        help="ARP modes to run; 'auto' runs both when this tree has "
                             "set_arp_enabled and says so when it does not")
    parser.add_argument("--allow-replica", action="store_true",
                        help="measure the shape replica when the shipped bake is absent")
    parser.add_argument("--sizes", default="640x360,1280x720,1920x1080")
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--repeat", type=int, default=1,
                        help="draw the set N times per frame; turns a per instance cost "
                             "under the submission floor into a measurable slope")
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--no-control", dest="control", action="store_false",
                        help="skip the plain device that never asked for timestamp "
                             "features; its wall ms is what proves the bracket is not "
                             "the thing that costs the time")
    parser.add_argument("--ceiling", type=float, default=5.0)
    parser.add_argument("--materials", action="append", default=[],
                        metavar="INDEX=PATH",
                        help="bind one .atree material row to one sidecar .T3D; repeatable "
                             "and/or comma separated, e.g. --materials 0=a/T3D,1=b.T3D. The "
                             "index is the only thing that fixes which row wears which skin: "
                             "a .T3D's own name does not match the row's baked name. Without "
                             "this the tool matches the asset's Material/ folder by leaf/bark "
                             "role and prints what it did")
    parser.add_argument("--allow-untextured", dest="allow_untextured", action="store_true",
                        help="measure anyway when no material row got a .T3D. The frames are "
                             "then texture-less, which is a different frame than the shipped "
                             "one and NOT a tier D acceptance picture; the run says so in "
                             "every place it can")
    parser.add_argument("--channel", default=PICTURE_CHANNEL,
                        help="which render channel the frame is drawn and saved under. "
                             "Default '%s': the product's own DEFAULT_CHANNEL is "
                             "'vertex_normal', a debug normals view in which no material "
                             "colour exists to judge, so a picture taken there cannot be "
                             "the acceptance picture either way the rows are bound"
                             % PICTURE_CHANNEL)
    parser.add_argument("--png-dir", default=None,
                        help="write every timed frame here (default: cache dir)")
    parser.add_argument("--json", dest="json_path", default=None)
    parser.add_argument("--list-node-sets", action="store_true",
                        help="report the node sets and exit")
    args = parser.parse_args(argv)

    sizes: List[Tuple[int, int]] = []
    for chunk in args.sizes.split(","):
        chunk = chunk.strip().lower()
        if not chunk:
            continue
        try:
            w, h = chunk.split("x")
            sizes.append((int(w), int(h)))
        except ValueError:
            print("bad size '%s', expected WxH" % chunk, file=sys.stderr)
            return EXIT_USAGE
    if not sizes:
        print("no sizes given", file=sys.stderr)
        return EXIT_USAGE
    arms = args.arm or ["mesh", "voxel0"]

    try:
        path, origin = resolve_asset(args.asset, args.allow_replica)
        from atreeviewer.cli import controller as controller_module
        from atreeviewer.render.offscreen import make_renderer

        controller = controller_module.HeadlessController()
        controller.load(path)
        # Binding and its refusal happen BEFORE a device is asked for: a run that cannot
        # produce a textured frame should say so in a second rather than after paying for a
        # Vulkan device, and the guard is then testable without a GPU at all.
        try:
            explicit = parse_material_specs(args.materials)
        except ProbeError as exc:
            print("gpu_frame_time: %s" % exc, file=sys.stderr)
            return EXIT_USAGE
        materials = bind_materials(controller, path, explicit if explicit else None)
        print(material_lines(materials))
        if not materials["materials_bound"]:
            if not args.allow_untextured:
                print("gpu_frame_time: no material row got a .T3D, so every frame this run "
                      "could draw would be texture-less. A texture-less frame is not the "
                      "picture the tier D ceiling is argued over and its milliseconds are "
                      "not the shipped frame's. Put the asset's Material/ folder beside it, "
                      "name the rows with --materials INDEX=PATH, or pass --allow-untextured "
                      "if you want the old texture-less measurement on purpose.",
                      file=sys.stderr)
                return EXIT_NO_MATERIALS
            print("WARNING: --allow-untextured, so these frames carry NO material textures "
                  "and none of the PNGs below is a tier D acceptance picture")
        adapter, device, queue = timestamped_device()
        available = [str(name) for name in (controller.available_channels() or [])]
        if args.channel not in available:
            raise ProbeError("channel '%s' is not one this asset offers (%s), so the frame "
                             "would be drawn under a name the renderer ignores"
                             % (args.channel, ", ".join(available) or "none at all"))
        channel_reply = dict(controller.set_channel(args.channel) or {})
        # A frame is only the acceptance picture if it wears the asset's materials AND was
        # drawn under a channel that shows them. Textures bound but rendered as packed
        # normals is a picture no human can judge.
        picture = bool(materials["acceptance_picture"] and args.channel == PICTURE_CHANNEL)
        materials["acceptance_picture"] = picture
        leaves = leaf_nodes(controller)
        storing = storing_nodes(controller)
        named = leaves if args.node_set == "leaves" else storing
        renderer = make_renderer(sizes[0][0], sizes[0][1], device=device)
        control = plain_control_renderer(sizes[0][0], sizes[0][1]) if args.control else None
        switch = arp_switch(controller, renderer)
        if args.arp == "both" and switch is None:
            raise ProbeError("--arp both asked for, but neither the controller nor the "
                             "renderer of this tree has set_arp_enabled")
        if switch is None:
            arp_modes: List[Optional[bool]] = [None]
            arp_note = ("no ARP in this tree: neither HeadlessController nor ViewerRenderer "
                        "exposes set_arp_enabled, so there is one pipeline mode to report")
        elif args.arp == "auto":
            arp_modes = [False, True]
            arp_note = "set_arp_enabled found, both modes measured"
        else:
            arp_modes = [False] if args.arp == "off" else (
                [True] if args.arp == "on" else [False, True])
            arp_note = "ARP forced to %s by --arp" % args.arp
        info = {
            "asset": path.replace("\\", "/"),
            "asset_origin": origin,
            "adapter": str(adapter.summary),
            "device_features_timestamp": sorted(
                str(f) for f in device.features if "timest" in str(f)),
            "nodes_in_asset": controller.node_count(),
            "leaf_nodes": len(leaves),
            "draw_all_nodes": len(storing),
            "arp_modes": ["none" if m is None else ("on" if m else "off")
                          for m in arp_modes],
            "arp_note": arp_note,
            "msaa_samples": int(renderer.stats().get("msaa_samples") or 0),
            "control_device": control is not None,
            # The material account travels with the record: a millisecond figure from a
            # texture-less frame must be identifiable as one without reading the notes.
            "materials_bound": int(materials["materials_bound"]),
            "material_rows": int(materials["rows_total"]),
            "material_how": materials["how"],
            "material_binding": materials,
            "acceptance_picture": bool(materials["acceptance_picture"]),
            "channel": args.channel,
            "channel_default": "vertex_normal",
            "channel_applied": bool(channel_reply.get("applied")),
            "channel_pending": bool(channel_reply.get("pending")),
            "untextured_override": bool(
                args.allow_untextured and not materials["acceptance_picture"]),
        }
        if args.list_node_sets:
            print(json.dumps(info, indent=2, sort_keys=True))
            return EXIT_OK

        png_dir = args.png_dir or harness.cache_dir("gpu_frame_time")
        os.makedirs(png_dir, exist_ok=True)

        records: List[Dict[str, Any]] = []
        for arp_mode in arp_modes:
            if arp_mode is None:
                arp_name = "none"
            else:
                renderer.set_arp_enabled(bool(arp_mode))
                arp_name = "on" if arp_mode else "off"
            for arm in arms:
                chosen, skipped = arm_rows(controller, named, arm)
                for node, rep in chosen.items():
                    controller.choose(int(node), {"representation_index": int(rep)})
                controller.draw_nodes(sorted(chosen))
                items = controller.render_items()
                counts = instanced_totals(
                    controller, {int(i["node"]): int(i["representation_index"]) for i in items})
                shared = scene_rows(controller.resource,
                                    [int(i["representation_index"]) for i in items])
                record = {
                    "arm": arm,
                    "arp": arp_name,
                    "node_set": args.node_set,
                    "materials_bound": int(materials["materials_bound"]),
                    "material_rows": int(materials["rows_total"]),
                    "acceptance_picture": bool(materials["acceptance_picture"]),
                    "nodes_named": len(named),
                    "nodes_arm_can_draw": len(chosen),
                    "nodes_skipped_by_arm": len(skipped),
                    "skipped_nodes": skipped[:12],
                    "items": len(items),
                    "rows": shared["distinct_rows"],
                    "triangles": counts["triangles"],
                    "voxels": counts["voxels"],
                    "triangles_shared_rows": shared["triangles_shared_rows"],
                    "voxels_shared_rows": shared["voxels_shared_rows"],
                    "timings": [],
                }
                for width, height in sizes:
                    renderer.resize(width, height)
                    stem = "%s_%s_%s_%dx%d" % (
                        os.path.splitext(os.path.basename(path))[0], arm, arp_name,
                        width, height)
                    if not materials["materials_bound"]:
                        # Named into the file so a PNG cannot be quoted as the acceptance
                        # picture by someone who never opened the JSON beside it.
                        stem += "_UNTEXTURED"
                    timing = time_frames(controller, renderer, width, height,
                                         args.samples, args.warmup, png_dir, stem,
                                         repeat=max(1, int(args.repeat)), control=control,
                                         materials=materials, channel=args.channel)
                    timing["pngs"] = sorted(f["png"] for f in timing["frames"] if "png" in f)
                    for row in timing["frames"]:
                        row.pop("png", None)
                    record["timings"].append(timing)
                records.append(record)
    except ProbeError as exc:
        print("gpu_frame_time: %s" % exc, file=sys.stderr)
        return EXIT_INTERNAL
    except Exception as exc:
        if "not enough memory" in str(exc).lower():
            print("gpu_frame_time: the GPU has no room left for this asset's buffers, so "
                  "nothing was measured. Other processes hold the card; rerun when its "
                  "memory frees (nvidia-smi).", file=sys.stderr)
            return EXIT_NO_ROOM
        print("gpu_frame_time: internal failure %s: %s" % (type(exc).__name__, exc),
              file=sys.stderr)
        return EXIT_INTERNAL

    utils = [int((t.get("gpu_load_before") or {}).get("utilization_percent") or 0)
             for r in records for t in r["timings"]]
    utils += [int((t.get("gpu_load_after") or {}).get("utilization_percent") or 0)
              for r in records for t in r["timings"]]
    # Reconcile the claim with the read-back. set_channel's own reply only says the request
    # is queued, so the channel the renderer reports after the frames is the one that counts.
    drawn_all = [t.get("channel_drawn") or {} for r in records for t in r["timings"]]
    info["channel_drawn"] = drawn_all[0] if drawn_all else {}
    info["channel_effective"] = next((d.get("drawn_as") for d in drawn_all
                                      if d.get("drawn_as")), None)
    if any(not t.get("channel_ok", True) for r in records for t in r["timings"]):
        info["acceptance_picture"] = False
        materials["acceptance_picture"] = False
        for r in records:
            r["acceptance_picture"] = False
            for t in r["timings"]:
                t["acceptance_picture"] = False
    payload = {"machine": info, "ceiling_ms": args.ceiling,
               "materials_bound": int(info["materials_bound"]),
               "acceptance_picture": bool(info["acceptance_picture"]),
               "card_peak_utilization_percent": max(utils) if utils else None,
               "arms": records}
    print("machine: %s" % info["adapter"])
    print("features: %s" % ", ".join(info["device_features_timestamp"]))
    print("asset %s [%s]: %d nodes, %d leaves, %d named by draw_all" % (
        os.path.basename(path), info["asset_origin"], info["nodes_in_asset"],
        info["leaf_nodes"], info["draw_all_nodes"]))
    print("arp: %s" % info["arp_note"])
    first_timing = records[0]["timings"][0] if records else {}
    texture_state_seen = first_timing.get("texture_state") or {}
    print("materials: %d of %d rows bound (%s); render layer held %s decoded textures "
          "(%s bytes) while the first cell was timed" % (
              info["materials_bound"], info["material_rows"], info["material_how"],
              texture_state_seen.get("cached_textures", "?"),
              texture_state_seen.get("texture_bytes", "?")))
    if not info["acceptance_picture"]:
        reason = ("the frames below carry no material textures"
                  if not info["materials_bound"] else
                  "the renderer drew them under '%s', not '%s', so material colour is "
                  "not on screen" % (info.get("channel_effective"), PICTURE_CHANNEL))
        print("NOT AN ACCEPTANCE PICTURE: %s" % reason)
    print("channel: requested %s, drawn as %s%s" % (
        info["channel"], info.get("channel_effective") or "unreadable",
        "" if info["channel"] == PICTURE_CHANNEL else
        " -- NOT %s, so material colour is not on screen in these frames" % PICTURE_CHANNEL))
    if args.repeat > 1:
        print("note: every frame drew its set %d times (--repeat), so gpu ms there is "
              "%d frames worth of instances" % (args.repeat, args.repeat))
    if info["asset_origin"] != "shipped":
        print("WARNING: measured on the shape replica, not the shipped bake; these numbers "
              "are not the shipped asset's baseline")
    for record in records:
        if record["nodes_skipped_by_arm"]:
            print("arm %s cannot name %d of the %d nodes in set '%s' (first ones: %s)" % (
                record["arm"], record["nodes_skipped_by_arm"], record["nodes_named"],
                record["node_set"], record["skipped_nodes"]))
        print("arm %s arp=%s set %s: %d items drawn from %d distinct rows, %d triangles, "
              "%d voxels" % (record["arm"], record.get("arp", "none"), record["node_set"],
                             record["items"], record["rows"], record["triangles"],
                             record["voxels"]))
    print("")
    print(format_table(records, args.ceiling))
    print(pass_breakdown(records))
    print(card_state_lines(records))
    control_text = control_lines(records)
    if control_text:
        print(control_text)
    pngs = [p for r in records for t in r["timings"] for p in t["pngs"]]
    if pngs:
        print("")
        print("%d frame PNGs%s:" % (
            len(pngs),
            "" if info["acceptance_picture"] else " (UNTEXTURED -- none of these is the "
            "tier D acceptance picture)"))
        for p in pngs:
            print("  %s" % p)

    json_path = args.json_path or os.path.join(HERE, "gpu_frame_time_last.json")
    parent = os.path.dirname(os.path.abspath(json_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
    print("\nmachine readable record: %s" % json_path.replace("\\", "/"))

    over = [(r["arm"], t["width"], t["height"], t["gpu_ms_median"])
            for r in records for t in r["timings"]
            if not t["gpu_ms_median"] < args.ceiling]
    if over:
        print("CEILING EXCEEDED (%.3f ms) by: %s" % (
            args.ceiling, ", ".join("%s %dx%d=%.3f" % o for o in over)), file=sys.stderr)
        return EXIT_OVER_CEILING
    print("all measured frames are under the %.3f ms ceiling" % args.ceiling)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
