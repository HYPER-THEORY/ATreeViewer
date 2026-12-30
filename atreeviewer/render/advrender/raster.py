"""Raster stages of the experimental Advanced Render Pipeline (owner dev3).

Three stages in SPEC 5's order, across four WGSL entry files: the visibility stage owns two
of them, so "one stage, one entry file" is no longer the shape of this module.

* ``ArpVisibilityStage`` -- ``shaders/arp_mesh.wgsl``, plus ``shaders/arp_mesh_indexed.wgsl``
  on a device that carries ``primitive-index``; ``stats()`` names only the first. SPEC 5
  step 3. A depth tested raster over dev2's merged draw set writes the rgba32uint id
  buffer and the depth32float plane. No colour and no attribute leaves this pass: the packed
  id is the only thing the shading pass needs in order to find the surface again.
* ``ArpGroundStage`` -- ``shaders/arp_ground.wgsl``, the analytic floor SPEC 5 step 5
  counts as part of shading. A second pass over the same two attachments claims the
  texels the plane covers and writes the plane's own depth with them, so every later
  pass reads one consistent G-buffer.
* ``ArpShadeStage`` -- ``shaders/arp_shade.wgsl``, SPEC 5 step 5. One pass over the
  rgba16float HDR target, one scissored full-screen call per draw plus one for the
  ground, each resolving its texels' ids back to a triangle and lighting it.

What this module does NOT own:

* the attachments. ``ArpTargets`` is dev6's (SPEC 6.1); this file only takes views off
  it, so an ARP pass never allocates a texture the context does not list.
* the draw buffers. ``ArpDrawSet`` is dev2's (SPEC 6.5); its table, params, index and
  vertex buffers are read here and never written.
* the frame and material bind groups. SPEC 4 binds the shading pass to the shipped
  ``renderer._frame_group`` and to each draw's ``MaterialLibrary`` group, so
  ``shade_fragment`` and ``material_eval`` run on the same bytes the forward path uses.

Contracts this module keeps:

* Nothing here runs while the pipeline is off, and nothing it builds reaches the shipped
  path: these three stages are the only writers of the ARP visibility, depth and HDR
  targets, ARP is single sample (SPEC 5.2), and no MSAA attachment is touched, so the one
  ``device.msaa_sample_count`` probe stays the only answer to "does this device take 4x".
* No ``atreeviewer.core`` import (``render/__init__.py`` forbids a runtime dependency on
  core) and no ``ui``. Error text is sanitised locally by ``_one_line``, which produces
  the same single ASCII line ``core.errors.single_line_ascii`` would.
* Group 0 is the ARP lane table (SPEC 14): b0 camera, b1 params, b2 shadow, b3 HiZ,
  b4 the draw table, b5 this pass's scratch. Each pipeline declares only the lanes it
  actually binds, and the scratch lane is a ``vec4<u32>`` reached through a dynamic
  offset, so one group serves every draw of the frame: ``SCRATCH_STRIDE`` bytes per lane
  because a uniform dynamic offset must be a multiple of
  ``min_uniform_buffer_offset_alignment``, which the WebGPU limit table guarantees to be
  at least 256 on every backend.
* Three refusals of this wgpu-native build are coded around rather than rediscovered. A
  dynamic binding written ``{"buffer": buf}`` binds the whole buffer and the device then
  allows no offset at all ("the maximum the binding can be offset is 0 bytes"), so the
  scratch binding carries an explicit ``size``. A group whose layout declared no dynamic
  offset rejects an offset list ("expects 0 dynamic offset, however 1 dynamic offset were
  provided"), which is why the ground stage -- one lane, static binding -- passes none.
  And the render pass method is ``set_scissor_rect``; there is no ``set_scissor``.
* A stage that fails does not take the frame with it: the failure is recorded, the stage
  marks itself down, and ``pipeline.py`` gets one exception message it can turn into a
  fidelity note (SPEC 6.2). Staying down until ``reset`` is what stops a broken pass from
  being retried on every frame of an idle viewer.
* Every number ``stats`` reports is CPU time. Not because the library lacks a query set --
  ``render/gpu_time.py`` has one -- but because these stages draw on the shared device, which
  asks for ``device.PREFERRED_FEATURES`` only and so carries no ``timestamp-query``. A wall
  clock around ``encode`` is all a stage here can measure, and the key says so; the
  device-side reading the renderer does publish lives at ``stats()["arp"]``, not in a
  stage's ``cpu_ms``.
"""

from __future__ import annotations

import struct
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import wgpu

from ..geometry import FRAME_UNIFORM_SIZE, MATERIAL_SIZE
from .context import cache_revision_of
from .params import ARPPARAMS_SIZE, GROUND_PLANE_ID, default as arp_default

__all__ = [
    "ArpRasterError",
    "ArpVisibilityStage",
    "ArpGroundStage",
    "ArpShadeStage",
    "STAGE_CLASSES",
    "VISIBILITY_FORMAT",
    "DEPTH_FORMAT",
    "HDR_FORMAT",
    "VISIBILITY_CLEAR",
    "HDR_CLEAR",
    "DEPTH_CLEAR",
    "ground_plane_lanes",
    "CAMERA_BYTES",
    "PARAMS_BYTES",
    "SHADOW_BYTES",
    "SCRATCH_BYTES",
    "SCRATCH_STRIDE",
    "INSTANCE_BYTES",
    "CULL_BLOCK",
    "SCAN_BLOCK",
    "CELL_SKIP_EXTENT_HIGH",
    "CELL_SKIP_EXTENT_LOW",
    "CELL_INDICES",
    "CELL_TRIANGLES",
    "CELL_CORNERS",
    "CELL_RECORD_BYTES",
    "CELL_ARGS_BYTES",
    "CELL_ROW_BYTES",
    "CELL_CAPACITY_BYTES",
]

#: SPEC 5.1. rgba32uint carries vec4u(draw id, primitive id, node id, coverage) and is
#: the only colour attachment the visibility raster has. A miss stays distinguishable
#: from draw 0 because the clear value is all zero and coverage is written as 1.
VISIBILITY_FORMAT = "rgba32uint"
#: SPEC 5.1, ARP's own, single sample. Never a MSAA attachment.
DEPTH_FORMAT = "depth32float"
#: SPEC 5.1, the linear HDR buffer the shading pass writes before dev5's composite.
HDR_FORMAT = "rgba16float"

VISIBILITY_CLEAR: Tuple[int, int, int, int] = (0, 0, 0, 0)
HDR_CLEAR: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
DEPTH_CLEAR = 1.0

#: Lane bytes. dev1's ``abi.py`` has landed and publishes the same table, but these are
#: restated rather than imported from it -- ``raster.py`` takes no ``abi`` import at all, and
#: only ``PARAMS_BYTES`` comes from another advrender module (``params.ARPPARAMS_SIZE``). The
#: drift risk that import would have removed is closed by pins instead:
#: ``tests/test_advrender_visibility.py`` checks these against the field lists in
#: ``shaders/arp_abi.wgsl``, and ``tests/test_advrender_abi.py`` checks ``abi.py``'s copies.
CAMERA_BYTES = 384            # ArpCamera, 96 lanes
PARAMS_BYTES = ARPPARAMS_SIZE  # ArpParams, 64 lanes, owned by params.py
SHADOW_BYTES = 128            # ArpShadow, 32 lanes
SCRATCH_BYTES = 16            # SPEC 14's g0 binding 5, one vec4<u32>
#: The placement table of the grouped visibility raster (g0 binding 6): ONE uint32 per draw
#: row that survives this frame's cull -- the row number, and nothing else. Every other fact
#: the raster needs (``params_row``, ``prim_base``, ``node``) is read from ``arp_draws`` by
#: that number, which is what keeps a texel's id naming the same row before and after grouping.
#: Four bytes each, so one group's rows are contiguous and the group's scratch lane only has to
#: say where they start.
INSTANCE_BYTES = 4

#: SPEC 14 gives binding 5 one vec4<u32> per call. The shading pass binds it with a
#: dynamic offset -- one entry per draw, so a single group 0 serves the whole frame --
#: and a uniform dynamic offset must be a multiple of
#: ``min_uniform_buffer_offset_alignment``. 256 is the value the WebGPU limit table
#: guarantees on every backend, so the stride is fixed rather than read per device.
SCRATCH_STRIDE = 256

#: ``shaders/arp_abi.wgsl``'s ARP_FLAG_* bits, pinned by a text test.
ARP_FLAG_VOXEL = 1
ARP_FLAG_TWO_SIDED = 2

#: What makes ``@builtin(primitive_index)`` readable at the fragment stage: the device
#: must have requested this feature AND the module must carry the enable directive.
#: Measured on wgpu-py 0.33 / wgpu-native, Vulkan/NVIDIA: without the feature the
#: directive itself is refused ("unsupported enable-extension"); with both, the fragment
#: stage accepts the builtin and the vertex stage still refuses it ("Built-in
#: PrimitiveIndex is not available at this stage"). The shipped non-indexed raster needs
#: neither, so an ARP session on a device that does not carry the feature builds exactly
#: the pipelines it built before this constant existed.
PRIMITIVE_INDEX_FEATURE = "primitive-index"
PRIMITIVE_INDEX_ENABLE = "enable primitive_index;\n"

#: ``geometry.VERTEX_STRIDE`` in bytes: one merged vertex record, of which the indexed
#: raster reads slot 0, the position. Bound as ``array_stride``, which is what lets one
#: box cost its 8 corner records instead of its 36 index slots.
VERTEX_RECORD_BYTES = 128

#: The vertex state of the indexed pipelines: the merged vertex buffer, stride 128, one
#: float32x4 attribute at offset 0 (slot 0 of the record) and one float32x2 at offset 64
#: (slot 4, the map uv the alpha-margin rule samples). ``arp_vertices`` is the same
#: bytes this pass already reads as storage through ``(vertex_base + index) * 8u``; the
#: fixed-function fetch and that expression name the same record because
#: ``ArpDraw.vertex_base`` is the offset the merged stream was staged with, which is also
#: what ``arp_shade.wgsl`` rebuilds its triangle from.
INDEXED_VERTEX_STATE = {
    "array_stride": VERTEX_RECORD_BYTES,
    "step_mode": wgpu.VertexStepMode.vertex,
    "attributes": [
        {"format": "float32x4", "offset": 0, "shader_location": 0},
        {"format": "float32x2", "offset": 64, "shader_location": 1},
    ],
}

#: The id ``arp_ground.wgsl`` writes, and the sentinel the shading pass uses for the
#: ground's extra call. Same number, and ``params.GROUND_PLANE_ID`` is its owner.
ARP_GROUND_ID = GROUND_PLANE_ID

# ---------------------------------------------------------------- the sub texel cell cull
#
#: The block width ``arp_vis_cull.wgsl``'s ``ARP_CULL_BLOCK`` dispatches with. One workgroup
#: walks 64 boxes of one table record, so a record whose box count is not a multiple of it
#: wastes the tail of one block and nothing else.
CULL_BLOCK = 64
#: The scan dispatch's width, ``arp_vis_cull.wgsl``'s ``ARP_SCAN_BLOCK``: one workgroup of
#: this many lanes turns the per block counts into the exclusive prefix, striping the block
#: list one stripe per lane. dev5d raised it from the first cut's 64, which had inherited
#: ``CULL_BLOCK``'s width and striped the reference frame's 36,509 real blocks 571 per lane;
#: 256 is wgpu's default ``maxComputeInvocationsPerWorkgroup`` and stripes them 143. The
#: visibility tests pin the host and shader constants equal.
SCAN_BLOCK = 256
#: What one voxel box costs the merged streams: ``voxel.INDICES_PER_VOXEL`` index slots, twelve
#: primitives, eight corner records. The cull offers a row only when its range divides by the
#: first, which is what makes ``cell`` a box number rather than a fraction of one.
CELL_INDICES = 36
CELL_TRIANGLES = 12
CELL_CORNERS = 8
#: Bytes of the buffer the cull writes: one ``vec2<u32>(row, cell)`` per surviving box, and the
#: four ``u32`` lanes of the ``draw_indirect`` arguments the same dispatch counts up.
CELL_RECORD_BYTES = 8
CELL_ARGS_BYTES = 16
#: Bytes of one ``ArpCellRow`` (row, cells, first_cell, block) in the table the dispatch
#: reads. dev5d: one record per REAL block -- the fourth lane is which ``CULL_BLOCK`` box
#: block OF ITS ROW this record walks, not a grid dimension -- so the table and the 1D
#: dispatch grid are the same length and no record names a block of padding.
CELL_ROW_BYTES = 16
#: The largest box list this will stage for one draw set. The list is sized for every box
#: surviving, which is the honest worst case, so a pile large enough to want more than this
#: keeps the grouped indexed raster: 18.7 MB is what the reference asset's 2.34 million boxes
#: cost, and a form that had to fail rather than over-run an instance list would be trading a
#: millisecond for a hole in the tree.
CELL_CAPACITY_BYTES = 96 << 20
#: ``limits.maxComputeWorkgroupsPerDimension``, which bounds the cull's dispatch grid. dev5d:
#: the grid is 1D now, one workgroup per record of the per block table, so one bound covers
#: every dispatch that walks the table; the bases dispatch is one workgroup whatever the size.
CELL_WORKGROUP_LIMIT = 65535


#: dev5d's adaptive skip: the two framing extents the skip policy decides between, as a
#: hysteresis pair. The extent is the subject's screen box longer side over the viewport
#: side, the same number ``PictureHarness.fit_subject`` fits and reports. Measured on the
#: certified instrument (voxel arm, LOD0, 1280x720, quiet card): at extent 0.374 (the
#: acceptance pose) the corner test keeps 8.4% of the boxes and the frame is 0.80 ms CHEAPER
#: with the cull; at extent 0.761 (fill 0.80) it keeps 34.0% and the frame is 0.34 ms
#: dearer; at extent 0.962 (fill 0.98) it keeps 71.6% and the frame is 1.44 ms dearer -- the
#: survivor list the cull compacts is then 60.2M index slots, and the cell raster prices
#: slots dearer than the indexed loops at that density. The cull pays while the camera is
#: far and loses once the canopy fills the screen, and the crossover sits between the
#: measured points. The policy: skip the cull's three dispatches for a frame when the
#: previous decision was to run and the extent reaches ``CELL_SKIP_EXTENT_HIGH``; resume
#: when the previous decision was to skip and the extent falls under
#: ``CELL_SKIP_EXTENT_LOW``. Both lines sit in the measured gap between the poses the cull
#: demonstrably pays at and the ones it demonstrably loses at, and the gap between them is
#: wider than any measured framing, so a camera hovering near the boundary holds one
#: decision instead of flip flopping -- a policy the frame's geometry decides, never a
#: history of timings, so the same framing always answers the same way. Skipping is safe on
#: pixels by the cull's own conservativeness: the cull drops only boxes that provably write
#: nothing, so the indexed loops drawing what the cull would have kept produces the same
#: picture (the documented tie class apart) and costs the OFF framing's time. When the
#: estimate cannot be formed -- no rect for a row, no viewport -- the decision fails safe to
#: RUNNING the cull, the shipped default.
CELL_SKIP_EXTENT_HIGH = 0.65
CELL_SKIP_EXTENT_LOW = 0.58


class ArpRasterError(RuntimeError):
    """One ARP raster stage could not be built or encoded. Single line ASCII."""


def _one_line(value: Any) -> str:
    """Collapse to one ASCII line the way ``core.errors`` would, without importing it.

    ``render`` must not depend on ``core`` at runtime, so the rule is repeated here:
    no newlines, no non-ASCII byte, bounded length.
    """
    text = " ".join(str(value).replace("\r", " ").replace("\n", " ").split())
    return text.encode("ascii", "backslashreplace").decode("ascii")[:400]


def _release(resource: Any) -> None:
    """Best effort device-object release; disposal is allowed to be reached twice."""
    try:
        resource._release()  # noqa: SLF001 - wgpu-py's own disposal entry point
    except Exception:
        pass


def _block(value: Any, size: int, what: str) -> bytes:
    """Exactly ``size`` bytes for one ARP uniform block, length checked before upload.

    A short block is the residue an ABI change leaves behind -- a packed camera of 352
    bytes against a shader that reads lane 95 -- and wgpu reports that at draw time, far
    from the code that made it. Asking here names the block and both sizes.
    """
    if value is None:
        raise ArpRasterError("%s block missing from the frame context" % what)
    tobytes = getattr(value, "tobytes", None)
    if callable(tobytes):
        raw = bytes(tobytes())
    elif isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
    else:
        raise ArpRasterError(
            "%s block is %s, want bytes or a numpy array" % (what, type(value).__name__)
        )
    if len(raw) != size:
        raise ArpRasterError(
            "%s block is %d bytes, arp_abi.wgsl declares %d" % (what, len(raw), size)
        )
    return raw


def _block_or_zero(value: Any, size: int, what: str) -> Tuple[bytes, bool]:
    """``_block`` that accepts a missing block, returning ``(bytes, was_missing)``.

    Used for ``ArpShadow``: dev4's block is optional in SPEC 6.1's sense -- a frame whose
    shadow pass never ran still has to shade -- and the shader's own contract is that
    ``shadow_enable`` off means the function returns 1.0 without reading a texture, so an
    all zero block is a faithful "no shadow" payload rather than a hazard.
    """
    if value is None:
        return bytes(size), True
    return _block(value, size, what), False


def _scratch_rows(words: Sequence[Tuple[Any, Any, Any, Any]]) -> bytes:
    """One ``SCRATCH_STRIDE`` byte entry per call, its first 16 bytes holding four u32s.

    The tail of every entry is zero padding, so a stray dynamic offset lands on a row the
    shader reads as draw 0 with no flags rather than on somebody else's payload.
    """
    rows = list(words) or [(0, 0, 0, 0)]
    out = bytearray(SCRATCH_STRIDE * len(rows))
    for index, row in enumerate(rows):
        base = index * SCRATCH_STRIDE
        out[base:base + SCRATCH_BYTES] = struct.pack(
            "<4I", *[int(word) & 0xFFFFFFFF for word in row]
        )
    return bytes(out)


