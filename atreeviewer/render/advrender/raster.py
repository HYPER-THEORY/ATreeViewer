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
#: float32x4 attribute at offset 0 (slot 0 of the record). ``arp_vertices`` is the same
#: bytes this pass already reads as storage through ``(vertex_base + index) * 8u``; the
#: fixed-function fetch and that expression name the same record because
#: ``ArpDraw.vertex_base`` is the offset the merged stream was staged with, which is also
#: what ``arp_shade.wgsl`` rebuilds its triangle from.
INDEXED_VERTEX_STATE = {
    "array_stride": VERTEX_RECORD_BYTES,
    "step_mode": wgpu.VertexStepMode.vertex,
    "attributes": [{"format": "float32x4", "offset": 0, "shader_location": 0}],
}

#: The id ``arp_ground.wgsl`` writes, and the sentinel the shading pass uses for the
#: ground's extra call. Same number, and ``params.GROUND_PLANE_ID`` is its owner.
ARP_GROUND_ID = GROUND_PLANE_ID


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
        self._counters: Dict[str, int] = {"frames": 0, "draws": 0, "draws_skipped": 0}
        self._shader_module: Any = None
        self._pipelines: Dict[Any, Any] = {}
        self._dead = False
        self._failure = ""
        self._set_key: Optional[Tuple[Any, ...]] = None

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

    def _write(self, buffer: Any, payload: bytes) -> None:
        self._device.queue.write_buffer(buffer, 0, payload)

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

    def _module(self) -> Any:
        if self._shader_module is None:
            self._shader_module = _loader().module_for(self._device, self.SHADER, self.INCLUDES)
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
    """

    LABEL = "arp-visibility"
    SHADER = "arp_mesh"
    INCLUDES: Tuple[str, ...] = ()
    #: The indexed entry points live in a file of their own so that the shipped module
    #: keeps compiling on a device that has not asked for ``primitive-index``: a module
    #: that mentions the builtin -- or its enable directive -- is refused at PARSE time,
    #: whatever entry point is asked for. Its chain is arp_abi.wgsl alone: SPEC 14 treats a
    #: file that declares bindings as an entry file and refuses to include it, so
    #: ``arp_mesh.wgsl`` cannot be one, and the three shared lines are a verbatim copy that
    #: the visibility tests pin equal.
    INDEXED_SHADER = "arp_mesh_indexed"
    INDEXED_INCLUDES: Tuple[str, ...] = ()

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
        # The per draw set loop plan: every record's count, variant, bases and flags read
        # once per set instead of once per frame per record. Keyed like the ao lane's box
        # cache -- (id(draws), cache_revision_of(ctx), indexed) -- so an orbit reuses it
        # and a content change pays the walk again. See ``_encode``.
        self._vis_plan: Optional[Tuple[Any, Tuple[tuple, ...]]] = None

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
        """The shipped drop, plus the indexed group that names this draw set's scratch.

        The indexed pipelines and their layout are device objects and stay; the bind
        group does not, so it goes in the set bucket with ``_g0``.
        """
        _RasterStage._drop_set(self)
        self._indexed_group0 = None
        self._vis_plan = None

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
        self._note("indexed visibility disabled, non indexed draw kept: %s"
                   % _one_line(exc))

    def _bind_merged(self, render_pass: Any, draws: Any) -> bool:
        """Bind the merged streams for the indexed variants; ``False`` when they are off.

        One pair of calls for the whole pass, which is the reason the ranges are offsets:
        the same shape ``shadow.py``'s caster paint uses on the same two buffers.
        """
        if not self._indexed_pipelines:
            return False
        vertex = getattr(draws, "vertex_buffer", None)
        index = getattr(draws, "index_buffer", None)
        if vertex is None or index is None or self._indexed_group0 is None:
            self._note("indexed visibility skipped for this frame: the draw set carries "
                       "no merged vertex and index buffer to bind")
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
        """Group 0, group 3 and the scratch array for one draw set."""
        key = self._set_key_of(draws, ctx)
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
        count = max(len(self._records(draws)), 1)
        self._camera_buffer = self._uniform(
            "_camera_buffer", "arp-visibility-camera", CAMERA_BYTES)
        scratch = self._uniform("_scratch_buffer", "arp-visibility-scratch",
                                SCRATCH_STRIDE * count)
        self._write(scratch, _scratch_rows([(index, 0, 0, 0) for index in range(count)]))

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
            self._layout_pair = (layout0, layout3)
            # Groups 1 and 2 are the shipped renderer's; this pass reads neither, but a
            # pipeline layout names every group up to the highest one it uses.
            self._pipeline_layout = self._track(self._device.create_pipeline_layout(
                label="arp-visibility-pipeline",
                bind_group_layouts=[layout0, self._empty_layout(),
                                    self._empty_layout(), layout3],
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
                    ],
                ))
                self._indexed_pipeline_layout = self._track(
                    self._device.create_pipeline_layout(
                        label="arp-visibility-pipeline-indexed",
                        bind_group_layouts=[self._indexed_layout0, self._empty_layout(),
                                            self._empty_layout(), layout3],
                    ))
        layout0, layout3 = self._layout_pair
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
        if self._indexed_pipeline_layout is not None:
            # The same three resources as ``_g0``, against the layout that lets the
            # fragment read them: a bind group belongs to the layout it was created for,
            # so the indexed pipelines get their own object.
            self._indexed_group0 = self._track_set(self._device.create_bind_group(
                label="arp-visibility-g0-indexed-group",
                layout=self._indexed_layout0,
                entries=[
                    {"binding": 0, "resource": self._camera_buffer},
                    {"binding": 4, "resource": buffers["table_buffer"]},
                    {"binding": 5, "resource": {"buffer": scratch, "size": SCRATCH_BYTES}},
                ],
            ))
        self._set_key = key
        self._counters["draw_set_switches"] = self._counters.get("draw_set_switches", 0) + 1

    def _encode(self, encoder: Any, ctx: Any, targets: Any) -> None:
        width, height = self._extent(targets)
        self._build_resources(self._draw_set(ctx), ctx)
        self._write(self._camera_buffer,
                    _block(getattr(ctx, "camera", None), CAMERA_BYTES, "ArpCamera"))
        draws = self._draw_set(ctx)
        records = self._records(draws)

        # The pass is opened even with an empty draw set: its load ops are what clear the
        # id buffer and the depth plane, and arp_ground.wgsl reads that clear as "sky".
        render_pass = encoder.begin_render_pass(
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
            empty = self._empty_group()
            render_pass.set_bind_group(1, empty)
            render_pass.set_bind_group(2, empty)
            render_pass.set_bind_group(3, self._g3)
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
            indexed = self._bind_merged(render_pass, draws)
            tables = self._indexed_pipelines if indexed else self._pipelines
            group = self._indexed_group0 if indexed else self._g0
            # The loop inputs are a per draw set product: every record's count, variant,
            # bases and flags read once per set, not once per frame per record. The key
            # names the set and the content it reports, so an orbit reuses the plan and a
            # content change pays the walk again; ``indexed`` is in the key because the
            # variant table it indexes into is the indexed one only when the merge bound.
            plan_key = (id(draws), cache_revision_of(ctx), indexed)
            plan = (self._vis_plan[1] if self._vis_plan is not None
                    and self._vis_plan[0] == plan_key else None)
            if plan is None:
                plan = tuple(
                    (
                        int(getattr(record, "index_count", 0) or 0),
                        self._variant(record),
                        int(getattr(record, "index_base", 0) or 0),
                        int(getattr(record, "vertex_base", 0) or 0),
                        bool(int(getattr(record, "flags", 0) or 0) & ARP_FLAG_VOXEL),
                        bool(getattr(record, "analytic", False)),
                    )
                    for record in records
                )
                self._vis_plan = (plan_key, plan)
            # The scratch bound is monotonic in the row index, so the largest row decides
            # for all of them: when it fits, no row needs the per record check that used
            # to run 292 times a frame. When it does not, the per record check stays --
            # only reachable if dev2's record count and the table disagree.
            rows = len(records)
            lane_ok = bool(rows) and (
                (rows - 1) * SCRATCH_STRIDE + SCRATCH_BYTES <= self._scratch_buffer.size)
            drawn = 0
            skipped = self._counters.get("draws_skipped", 0)
            pipeline_binds = self._counters.get("pipeline_binds", 0)
            index_slots = self._counters.get("index_slots", 0)
            primitives = self._counters.get("primitives", 0)
            vertex_records = self._counters.get("vertex_records", 0)
            vertex_slots = self._counters.get("vertex_slots", 0)
            skipped0, binds0 = skipped, pipeline_binds
            index0, prim0 = index_slots, primitives
            vrec0, vslot0 = vertex_records, vertex_slots
            for index, row in enumerate(plan):
                count, variant, index_base, vertex_base, voxel_row, analytic = row
                if count <= 0:
                    skipped += 1
                    if analytic:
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
                    continue
                if not lane_ok and index * SCRATCH_STRIDE + SCRATCH_BYTES > \
                        self._scratch_buffer.size:
                    skipped += 1
                    self._note("draw %d has no scratch lane" % index)
                    continue
                pipeline = tables[variant]
                if pipeline is not bound_pipeline:
                    render_pass.set_pipeline(pipeline)
                    bound_pipeline = pipeline
                    pipeline_binds += 1
                render_pass.set_bind_group(0, group, [index * SCRATCH_STRIDE])
                if indexed:
                    # ``index_base`` is the offset of this range in the merged index list
                    # and ``vertex_base`` the offset of its attribute records in the
                    # merged vertex stream, so base_vertex turns the geometry-local
                    # indices ``sources.py`` copied verbatim back into merged ones -- the
                    # rule ``shadow._draw_range`` states for these same two buffers.
                    render_pass.draw_indexed(count, 1, index_base, vertex_base, 0)
                    index_slots += count
                    primitives += count // 3
                    # The bound on what the vertex stage is asked to do. A voxel row is
                    # the CPU expanded box soup ``voxel._BOX_TRIANGLES`` stages: 8 records
                    # and 36 indices per box, so its range reaches exactly
                    # ``index_count * 8 / 36`` records whatever the order. A mesh row is
                    # counted at its index slots because nothing in ``ArpDraw`` says how
                    # far its list shares records, and a bound has to come from the ABI.
                    vertex_records += (count // 36) * 8 if voxel_row else count
                else:
                    # Vertices, one per index slot: the draw is deliberately non indexed,
                    # so ``index_count`` is the count argument and not an index buffer
                    # range. This is the shipped form, kept for a device whose
                    # ``features`` do not carry ``primitive-index``.
                    render_pass.draw(count, 1, 0, 0)
                    vertex_slots += count
                drawn += 1
            # A counter that did not move this frame is not written: the arms are told
            # apart by which keys a frame's stats carries at all, so the loop keeps the
            # old inline rule of touching a counter only when it counted something.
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
            if vertex_slots != vslot0:
                self._counters["vertex_slots"] = vertex_slots
        finally:
            render_pass.end()
        self._counters["draws"] = drawn
        self._counters["frames"] += 1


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
        self._neutral_sampler: Any = None
        self._neutral_texture: Any = None
        self._neutral_group_cached: Any = None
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
            label="arp-shade-g1",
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
            label="arp-shade-g2",
            entries=[
                _sampler_entry(0, stages),
                _texture_entry(1, stages, wgpu.TextureSampleType.float),
                _texture_entry(2, stages, wgpu.TextureSampleType.float),
                _buffer_entry(3, stages, MATERIAL_SIZE,
                              wgpu.BufferBindingType.read_only_storage),
            ],
        )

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

    def _shadow_sampler(self) -> Any:
        """A clamp-to-edge filtering sampler for the shadow map.

        Not the material library's: that one repeats, which is right for a UV that walks
        off the end of a texture map and wrong for a shadow map whose edge is the edge of
        the light's frustum. Permanent because nothing in the scene changes it.
        """
        if self._neutral_sampler is None:
            self._neutral_sampler = self._track(self._device.create_sampler(
                label="arp-shade-shadow-sampler",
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
        is unbound (``renderer.py``'s module docstring, and SPEC 4).
        """
        if self._neutral_group_cached is not None:
            return self._neutral_group_cached
        device = self._device
        if self._neutral_texture is None:
            self._neutral_texture = self._track(device.create_texture(
                label="arp-shade-neutral-texture", size=(1, 1, 1),
                dimension=wgpu.TextureDimension.d2, format="rgba8unorm", sample_count=1,
                usage=int(wgpu.TextureUsage.TEXTURE_BINDING) | int(wgpu.TextureUsage.COPY_DST),
            ))
            device.queue.write_texture(
                {"texture": self._neutral_texture, "mip_level": 0,
                 "origin": {"x": 0, "y": 0, "z": 0}},
                bytes((255, 255, 255, 255)),
                {"bytes_per_row": 4, "rows_per_image": 1}, (1, 1, 1))
        buffer = self._storage("_neutral_buffer", "arp-shade-neutral-material",
                               bytes(MATERIAL_SIZE))
        group = device.create_bind_group(
            label="arp-shade-g2-neutral",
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
            g0 = self._g0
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
            bound_group = None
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
                            # have refused; keep its counter, then refuse it the same way.
                            self._count_rect(rect, entry[1])
                            rect = None
                        elif entry[1]:
                            # A viewport straddler keeps its expanded counter.
                            self._count_rect(rect, entry[1])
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
                render_pass.set_scissor_rect(*rect)
                render_pass.set_bind_group(0, g0, [index * SCRATCH_STRIDE])
                if group is not bound_group:
                    # A row that follows a row of the same material binds the same group
                    # object again; re-recording that call changes no texel and only spends
                    # a driver round trip, so it is elided -- the same bound-material elision
                    # the shipped renderer's loop makes. The first row always binds because
                    # ``bound_group`` starts empty, and the ground call below rebinds
                    # unconditionally exactly as it always did.
                    render_pass.set_bind_group(2, group)
                    bound_group = group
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
                render_pass.set_bind_group(0, self._g0, [count * SCRATCH_STRIDE])
                render_pass.set_bind_group(2, self._neutral_group())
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