def _plane_words(values: Sequence[float]) -> bytes:
    """The ground plane's four f32 lanes as the 16 bytes g0 binding 5 holds."""
    return struct.pack("<4f", *[float(value) for value in values])


def _cell_row_payload(entries: Sequence[Tuple[Any, Any, Any, Any]]) -> bytes:
    """One ``CELL_ROW_BYTES`` record per offered BLOCK: row, boxes, first box, block.

    The tight four u32 packing ``arp_vis_cull.wgsl``'s ``ArpCellRow`` reads, and the same order
    the shader's field list states. ``row`` is a row of ``arp_draws`` -- the number a texel
    stores and the shading pass resolves -- and never a group, an instance or a placement index,
    which is the property that keeps the ids of the other two forms identical to this one's.
    ``block`` is the record's own ordinal within its row, so the dispatch's
    ``block * CULL_BLOCK + lane`` names the boxes this record walks and the 1D dispatch grid is
    the table itself: one function, evaluated by the host's record count and the shader's
    arithmetic alike.
    """
    rows = list(entries)
    out = bytearray(CELL_ROW_BYTES * len(rows))
    for index, row in enumerate(rows):
        base = index * CELL_ROW_BYTES
        out[base:base + CELL_ROW_BYTES] = struct.pack(
            "<4I", *[int(word) & 0xFFFFFFFF for word in row]
        )
    return bytes(out)


def _loader() -> Any:
    """dev1's ``render/advrender/loader.py``, imported lazily and shape checked.

    Imported inside the call rather than at module scope so a worktree that has the
    shaders but not yet the loader can still import this module: the text assertions in
    ``tests/test_advrender_visibility.py`` have to run with no GPU, and an ImportError at
    module scope would take them down with it.
    """
    try:
        from . import loader  # noqa: WPS433 - lazy on purpose, see the docstring
    except Exception as exc:
        raise ArpRasterError(
            "render.advrender.loader is not importable (%s)" % _one_line(exc)
        ) from exc
    missing = [name for name in ("module_for", "read_arp_source") if not hasattr(loader, name)]
    if missing:
        raise ArpRasterError("render.advrender.loader lacks %s" % ",".join(missing))
    return loader


_VS = int(wgpu.ShaderStage.VERTEX)
_FS = int(wgpu.ShaderStage.FRAGMENT)
_CS = int(wgpu.ShaderStage.COMPUTE)
_VSFS = _VS | _FS
_ALL = _VS | _FS | _CS


def _buffer_entry(binding: int, visibility: int, size: Optional[int],
                  kind: Any = None, dynamic: bool = False) -> Dict[str, Any]:
    """One bind group layout entry for a buffer, in the shape wgpu-py 0.33 reads."""
    return {
        "binding": binding,
        "visibility": visibility,
        "buffer": {
            "type": str(kind or wgpu.BufferBindingType.uniform),
            "has_dynamic_offset": bool(dynamic),
            "min_binding_size": size,
        },
    }


def _texture_entry(binding: int, visibility: int, sample_type: Any,
                   dimension: str = "2d", multisampled: bool = False) -> Dict[str, Any]:
    return {
        "binding": binding,
        "visibility": visibility,
        "texture": {
            "sample_type": str(sample_type),
            "view_dimension": dimension,
            "multisampled": bool(multisampled),
        },
    }


def _sampler_entry(binding: int, visibility: int, kind: Any = None) -> Dict[str, Any]:
    return {
        "binding": binding,
        "visibility": visibility,
        "sampler": {"type": str(kind or wgpu.SamplerBindingType.filtering)},
    }


class _RasterStage:
    """What every ARP raster stage owes SPEC 6.2: notes, timings, disposal, failure latch.

    Device objects live in two buckets. ``_permanent`` holds what depends only on the
    device and the shader -- bind group layouts, pipeline layouts, pipelines, samplers --
    and is released by ``dispose`` alone. ``_set_objects`` holds what names a particular
    ``ArpDrawSet`` or a particular ``ArpTargets``: bind groups and the buffers written
    every frame. Switching draw set, resizing the scratch, or ``reset`` releases that
    bucket, which is what keeps a long ARP session from leaking one bind group per frame.
    """

    LABEL = "arp-raster"
    SHADER = ""
    INCLUDES: Tuple[str, ...] = ()

    def __init__(self, device: Any, adapter: Any = None) -> None:
        self._device = device
        self._adapter = adapter
        self._permanent: List[Any] = []
        self._set_objects: List[Any] = []
        self._notes: List[str] = []
        self._seen_notes: set = set()
        self._timings: Dict[str, List[float]] = {}
        self._counters: Dict[str, int] = {"frames": 0, "draws": 0, "draws_skipped": 0,
                                          "compile_refusals": 0}
        self._shader_module: Any = None
        self._pipelines: Dict[Any, Any] = {}
        self._dead = False
        self._failure = ""
        self._set_key: Optional[Tuple[Any, ...]] = None
        self._neutral_sampler: Any = None
        self._neutral_texture: Any = None
        self._neutral_group_cached: Any = None

    # ------------------------------------------------------------------ bookkeeping
    def _track(self, resource: Any) -> Any:
        self._permanent.append(resource)
        return resource

    def _track_set(self, resource: Any) -> Any:
        self._set_objects.append(resource)
        return resource

    def _note(self, text: str) -> None:
        line = _one_line(text)
        if line and line not in self._seen_notes:
            self._seen_notes.add(line)
            self._notes.append(line)

    def _spent(self, key: str, seconds: float) -> None:
        row = self._timings.setdefault(key, [0.0, 0])
        row[0] += seconds
        row[1] += 1

    def _fail(self, exc: BaseException) -> ArpRasterError:
        """Mark the stage down and hand the caller the one line to report."""
        line = _one_line(exc)
        self._dead = True
        self._failure = line
        self._note("%s disabled: %s" % (self.LABEL, line))
        return ArpRasterError("%s: %s" % (self.LABEL, line))

    def notes(self) -> List[str]:
        """Degradations this stage reported, oldest first, one ASCII line each."""
        return list(self._notes)

    def stats(self) -> Dict[str, Any]:
        """Counters plus CPU time.

        ``cpu_ms`` bounds the ``ensure`` and ``encode`` calls only. A wgpu submit is
        asynchronous, so the GPU time those commands cost is not in here and must not be
        read as if it were; ``timing`` says which of the two this is.
        """
        out: Dict[str, Any] = {
            "stage": self.LABEL,
            "shader": self.SHADER,
            "includes": list(self.INCLUDES),
            "timing": "cpu",
            "active": not self._dead,
            "pipelines": len(self._pipelines),
        }
        for key in sorted(self._counters):
            out[key] = self._counters[key]
        out["cpu_ms"] = {
            key: round(value[0] * 1000.0, 3) for key, value in sorted(self._timings.items())
        }
        out["calls"] = {key: int(value[1]) for key, value in sorted(self._timings.items())}
        if self._failure:
            out["error"] = self._failure
        return out

    def reset(self, reason: str) -> None:
        """Drop everything reusable across frames, including the failure latch.

        Pipelines and layouts survive: they depend on the device and the shader text, not
        on the scene, and rebuilding them is the expensive half. ``reason`` is kept in the
        stats so a frame trace can say why the caches emptied.

        Under the split this is a cache-dropping action, and the audit question is whether
        anything here outlives a frame that only moved the camera. It does not, and the
        reason is that a bind group holds no camera value: every product of this stage is
        either a per-frame write (the visibility raster, the shading pass, the ground plane's
        scratch row -- re-issued from ``ctx.camera`` at ``encode`` time whatever the cache
        says) or a binding of objects that only a content change replaces. ``_drop_set``
        therefore has nothing that a camera-only frame needs it for, which is exactly why the
        pipeline stopped calling it, and ``resets`` in ``stats()`` is the counter that says
        how often it did.
        """
        self._drop_set()
        self._dead = False
        self._failure = ""
        self._counters["resets"] = self._counters.get("resets", 0) + 1
        self._note("reset for %s" % (reason or "unspecified"))

    def dispose(self) -> None:
        """Release every device object this stage created. Best effort, twice safe."""
        self._drop_set()
        for resource in reversed(self._permanent):
            _release(resource)
        del self._permanent[:]
        self._shader_module = None
        self._pipelines.clear()
        if hasattr(self, "_indexed_pipelines"):
            self._indexed_pipelines.clear()
            self._indexed_module = None
            self._indexed_pipeline_layout = None
            self._indexed_layout0 = None
        if hasattr(self, "_cell_pipelines"):
            self._cell_pipelines.clear()
            self._cell_module = None
            self._cull_module = None
            self._cell_pipeline = None
            self._cell_pipeline_layout = None
            self._cell_layout0 = None
            self._cull_pipeline = None
            self._cull_pipeline_layout = None
            self._cull_layout = None
            self._bases_pipeline = None
            self._compact_pipeline = None
            self._scan_layout = None
            self._scan_pipeline_layout = None
        self._dead = True

    def _drop_set(self) -> None:
        for resource in reversed(self._set_objects):
            _release(resource)
        del self._set_objects[:]
        for name in ("_camera_buffer", "_params_buffer", "_shadow_buffer", "_scratch_buffer",
                     "_neutral_buffer", "_g0", "_g3", "_neutral_group_cached", "_input_key"):
            setattr(self, name, None)
        self._set_key = None

    # ------------------------------------------------------------------ resources
    def _uniform(self, name: str, label: str, size: int) -> Any:
        """A uniform buffer of exactly ``size`` bytes, built once and rewritten per frame."""
        return self._block_buffer(name, label, size, int(wgpu.BufferUsage.UNIFORM))

    def _storage(self, name: str, label: str, payload: bytes) -> Any:
        """A read-only storage buffer seeded with ``payload`` and never rewritten.

        The g2 copy needs its Material lane as a storage buffer, which is a different
        usage from every other per-frame buffer in this module; a row of zeros is the
        neutral value the shipped loader hands an entity with no material record.
        """
        buffer = self._block_buffer(name, label, max(len(payload), 4),
                                    int(wgpu.BufferUsage.STORAGE))
        self._write(buffer, payload)
        return buffer

    def _block_buffer(self, name: str, label: str, size: int, usage: int) -> Any:
        cached = getattr(self, name, None)
        if cached is None or cached.size != size or cached.usage != usage:
            buffer = self._track_set(self._device.create_buffer(
                label=label, size=size, usage=usage | int(wgpu.BufferUsage.COPY_DST),
            ))
            setattr(self, name, buffer)
            self._counters["uniform_buffers"] = self._counters.get("uniform_buffers", 0) + 1
            return buffer
        return cached

    def _write(self, buffer: Any, payload: bytes, offset: int = 0) -> None:
        self._device.queue.write_buffer(buffer, offset, payload)

    def _empty_layout(self) -> Any:
        """A layout for a group this pipeline does not read.

        ``create_pipeline_layout`` refuses a ``None`` slot on this wgpu build (measured:
        ``'NoneType' object has no attribute '_internal'``), and a layout has to name
        every group up to the highest one it uses, so the gap gets an empty entry. The
        empty group is then bound like any other: whether wgpu-native requires a binding
        for a group with no entries is not documented anywhere in this repository, and
        binding one is correct either way.
        """
        if getattr(self, "_empty", None) is None:
            self._empty = self._track(self._device.create_bind_group_layout(
                label="arp-%s-empty" % self.LABEL, entries=[]))
        return self._empty

    def _empty_group(self) -> Any:
        if getattr(self, "_empty_group_object", None) is None:
            self._empty_group_object = self._track(self._device.create_bind_group(
                label="arp-%s-empty-group" % self.LABEL,
                layout=self._empty_layout(), entries=[]))
        return self._empty_group_object

    # The four readers below were ArpShadeStage's alone until the alpha-margin rule
    # moved the material library into the visibility raster as well (dev8d): a pass
    # that decides coverage from the map's alpha binds the shipped material group per
    # record exactly as the shading pass does. They live on the base because both
    # stages spell them identically and a second copy is how the two rasters drift.

    def _frame_layout(self, ctx: Any) -> Any:
        """The shipped renderer's group 1 layout, or an entry for entry copy of it.

        SPEC 4 says reuse rather than rebuild so ``shade_fragment`` cannot drift, and
        ``ctx`` names the real object when the pipeline has it. A copy is still a match:
        wgpu 0.33 compares a bind group's layout against the pipeline layout entry
        structurally (measured), and the copy is built from the same three numbers
        ``renderer.py`` uses.
        """
        layout = getattr(ctx, "frame_layout", None)
        if layout is not None:
            return layout
        return self._device.create_bind_group_layout(
            label="arp-%s-g1" % self.LABEL,
            entries=[_buffer_entry(0, _ALL, FRAME_UNIFORM_SIZE)])

    def _material_layout(self, ctx: Any) -> Any:
        """``MaterialLibrary.bind_group_layout``, or a copy of it.

        The mask is FRAGMENT | COMPUTE rather than the FRAGMENT this pass alone needs
        because the groups being bound were built against the shipped layout, and the
        structural match includes the mask.
        """
        layout = getattr(ctx, "material_layout", None)
        if layout is not None:
            return layout
        stages = _FS | _CS
        return self._device.create_bind_group_layout(
            label="arp-%s-g2" % self.LABEL,
            entries=[
                _sampler_entry(0, stages),
                _texture_entry(1, stages, wgpu.TextureSampleType.float),
                _texture_entry(2, stages, wgpu.TextureSampleType.float),
                _buffer_entry(3, stages, MATERIAL_SIZE,
                              wgpu.BufferBindingType.read_only_storage),
            ],
        )

    def _shadow_sampler(self) -> Any:
        """A clamp-to-edge filtering sampler for the shadow map.

        Not the material library's: that one repeats, which is right for a UV that walks
        off the end of a texture map and wrong for a shadow map whose edge is the edge of
        the light's frustum. Permanent because nothing in the scene changes it.
        """
        if self._neutral_sampler is None:
            self._neutral_sampler = self._track(self._device.create_sampler(
                label="arp-%s-shadow-sampler" % self.LABEL,
                address_mode_u="clamp-to-edge",
                address_mode_v="clamp-to-edge",
                address_mode_w="clamp-to-edge",
                mag_filter="linear",
                min_filter="linear",
                mipmap_filter="nearest",
            ))
        return self._neutral_sampler

    def _neutral_group(self) -> Any:
        """A group 2 bind group that nothing reads, for the calls that shade no material.

        The ground call needs one: ``arp_shade.wgsl`` declares the material library and
        never touches it on the plane branch, and wgpu rejects a draw whose declared group
        is unbound (``renderer.py``'s module docstring, and SPEC 4). The visibility pass
        binds it for a record that carries no material group, so its zeroed ``Material``
        row reads model 0 with no base colour map and the alpha-margin rule keeps the
        fragment: coverage is exactly what it was before the rule existed.
        """
        if self._neutral_group_cached is not None:
            return self._neutral_group_cached
        device = self._device
        if self._neutral_texture is None:
            self._neutral_texture = self._track(device.create_texture(
                label="arp-%s-neutral-texture" % self.LABEL, size=(1, 1, 1),
                dimension=wgpu.TextureDimension.d2, format="rgba8unorm", sample_count=1,
                usage=int(wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_DST),
            ))
            device.queue.write_texture(
                {"texture": self._neutral_texture, "mip_level": 0,
                 "origin": {"x": 0, "y": 0, "z": 0}},
                bytes((255, 255, 255, 255)),
                {"bytes_per_row": 4, "rows_per_image": 1}, (1, 1, 1))
        buffer = self._storage("_neutral_buffer",
                               "arp-%s-neutral-material" % self.LABEL,
                               bytes(MATERIAL_SIZE))
        group = device.create_bind_group(
            label="arp-%s-g2-neutral" % self.LABEL,
            layout=self._layout_pair[2],
            entries=[
                {"binding": 0, "resource": self._shadow_sampler()},
                {"binding": 1, "resource": self._neutral_texture.create_view()},
                {"binding": 2, "resource": self._neutral_texture.create_view()},
                {"binding": 3, "resource": {"buffer": buffer, "offset": 0,
                                            "size": MATERIAL_SIZE}},
            ],
        )
        self._neutral_group_cached = self._track_set(group)
        return self._neutral_group_cached

    def _module(self) -> Any:
        if self._shader_module is None:
            try:
                self._shader_module = _loader().module_for(self._device, self.SHADER, self.INCLUDES)
            except Exception:
                # The refusal costs a note (the ``_fail`` path), but a note is not
                # an assertion: count it so a liveness test can require the number
                # to move, the way the cull counters do.
                self._counters["compile_refusals"] = self._counters.get("compile_refusals", 0) + 1
                raise
        return self._shader_module

    # ------------------------------------------------------------------ context reads
    @staticmethod
    def _state(ctx: Any) -> Dict[str, Any]:
        return dict(getattr(ctx, "state", None) or {})

    def _draw_set(self, ctx: Any) -> Any:
        draws = getattr(ctx, "draws", None)
        if draws is None:
            raise ArpRasterError(
                "frame context carries no draws (ArpDrawSet), %s cannot encode" % self.LABEL
            )
        return draws

    @staticmethod
    def _records(draws: Any) -> List[Any]:
        return list(getattr(draws, "records", ()) or ())

    @staticmethod
    def _view(targets: Any, name: str) -> Any:
        view = getattr(targets, name, None)
        if view is None:
            raise ArpRasterError(
                "ArpTargets has no %s (SPEC 6.1), so it cannot be bound" % name
            )
        return view

    @staticmethod
    def _extent(targets: Any) -> Tuple[int, int]:
        width = int(getattr(targets, "width", 0) or 0)
        height = int(getattr(targets, "height", 0) or 0)
        if width <= 0 or height <= 0:
            raise ArpRasterError("ArpTargets extent is %dx%d" % (width, height))
        return width, height

    def _set_key_of(self, draws: Any, ctx: Any, extra: Sequence[Any] = ()) -> Tuple[Any, ...]:
        """Identity of everything a bind group names.

        ``ArpDrawSet`` is rebuilt when the scene changes (dev2 caches per geometry), and
        ``ArpTargets`` is rebuilt on resize, so the ids of the buffers and views are the
        honest question: same ids means the bind group is still pointing at live objects.
        A released buffer keeps its id, which is why ``reset`` exists for the cases the id
        cannot see -- and dev2's own ``_buffer_unusable`` gate keeps dead buffers out of
        the draw set in the first place (SPEC 6.5).

        The revision member is ``cache_revision_of(ctx)`` rather than ``scene_revision``. A
        bind group is a list of *objects*, and a camera push changes no object: the frame's
        matrices reach the shader through a uniform buffer this stage owns and rewrites in
        place (``_write(self._camera_buffer, ...)``), so the binding outlives the value and
        rebuilding it for an orbit was a device allocation bought with a byte the pass reads
        out of a buffer anyway. The objects that *can* move a binding -- the draw set's
        buffers, and the merged streams that come with them -- all follow the content
        counter, which is why the guard stays in the key instead of being dropped from it.
        The views this stage binds from ``ArpTargets`` are keyed by their own identity in
        :meth:`ArpShadeStage._sync_input_group`, so nothing here is relying on the revision
        to notice a rebuilt attachment.
        """
        return tuple(
            [id(getattr(draws, name, None)) for name in
             ("table_buffer", "params_buffer", "index_buffer", "vertex_buffer")]
            + [len(self._records(draws)), cache_revision_of(ctx),
               getattr(ctx, "frame_index", None) is not None]
            + list(extra)
        )

    def _pipeline(self, key: Any, **descriptor: Any) -> Any:
        cached = self._pipelines.get(key)
        if cached is None:
            cached = self._track(self._device.create_render_pipeline(**descriptor))
            self._pipelines[key] = cached
        return cached


class ArpVisibilityStage(_RasterStage):
    """SPEC 5 step 3: the visibility raster, in both its entry files.

    ``shaders/arp_mesh.wgsl`` is the shipped non-indexed pass and ``INDEXED_SHADER`` below is
    its indexed counterpart; ``SHADER`` names only the first because that is the table
    ``stats()["pipelines"]`` counts, whatever a given frame actually drew.

    No key of ``stats()`` says which table a frame drew with: ``shader``, ``includes``,
    ``pipelines`` and ``timing`` read the same either way, because they describe the shipped
    table. The record is in the counters, since the two arms grow different ones -- an indexed
    draw adds to ``index_slots``, ``primitives`` and ``vertex_records``, a shipped one to
    ``vertex_slots``, and ``_bind_merged`` decides once for a whole pass. ``indexed_pipelines``
    says the indexed table was built, which is a weaker claim: a pass that found no merged
    buffers or no group to bind falls back to the shipped draw, so that frame grows only
    ``vertex_slots``.

    A frame that drew grouped adds two more: ``draw_calls`` is the number of ``draw_indexed``
    calls the pass submitted and ``draws`` stays the number of TABLE ROWS inside them, so the
    two can never be mistaken for each other and ``instances`` is what they meet at. The pass
    costs milliseconds per index slot and per call. Only the second number moved here, and far
    less than its price on the host suggests: 292 calls becoming 6 took the lane from 0.9359 ms
    to 0.9185 ms (p10 over 245 timed frames per side, tier D leaves at 1280x720, a card sampled
    at 2520 MHz), because a queue this deep absorbs the per-draw bracket instead of waiting for
    it. The slots are what the millisecond is, and a grouped frame hands over exactly as many as
    a per-row one -- which is why the voxel arm, at 84 million of them, is still over budget.
    """

    LABEL = "arp-visibility"
    SHADER = "arp_mesh"
    INCLUDES: Tuple[str, ...] = ()
    #: The indexed entry points live in a file of their own so that the shipped module
    #: keeps compiling on a device that has not asked for ``primitive-index``: a module
    #: that mentions the builtin -- or its enable directive -- is refused at PARSE time,
    #: whatever entry point is asked for. Its chain is arp_abi.wgsl + common.wgsl: SPEC 14
    #: treats a file that declares bindings as an entry file and refuses to include it, so
    #: ``arp_mesh.wgsl`` cannot be one, and the three shared lines are a verbatim copy that
    #: the visibility tests pin equal. ``common.wgsl`` declares no bindings of its own, so
    #: it may be included, and it carries the ``Material`` struct and the ``mat_*`` helpers
    #: the alpha-margin rule reads -- the same words ``shade_fragment`` reads, which is the
    #: point: the visibility raster must apply the shipped clip rule, not its own dialect.
    INDEXED_SHADER = "arp_mesh_indexed"
    INDEXED_INCLUDES: Tuple[str, ...] = ("common",)
    #: The sub texel cell form, in its two halves: ``CULL_SHADER`` is the compute entry point
    #: that decides which boxes of a voxel row can reach a sample, ``CELL_SHADER`` is the raster
    #: that draws the survivors out of the list that dispatch wrote. Two modules and not one for
    #: the same reason ``INDEXED_SHADER`` is a module of its own -- SPEC 14 treats a file that
    #: declares bindings as an entry file, and a compute entry point sharing the raster's module
    #: would drag its group 0 and group 3 into the compute pipeline layout.
    CULL_SHADER = "arp_vis_cull"
    CULL_INCLUDES: Tuple[str, ...] = ()
    CELL_SHADER = "arp_vis_cells"
    CELL_INCLUDES: Tuple[str, ...] = ()

    def __init__(self, device: Any, adapter: Any = None) -> None:
        _RasterStage.__init__(self, device, adapter)
        self._drop_set()
        self._empty: Any = None
        self._empty_group_object: Any = None
        self._pipeline_layout: Any = None
        # The indexed raster (``vs_*_indexed`` + ``fs_indexed`` in ``arp_mesh_indexed.wgsl``) and
        # what it needs that the shipped form does not: a second module compiled with the
        # enable directive, a second pipeline layout whose group 0 lets the fragment read
        # the draw record, the pipelines keyed apart from ``_pipelines`` so
        # ``stats()["pipelines"]`` keeps counting the shipped three, and the answer to
        # whether this device may use any of it.
        self._indexed_module: Any = None
        self._indexed_pipelines: Dict[Any, Any] = {}
        self._indexed_pipeline_layout: Any = None
        self._indexed_layout0: Any = None
        self._indexed_group0: Any = None
        self._primitive_index: Optional[bool] = None
        # The grouped submission: the placement list the instance entry points read, the
        # scratch lane that says where each group starts in it, and the grouping itself.
        # ``_placements`` is the ``((key, rows), ...)`` tuple for the draw set this stage's
        # buffers were built for, ``_lane_base`` is the row-lane count that the GROUP lanes are
        # appended after in the same buffer, and the two payloads memo the two writes so a
        # frame whose cull did not change re-names nothing. A device without
        # ``primitive-index`` never gets here; a device that has it and cannot build the
        # placement list keeps the shipped non indexed raster.
        self._instance_buffer: Any = None
        self._placements: Any = None
        self._lane_base = 0
        self._instance_payload: Optional[bytes] = None
        self._lane_payload: Optional[bytes] = None
        # The sub texel cell form: the cull dispatches, the one indirect draw they feed, and the
        # per draw set bookkeeping that ties them to this table. ``_cell_entries`` is the
        # ``ArpCellRow`` list (row, boxes, first box, block) -- one record per CULL_BLOCK box
        # block of an offered row -- ``_cell_row_set`` is the row numbers the other two rasters
        # must NOT draw, ``_cell_row_count`` is how many distinct rows that is, and
        # ``_cell_grid`` is the 1D dispatch (table records, 1). ``_cells_off`` latches the
        # whole form out, the way ``_primitive_index = False`` latches the indexed one out, when
        # a build is refused; a device that has never been asked is the ``_cell_pipelines``
        # being empty with that flag still false.
        self._cull_module: Any = None
        self._cell_module: Any = None
        self._cull_layout: Any = None
        self._cull_pipeline_layout: Any = None
        self._cull_pipeline: Any = None
        self._scan_layout: Any = None
        self._scan_pipeline_layout: Any = None
        self._bases_pipeline: Any = None
        self._compact_pipeline: Any = None
        self._cell_layout0: Any = None
        self._cell_pipeline_layout: Any = None
        self._cell_pipeline: Any = None
        self._cell_pipelines: Dict[Any, Any] = {}
        self._cells_off = False
        self._cell_args_buffer: Any = None
        self._cell_list_buffer: Any = None
        self._cell_rows_buffer: Any = None
        self._cell_counts_buffer: Any = None
        self._cell_bases_buffer: Any = None
        self._cell_scratch_buffer: Any = None
        self._cell_group0: Any = None
        self._cull_group: Any = None
        self._scan_group: Any = None
        self._cell_entries: Tuple[Any, ...] = ()
        self._cell_row_set: Any = frozenset()
        self._cell_row_count: int = 0
        self._cell_grid: Tuple[int, int] = (0, 0)
        # task-arp6b's per draw set loop plan (``_vis_plan``) is NOT landed here: the
        # grouping form below already memoises the per frame products into
        # ``_placements``/``_instance_payload``/``_lane_payload``, and stacking the plan
        # on those memos would double-key the same content revision for a walk the
        # grouped form does not perform per frame any more. The plan cache stays a drop
        # candidate pending the post-merge CPU re-measure; if it re-lands its key must
        # name the form (merged/cell/non-indexed), not only the set.
        # dev5d's adaptive skip: the latched skip decision and the last extent the decision
        # was made from, both per stage and documented at CELL_SKIP_EXTENT_HIGH above.
        self._cell_skip = False
        self._cell_skip_extent: Optional[float] = None

    # ------------------------------------------------------------------ interface
    def ensure(self, ctx: Any) -> None:
        if self._dead:
            return
        started = time.perf_counter()
        try:
            self._ensure(ctx)
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self._spent("ensure", time.perf_counter() - started)

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        if self._dead:
            return
        started = time.perf_counter()
        try:
            # Re-ensuring is not redundant work: the draw set can be swapped between the
            # frame's ``ensure`` and its ``encode`` (dev6 rebuilds it on a geometry edit),
            # and the scratch array whose lanes the dynamic offsets index belongs to the
            # set. ``_ensure`` returns without touching the device when the key matches.
            self._ensure(ctx)
            self._encode(encoder, ctx, targets)
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self._spent("encode", time.perf_counter() - started)

    # ------------------------------------------------------------------ internals
    def _drop_set(self) -> None:
        """The shipped drop, plus the indexed group and the placement list it names.

        The indexed pipelines and their layout are device objects and stay; the bind
        group does not, so it goes in the set bucket with ``_g0``. The placement memo goes
        with it because the buffers the group binds are in that bucket too: a cached payload
        that outlived its buffer would skip the write that fills the new one. The cell
        form's buffers and groups are the same kind of object -- sized from one draw set's
        box count, bound by one draw set's groups -- and the attributes have to forget them
        in the same breath ``_set_objects`` releases them, because ``_block_buffer`` reuses
        a cached buffer on a size match and a size match against a destroyed buffer is
        exactly the reuse that turns into a device error on the frame after a set switch.
        """
        _RasterStage._drop_set(self)
        self._indexed_group0 = None
        self._instance_buffer = None
        self._placements = None
        self._lane_base = 0
        self._instance_payload = None
        self._lane_payload = None
        # The cell form's groups and buffers name this set's merged streams and this set's
        # box count, so they go in the set bucket with ``_g0`` -- and the attributes have to
        # forget them in the same breath ``_set_objects`` releases them, because
        # ``_block_buffer`` reuses a cached buffer on a size match and a size match against a
        # destroyed buffer is exactly the reuse that turns into a device error on the frame
        # after a set switch. The row table goes too because it is derived from the record
        # list: a memo of the old table would size the new buffers and hand the dispatch a
        # row number that now names a different geometry.
        self._cell_group0 = None
        self._cull_group = None
        self._scan_group = None
        self._cell_args_buffer = None
        self._cell_list_buffer = None
        self._cell_rows_buffer = None
        self._cell_counts_buffer = None
        self._cell_bases_buffer = None
        self._cell_scratch_buffer = None
        self._cell_entries = ()
        self._cell_row_set = frozenset()
        self._cell_row_count = 0
        self._cell_grid = (0, 0)

    def _wants_primitive_index(self) -> bool:
        """Whether this device may read ``@builtin(primitive_index)`` at all.

        Asked once and remembered, because the answer belongs to the device and not to
        the frame. A device object that carries no ``features`` -- the recorder stubs of
        ``tests/test_advrender_visibility.py`` -- answers no, which is the right answer
        for them: they exist to read the descriptors of the shipped form.
        """
        if self._primitive_index is None:
            try:
                names = {str(f) for f in (getattr(self._device, "features", None) or ())}
            except Exception:
                names = set()
            self._primitive_index = PRIMITIVE_INDEX_FEATURE in names
            if self._primitive_index:
                self._counters["primitive_index"] = 1
        return bool(self._primitive_index)

    def _indexed_source(self) -> str:
        """``arp_mesh_indexed.wgsl`` with the enable directive in front of the module.

        ``loader.read_arp_source`` assembles ``arp_abi.wgsl`` + ``arp_mesh_indexed.wgsl``,
        and an ``enable`` directive has to precede every item, so it goes on the assembled
        text here rather than into the file, where the prefix would push it second. It
        cannot go in ``arp_mesh.wgsl`` at all: that file compiles the SHIPPED non-indexed
        entry points too, without the feature, and a module carrying either the builtin or
        its directive is refused outright by a device that has not requested
        ``primitive-index``. The shared device does request it now -- it is in
        ``device.PREFERRED_FEATURES`` -- and ``_wants_primitive_index`` is precisely the check
        on whether the adapter granted it, since it reads ``device.features``. The ask is a wish
        and not a demand, so a caller that forced its own door (a named backend, a power
        preference, an explicit ``required_features``) still builds a device that never asked,
        and an adapter without the feature has nothing to grant anyone.
        """
        return PRIMITIVE_INDEX_ENABLE + _loader().read_arp_source(
            self.INDEXED_SHADER, self.INDEXED_INCLUDES)

    def _ensure_indexed(self) -> None:
        """Build the ``draw_indexed`` variants, or quietly stop asking for them.

        A device that advertises ``primitive-index`` is expected to compile the
        directive, but a driver that changed its mind should not take the whole ARP frame
        down: a refusal here downgrades this stage to the shipped non-indexed form and
        records it in the notes, instead of latching the stage dead.
        """
        if self._indexed_pipelines or not self._wants_primitive_index():
            return
        try:
            self._indexed_module = self._track(self._device.create_shader_module(
                label="atree-arp-%s" % self.INDEXED_SHADER[4:],
                code=self._indexed_source()))
        except Exception as exc:
            self._disable_indexed(exc)
            return
        module = self._indexed_module
        for voxel in (False, True):
            for two_sided in (False, True):
                cull_mode = self._cull_mode(voxel, two_sided)
                key = (voxel, cull_mode)
                if key in self._indexed_pipelines:
                    continue
                try:
                    self._indexed_pipelines[key] = self._track(
                        self._device.create_render_pipeline(
                            label="arp-visibility-indexed-%s-%s" % (
                                "voxel" if voxel else "mesh", cull_mode),
                            layout=self._indexed_pipeline_layout,
                            vertex={
                                "module": module,
                                "entry_point": ("vs_voxel_indexed" if voxel
                                                else "vs_mesh_indexed"),
                                # The merged stream IS the vertex buffer now: the record
                                # reaches the stage as an attribute and ``arp_indices`` is
                                # read by nothing in this pipeline.
                                "buffers": [dict(INDEXED_VERTEX_STATE)],
                            },
                            fragment={
                                "module": module,
                                "entry_point": "fs_indexed",
                                "targets": [{"format": VISIBILITY_FORMAT}],
                            },
                            primitive={
                                "topology": wgpu.PrimitiveTopology.triangle_list,
                                "front_face": wgpu.FrontFace.ccw,
                                "cull_mode": cull_mode,
                            },
                            depth_stencil={
                                "format": DEPTH_FORMAT,
                                "depth_write_enabled": True,
                                "depth_compare": wgpu.CompareFunction.less,
                            },
                            multisample={"count": 1, "mask": 0xFFFFFFFF,
                                         "alpha_to_coverage_enabled": False}))
                except Exception as exc:
                    for held in self._indexed_pipelines.values():
                        _release(held)
                    self._indexed_pipelines.clear()
                    self._disable_indexed(exc)
                    return
        self._counters["indexed_pipelines"] = len(self._indexed_pipelines)

    def _disable_indexed(self, exc: BaseException) -> None:
        """Fall back to the shipped raster and say why, without failing the stage."""
        self._primitive_index = False
        self._counters.pop("primitive_index", None)
        self._counters.pop("indexed_pipelines", None)
        # The grouping is part of what is being given up: the group lanes live in a region of
        # the scratch array that only the indexed entry points are told how to read.
        self._placements = None
        self._instance_payload = None
        self._lane_payload = None
        self._note("indexed visibility disabled, non indexed draw kept: %s"
                   % _one_line(exc))

    def _bind_merged(self, render_pass: Any, draws: Any) -> bool:
        """Bind the merged streams for the indexed variants; ``False`` when they are off.

        One pair of calls for the whole pass, which is the reason the ranges are offsets:
        the same shape ``shadow.py``'s caster paint uses on the same two buffers. The third
        thing the indexed entry points need is the placement list: ``vs_*_indexed`` looks a
        row up in ``arp_instances`` before it can look anything up in ``arp_draws``, so a
        frame that grouped to nothing has nothing for them to draw.
        """
        if not self._indexed_pipelines:
            return False
        if self._placements is not None and not self._placements:
            # Grouped already, and the answer is that nothing in this table can be drawn: an
            # empty table, or one whose rows all own no triangles. Not a degradation to report
            # -- the shipped loop draws exactly as little of it, and it is that loop which
            # notes the empty rows. ``None`` is the other case: no grouping was ever built, so
            # the guard below has something to say about it.
            return False
        vertex = getattr(draws, "vertex_buffer", None)
        index = getattr(draws, "index_buffer", None)
        if (vertex is None or index is None or self._indexed_group0 is None
                or self._instance_buffer is None):
            self._note("indexed visibility skipped for this frame: the draw set carries "
                       "no merged vertex and index buffer to bind, or no placement list "
                       "to group with")
            return False
        render_pass.set_vertex_buffer(0, vertex, 0, 0)
        render_pass.set_index_buffer(index, str(wgpu.IndexFormat.uint32), 0, 0)
        return True

    @staticmethod
    def _cull_mode(voxel: bool, two_sided: bool) -> Any:
        """Which faces of one visibility draw the rasterizer is allowed to skip.

        One place, because this is ``renderer.ViewerRenderer._cull_mode`` restricted to the
        two kinds this pass draws, and it has to stay that restriction: the id and depth
        planes written here are the surface the shading pass resolves and the shipped
        forward path resolves on its own, and a face one path draws while the other culls it
        is a depth winner the two frames disagree about.
        ``tests/test_advrender_visibility.py`` asserts this table against that callable
        row for row rather than against a copy of it written down twice.

        For a mesh row ``two_sided`` is the whole answer, exactly as in the shipped
        pipeline. A leaf card is a sheet, the back of the sheet is on screen, and a single
        sided sheet that kept its back faces would win its own depth test and be its own
        occluder.

        For a voxel row it is not, and the sheet argument does not travel. ``sources.py``
        stages a voxel representation as the CPU expanded box the shipped triangle path
        already draws -- twelve triangles wound counter clockwise seen from outside,
        ``voxel._BOX_TRIANGLES`` -- and ``vs_voxel`` in ``arp_mesh.wgsl`` is ``vs_mesh``
        unchanged, so what this pass rasterises is that box and not the surface the material
        flag was set for. A box is solid: seen from anywhere outside it at most three of the
        six faces are nearer than the rest, and with ``depth_compare: less`` and a depth
        write the far three lose the test they already sit behind, so they cannot be their
        own occluder and cannot reach a texel. Honouring ``two_sided`` there draws the inside
        of every box instead. The reference asset's leaf material is literally named
        ``TwoSided_Material`` (docs/CONTRACT.md 10.61) and 146 of asset D's 292 voxel-arm
        records carry that bit, so taking the flag at its word there puts 12,780,690 hidden
        box faces -- half of the 25,561,380 triangles those rows hold, out of an arm total of
        28,038,708 -- in front of the rasteriser for no texel the depth test had not already
        lost.

        The case this rule cannot see is the case the shipped rule names as well: a mirrored
        instance flips every counter clockwise face clockwise and the culled half becomes the
        visible one. No shipped bake makes one -- measured over the 146 instances of asset D's
        leaf arm, every ``_Draw.model`` has a determinant between 0.79 and 1.10 -- and a file
        that did would show it as a box drawn from the inside, not a silently wrong texel
        count. ``ViewerRenderer._voxel_cull_back`` is the shipped escape hatch for that
        pairing test; ARP has no compute voxel backend to pair against, so it needs none.
        """
        if voxel:
            return wgpu.CullMode.back
        return wgpu.CullMode.none if two_sided else wgpu.CullMode.back

    @staticmethod
    def _off_screen(draws: Any, index: int, ctx: Any) -> bool:
        """Whether one row's projected box covers no texel, as dev2's rect table answers it.

        ``ArpDrawSet.screen_rect(index, ctx)`` is the same call the shading pass scissors with
        (``ArpShadeStage._rect``), on the same eight world corners of the same record, through
        the same ``arp_texel`` arithmetic, and it is memoised for the frame. Three answers: a
        rect with area, a rect with none, and ``None`` for the cases it cannot name -- a draw
        with no usable world box, a box wholly behind the eye, a box straddling the eye plane,
        an unreadable camera, no viewport size. Only the middle one is a cull here: ``None`` is
        no opinion, and a visibility pass that acts on no opinion can drop a node the picture
        needed. The rect is built with ``floor`` on the left and top and ``ceil`` on the right
        and bottom, so an answer of zero width or zero height cannot be a row that covers a
        texel and does not say so.
        """
        screen_rect = getattr(draws, "screen_rect", None)
        if screen_rect is None:
            return False
        try:
            rect = screen_rect(index, ctx)
        except Exception:
            return False
        if rect is None:
            return False
        return int(rect[2]) <= 0 or int(rect[3]) <= 0

    # ------------------------------------------------------- the sub texel cell form
    @staticmethod
    def _cells_enabled(ctx: Any) -> bool:
        """Whether the box cull is asked for, which is ``vis.cells`` and nothing else.

        A host side switch rather than a parameter lane, and that is the point: a pass that had
        to read the flag out of the block to decide whether to run is a pass that had to be
        built to run it, so the off frame would still pay for the dispatch. ``params.ARP_GATES``
        ties the key to ``enable``, and the answer travels in the set identity so that flipping
        it rebuilds the buffers it sizes instead of leaving a stale row table bound.
        """
        return bool(_RasterStage._state(ctx).get("vis.cells", True))

    @classmethod
    def _cell_range(cls, record: Any) -> Tuple[int, int]:
        """``(boxes, first_box)`` for a row whose range is a run of whole boxes.

        ``(0, 0)`` means the row keeps whichever raster already draws it, and three things have
        to hold before a row is offered, because both new files index with the numbers this
        returns:

        * ``ARP_FLAG_VOXEL``. A mesh payload shares its corner records between triangles however
          its builder chose to, so ``cell * 8`` names nothing for it and the cull would be
          guessing at geometry it cannot see. Mesh rows therefore keep the grouped indexed draw
          either way, which is what makes ``vis.cells`` a no-op on the mesh arm instead of a
          risk on it. The flag is the same read ``_variant`` makes, so an offered row is a row
          whose pipeline this class would already have picked for it -- ``back`` culling included.
        * ``index_count % 36 == 0``, so the range ends on a box. A trailing partial box would be
          walked by a thread whose remaining index slots belong to the next box's records.
        * ``first_index % 36 == 0``, so the range also STARTS on a box. ``cell`` is counted from
          ``index_base`` in the merged list, and the corner lookup is
          ``vertex_base + (first_box + cell) * 8`` in the payload; a row that began mid box would
          read a neighbour's corners and be culled on a lie about where it is.

        ``voxel.voxel_boxes`` numbers a payload's units from 0 with 36 slots apiece and
        ``sources.py`` copies a whole payload's index list, so both divisibilities hold for
        every voxel row of a shipped bake. They are checked rather than assumed, and the check
        costs one modulo per row per draw set build.
        """
        count = int(getattr(record, "index_count", 0) or 0)
        first = int(getattr(record, "first_index", 0) or 0)
        if count <= 0 or count % CELL_INDICES or first % CELL_INDICES:
            return (0, 0)
        if not int(getattr(record, "flags", 0) or 0) & ARP_FLAG_VOXEL:
            return (0, 0)
        return (count // CELL_INDICES, first // CELL_INDICES)

    def _cell_offer(self, records: Sequence[Any]) -> Tuple[Any, ...]:
        """The ``ArpCellRow`` table for one draw set: structural questions only.

        dev5d: a row is offered once per ``CULL_BLOCK`` box block it holds, and every record
        names the row, the row's whole box range, the box the range starts at and WHICH block
        of that row this record is. The first cut offered one record per row and launched a
        ``(rows, blocks of the longest row)`` grid, so the reference frame launched 105,120
        workgroups of which about 36,500 named boxes that exist -- the other two thirds were
        records for blocks of padding, whose threads read the count, returned, and whose
        counts, bases and scratch slots were sized, dispatched and scanned anyway. The per
        block table is pad free: the dispatch grid is 1D and IS the table, one workgroup per
        block that owns boxes, and the waste is the tail of one block per row and nothing
        else. ``cell`` is ``block * CULL_BLOCK + lane`` and the guard ``cell >= cells`` keeps
        only that tail.

        Nothing here touches the device, which is what lets ``_build_resources`` ask it before
        it compiles the form: a mesh only table, or a scaffold whose rows are six slots long,
        gets no compute pipeline and no note, because there was never a box for one to walk.
        """
        offered = []
        for index, record in enumerate(records):
            boxes, first_box = self._cell_range(record)
            if boxes:
                offered.append((index, boxes, first_box))
        if not offered:
            return ()
        boxes = sum(int(entry[1]) for entry in offered)
        if boxes * CELL_RECORD_BYTES > CELL_CAPACITY_BYTES:
            self._counters["cell_capacity_refused"] = boxes
            self._note(
                "sub texel cell cull skipped for this draw set: %d boxes need %d bytes of "
                "instance list, over the %d byte ceiling, so the grouped indexed raster keeps "
                "these rows" % (boxes, boxes * CELL_RECORD_BYTES, CELL_CAPACITY_BYTES))
            return ()
        blocks = sum((int(entry[1]) + CULL_BLOCK - 1) // CULL_BLOCK for entry in offered)
        if blocks > CELL_WORKGROUP_LIMIT:
            self._counters["cell_grid_refused"] = blocks
            self._note(
                "sub texel cell cull skipped for this draw set: %d box blocks are over the %d "
                "per dimension compute limit, so the grouped indexed raster keeps these rows"
                % (blocks, CELL_WORKGROUP_LIMIT))
            return ()
        self._cell_grid = (blocks, 1)
        # The first three lanes repeat the row's range on every record of the row (the
        # dispatch reads them per record and the packing stays positional four u32), and the
        # fourth is the block ordinal within the row -- the number that makes ``cell`` name
        # the boxes this record owns and no other record walks.
        table = []
        for index, row_boxes, first_box in offered:
            for block in range((int(row_boxes) + CULL_BLOCK - 1) // CULL_BLOCK):
                table.append((index, row_boxes, first_box, block))
        return tuple(table)

    def _ensure_cells(self) -> None:
        """Compile the cull dispatches and the cell raster, or quietly stop asking for either.

        Three compute pipelines and one render pipeline, where the shipped form needed four and
        the indexed form three. The per instance variety that forced those variants to be split
        by cull mode and payload is carried in the instance list here, and an offered row is a
        voxel row, so ``_cull_mode`` answers ``back`` for all of them and this is one descriptor.
        The three dispatches are the deterministic compaction of ``arp_vis_cull.wgsl``'s header:
        the corner test and its per block staging, the exclusive prefix that turns the per block
        counts into bases, and the gather that packs the staged boxes into the list the draw
        reads. No atomic anywhere, so the packed list is a function of the table order and of
        nothing the scheduler chooses. A refusal downgrades the stage to the two rasters that
        were here before, exactly like ``_disable_indexed``: the box cull is a saving and not a
        requirement.
        """
        if self._cell_pipelines or self._cells_off or self._layout_pair is None:
            return
        layout3 = self._layout_pair[3]
        loader = _loader()
        try:
            self._cull_module = loader.module_for(
                self._device, self.CULL_SHADER, self.CULL_INCLUDES)
            self._cell_module = loader.module_for(
                self._device, self.CELL_SHADER, self.CELL_INCLUDES)
        except Exception as exc:
            self._disable_cells(exc)
            return
        try:
            storage = wgpu.BufferBindingType.read_only_storage
            rw = wgpu.BufferBindingType.storage
            cull_layout = self._track(self._device.create_bind_group_layout(
                label="arp-visibility-cull",
                entries=[
                    _buffer_entry(0, _CS, CAMERA_BYTES),
                    _buffer_entry(1, _CS, None, storage),
                    _buffer_entry(2, _CS, None, storage),
                    _buffer_entry(3, _CS, None, storage),
                    _buffer_entry(4, _CS, None, storage),
                    # One plain u32 survivor count per block, written by the cull dispatch's
                    # lane 0 and read by the bases and gather dispatches. Plain, not atomic:
                    # each block writes its own slot and nothing else touches it.
                    _buffer_entry(5, _CS, 4, rw),
                    # The per block staging: one vec2<u32>(row, cell) slot per lane of every
                    # block, packed by the in-block rank. The gather dispatch reads it back at
                    # the same slot, so the staging is a private scratch and not the draw list.
                    _buffer_entry(6, _CS, 8, rw),
                ]))
            self._cull_layout = cull_layout
            # Group 0 is the shipped renderer's and is read by nothing here, and a pipeline
            # layout names every group up to the highest one its modules use.
            self._cull_pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-visibility-cull-pipeline",
                bind_group_layouts=[self._empty_layout(), cull_layout]))
            self._cull_pipeline = self._track(self._device.create_compute_pipeline(
                label="arp-visibility-cull-dispatch",
                layout=self._cull_pipeline_layout,
                compute={"module": self._cull_module, "entry_point": "cs_cell_cull"}))
            # Group 0 of the scan and gather dispatches: the counts they both read, the bases
            # the scan writes and the gather reads, the staging the cull filled, the draw
            # arguments whose instance count lane the scan computes, the row table both gather
            # workgroups walk, and the packed list the gather fills. One layout, two pipelines.
            scan_layout = self._track(self._device.create_bind_group_layout(
                label="arp-visibility-cell-scan",
                entries=[
                    _buffer_entry(0, _CS, 4, storage),
                    _buffer_entry(1, _CS, 4, rw),
                    _buffer_entry(2, _CS, 8, rw),
                    # The four draw_indirect arguments, written by the scan dispatch, read by
                    # nothing here: the indirect draw reads the buffer itself.
                    _buffer_entry(3, _CS, CELL_ARGS_BYTES, rw),
                    _buffer_entry(4, _CS, CELL_ROW_BYTES, storage),
                    # The packed list, written and never read here: the cell raster's own
                    # binding reads it in the render pass that follows.
                    _buffer_entry(5, _CS, CELL_RECORD_BYTES, rw),
                ]))
            self._scan_layout = scan_layout
            self._scan_pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-visibility-cell-scan-pipeline",
                bind_group_layouts=[scan_layout]))
            self._bases_pipeline = self._track(self._device.create_compute_pipeline(
                label="arp-visibility-cull-bases",
                layout=self._scan_pipeline_layout,
                compute={"module": self._cull_module, "entry_point": "cs_cell_bases"}))
            self._compact_pipeline = self._track(self._device.create_compute_pipeline(
                label="arp-visibility-cull-compact",
                layout=self._scan_pipeline_layout,
                compute={"module": self._cull_module, "entry_point": "cs_cell_compact"}))
            layout0 = self._track(self._device.create_bind_group_layout(
                label="arp-visibility-g0-cells",
                entries=[
                    _buffer_entry(0, _VS, CAMERA_BYTES),
                    _buffer_entry(4, _VS, None, storage),
                    _buffer_entry(7, _VS, None, storage),
                ]))
            self._cell_layout0 = layout0
            self._cell_pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-visibility-pipeline-cells",
                # Groups 1 and 2 name the real frame and material layouts although this
                # module reads neither: a bind group is validated against the pipeline
                # that draws with it even where the shader is silent, and the pass binds
                # the frame and the neutral material ONCE for all three raster forms.
                bind_group_layouts=[layout0, self._layout_pair[1],
                                    self._layout_pair[2], layout3]))
            self._cell_pipeline = self._track(self._device.create_render_pipeline(
                label="arp-visibility-cells",
                layout=self._cell_pipeline_layout,
                vertex={
                    "module": self._cell_module,
                    "entry_point": "vs_cell_box",
                    # No vertex buffer, as in the other two forms: the box template is walked by
                    # ``vertex_index`` and the corner records come out of ``arp_vertices``.
                    "buffers": [],
                },
                fragment={
                    "module": self._cell_module,
                    "entry_point": "fs_cell",
                    "targets": [{"format": VISIBILITY_FORMAT}],
                },
                primitive={
                    "topology": wgpu.PrimitiveTopology.triangle_list,
                    "front_face": wgpu.FrontFace.ccw,
                    "cull_mode": wgpu.CullMode.back,
                },
                depth_stencil={
                    "format": DEPTH_FORMAT,
                    "depth_write_enabled": True,
                    "depth_compare": wgpu.CompareFunction.less,
                },
                # SPEC 5.2: ARP is single sample, always. The cull's sample-centre test is
                # written for one sample per texel and this line is what makes it true.
                multisample={"count": 1, "mask": 0xFFFFFFFF,
                             "alpha_to_coverage_enabled": False}))
        except Exception as exc:
            self._disable_cells(exc)
            return
        self._cell_pipelines["cells"] = self._cell_pipeline
        self._counters["cell_pipelines"] = len(self._cell_pipelines)
        self._counters["cell_compute_pipelines"] = 3

    def _disable_cells(self, exc: BaseException) -> None:
        """Give up on the box cull and say so, without failing the stage.

        The latch is for the life of the stage, like ``_disable_indexed``'s answer to
        ``_wants_primitive_index``: a driver that refused the descriptor once is asked again
        only by a ``dispose``, not by every frame.
        """
        self._cells_off = True
        self._cell_entries = ()
        self._cell_row_set = frozenset()
        self._cell_row_count = 0
        self._cell_grid = (0, 0)
        self._scan_group = None
        for name in ("cell_pipelines", "cell_compute_pipelines", "cell_dispatches"):
            self._counters.pop(name, None)
        self._note("sub texel cell cull disabled, indexed raster kept: %s" % _one_line(exc))

    def _build_cells(self, buffers: Dict[str, Any], entries: Tuple[Any, ...]) -> None:
        """The instance list, the row table, the cull scratch, and the bind groups that reach them.

        The list and the scratch are sized for the worst case -- every box surviving -- so no
        dispatch can write past the list it was handed and a capacity surprise is impossible by
        construction rather than by a count the host cannot see. The ``INDIRECT`` usage is what
        lets the draw read its arguments from the 16 byte block the scan dispatch computes.

        The arguments and the list are TWO buffers, and that is an alignment answer, not a
        taste: a storage binding whose resource carries an offset has to respect the device's
        ``min_storage_buffer_offset_alignment`` (measured, 32 bytes on this card), and the list
        would start 16 bytes into a shared buffer. Two whole-buffer bindings carry no offset,
        so no device limit has a say. The first cut bound one buffer with the list at byte 16
        and the card refused the bind group outright; an earlier cut bound one buffer with the
        list at byte 0 and the argument block aliased into ``arp_cells[0]`` -- row 36 of the
        table read as corner records, the real last survivor off the end of what is drawn, and
        1,297 texels of the reference frame gone while every counter said all five staged
        boxes were submitted. Whole buffer, own binding: the aliasing is not possible and the
        offset is not a number the host has to get right.

        The argument block is written ONCE here and never again: lanes 0, 2 and 3 (a box's 36
        vertex slots, first vertex 0, first instance 0) belong to the draw set and never change
        under a set the bind group was built for, and lane 1 -- the instance count -- is reset on
        the GPU by ``_encode_cull``'s clear and computed by the bases dispatch. A per frame CPU
        write of that 16 byte block would race the still in flight frame whose bases dispatch is
        writing the same lane, and a lost reset does not fail, it draws stale boxes forever.
        """
        if not entries:
            return
        # The list is sized for every box the table offers. The table is per BLOCK now, so a
        # row's box count rides on every record of that row and a flat sum would multiply it
        # by the row's block count; one entry per distinct row is the honest count, and the
        # records of a row all carry the same range by construction.
        row_boxes: Dict[int, int] = {}
        for entry in entries:
            row_boxes[int(entry[0])] = int(entry[1])
        boxes = sum(row_boxes.values())
        # COPY_SRC is on this buffer so the survivor count is READABLE, not because the frame
        # reads it: lane 1 is the number the draw submits, and a header or a report that quotes
        # it without being able to copy it out is a quote nobody can check -- which is exactly
        # how the first cut's 196,479 stayed unverified for two rounds. The frame loop itself
        # still never maps it; the readback is a debug/probe move.
        usages = (int(wgpu.BufferUsage.STORAGE) | int(wgpu.BufferUsage.INDIRECT)
                  | int(wgpu.BufferUsage.COPY_SRC))
        args = self._block_buffer("_cell_args_buffer", "arp-visibility-cell-args",
                                  CELL_ARGS_BYTES, usages)
        boxes_buf = self._block_buffer("_cell_list_buffer", "arp-visibility-cell-list",
                                       CELL_RECORD_BYTES * boxes, int(wgpu.BufferUsage.STORAGE))
        rows = self._block_buffer("_cell_rows_buffer", "arp-visibility-cell-rows",
                                  CELL_ROW_BYTES * len(entries),
                                  int(wgpu.BufferUsage.STORAGE))
        blocks = self._cell_grid[0] * self._cell_grid[1]
        counts = self._block_buffer("_cell_counts_buffer", "arp-visibility-cell-counts",
                                    4 * blocks, int(wgpu.BufferUsage.STORAGE))
        bases = self._block_buffer("_cell_bases_buffer", "arp-visibility-cell-bases",
                                   4 * blocks, int(wgpu.BufferUsage.STORAGE))
        scratch = self._block_buffer("_cell_scratch_buffer", "arp-visibility-cell-scratch",
                                     CULL_BLOCK * CELL_RECORD_BYTES * blocks,
                                     int(wgpu.BufferUsage.STORAGE))
        self._write(rows, _cell_row_payload(entries))
        self._write(args, struct.pack("<4I", CELL_INDICES, 0, 0, 0))
        self._cell_group0 = self._track_set(self._device.create_bind_group(
            label="arp-visibility-g0-cells-group",
            layout=self._cell_layout0,
            entries=[
                {"binding": 0, "resource": self._camera_buffer},
                {"binding": 4, "resource": buffers["table_buffer"]},
                # The list, bound WHOLE: the buffer is the list and nothing else, so the
                # shader's ``arp_cells[0]`` is the first survivor and not a lane of a
                # neighbouring block (see the docstring for the aliasing this replaces).
                {"binding": 7, "resource": boxes_buf},
            ],
        ))
        self._cull_group = self._track_set(self._device.create_bind_group(
            label="arp-visibility-cull-group",
            layout=self._cull_layout,
            entries=[
                {"binding": 0, "resource": self._camera_buffer},
                {"binding": 1, "resource": rows},
                {"binding": 2, "resource": buffers["table_buffer"]},
                {"binding": 3, "resource": buffers["params_buffer"]},
                {"binding": 4, "resource": buffers["vertex_buffer"]},
                {"binding": 5, "resource": counts},
                {"binding": 6, "resource": scratch},
            ],
        ))
        self._scan_group = self._track_set(self._device.create_bind_group(
            label="arp-visibility-cell-scan-group",
            layout=self._scan_layout,
            entries=[
                {"binding": 0, "resource": counts},
                {"binding": 1, "resource": bases},
                {"binding": 2, "resource": scratch},
                {"binding": 3, "resource": args},
                {"binding": 4, "resource": rows},
                {"binding": 5, "resource": boxes_buf},
            ],
        ))
        self._cell_entries = entries
        self._cell_row_set = frozenset(int(entry[0]) for entry in entries)
        # dev5d: ``cell_rows`` keeps its meaning across the per block table -- the count of
        # ``arp_draws`` rows the cull took over -- while ``cell_blocks`` is the table's own
        # length, one record per real block, which is now also the dispatch grid's size.
        self._cell_row_count = len(row_boxes)
        self._counters["cell_rows"] = self._cell_row_count
        self._counters["cell_boxes"] = boxes
        self._counters["cell_blocks"] = len(entries)
        self._counters["cell_args_bytes"] = args.size
        self._counters["cell_list_bytes"] = boxes_buf.size
        self._counters["cell_rows_bytes"] = rows.size
        self._counters["cell_scratch_bytes"] = scratch.size

    def _decide_cell_skip(self, draws: Any, records: Sequence[Any], ctx: Any,
                          width: int, height: int) -> None:
        """dev5d's adaptive skip: whether this frame runs the corner test at all.

        The estimate is the framing extent of the rows the cell table owns -- the union of
        their screen rects (the same memoised ``screen_rect`` the scissor and the off screen
        cull read), its longer side over the shorter viewport side, the number
        ``PictureHarness.fit_subject`` fits and reports. That is a CPU answer the frame's own
        camera already paid for: the rects are memoised per camera revision, so a steady
        camera costs a dict lookup per row and a moving one costs the projection the other
        per row culls were doing anyway. The policy and its measured justification are
        documented at ``CELL_SKIP_EXTENT_HIGH``; in brief, the cull pays while the subject is
        small on screen and loses once the canopy fills it, the two thresholds sit in the
        measured gap between those regimes, and the hysteresis gap between them is what keeps
        the decision from flip flopping frame to frame.

        Determinism: the decision is a pure function of the frame's geometry and of the
        latched decision -- the same framing always answers the same way, no timing history
        is read, and the latch only ever moves across the two documented lines. Failure mode:
        any row the rect table cannot name, or a viewport it cannot size, latches the decision
        back to RUNNING the cull -- the shipped default and the pixel-proven path. The extent
        is counted in ``cell_extent_milli`` (extent times 1000, summed over frames) and the
        skips in ``cell_skips``, so a report can quote both without a readback; the engage and
        release transitions are said out loud once each through ``_note``.
        """
        if not self._cell_entries or self._cell_args_buffer is None:
            self._cell_skip = False
            self._cell_skip_extent = None
            return
        rect_of = getattr(draws, "screen_rect", None)
        extent = None
        if rect_of is not None and width > 0 and height > 0:
            x0 = y0 = None
            x1 = y1 = None
            for row in sorted(self._cell_row_set):
                try:
                    rect = rect_of(row, ctx)
                except Exception:
                    rect = None
                if rect is None:
                    # No opinion for one row means the union is not known, and a policy that
                    # guessed from a partial union could skip a frame the cull would have
                    # paid for. Doubt resolves towards running the cull.
                    extent = None
                    break
                rx0, ry0, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
                if rw <= 0 or rh <= 0:
                    # A row with no area contributes nothing to the union, by the same rule
                    # ``_off_screen`` uses: an empty rect is a row that covers no texel.
                    continue
                if x0 is None:
                    x0, y0, x1, y1 = rx0, ry0, rx0 + rw, ry0 + rh
                else:
                    x0 = min(x0, rx0)
                    y0 = min(y0, ry0)
                    x1 = max(x1, rx0 + rw)
                    y1 = max(y1, ry0 + rh)
            else:
                if x0 is not None:
                    extent = max((x1 - x0) / float(width), (y1 - y0) / float(height))
        self._cell_skip_extent = extent
        self._counters["cell_extent_milli"] = (
            self._counters.get("cell_extent_milli", 0)
            + (int(round(extent * 1000)) if extent is not None else 0))
        if extent is None:
            if self._cell_skip:
                self._cell_skip = False
                self._note("sub texel cell cull resumed: the framing estimate is unavailable, "
                           "the corner test runs again")
            return
        was = self._cell_skip
        if was:
            if extent < CELL_SKIP_EXTENT_LOW:
                self._cell_skip = False
        else:
            if extent >= CELL_SKIP_EXTENT_HIGH:
                self._cell_skip = True
        if self._cell_skip != was:
            if self._cell_skip:
                self._note(
                    "sub texel cell cull skipped at framing extent %.3f (over the %.2f skip "
                    "line): the survivor list would cover most of the screen, the corner "
                    "test cannot pay its keep there, and the indexed loops draw these rows "
                    "until the extent falls under %.2f"
                    % (extent, CELL_SKIP_EXTENT_HIGH, CELL_SKIP_EXTENT_LOW))
            else:
                self._note(
                    "sub texel cell cull resumed at framing extent %.3f (under the %.2f "
                    "resume line): the subject is small on screen again and the corner test "
                    "pays for itself" % (extent, CELL_SKIP_EXTENT_LOW))

    def _encode_cull(self, encoder: Any) -> bool:
        """Dispatch the box cull ahead of the visibility pass; ``False`` when there is none.

        Three dispatches in one compute pass, in the order ``arp_vis_cull.wgsl``'s header
        states: the corner test that counts and stages each block's survivors, the one
        workgroup exclusive prefix that turns those counts into bases and the total into the
        instance count lane, and the gather that packs the staging into the list. Dispatches
        within one pass are ordered and their storage writes visible to the next dispatch, so
        the pass is all the synchronisation the chain needs; the pass itself is ordered before
        the render pass by where it is encoded, which is what makes the read of the list by
        ``arp_vis_cells`` safe without help from here. The first and third dispatches run over
        the 1D per block table -- dev5d's pad free grid, one workgroup per block that owns
        boxes -- and the middle one is a single workgroup whatever the table holds.

        The instance count lane is CLEARED here -- ``clear_buffer`` on bytes [4, 8) of the
        argument block, the only lane the GPU owns -- so a dispatch that never runs draws
        nothing rather than the previous frame's boxes, and then OVERWRITTEN by the bases
        dispatch with a value that is a function of this frame's counts alone. Clear plus
        overwrite is redundant and cheap, and it is what makes a dead pass fail the frame
        instead of silently resubmitting stale geometry.

        ``False`` also comes back when dev5d's adaptive skip latched on for this frame
        (``_decide_cell_skip``): nothing is encoded, no clear runs, and the table's rows
        return to the indexed loops. Skipping changes time and never pixels -- the cull only
        ever drops boxes that write nothing -- so the skip's risk budget is the OFF framing's
        millisecond cost, not a picture difference.
        """
        if not self._cell_entries or self._cell_args_buffer is None:
            return False
        if self._cell_skip:
            # dev5d's adaptive skip: the framing decision in ``_decide_cell_skip`` said the
            # corner test cannot pay for itself at this extent, so nothing is encoded this
            # frame and the rows the table owns go back to the indexed loops through the
            # empty ``cells`` set ``_draw_rows``/``_draw_groups`` read. No clear either: the
            # argument block's count lane is only read by the draw this frame is not making.
            self._counters["cell_skips"] = self._counters.get("cell_skips", 0) + 1
            return False
        started = time.perf_counter()
        try:
            # Bytes [4, 8) of the argument block: lane 1, the instance count, and only lane 1.
            # Both numbers are 4 because a u32 lane is 4 bytes and lane 1 starts at 4.
            encoder.clear_buffer(self._cell_args_buffer, 4, 4)
            compute = encoder.begin_compute_pass(label="arp_vis_cull")
            try:
                blocks_n = self._cell_grid[0]
                compute.set_pipeline(self._cull_pipeline)
                compute.set_bind_group(0, self._empty_group())
                compute.set_bind_group(1, self._cull_group)
                compute.dispatch_workgroups(blocks_n, 1, 1)
                compute.set_pipeline(self._bases_pipeline)
                compute.set_bind_group(0, self._scan_group)
                compute.dispatch_workgroups(1, 1, 1)
                compute.set_pipeline(self._compact_pipeline)
                compute.set_bind_group(0, self._scan_group)
                compute.dispatch_workgroups(blocks_n, 1, 1)
            finally:
                compute.end()
        except Exception as exc:
            raise self._fail(exc)
        finally:
            self._spent("cull", time.perf_counter() - started)
        # Count the dispatch CALLS, three per frame the cull runs -- cull, bases, gather --
        # so a liveness check that asks whether the cull executed can require this to move,
        # and a dispatch that was dropped on the floor somewhere between encode and submit
        # cannot hide behind a counter that only counted the frame it was encoded in.
        self._counters["cell_dispatches"] = self._counters.get("cell_dispatches", 0) + 3
        return True

    def _draw_cells(self, render_pass: Any) -> int:
        """The one indirect call that carries every box row of the arm.

        Returns the number of TABLE ROWS it covers, so the caller's ``draws`` counter says what
        the pass drew and not how many times it drew it. The surviving-box count -- the number
        this actually submits -- lives in the argument block on the GPU and is never read back:
        reading it would be a submit and wait per frame, and the count is not what the picture
        depends on.
        """
        render_pass.set_pipeline(self._cell_pipeline)
        render_pass.set_bind_group(0, self._cell_group0)
        render_pass.draw_indirect(self._cell_args_buffer, 0)
        self._counters["cell_calls"] = self._counters.get("cell_calls", 0) + 1
        # The distinct ``arp_draws`` rows the one call carries -- the per block table holds
        # one record per block of a row, and the count the caller publishes is rows, not
        # blocks.
        return self._cell_row_count

    # ------------------------------------------------------------- the placement grouping
    @classmethod
    def _placement_key(cls, record: Any) -> Tuple[Any, ...]:
        """What one grouped draw call needs every one of its instances to share.

        ``index_base`` and ``index_count`` because a ``draw_indexed`` carries one index range
        for the whole call, ``vertex_base`` because ``base_vertex`` is the same for all of them,
        ``prim_base`` because the group's scratch lane publishes it once and ``fs_instances``
        adds ``@builtin(primitive_index)`` to it, and ``_variant`` because the pipeline is bound
        once per call. ``ArpDraw.prim_base`` is ``index_base / 3u`` by ``sources.py``'s own rule,
        so the fourth component costs nothing as a key and buys the guarantee that a lane whose
        ``prim_base`` ever disagrees with its ``index_base`` cannot be batched with one that
        does not. A stand-in record that carries no ``prim_base`` at all is read by the same
        rule rather than as zero. The identity of the record's material bind group is the last
        component (dev8d): the alpha-margin rule reads the material library at group 2, which
        one call binds once, so rows that disagree about the material cannot share a call --
        they split into two groups over the same range, which costs one extra ``draw_indexed``
        and nothing else. ``id()`` is deliberately conservative: two rows borrowing the same
        shipped object group together, and two objects that point at equal bytes merely cost
        a call.
        """
        index_base = int(getattr(record, "index_base", 0) or 0)
        prim_base = getattr(record, "prim_base", None)
        return (index_base, int(getattr(record, "index_count", 0) or 0),
                int(getattr(record, "vertex_base", 0) or 0),
                index_base // 3 if prim_base is None else int(prim_base),
                cls._variant(record),
                id(getattr(record, "material_group", None)))

    @classmethod
    def _build_placements(cls, records: Sequence[Any]) -> Tuple[Any, ...]:
        """``((placement_key, (row, row, ...)), ...)`` for one draw set, in table order.

        Order of first appearance, so a frame that draws the table straight through draws each
        group at the position of its earliest row. Rows with no triangles -- the analytic ground
        plane -- are left out, because there is nothing to draw for them and a group of rows
        that own no range would issue a call that writes nothing.

        The rows are TABLE ROWS, not placement numbers or group offsets, and that is the whole
        point of the list: ``arp_instances`` carries them verbatim, ``vs_*_indexed`` looks its
        ``ArpDraw`` up with one, and so the id a texel holds names the same row of
        ``arp_draws`` the shading pass resolves that it named when that row owned its own draw
        call. ``tests/test_advrender_raster_perf.py`` pins the round trip.
        """
        groups: List[List[Any]] = []
        where: Dict[Tuple[Any, ...], int] = {}
        for index, record in enumerate(records):
            if int(getattr(record, "index_count", 0) or 0) <= 0:
                continue
            key = cls._placement_key(record)
            slot = where.get(key)
            if slot is None:
                slot = len(groups)
                where[key] = slot
                groups.append([key, []])
            groups[slot][1].append(index)
        return tuple((key, tuple(rows)) for key, rows in groups)

    def _culled_rows(self, draws: Any, ctx: Any, records: Sequence[Any]) -> List[bool]:
        """The frame's answer to "can this row reach a texel", asked once per row.

        ``_off_screen`` is the cull the owner authorised outright and the previous commit
        landed; this only asks it up front so the grouping can drop a whole group at once
        instead of one row at a time, which is the same decision made at the same granularity.
        """
        out = []
        for index in range(len(records)):
            out.append(bool(self._off_screen(draws, index, ctx)))
        return out

    @classmethod
    def _variant(cls, record: Any) -> Tuple[Any, Any]:
        """``_ensure``'s cache key for one draw record.

        Both inputs come out of ``ArpDraw.flags``, because that lane is the only place the
        record says either of them. ``ArpDrawRecord`` is sixteen uint32 lanes and no
        attribute of its own for sidedness or kind: ``sources.py`` folds the representation
        kind into ``ARP_FLAG_VOXEL`` and the material answer into ``ARP_FLAG_TWO_SIDED`` on
        the way in, and ``arp_abi.wgsl`` reads the same two bits back. Reading
        ``getattr(record, "voxel", False)`` and ``getattr(record, "two_sided", False)``
        instead answered ``(mesh, single)`` for every row of the reference asset -- measured
        on asset D's voxel arm: 292 records, 146 of them carrying both ``ARP_FLAG_VOXEL`` and
        ``ARP_FLAG_TWO_SIDED`` for 25,561,380 triangles and 146 the voxel bit alone for
        2,477,328, with one mesh pipeline bound for all of them -- so this pass bound
        ``vs_mesh`` for boxes, honoured no material's ``two_sided`` answer anywhere, and
        left the three other variants built and unreachable. The name was easy to reach for:
        ``renderer._Draw``, the record this table is staged FROM, does carry both attributes
        (``renderer.py:447-448``), and :func:`sources.build` is what folds them into the lane
        before handing the record over. ``arp_mesh.wgsl`` documents the other half of the
        contract in words -- "``ARP_FLAG_VOXEL`` on this record is what makes Python bind the
        other pipeline, not a difference in this code" (``arp_mesh.wgsl:107-108``) -- and the
        two ``ARP_FLAG_*`` constants at the top of this module were declared for that binding
        and read by nothing. The stand-in record in ``tests/test_advrender_visibility.py``
        carried the attributes the real one does not, which is why the suite agreed with the
        draw loop instead of catching it. On the mesh arm the same fold sets
        ``ARP_FLAG_TWO_SIDED`` on 146 records holding 8,020,931 triangles, and those are now
        drawn both ways: the work this key ADDS to the raster, and the reason the mesh arm's
        frame moves while the voxel arm's does not.
        """
        flags = int(getattr(record, "flags", 0) or 0)
        voxel = bool(flags & ARP_FLAG_VOXEL)
        return (voxel, cls._cull_mode(voxel, bool(flags & ARP_FLAG_TWO_SIDED)))

    def _ensure(self, ctx: Any) -> None:
        draws = self._draw_set(ctx)
        module = self._module()
        self._build_resources(draws, ctx)
        # The four flag pairs a table can carry, keyed by the two facts that decide the
        # descriptor. A voxel's ``two_sided`` bit changes nothing in it, so the two voxel
        # rows land on one entry and the cache holds three pipelines, every one of which
        # ``_variant`` can name; ``tests/test_advrender_visibility.py`` counts them.
        for voxel in (False, True):
            for two_sided in (False, True):
                cull_mode = self._cull_mode(voxel, two_sided)
                self._pipeline(
                    (voxel, cull_mode),
                    label="arp-visibility-%s-%s" % (
                        "voxel" if voxel else "mesh", cull_mode),
                    layout=self._pipeline_layout,
                    vertex={
                        "module": module,
                        "entry_point": "vs_voxel" if voxel else "vs_mesh",
                        # No vertex buffer, deliberately. The merged index list is read as
                        # a storage buffer so that ``vertex_index`` can name an index slot
                        # and the primitive id stay exact. The naga refusals that this form
                        # grew out of are recorded in both mesh files now -- each quotes the
                        # ``enable primitive_index;`` refusals and the stage refusals -- and
                        # ``arp_mesh.wgsl`` adds that the original "primitive_index is
                        # unavailable" reading was taken on a device that had not asked for
                        # the feature, so it was wrong about its own reason. What still
                        # forces the shipped form is the separate vertex-stage refusal both
                        # files quote: ``Built-in PrimitiveIndex is not available at this
                        # stage``, whatever the device carries. Without a vertex-side prim,
                        # the only way to name one is ``vertex_index / 3u`` over a list the
                        # vertex stage reads itself, which is what these empty buffers
                        # buy.
                        "buffers": [],
                    },
                    fragment={
                        "module": module,
                        "entry_point": "fs_main",
                        "targets": [{"format": VISIBILITY_FORMAT}],
                    },
                    primitive={
                        "topology": wgpu.PrimitiveTopology.triangle_list,
                        "front_face": wgpu.FrontFace.ccw,
                        "cull_mode": cull_mode,
                    },
                    depth_stencil={
                        "format": DEPTH_FORMAT,
                        "depth_write_enabled": True,
                        "depth_compare": wgpu.CompareFunction.less,
                    },
                    # SPEC 5.2: ARP is single sample, always, on its own attachment.
                    multisample={"count": 1, "mask": 0xFFFFFFFF,
                                 "alpha_to_coverage_enabled": False},
                )
        self._counters["pipelines"] = len(self._pipelines)
        # The shipped variants are built first and unconditionally: they are what a
        # device without ``primitive-index`` draws with, and what the indexed build
        # falls back to if the directive or a pipeline descriptor is refused.
        if self._wants_primitive_index():
            self._ensure_indexed()

    def _build_resources(self, draws: Any, ctx: Any) -> None:
        """Group 0, group 3, the scratch array and the cell list for one draw set.

        The ``vis.cells`` answer is part of the set identity, not a per frame branch: the row
        table and the box list are derived from the record list and the switch decides whether
        they exist, so a frame that flips it has to re-name the buffers rather than keep binding
        the table the other answer built.

        Groups 1 and 2 are bound from the frame context and the records, not built here
        (dev8d): group 1 is the frame's ``FrameUniform`` -- its ``alpha_clip`` is the fallback
        threshold the alpha-margin rule reads -- and group 2 is the per-record ``Material``
        row, bound per group in ``_draw_groups``. Both are the shipped renderer's own layouts,
        so a bind group built for ``arp_shade.wgsl`` binds here unchanged.
        """
        key = self._set_key_of(draws, ctx, extra=(self._cells_enabled(ctx),))
        if key == self._set_key:
            return
        self._drop_set()
        buffers = {}
        for name in ("table_buffer", "params_buffer", "index_buffer", "vertex_buffer"):
            buffer = getattr(draws, name, None)
            if buffer is None:
                raise ArpRasterError(
                    "ArpDrawSet has no %s (SPEC 6.5), arp_mesh.wgsl cannot bind it" % name
                )
            buffers[name] = buffer
        records = self._records(draws)
        count = max(len(records), 1)
        # Asked once for the set, so the cell block at the end of this method and the key above
        # agree about what this table was built for.
        self._cells_wanted = self._cells_enabled(ctx)
        # The grouping is asked for before the buffers exist because it sizes two of them: the
        # scratch array carries one GROUP lane after the one lane per row, and the placement
        # list carries one uint32 per row. A set whose grouping cannot be built is a set whose
        # indexed raster cannot be built, so the answer is the shipped raster and a note.
        self._placements = self._build_placements(records)
        self._lane_base = len(records)
        groups = len(self._placements) if self._wants_primitive_index() else 0
        self._camera_buffer = self._uniform(
            "_camera_buffer", "arp-visibility-camera", CAMERA_BYTES)
        scratch = self._uniform("_scratch_buffer", "arp-visibility-scratch",
                                SCRATCH_STRIDE * (count + groups))
        self._write(scratch, _scratch_rows(
            [(index, 0, 0, 0) for index in range(count)] + [(0, 0, 0, 0)] * groups))
        if groups:
            try:
                self._instance_buffer = self._block_buffer(
                    "_instance_buffer", "arp-visibility-instances",
                    INSTANCE_BYTES * count, int(wgpu.BufferUsage.STORAGE))
            except Exception as exc:
                # ``_disable_indexed`` answers no to ``_wants_primitive_index``, so the indexed
                # layout below is never built and the group lanes are never asked for.
                self._disable_indexed(exc)

        if self._pipeline_layout is None:
            layout0 = self._track(self._device.create_bind_group_layout(
                label="arp-visibility-g0",
                entries=[
                    _buffer_entry(0, _VSFS, CAMERA_BYTES),
                    _buffer_entry(4, _VS, None, wgpu.BufferBindingType.read_only_storage),
                    _buffer_entry(5, _VS, SCRATCH_BYTES, dynamic=True),
                ],
            ))
            layout3 = self._track(self._device.create_bind_group_layout(
                label="arp-visibility-g3",
                entries=[
                    _buffer_entry(index, _VS, None, wgpu.BufferBindingType.read_only_storage)
                    for index in (0, 1, 2)
                ],
            ))
            layout1 = self._track(self._frame_layout(ctx))
            layout2 = self._track(self._material_layout(ctx))
            self._layout_pair = (layout0, layout1, layout2, layout3)
            # Groups 1 and 2 are the shipped renderer's layouts, the very objects the
            # shade pass builds against, so a material bind group works in either raster.
            self._pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-visibility-pipeline",
                bind_group_layouts=[layout0, layout1, layout2, layout3],
            ))
            if self._wants_primitive_index():
                # One difference from ``layout0``: ``fs_indexed`` turns
                # @builtin(primitive_index) into a global primitive id by reading
                # ``arp_draws[].prim_base``, so binding 4 and the scratch lane have to be
                # visible to the fragment as well as the vertex stage. Group 3 is shared
                # unchanged -- the indexed vertex stage reads only the DrawParams rows.
                self._indexed_layout0 = self._track(self._device.create_bind_group_layout(
                    label="arp-visibility-g0-indexed",
                    entries=[
                        _buffer_entry(0, _VS, CAMERA_BYTES),
                        _buffer_entry(4, _VS | _FS, None,
                                      wgpu.BufferBindingType.read_only_storage),
                        _buffer_entry(5, _VS | _FS, SCRATCH_BYTES, dynamic=True),
                        # The placement list, read at the vertex stage only: ``fs_indexed``
                        # resolves the row it was handed out of binding 4 instead.
                        _buffer_entry(6, _VS, None, wgpu.BufferBindingType.read_only_storage),
                    ],
                ))
                self._indexed_pipeline_layout = self._track(
                    self._device.create_pipeline_layout(
                        label="arp-visibility-pipeline-indexed",
                        bind_group_layouts=[self._indexed_layout0, layout1, layout2,
                                            layout3],
                    ))
        layout0, _layout1, _layout2, layout3 = self._layout_pair
        self._g0 = self._track_set(self._device.create_bind_group(
            label="arp-visibility-g0-group",
            layout=layout0,
            entries=[
                {"binding": 0, "resource": self._camera_buffer},
                {"binding": 4, "resource": buffers["table_buffer"]},
                {"binding": 5, "resource": {"buffer": scratch, "size": SCRATCH_BYTES}},
            ],
        ))
        self._g3 = self._track_set(self._device.create_bind_group(
            label="arp-visibility-g3-group",
            layout=layout3,
            entries=[
                {"binding": 0, "resource": buffers["params_buffer"]},
                {"binding": 1, "resource": buffers["index_buffer"]},
                {"binding": 2, "resource": buffers["vertex_buffer"]},
            ],
        ))
        if self._indexed_layout0 is not None and self._instance_buffer is not None:
            # The same three resources as ``_g0`` plus the placement list, against the layout
            # that lets the fragment read them: a bind group belongs to the layout it was
            # created for, so the indexed pipelines get their own object.
            self._indexed_group0 = self._track_set(self._device.create_bind_group(
                label="arp-visibility-g0-indexed-group",
                layout=self._indexed_layout0,
                entries=[
                    {"binding": 0, "resource": self._camera_buffer},
                    {"binding": 4, "resource": buffers["table_buffer"]},
                    {"binding": 5, "resource": {"buffer": scratch, "size": SCRATCH_BYTES}},
                    {"binding": 6, "resource": self._instance_buffer},
                ],
            ))
        # The sub texel cell form, last and on purpose: it needs ``layout3`` from the layout
        # block above, ``self._camera_buffer`` from the buffer block, and the record list, and it
        # has to be able to fail without disturbing any of them. A refusal here leaves the two
        # rasters that were built before exactly as they were, the same downgrade
        # ``_disable_indexed`` performs.
        self._cell_entries = ()
        self._cell_row_set = frozenset()
        self._cell_row_count = 0
        if self._cells_wanted:
            entries = self._cell_offer(records)
            if entries:
                self._ensure_cells()
                if not self._cells_off:
                    try:
                        self._build_cells(buffers, entries)
                    except Exception as exc:
                        self._disable_cells(exc)
        self._set_key = key
        self._counters["draw_set_switches"] = self._counters.get("draw_set_switches", 0) + 1

    def _encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        width, height = self._extent(targets)
        self._build_resources(self._draw_set(ctx), ctx)
        self._write(self._camera_buffer,
                    _block(getattr(ctx, "camera", None), CAMERA_BYTES, "ArpCamera"))
        frame_group = getattr(ctx, "frame_group", None)
        if frame_group is None:
            raise ArpRasterError(
                "frame context carries no frame_group, so arp_mesh_indexed.wgsl would read a "
                "FrameUniform that is not the one the picture was built from (SPEC 4)"
            )
        draws = self._draw_set(ctx)
        records = self._records(draws)
        # dev5d's adaptive skip decides BEFORE the cull is asked, from this frame's own
        # camera and rects, so the skip and the run are two shapes of the same frame and the
        # decision never reads a timing history.
        self._decide_cell_skip(draws, records, ctx, width, height)
        # The box cull runs ahead of the pass, in its own compute pass, because the list it
        # writes is what the cell draw reads. Nothing is encoded when the form is off, and
        # nothing below changes shape when it is: the two rasters keep their own order.
        cells = self._encode_cull(encoder)

        # The pass is opened even with an empty draw set: its load ops are what clear the
        # id buffer and the depth plane, and arp_ground.wgsl reads that clear as "sky".
        render_pass = encoder.begin_render_pass(
            # The name the timing tool prints for this lane. An unlabelled pass is numbered by
            # submission order, so this one reported as ``pass_0`` -- a slot index that moves
            # whenever a stage above it starts or stops opening a pass. Same shape as the
            # ``arp_ao_*`` / ``arp_post_*`` labels the other advrender modules set.
            label="arp_vis_visibility",
            color_attachments=[{
                "view": self._view(targets, "visibility_view"),
                "resolve_target": None,
                "load_op": wgpu.LoadOp.clear,
                "store_op": wgpu.StoreOp.store,
                "clear_value": VISIBILITY_CLEAR,
            }],
            depth_stencil_attachment={
                "view": self._view(targets, "depth_view"),
                "depth_load_op": wgpu.LoadOp.clear,
                "depth_store_op": wgpu.StoreOp.store,
                "depth_clear_value": DEPTH_CLEAR,
            },
        )
        try:
            render_pass.set_viewport(0, 0, float(width), float(height), 0.0, 1.0)
            render_pass.set_scissor_rect(0, 0, width, height)
            render_pass.set_bind_group(1, frame_group)
            # Group 2 is read by the indexed fragment's alpha-margin rule alone, but every
            # pipeline this pass draws with declares the real material layout at the slot,
            # so the declared group needs a bind that is COMPATIBLE, not merely present:
            # the neutral zeroed ``Material`` row, whose rule outcome is "keep". The
            # non-indexed loop and the cell draw inherit it; ``_draw_groups`` rebinds it
            # per group with the group's own material row.
            render_pass.set_bind_group(2, self._neutral_group())
            render_pass.set_bind_group(3, self._g3)
            # Two raster forms, and one call decides between them. ``_bind_merged`` binds the
            # merged streams once for the whole frame and answers whether the indexed entry
            # points have anything to read -- the two buffers, a group 0 that names them, and a
            # placement list to group with. When they do not, this pass draws the shipped way:
            # one bare non indexed ``draw`` per row. When they do, the rows go out by group.
            #
            # A third form is in front of both when ``vis.cells`` is on: the boxes the cull
            # standing left go out as one ``draw_indirect``, and the rows it took over are the
            # ones the two loops below skip through ``self._cell_row_set``. Drawn first because
            # it is the pile the other two are drawing over, and the only sequence this form
            # changes is a tie between a box face and a triangle at bit equal depth -- which
            # no shipped arm puts in one table, a voxel row and a mesh row being the two answers
            # a node's representation can give.
            drawn = self._draw_cells(render_pass) if cells else 0
            if self._bind_merged(render_pass, draws):
                drawn += self._draw_groups(render_pass, draws, records, ctx)
            else:
                drawn += self._draw_rows(render_pass, draws, records, ctx)
            if cells:
                # ``_draw_groups`` owns ``draw_calls`` and assigns it, so the cell call is added
                # after it rather than before. One call for the whole arm, however many rows.
                self._counters["draw_calls"] = self._counters.get("draw_calls", 0) + 1
        finally:
            render_pass.end()
        self._counters["draws"] = drawn
        self._counters["frames"] += 1

    def _note_empty_row(self, index: int, record: Any, count: int) -> None:
        """One row that owns no triangles: skipped, counted, and said out loud once."""
        self._counters["draws_skipped"] += 1
        if getattr(record, "analytic", False):
            # Not a broken row. The analytic ground plane is in the table so a
            # visibility texel can name it, and it owns no triangles by
            # construction, so this pass has nothing to draw for it and the
            # ground pass does. Saying "draw N has index_count 0" made a row
            # that is exactly what it should be read like a dropped node.
            self._note(
                "row %d is the analytic ground plane (index_count 0, no geometry); "
                "the ground pass draws it" % index)
        else:
            self._note("draw %d has index_count %d" % (index, count))

    def _draw_rows(self, render_pass: Any, draws: Any, records: Sequence[Any],
                   ctx: Any) -> int:
        """The shipped raster: one non indexed ``draw`` per table row.

        Kept because it is the only form a device that never asked for ``primitive-index``
        can build, and because a frame that loses the indexed path must not lose the tree.
        """
        drawn = 0
        # The scratch bound is monotonic in the row index, so the largest row decides for
        # all of them: when it fits, no row needs the per record check that used to run
        # once per row. When it does not, the per record check stays -- only reachable if
        # dev2's record count and the table disagree.
        rows = len(records)
        lane_ok = bool(rows) and (
            (rows - 1) * SCRATCH_STRIDE + SCRATCH_BYTES <= self._scratch_buffer.size)
        # The counters accumulate locally and are written back only when they moved: the
        # arms are told apart by which keys a frame's stats carries at all, so the loop
        # keeps the old inline rule of touching a counter only when it counted something.
        skipped = self._counters.get("draws_skipped", 0)
        culled = self._counters.get("draws_culled", 0)
        pipeline_binds = self._counters.get("pipeline_binds", 0)
        vertex_slots = self._counters.get("vertex_slots", 0)
        skipped0, culled0, binds0, vslot0 = skipped, culled, pipeline_binds, vertex_slots
        # ``set_pipeline`` is a state write and not a draw argument. Every variant this
        # loop can name was built against the ONE ``self._pipeline_layout`` object
        # (``_ensure`` passes ``layout=self._pipeline_layout`` to all four of them), so
        # rebinding the pipeline that is already bound cannot change a texel: the
        # raster state, the vertex stage, the fragment stage and all four group layouts
        # are the same objects. What it does cost is one driver command per record. The
        # memo is seeded empty because a fresh render pass has nothing bound -- the same
        # shape ``shadow.py``'s paint loop uses for its material slot with
        # ``if group is not bound_material``, and it starts from ``standby`` there for the
        # same reason this one starts from ``None``.
        bound_pipeline = None
        # dev5d: when the adaptive skip latched on for this frame, the cell draw is not
        # encoded and every row goes back through here -- the empty set skips nothing.
        cells = frozenset() if self._cell_skip else self._cell_row_set
        for index, record in enumerate(records):
            if index in cells:
                # The box cull drew this row with its one indirect call. This loop is the form a
                # device without ``primitive-index`` falls back to, and the cell form does not
                # need that feature, so the two meet here more often than the naming suggests.
                continue
            count = int(getattr(record, "index_count", 0) or 0)
            if count <= 0:
                self._note_empty_row(index, record, count)
                continue
            if not lane_ok and index * SCRATCH_STRIDE + SCRATCH_BYTES > \
                    self._scratch_buffer.size:
                # Only reachable if dev2's record count and the table disagree.
                skipped += 1
                self._note("draw %d has no scratch lane" % index)
                continue
            if self._off_screen(draws, index, ctx):
                # The row's own projected box covers no texel of this frame, so it cannot
                # write an id: the shading pass already refuses to shade it (its scissor is
                # this same rect, and a degenerate one is what it skips on). Drawing it is
                # work that provably reaches no pixel, and at 292 rows of a box soup it is
                # the difference between the pass fitting a frame budget and not. Frustum
                # culling is the one cull the owner authorised outright for this pass, and
                # the one that cannot change the picture: the answer comes from the draw's
                # world box, not from a history, a threshold or a proxy.
                culled += 1
                continue
            pipeline = self._pipelines[self._variant(record)]
            if pipeline is not bound_pipeline:
                render_pass.set_pipeline(pipeline)
                bound_pipeline = pipeline
                pipeline_binds += 1
            render_pass.set_bind_group(0, self._g0, [index * SCRATCH_STRIDE])
            # Vertices, one per index slot: the draw is deliberately non indexed, so
            # ``index_count`` is the count argument and not an index buffer range. This is
            # the shipped form, kept for a device whose ``features`` do not carry
            # ``primitive-index``.
            render_pass.draw(count, 1, 0, 0)
            vertex_slots += count
            drawn += 1
        # A counter that did not move this frame is not written.
        if skipped != skipped0:
            self._counters["draws_skipped"] = skipped
        if culled != culled0:
            self._counters["draws_culled"] = culled
        if pipeline_binds != binds0:
            self._counters["pipeline_binds"] = pipeline_binds
        if vertex_slots != vslot0:
            self._counters["vertex_slots"] = vertex_slots
        return drawn

    def _draw_groups(self, render_pass: Any, draws: Any, records: Sequence[Any],
                     ctx: Any) -> int:
        """The indexed raster: one ``draw_indexed`` per run of placements on one payload.

        ``_build_placements`` grouped the table by the four things a ``draw_indexed`` carries
        in its arguments -- index range, vertex base, primitive base, pipeline variant -- so
        every instance of a group IS the same geometry, and the only per instance value the
        raster needs is which ``ArpDraw`` row to take its transform from. That row number is
        what goes into the placement list, and ``vs_*_indexed`` reads nothing else from it:
        ``params_row``, ``prim_base`` and ``node`` still come out of ``arp_draws``, so the id a
        texel carries names the same row and the same triangle it named when the row owned its
        own draw call. The reference asset's 292 rows are 6 groups here; ``stats()`` says
        ``draw_calls`` against ``draws`` so the two are never confused for each other.

        The cull still runs per ROW, not per group. A group is a payload, and a payload's
        placements point all over the scene: dropping a group because one of its rows missed
        would drop the rows that did not. Compaction is what keeps the placement list, and so
        the lane's start offset, pointing at the rows this frame actually draws.
        """
        drawn = 0
        calls = 0
        instances = 0
        rows: List[int] = []
        lanes: List[Tuple[int, int, int, int]] = []
        bound_pipeline = None
        # The counters accumulate locally and are written back only when they moved: the
        # arms are told apart by which keys a frame's stats carries at all, so the loop
        # keeps the old inline rule of touching a counter only when it counted something.
        culled = self._counters.get("draws_culled", 0)
        skipped = self._counters.get("draws_skipped", 0)
        pipeline_binds = self._counters.get("pipeline_binds", 0)
        index_slots = self._counters.get("index_slots", 0)
        primitives = self._counters.get("primitives", 0)
        vertex_records = self._counters.get("vertex_records", 0)
        culled0, skipped0, binds0 = culled, skipped, pipeline_binds
        index0, prim0, vrec0 = index_slots, primitives, vertex_records
        # The rows the indirect cell draw is carrying this frame, skipped here so a box is never
        # rasterised twice. They stay in the placement groups -- which are built from the payload
        # they share with nothing -- and a group whose every row was taken over simply does not
        # issue a call, which is what keeps the group lanes and the placement list consistent.
        # dev5d: when the adaptive skip latched on, the cell draw is not encoded this frame and
        # the empty set hands every group back to the indexed loops.
        cells = frozenset() if self._cell_skip else self._cell_row_set
        for index, record in enumerate(records):
            count = int(getattr(record, "index_count", 0) or 0)
            if count <= 0:
                self._note_empty_row(index, record, count)
        for key, held in (self._placements or ()):
            (index_base, count, vertex_base, prim_base, variant,
             _material_id) = key
            offered = [row for row in held if row not in cells]
            keep = [row for row in offered if not self._off_screen(draws, row, ctx)]
            missed = len(offered) - len(keep)
            if missed:
                culled += missed
            if not keep:
                continue
            if (len(lanes) + 1) * SCRATCH_STRIDE > self._scratch_buffer.size:
                # Only reachable if this frame's grouping outgrew the scratch array it was
                # sized against, which is a draw set whose record list changed underneath the
                # set key. The rows are kept and drawn, so the count says what happened.
                # (Not hoistable like the per row form's bound: it is monotonic in the
                # lanes this frame kept, not in the group index.)
                skipped += len(keep)
                self._note("group at index_base %d has no scratch lane" % index_base)
                continue
            pipeline = self._indexed_pipelines[variant]
            if pipeline is not bound_pipeline:
                render_pass.set_pipeline(pipeline)
                bound_pipeline = pipeline
                pipeline_binds += 1
            lane = self._lane_base + len(lanes)
            lanes.append((len(rows), len(keep), prim_base, 0))
            rows.extend(keep)
            # The same dynamic-offset group 0 the per row form bound, at a lane past the end
            # of the row lanes: ``x`` where this call's instances start in the placement list.
            # A multiple of the 256 byte stride, so it clears the alignment rule the row lanes
            # clear.
            render_pass.set_bind_group(0, self._indexed_group0, [lane * SCRATCH_STRIDE])
            # Group 2 is the record's ``Material`` row, the input the alpha-margin rule
            # reads, and the placement key put every row of this group under one material
            # identity, so the first kept row's group is the group's. A row without one
            # keeps the neutral group -- zeroed ``Material``, model 0, no base colour map
            # -- whose rule outcome is "keep", so coverage is exactly what it was before
            # the rule existed. The shade pass instead skips such a record, which is right
            # there: a texel nobody shades must not lose its visibility owner, the id
            # buffer still has to name a surface for the composite to tell sky from hole.
            render_pass.set_bind_group(
                2, getattr(records[keep[0]], "material_group", None)
                or self._neutral_group())
            render_pass.draw_indexed(count, len(keep), index_base, vertex_base, 0)
            calls += 1
            instances += len(keep)
            drawn += len(keep)
            index_slots += count * len(keep)
            primitives += (count // 3) * len(keep)
            # The bound on what the vertex stage is asked to do, and grouping does not move
            # it: ``instanceCount`` rows of a range that spans ``index_count / 36 * 8`` corner
            # records is the same number of invocations as that many separate calls. A mesh
            # row is counted at its index slots because nothing in ``ArpDraw`` says how far
            # its list shares records, and a bound has to come from the ABI.
            voxel_row = bool(variant[0])
            vertex_records += (((count // 36) * 8 if voxel_row else count)) * len(keep)
        self._upload_placements(rows, lanes)
        # A counter that did not move this frame is not written.
        if culled != culled0:
            self._counters["draws_culled"] = culled
        if skipped != skipped0:
            self._counters["draws_skipped"] = skipped
        if pipeline_binds != binds0:
            self._counters["pipeline_binds"] = pipeline_binds
        if index_slots != index0:
            self._counters["index_slots"] = index_slots
        if primitives != prim0:
            self._counters["primitives"] = primitives
        if vertex_records != vrec0:
            self._counters["vertex_records"] = vertex_records
        self._counters["draw_calls"] = calls
        self._counters["instances"] = instances
        return drawn

    def _upload_placements(self, rows: Sequence[int],
                           lanes: Sequence[Tuple[int, int, int, int]]) -> None:
        """Write this frame's placement list and group lanes, when the frame changed them.

        Both travel through buffers the bind group was built against, which is the reason one
        group 0 serves a whole frame: a dynamic offset names a LANE, and a lane's content is
        rewritten here rather than rebound there. The memos make a camera-only frame -- the
        common case, and the one the timing loop runs -- re-name nothing.
        """
        if rows:
            payload = struct.pack("<%dI" % len(rows), *[int(r) & 0xFFFFFFFF for r in rows])
            if payload != self._instance_payload:
                self._write(self._instance_buffer, payload)
                self._instance_payload = payload
        if lanes:
            payload = _scratch_rows(lanes)
            offset = self._lane_base * SCRATCH_STRIDE
            if payload != self._lane_payload:
                self._write(self._scratch_buffer, payload, offset)
                self._lane_payload = payload


class ArpGroundStage(_RasterStage):
    """SPEC 5 step 5's analytic floor (``shaders/arp_ground.wgsl``)."""

    LABEL = "arp-ground"
    SHADER = "arp_ground"
    INCLUDES: Tuple[str, ...] = ()

    def __init__(self, device: Any, adapter: Any = None) -> None:
        _RasterStage.__init__(self, device, adapter)
        self._drop_set()
        self._pipeline_layout: Any = None

    @staticmethod
    def _enabled(ctx: Any) -> bool:
        state = _RasterStage._state(ctx)
        return bool(state.get("enable", False)) and bool(state.get("ground.enable", False))

    def ensure(self, ctx: Any) -> None:
        if self._dead or not self._enabled(ctx):
            # Off means off: nothing is built, nothing is encoded, and the frame reads
            # byte for byte like one where the plane never existed (SPEC 5.4's rule).
            return
        started = time.perf_counter()
        try:
            self._ensure(ctx)
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self._spent("ensure", time.perf_counter() - started)

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        if self._dead:
            return
        if not self._enabled(ctx):
            self._counters["frames_off"] = self._counters.get("frames_off", 0) + 1
            return
        started = time.perf_counter()
        try:
            self._ensure(ctx)
            self._encode(encoder, ctx, targets)
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self._spent("encode", time.perf_counter() - started)

    def _ensure(self, ctx: Any) -> None:
        module = self._module()
        if self._pipeline_layout is None:
            layout0 = self._track(self._device.create_bind_group_layout(
                label="arp-ground-g0",
                entries=[
                    _buffer_entry(0, _FS, CAMERA_BYTES),
                    _buffer_entry(1, _FS, PARAMS_BYTES),
                    _buffer_entry(5, _FS, SCRATCH_BYTES),
                ],
            ))
            self._layout_pair = (layout0,)
            self._pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-ground-pipeline", bind_group_layouts=[layout0]))
        if not self._pipelines:
            self._pipeline(
                "ground",
                label="arp-ground",
                layout=self._pipeline_layout,
                vertex={"module": module, "entry_point": "vs_main", "buffers": []},
                fragment={"module": module, "entry_point": "fs_main",
                          "targets": [{"format": VISIBILITY_FORMAT}]},
                primitive={"topology": wgpu.PrimitiveTopology.triangle_list},
                depth_stencil={
                    "format": DEPTH_FORMAT,
                    "depth_write_enabled": True,
                    # less-equal is the whole anti z fighting argument: a texel where the
                    # plane and the asset agree to the last bit goes to the plane, which is
                    # what ``ground.offset`` buys, and a texel where the asset is nearer is
                    # left alone. The fragment supplies the plane's own window depth.
                    "depth_compare": wgpu.CompareFunction.less_equal,
                },
                multisample={"count": 1, "mask": 0xFFFFFFFF,
                             "alpha_to_coverage_enabled": False},
            )

    def _encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        width, height = self._extent(targets)
        key = self._set_key_of(None, ctx, extra=[(width, height)])
        if key != self._set_key:
            self._drop_set()
            self._camera_buffer = self._uniform(
                "_camera_buffer", "arp-ground-camera", CAMERA_BYTES)
            self._params_buffer = self._uniform(
                "_params_buffer", "arp-ground-params", PARAMS_BYTES)
            self._scratch_buffer = self._uniform(
                "_scratch_buffer", "arp-ground-scratch", SCRATCH_BYTES)
            self._g0 = self._track_set(self._device.create_bind_group(
                label="arp-ground-g0-group",
                layout=self._layout_pair[0],
                entries=[
                    {"binding": 0, "resource": self._camera_buffer},
                    {"binding": 1, "resource": self._params_buffer},
                    {"binding": 5, "resource": {"buffer": self._scratch_buffer,
                                                          "size": SCRATCH_BYTES}},
                ],
            ))
            self._set_key = key
        self._write(self._camera_buffer,
                    _block(getattr(ctx, "camera", None), CAMERA_BYTES, "ArpCamera"))
        self._write(self._params_buffer,
                    _block(getattr(ctx, "params", None), PARAMS_BYTES, "ArpParams"))
        self._write(self._scratch_buffer, _plane_words(self._plane_lanes(ctx)))

        # Load, not clear: the visibility pass wrote both attachments this pass reads, and
        # the floor only takes over the texels it wins.
        render_pass = encoder.begin_render_pass(
            # Named for the same reason as the visibility pass above: the timing tool numbers
            # an unlabelled pass by its submission order, and this one only exists while
            # ``ground.enable`` is on, so it would shift every lane below it when it appears.
            label="arp_vis_ground",
            color_attachments=[{
                "view": self._view(targets, "visibility_view"),
                "resolve_target": None,
                "load_op": wgpu.LoadOp.load,
                "store_op": wgpu.StoreOp.store,
            }],
            depth_stencil_attachment={
                "view": self._view(targets, "depth_view"),
                "depth_load_op": wgpu.LoadOp.load,
                "depth_store_op": wgpu.StoreOp.store,
            },
        )
        try:
            render_pass.set_viewport(0, 0, float(width), float(height), 0.0, 1.0)
            render_pass.set_scissor_rect(0, 0, width, height)
            render_pass.set_pipeline(self._pipelines["ground"])
            # No dynamic offset list on purpose: the ground layout declares its scratch
            # lane static (it has exactly one lane, measured as "BindGroup ... expects 0
            # dynamic offset" when one is passed), unlike the visibility and shading
            # layouts, which index a lane per draw.
            render_pass.set_bind_group(0, self._g0)
            render_pass.draw(3, 1, 0, 0)
        finally:
            render_pass.end()
        # The plane is one draw call however big it looks on screen: one triangle that the
        # vertex stage blows up past the viewport, which is why a report that counted only
        # the geometry draws would say the floor paints nothing.
        self._counters["draws"] = 1
        self._counters["frames"] += 1

    def _plane_lanes(self, ctx: Any) -> Tuple[float, float, float, float]:
        return ground_plane_lanes(
            self._state(ctx),
            getattr(ctx, "scene_aabb", None),
            float(getattr(ctx, "scene_radius", 0.0) or 0.0),
        )


def ground_plane_lanes(
    state: Dict[str, Any], aabb: Any, scene_radius: float
) -> Tuple[float, float, float, float]:
    """``(plane y, half extent, centre x, centre z)`` in world units.

    The lane order is the one ``arp_ground.wgsl`` documents. ``ground.offset`` is
    folded into the height here rather than compared against in the shader, so the
    plane's own equation carries the bias and the depth test stays one question.

    One function rather than a stage method, because the shadow stage has to know where
    the floor is before it can size a volume around the shadow that floor receives, and
    two copies of a plane equation is how a shadow ends up fitted to a ground the
    renderer no longer draws.
    """
    radius = float(scene_radius)
    if not aabb or len(aabb) < 2:
        raise ArpRasterError("frame context carries no scene_aabb for the ground plane")
    if radius <= 0.0:
        raise ArpRasterError("frame context scene_radius is %r" % (radius,))
    lo = [float(value) for value in aabb[0]]
    hi = [float(value) for value in aabb[1]]
    if len(lo) < 3 or len(hi) < 3:
        raise ArpRasterError("scene_aabb lanes are %d and %d, want 3 and 3"
                             % (len(lo), len(hi)))
    size = float(state.get("ground.size", arp_default("ground.size")))
    offset = float(state.get("ground.offset", arp_default("ground.offset")))
    return (lo[1] + offset * radius, max(size * radius, 1.0e-6),
            (lo[0] + hi[0]) * 0.5, (lo[2] + hi[2]) * 0.5)


class ArpShadeStage(_RasterStage):
    """SPEC 5 step 5: deferred shading of the visibility buffer (``arp_shade.wgsl``)."""

    LABEL = "arp-shade"
    SHADER = "arp_shade"
    #: SPEC 14's include chain for this entry file. The order is the concatenation order,
    #: so ``arp_lib_shadow``'s functions are in scope before ``common.wgsl``'s.
    INCLUDES = ("arp_lib_shadow", "common")

    def __init__(self, device: Any, adapter: Any = None) -> None:
        _RasterStage.__init__(self, device, adapter)
        self._drop_set()
        self._pipeline_layout: Any = None
        self._input_key: Optional[Tuple[Any, ...]] = None
        self._g3: Any = None
        # The per draw set shade order: draws grouped by material group so the pass
        # binds group 2 once per material instead of once per draw. Keyed like the
        # ao lane's box cache -- (id(draws), cache_revision_of(ctx)) -- so an orbit
        # reuses it and a content change pays the sort again. See ``_encode``.
        self._shade_order: Optional[Tuple[Any, Tuple[int, ...]]] = None

    def _drop_set(self) -> None:
        """The shipped drop, plus the per draw set shade order (it names the records)."""
        _RasterStage._drop_set(self)
        self._shade_order = None

    # ------------------------------------------------------------------ interface
    def ensure(self, ctx: Any) -> None:
        if self._dead:
            return
        started = time.perf_counter()
        try:
            self._ensure(ctx)
            targets = getattr(ctx, "targets", None)
            if targets is not None:
                self._sync_input_group(ctx, targets)
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self._spent("ensure", time.perf_counter() - started)

    def encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        if self._dead:
            return
        started = time.perf_counter()
        try:
            self._ensure(ctx)
            # Group 3 names the visibility and shadow views, so it belongs to
            # ``ArpTargets`` and can only be completed where the targets are.
            self._sync_input_group(ctx, targets)
            self._encode(encoder, ctx, targets)
        except Exception as exc:
            raise self._fail(exc) from exc
        finally:
            self._spent("encode", time.perf_counter() - started)

    # ------------------------------------------------------------------ internals
    def _ensure(self, ctx: Any) -> None:
        draws = self._draw_set(ctx)
        module = self._module()
        self._build_resources(draws, ctx)
        if not self._pipelines:
            self._pipeline(
                "shade",
                label="arp-shade",
                layout=self._pipeline_layout,
                vertex={"module": module, "entry_point": "vs_main", "buffers": []},
                fragment={"module": module, "entry_point": "fs_main",
                          "targets": [{"format": HDR_FORMAT}]},
                primitive={"topology": wgpu.PrimitiveTopology.triangle_list},
                # No depth attachment in this pass. The id buffer already says which
                # surface owns a texel and each call writes only its own texels, so a
                # depth test here would only re-ask a question the raster answered.
                multisample={"count": 1, "mask": 0xFFFFFFFF,
                             "alpha_to_coverage_enabled": False},
            )

    def _build_resources(self, draws: Any, ctx: Any) -> None:
        key = self._set_key_of(draws, ctx, extra=[id(getattr(ctx, "frame_group", None))])
        if key == self._set_key:
            return
        self._drop_set()
        for name in ("table_buffer", "params_buffer", "index_buffer", "vertex_buffer"):
            if getattr(draws, name, None) is None:
                raise ArpRasterError(
                    "ArpDrawSet has no %s (SPEC 6.5), arp_shade.wgsl cannot bind it" % name
                )
        count = max(len(self._records(draws)), 1)
        self._camera_buffer = self._uniform("_camera_buffer", "arp-shade-camera", CAMERA_BYTES)
        self._params_buffer = self._uniform("_params_buffer", "arp-shade-params", PARAMS_BYTES)
        self._shadow_buffer = self._uniform("_shadow_buffer", "arp-shade-shadow", SHADOW_BYTES)
        # One scratch entry per draw, then the ground's, holding ARP_GROUND_ID. That is how
        # ``arp_shade.wgsl``'s fragment tells the plane call from an asset call.
        self._scratch_buffer = self._uniform(
            "_scratch_buffer", "arp-shade-scratch", SCRATCH_STRIDE * (count + 1))
        self._write(self._scratch_buffer, _scratch_rows(
            [(index, 0, 0, 0) for index in range(count)] + [(ARP_GROUND_ID, 0, 0, 0)]))

        if self._pipeline_layout is None:
            layout0 = self._track(self._device.create_bind_group_layout(
                label="arp-shade-g0",
                entries=[
                    _buffer_entry(0, _FS, CAMERA_BYTES),
                    _buffer_entry(1, _FS, PARAMS_BYTES),
                    _buffer_entry(2, _FS, SHADOW_BYTES),
                    _buffer_entry(4, _FS, None, wgpu.BufferBindingType.read_only_storage),
                    _buffer_entry(5, _FS, SCRATCH_BYTES, dynamic=True),
                ],
            ))
            layout1 = self._track(self._frame_layout(ctx))
            layout2 = self._track(self._material_layout(ctx))
            layout3 = self._track(self._device.create_bind_group_layout(
                label="arp-shade-g3",
                entries=[
                    _texture_entry(0, _FS, wgpu.TextureSampleType.uint),
                    _texture_entry(1, _FS, wgpu.TextureSampleType.depth),
                    _texture_entry(2, _FS, wgpu.TextureSampleType.depth),
                    # ``shadow_moments`` is rg16float (SPEC 5.1), which is not
                    # float-filterable, so the layout says unfilterable and dev4's
                    # function reads it with textureLoad. Declaring ``float`` here would
                    # make the bind itself invalid on this device.
                    _texture_entry(3, _FS, wgpu.TextureSampleType.unfilterable_float),
                    _sampler_entry(4, _FS),
                    _buffer_entry(5, _FS, None, wgpu.BufferBindingType.read_only_storage),
                    _buffer_entry(6, _FS, None, wgpu.BufferBindingType.read_only_storage),
                    _buffer_entry(7, _FS, None, wgpu.BufferBindingType.read_only_storage),
                ],
            ))
            self._layout_pair = (layout0, layout1, layout2, layout3)
            self._pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-shade-pipeline",
                bind_group_layouts=[layout0, layout1, layout2, layout3],
            ))
        layout0, _layout1, _layout2, _layout3 = self._layout_pair
        self._g0 = self._track_set(self._device.create_bind_group(
            label="arp-shade-g0-group",
            layout=layout0,
            entries=[
                {"binding": 0, "resource": self._camera_buffer},
                {"binding": 1, "resource": self._params_buffer},
                {"binding": 2, "resource": self._shadow_buffer},
                {"binding": 4, "resource": draws.table_buffer},
                {"binding": 5, "resource": {"buffer": self._scratch_buffer,
                                                      "size": SCRATCH_BYTES}},
            ],
        ))
        self._set_key = key
        self._counters["draw_set_switches"] = self._counters.get("draw_set_switches", 0) + 1

    def _sync_input_group(self, ctx: Any, targets: Any) -> None:
        """Group 3: the pass's inputs, which belong to ``ArpTargets``, not to the draw set."""
        draws = self._draw_set(ctx)
        views = [self._view(targets, name) for name in
                 ("visibility_view", "depth_view", "shadow_depth_view", "shadow_moments_view")]
        key = tuple(id(view) for view in views)
        if key == getattr(self, "_input_key", None) and self._g3 is not None:
            return
        self._g3 = self._track_set(self._device.create_bind_group(
            label="arp-shade-g3-group",
            layout=self._layout_pair[3],
            entries=[
                {"binding": 0, "resource": views[0]},
                {"binding": 1, "resource": views[1]},
                {"binding": 2, "resource": views[2]},
                {"binding": 3, "resource": views[3]},
                {"binding": 4, "resource": self._shadow_sampler()},
                {"binding": 5, "resource": draws.params_buffer},
                {"binding": 6, "resource": draws.index_buffer},
                {"binding": 7, "resource": draws.vertex_buffer},
            ],
        ))
        self._input_key = key

    def _encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        width, height = self._extent(targets)
        self._write(self._camera_buffer,
                    _block(getattr(ctx, "camera", None), CAMERA_BYTES, "ArpCamera"))
        self._write(self._params_buffer,
                    _block(getattr(ctx, "params", None), PARAMS_BYTES, "ArpParams"))
        shadow, missing = _block_or_zero(
            getattr(ctx, "shadow", None), SHADOW_BYTES, "ArpShadow")
        if missing:
            self._note("frame context carries no shadow block, shaded with none")
        self._write(self._shadow_buffer, shadow)
        frame_group = getattr(ctx, "frame_group", None)
        if frame_group is None:
            raise ArpRasterError(
                "frame context carries no frame_group, so arp_shade.wgsl would read a "
                "FrameUniform that is not the one the picture was built from (SPEC 4)"
            )

        draws = self._draw_set(ctx)
        records = self._records(draws)
        count = max(len(records), 1)
        render_pass = encoder.begin_render_pass(
            label="arp_vis_shade",
            color_attachments=[{
                "view": self._view(targets, "hdr_view"),
                "resolve_target": None,
                # Cleared once for the whole sequence: every call inside writes only the
                # texels its own draw id owns, so a texel nobody owns keeps this value and
                # dev5's composite can still tell it from a surface through the id buffer.
                "load_op": wgpu.LoadOp.clear,
                "store_op": wgpu.StoreOp.store,
                "clear_value": HDR_CLEAR,
            }],
        )
        try:
            render_pass.set_pipeline(self._pipelines["shade"])
            render_pass.set_viewport(0, 0, float(width), float(height), 0.0, 1.0)
            render_pass.set_bind_group(1, frame_group)
            render_pass.set_bind_group(2, self._neutral_group())
            render_pass.set_bind_group(3, self._g3)
            drawn = 0
            unrected = 0
            # What the last call actually left on the state, so a repeat costs a comparison.
            # Group 2 is the material and groups of records share one material; the scissor
            # follows the projected box, which several neighbours often agree on. Group 0 is
            # the frame's own table plus a dynamic scratch lane per record, so its offset
            # changes every call and no amount of hoisting can take it out of the loop.
            bound: Dict[int, Any] = {2: None}
            last_rect: Optional[Tuple[int, int, int, int]] = None
            # Every row's box, read from the draw set's scissor table in one call: the
            # table is filled once per frame's revision and extent, and the rows it does
            # not name (a record with no usable world box, the analytic ground plane) fall
            # back to the per row door, which answers them with the same refusal note and
            # the same counters a row by row walk produced.
            rects = None
            rect_table = getattr(draws, "screen_rect_table", None)
            if rect_table is not None:
                try:
                    rects = rect_table(ctx)
                except Exception as exc:
                    rects = None
                    self._note("screen_rect_table(%d rows) failed: %s"
                               % (len(records), _one_line(exc)))
            screen_rect = getattr(draws, "screen_rect", None)
            # Draws are recorded grouped by material group. The pass writes each texel
            # only from the draw whose visibility id that texel carries, so the sets the
            # draws shade are disjoint and the order they are recorded in cannot move a
            # texel; what the order does change is how often group 2 must be named --
            # the shipped asset interleaves its two material rows per leaf card, which
            # had the loop re-binding the same two groups 292 times a frame. The order
            # is a per draw set product, keyed like the ao lane's caches, and a stable
            # sort keeps every group's rows in table order (so the counters and the
            # per draw notes this loop emits keep their record order within a group).
            order_key = (id(draws), cache_revision_of(ctx))
            order = (self._shade_order[1] if self._shade_order is not None
                     and self._shade_order[0] == order_key else None)
            if order is None:
                order = tuple(sorted(range(len(records)),
                                     key=lambda i: id(getattr(records[i],
                                                              "material_group", None))))
                self._shade_order = (order_key, order)
            for index in order:
                record = records[index]
                if rects is not None:
                    entry = rects.get(index)
                    if entry is None:
                        # The table does not name this row: ask the per row door so the
                        # refusal is noted and counted exactly as a row by row walk had it.
                        rect = self._rect(draws, index, ctx, width, height, screen_rect)
                    else:
                        rect = entry[0]
                        if rect is not None and (rect[2] <= 0 or rect[3] <= 0):
                            # The fill clamps every box into the viewport already, so a
                            # zero area box here is exactly what the per row door would
                            # have refused: re-ask it there, so the refusal keeps the
                            # door's own counter and note, then refuse as the walk did.
                            rect = self._rect(draws, index, ctx, width, height, screen_rect)
                        elif entry[1]:
                            # A viewport straddler keeps its expanded counter, and the
                            # per row door is what moves it: ask it; the memo answers
                            # from the table it just handed back.
                            rect = self._rect(draws, index, ctx, width, height, screen_rect)
                else:
                    rect = self._rect(draws, index, ctx, width, height, screen_rect)
                if rect is None:
                    unrected += 1
                    continue
                group = getattr(record, "material_group", None)
                if group is None:
                    self._counters["draws_skipped"] += 1
                    self._note("draw %d carries no material_group (SPEC 6.5)" % index)
                    continue
                if rect != last_rect:
                    render_pass.set_scissor_rect(*rect)
                    last_rect = rect
                    self._counters["scissor_sets"] = self._counters.get("scissor_sets", 0) + 1
                render_pass.set_bind_group(0, self._g0, [index * SCRATCH_STRIDE])
                if bound[2] is not group:
                    render_pass.set_bind_group(2, group)
                    bound[2] = group
                    self._counters["bind_sets"] = self._counters.get("bind_sets", 0) + 1
                else:
                    self._counters["bind_reuses"] = self._counters.get("bind_reuses", 0) + 1
                render_pass.draw(3, 1, 0, 0)
                drawn += 1
            if unrected:
                self._counters["draws_skipped"] += unrected
                # ``screen_rect`` answers None for two different things: a node whose box is
                # off screen, and the analytic ground row, which has no box to project and is
                # drawn by the call below. Only the first is a loss of coverage.
                analytic = sum(1 for record in records if getattr(record, "analytic", False))
                self._note("%d draws shaded nothing this frame (screen_rect), of which %d "
                           "are the analytic ground plane" % (unrected, analytic))
            if self._ground_enabled(ctx):
                if count * SCRATCH_STRIDE + SCRATCH_BYTES > self._scratch_buffer.size:
                    # Unreachable through ensure; it is here because a dynamic offset that
                    # runs off the end of its buffer is a device error, not a note.
                    raise ArpRasterError(
                        "scratch buffer holds %d lanes, the ground call wants lane %d"
                        % (self._scratch_buffer.size // SCRATCH_STRIDE, count))
                render_pass.set_scissor_rect(0, 0, width, height)
                self._counters["scissor_sets"] = self._counters.get("scissor_sets", 0) + 1
                render_pass.set_bind_group(0, self._g0, [count * SCRATCH_STRIDE])
                neutral = self._neutral_group()
                if bound[2] is not neutral:
                    render_pass.set_bind_group(2, neutral)
                    self._counters["bind_sets"] = self._counters.get("bind_sets", 0) + 1
                render_pass.draw(3, 1, 0, 0)
                drawn += 1
        finally:
            render_pass.end()
        self._counters["draws"] = drawn
        self._counters["frames"] += 1

    @staticmethod
    def _ground_enabled(ctx: Any) -> bool:
        state = _RasterStage._state(ctx)
        return bool(state.get("enable", False)) and bool(state.get("ground.enable", False))

    def _rect(self, draws: Any, index: int, ctx: Any, width: int,
              height: int,
              screen_rect: Any = None) -> Optional[Tuple[int, int, int, int]]:
        """``ArpDrawSet.screen_rect`` clamped into the viewport, or ``None``.

        A draw whose projected box is degenerate or behind the camera shades nothing.
        SPEC 6.5 asks for that to be counted rather than silent, so ``None`` leaves the
        draw out and ``_encode``'s counter says how many went that way. ``screen_rect``
        may be handed in pre-read: the per record loop asks for it several hundred times
        a frame, and the ``getattr`` is the same answer every time.
        """
        if screen_rect is None:
            screen_rect = getattr(draws, "screen_rect", None)
        if screen_rect is None:
            self._note("ArpDrawSet has no screen_rect(index, ctx) (SPEC 6.5)")
            return None
        try:
            rect = screen_rect(index, ctx)
        except Exception as exc:
            self._note("screen_rect(%d) failed: %s" % (index, _one_line(exc)))
            return None
        if rect is None:
            return None
        x = int(rect[0])
        y = int(rect[1])
        w = int(rect[2])
        h = int(rect[3])
        x = max(0, min(x, width))
        y = max(0, min(y, height))
        w = max(0, min(w, width - x))
        h = max(0, min(h, height - y))
        if w <= 0 or h <= 0:
            return None
        return (x, y, w, h)


#: dev6 builds one of each per session and calls them in this order (SPEC 5 steps 3, 5).
STAGE_CLASSES: Tuple[type, ...] = (ArpVisibilityStage, ArpGroundStage, ArpShadeStage)
