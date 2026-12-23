"""MSAA acceptance suite for atreeviewer.render.

Runnable three ways, no pytest:

    python tests/test_render_msaa.py
    python tests/test_render_msaa.py -v
    python -m unittest tests.test_render_msaa -v

What this file is
-----------------

The frozen contract for 4x multisampling, written as executable assertions before
the implementation exists. Cases are therefore EXPECTED TO FAIL on a tree that has
not landed MSAA yet: a failure here names a contract the render layer still owes,
never a bug in the assertion. Each case says which contract line it guards in its
own docstring, and every assertion goes through a harness ``assert_*`` so the
message carries the contract phrase rather than a bare ``assertEqual`` diff.

The approved decisions this suite encodes:

1. Exactly four samples are requested. No runtime switch, no environment variable,
   no public setter -- so nothing here may *ask* for a sample count, it can only
   observe the one the renderer chose.
2. The geometry pass draws into a new multisampled colour+depth pair and resolves
   into the existing single-sample view. The canvas format and its sample count are
   untouched, so the observable surface is the renderer, not the target.
3. On by default, silent internal fallback to 1x when probing or creation fails,
   and a reader must be able to tell "fell back" from "really running": that is what
   ``sample_count`` plus the three ``stats`` keys are for.
4. The leaf alpha cutout is unchanged -- every ``discard`` stays, and
   ``alpha_to_coverage_enabled`` is False on every pipeline. A2C would turn a cutout
   into a coverage blend, which is a different picture, not a smoother one.
5. The "one tint layer per pixel" stencil invariant survives because the tint moves
   to a *single-sample* pass after the resolve.
6. The debug overlay moves to that same post-resolve single-sample pass so glyph
   edges stay sharp.
7. MSAA textures follow the existing ``_ensure_targets`` size-cache semantics.
8. Pixel baselines are re-frozen, and a baseline alone only proves "the picture did
   not change". :meth:`MsaaEdgeQualityTest.test_diagonal_edge_beats_the_single_sample_baseline`
   is the case that proves the picture got *better*.

How the single-sample reference is obtained
-------------------------------------------

Decision 1 forbids a sample-count switch, so after the implementation lands there is
no supported way to ask a renderer for a 1x frame. Rather than freeze a stale pixel
table, this suite builds the reference by *degrading the device*: a forwarder whose
``create_texture`` ignores a ``sample_count`` argument and whose ``create_render_pipeline``
rewrites ``multisample["count"]`` to 1, plus dropping any ``resolve_target`` that would
then name a non-multisampled attachment. That is exactly what an MSAA-incapable adapter
produces, it needs no cooperation from the renderer, and it is reproducible on any
machine -- which is why the edge discriminant below is measured against a live frame
rather than a constant copied from a log.

The frozen numbers in :data:`FROZEN_SINGLE_SAMPLE_EDGE` are the *cross-check* on that
reference: they are what the current ``main`` path yields for this scene on the
development adapter (NVIDIA RTX 4070 SUPER, Vulkan), and a reference frame that no
longer matches them means the scene stopped being the scene this metric was calibrated
on. Re-measure with::

    python -m unittest tests.test_render_msaa.MsaaEdgeQualityTest -v

GPU cases skip with a reason when no device exists (the ``test_render_debug`` /
``test_render_selection_highlight`` idiom), while the structural cases that read a
descriptor -- and the device-module probes -- run anywhere ``wgpu`` imports.
"""

from __future__ import annotations

import contextlib
import inspect
import os
import sys
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import wgpu  # noqa: E402

from tests import harness  # noqa: E402
from atreeviewer.render import _fake, camera_util, channels, offscreen  # noqa: E402
from atreeviewer.render import background as background_model  # noqa: E402
from atreeviewer.render import debug_overlay as debug_overlay_module  # noqa: E402
from atreeviewer.render import device as device_util  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render import voxel_compute as voxel_compute_module  # noqa: E402
from atreeviewer.render.geometry import RenderItem  # noqa: E402
from atreeviewer.render.materials_gpu import DEFAULT_ALPHA_CLIP  # noqa: E402
from atreeviewer.render.renderer import (  # noqa: E402
    NO_BACKGROUND_CLEAR,
    ViewerRenderer,
)

WIDTH, HEIGHT = 320, 240

#: The sample count decision 1 froze. Read from the device module where the contract
#: put it, with the literal as the fallback so a module that lost the constant fails
#: its own surface case instead of silently accepting any renderer.
REQUESTED_SAMPLES = 4

#: Horizontal pixel runs examined by the edge metric: inside the frame border so a
#: target edge cannot be mistaken for a shape edge, across the whole width otherwise.
EDGE_SPAN = (40, 280)

#: A step this large a fraction of the shape's own luminance is an unresolved cliff.
#: Four geometric samples can only land on 0, 1/4, 2/4, 3/4 or 1 coverage, so the widest
#: step a resolved shallow edge may show is half the peak; a single sample shows the whole
#: jump. 0.8 sits between the two: above anything a resolve can produce, below the cliff
#: an unresolved boundary always leaves.
CLIFF_FRACTION = 0.8

#: The band that counts as a partial tone: strictly inside the two end colours.
#: These fractions must straddle 0.5 -- the widest step a four sample resolve may
#: produce -- so that 1/4, 1/2 and 3/4 coverage all read as intermediate while the
#: bare background and the full shape do not.
PARTIAL_BAND = (0.15, 0.85)

#: What today's single-sample path yields for :func:`_edge_scene` on the development
#: adapter, measured three times with identical output. Guards the reference frame, not
#: the claim: see the module docstring for why the claim itself is measured live.
FROZEN_SINGLE_SAMPLE_EDGE = {
    "hard_rows": 47,
    "row_step_sum": 7974.3,
    "max_step": 169.7,
    "intermediate": 0,
    "peak": 169.66666666666666,
}

#: Exact interior colours of the fake brick voxel under the compute backend, one eroded
#: block, background off, frozen twice identically on ``main``. The voxel resolve writes
#: a colour per pixel, so multisampling has to leave this set untouched: an extra entry
#: here means the resolve blend invented tones the geometry never had.
FROZEN_VOXEL_INTERIOR_COLORS = [
    (144, 145, 253, 255),
    (153, 145, 251, 255),
    (168, 155, 245, 255),
    (179, 154, 241, 255),
    (191, 160, 233, 255),
]

#: From ``test_render_selection_highlight``: the residual of one ``HIGHLIGHT_ALPHA``
#: layer, and the smallest channel span that carries usable signal. Kept local and
#: unmodified so this file cannot move that suite's numbers.
LAYER_SLACK = 0.06
FRACTION_MIN_DELTA = 12.0

_STATE = {}


# ---------------------------------------------------------------------------
# scenes
# ---------------------------------------------------------------------------


def _edge_scene(representation_index=1):
    """A screen-quad with one deliberately shallow diagonal boundary.

    The fourth vertex is 0.8 world units above the third, so the bottom edge crosses the
    frame at roughly 11 degrees instead of meeting a pixel border. A shallow edge is what
    multisampling is for: at one sample per pixel that boundary can only be a staircase of
    all-or-nothing rows, and the resolve is the only thing that can put a partial value in
    one of those pixels.

    Winding is counter clockwise seen from +Z because ``FakeMaterialParams`` defaults
    ``two_sided`` to False and the material's answer wins over the renderer fallback --
    the wrong order gives a culled quad and a silently vacuous metric.
    """
    positions = np.array(
        [[-2.0, 1.0, 0.0], [2.0, 1.0, 0.0],
         [2.0, -1.0, 0.0], [-2.0, -0.2, 0.0]],
        np.float32,
    )
    return _fake.FakeGeometry(
        representation_index=representation_index,
        kind="mesh",
        space="local",
        lod_error=0.0,
        positions=positions,
        indices=np.array([0, 2, 1, 0, 3, 2], np.uint32),
        normals=np.tile(np.array([0.0, 0.0, 1.0], np.float32), (4, 1)),
        tangents=np.tile(np.array([1.0, 0.0, 0.0, 1.0], np.float32), (4, 1)),
        colors=np.tile(np.array([1.0, 1.0, 1.0, 1.0], np.float32), (4, 1)),
        uv_sets=[np.zeros((4, 2), np.float32)],
        element_material=np.zeros((2,), np.uint32),
        bounds=np.stack([positions.min(axis=0), positions.max(axis=0)]).astype(
            np.float32
        ),
    )


def _front_pose():
    """The head on view and projection :func:`_front_camera` installs.

    Spelled out separately so :class:`MsaaBackgroundTest` can hand the same camera to the
    CPU ramp model: the dither gate compares the painted frame against what this pose should
    produce, and a second copy of the numbers would drift the moment one is retuned.
    """
    view = camera_util.look_at([0.0, 0.0, 3.0], [0.0, 0.0, 0.0])
    proj = camera_util.perspective(50.0, WIDTH / HEIGHT, 0.1, 50.0)
    return view, proj


def _front_camera(renderer):
    """A head on view of the xy plane, so the quad's edge stays a screen diagonal.

    ``fit_view`` raises the eye, which turns the shallow edge into a near horizontal band
    and makes the row metric read the frame border instead of the boundary.
    """
    view, proj = _front_pose()
    eye = np.array([0.0, 0.0, 3.0], np.float32)
    renderer.set_camera(view, proj, eye)
    return (view, proj, eye)


# ---------------------------------------------------------------------------
# device forwarders: one that records, one that degrades to a single sample
# ---------------------------------------------------------------------------


class _QueueForwarder:
    """Forwards the queue and counts the batches submitted, so "one submit" is checkable.

    The renderer caches ``device.queue`` in ``__init__``, which is why the spy hands out
    this object eagerly rather than on attribute miss: whichever way the renderer reads
    the queue, it gets the counted one.
    """

    def __init__(self, target, owner):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_owner", owner)

    def submit(self, batches):
        record = object.__getattribute__(self, "_owner")
        record.submits += 1
        record.submit_sizes.append(len(batches) if batches is not None else 0)
        return getattr(object.__getattribute__(self, "_target"), "submit")(batches)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_target"), name)


class _DeviceRecorder:
    """Forwards every call and keeps the descriptor each returned object was built from.

    A wgpu ``GPUTextureView`` exposes only ``label``, ``size``, ``texture`` and ``uid``,
    and a ``GPURenderPipeline`` only ``label`` and ``uid``: neither reports the sample
    count it was created with. That is why the assertions read descriptors off this
    recorder instead of bound objects, and why ``view.texture`` identity is the join key
    between an attachment and the texture that owns it.

    ``degrade`` makes this the reference device: multisampled textures are built single
    sampled, every pipeline is built at one sample, and a ``resolve_target`` that would
    consequently name a non-multisampled attachment is dropped. The renderer is not asked
    to cooperate, so what the degraded frame shows is what an adapter without MSAA shows.

    Everything is forwarded through :class:`atreeviewer.render._fake.MsaaProbeDevice`, so the
    structural verdict on a frame -- attachment shapes, resolve targets, copies -- is available
    from the shipped probe as well as from these records, and the two can be required to agree
    instead of leaving this class as the only witness. The recorder is not replaced by the
    probe, because the probe does four things this suite needs and does not do: it cannot
    degrade a device, it does not track ``_release`` (case 9), it does not count encoders or
    submits (case 4), and it normalises an absent ``alpha_to_coverage_enabled`` to ``False``
    where case 7 asserts the key is actually named.
    """

    def __init__(self, target, degrade=False):
        probe = _fake.MsaaProbeDevice(target)
        object.__setattr__(self, "_target", probe)
        object.__setattr__(self, "probe", probe)
        object.__setattr__(self, "_degrade", bool(degrade))
        object.__setattr__(self, "textures", [])
        object.__setattr__(self, "texture_records", {})
        object.__setattr__(self, "pipeline_records", {})
        object.__setattr__(self, "pipelines", [])
        object.__setattr__(self, "passes", [])
        object.__setattr__(self, "encoders", 0)
        object.__setattr__(self, "submits", 0)
        object.__setattr__(self, "submit_sizes", [])
        object.__setattr__(self, "view_sample", {})
        object.__setattr__(
            self, "queue", _QueueForwarder(target.queue, self)
        )

    # -- helpers ----------------------------------------------------------

    def _degrading(self):
        return bool(object.__getattribute__(self, "_degrade"))

    def texture_of(self, view):
        """The create kwargs of the texture a view belongs to, or None if unseen."""
        texture = getattr(view, "texture", None)
        if texture is None:
            return None
        return object.__getattribute__(self, "texture_records").get(id(texture))

    def pipelines_built(self, *fragments):
        """Recorded pipeline descriptors whose label contains any fragment."""
        out = []
        for entry in object.__getattribute__(self, "pipelines"):
            label = str(entry["kwargs"].get("label", "")).lower()
            if not fragments or any(f.lower() in label for f in fragments):
                out.append(entry)
        return out

    def pass_for(self, fragment):
        """Recorded passes whose bound pipeline label contains ``fragment``."""
        out = []
        for record in object.__getattribute__(self, "passes"):
            for bound in record["bound"]:
                if fragment.lower() in str(bound["label"]).lower():
                    out.append(record)
                    break
        return out

    # -- device surface ---------------------------------------------------

    def __getattr__(self, name):
        target = object.__getattribute__(self, "_target")
        value = getattr(target, name)
        if name == "create_texture" and callable(value):
            return self._make_texture(value)
        if name == "create_render_pipeline" and callable(value):
            return self._make_pipeline(value)
        if name == "create_command_encoder" and callable(value):
            return self._make_encoder(value)
        return value

    def _make_texture(self, real):
        def create(*args, **kwargs):
            if self._degrading() and int(kwargs.get("sample_count") or 1) > 1:
                kwargs["sample_count"] = 1
            texture = real(*args, **kwargs)
            record = dict(kwargs)
            record["position"] = len(object.__getattribute__(self, "textures"))
            record["released"] = False
            object.__getattribute__(self, "textures").append(record)
            object.__getattribute__(self, "texture_records")[id(texture)] = record
            real_release = getattr(texture, "_release", None)
            if callable(real_release):
                def release(*ra, _fn=real_release, _rec=record, **rk):
                    _rec["released"] = True
                    return _fn(*ra, **rk)

                texture._release = release
            return texture

        return create

    def _make_pipeline(self, real):
        def create(*args, **kwargs):
            if self._degrading():
                multisample = dict(kwargs.get("multisample") or {})
                multisample["count"] = 1
                kwargs["multisample"] = multisample
            pipeline = real(*args, **kwargs)
            entry = {"pipeline": pipeline, "kwargs": kwargs,
                     "order": len(object.__getattribute__(self, "pipelines"))}
            object.__getattribute__(self, "pipelines").append(entry)
            object.__getattribute__(self, "pipeline_records")[id(pipeline)] = kwargs
            return pipeline

        return create

    def _make_encoder(self, real):
        def create(*args, **kwargs):
            encoder = real(*args, **kwargs)
            object.__setattr__(
                self, "encoders", object.__getattribute__(self, "encoders") + 1
            )
            real_begin = encoder.begin_render_pass

            def begin(*ba, **bk):
                record = self._record_pass(bk if bk else (ba[0] if ba else {}))
                object.__getattribute__(self, "passes").append(record)
                render_pass = real_begin(*ba, **bk)
                self._wrap_pass(render_pass, record)
                return render_pass

            encoder.begin_render_pass = begin
            return encoder

        return create

    def _record_pass(self, kwargs):
        """Normalise one ``begin_render_pass`` descriptor into what the contract names."""
        degrade = self._degrading()
        attachments = []
        for attachment in kwargs.get("color_attachments") or []:
            if not isinstance(attachment, dict):
                continue
            view = attachment.get("view")
            resolve = attachment.get("resolve_target")
            if degrade and resolve is not None:
                # A single sampled attachment may not name a resolve target, and the
                # reference device builds every texture at one sample.
                resolve = None
                attachment = dict(attachment, resolve_target=None)
            owner = self.texture_of(view)
            resolve_owner = self.texture_of(resolve) if resolve is not None else None
            attachments.append({
                "view": view,
                "resolve": resolve,
                "kwargs": attachment,
                "samples": int((owner or {}).get("sample_count") or 1),
                "resolve_samples": (
                    int((resolve_owner or {}).get("sample_count") or 1)
                    if resolve is not None else None
                ),
                "label": str((owner or {}).get("label", "")),
                "format": str((owner or {}).get("format", "")),
            })
        depth = kwargs.get("depth_stencil_attachment")
        depth_record = None
        if isinstance(depth, dict) and depth.get("view") is not None:
            owner = self.texture_of(depth["view"])
            depth_record = {
                "view": depth["view"],
                "kwargs": depth,
                "samples": int((owner or {}).get("sample_count") or 1),
                "label": str((owner or {}).get("label", "")),
                "format": str((owner or {}).get("format", "")),
            }
        return {"attachments": attachments, "depth": depth_record, "bound": []}

    def _wrap_pass(self, render_pass, record):
        real_set_pipeline = render_pass.set_pipeline

        def set_pipeline(pipeline, *rest, **kw):
            kwargs = object.__getattribute__(self, "pipeline_records").get(
                id(pipeline), {}
            )
            record["bound"].append({
                "id": id(pipeline),
                "label": str(kwargs.get("label", getattr(pipeline, "label", ""))),
                "multisample": dict(kwargs.get("multisample") or {}),
            })
            return real_set_pipeline(pipeline, *rest, **kw)

        render_pass.set_pipeline = set_pipeline


def _gpu(case):
    """Skip a whole GPU test class with a reason when there is no device."""

    @unittest.skipIf(bool(_STATE.get("skip")), "no wgpu device: %s" % _STATE.get("skip"))
    class _Test(case):
        pass

    _Test.__name__ = case.__name__
    _Test.__qualname__ = case.__qualname__
    return _Test


def setUpModule():
    try:
        _adapter, device, _queue = device_util.get_device()
    except Exception as exc:  # pragma: no cover - environment dependent
        _STATE["skip"] = renderer_module.sanitize(str(exc))
        return
    _STATE["skip"] = None
    _STATE["device"] = device


def tearDownModule():
    _STATE.clear()


# ---------------------------------------------------------------------------
# assertion helpers
# ---------------------------------------------------------------------------


def edge_profile(array, span=EDGE_SPAN, fraction=CLIFF_FRACTION):
    """Luminance step statistics across every horizontal pixel run.

    Self calibrating: ``peak`` is the median luminance of the pixels the shape actually
    covers, and every threshold is a fraction of it, so a material or channel change moves
    the scale and not the verdict.

    The physical claim is about amplitude and about partial tones, not about step count. A
    one sample boundary is a cliff: some pixel goes from 0 to peak inside a single step, so
    ``hard_rows`` equals the number of rows the edge crosses and no pixel holds anything but
    the two end colours. Four geometric samples land on 0, 1/4, 2/4, 3/4 or 1 coverage, so
    a step of the whole peak cannot survive a resolve and ``intermediate`` -- pixels holding
    a genuine partial tone -- rises from zero. Counting raw steps alone would be wrong in
    both directions: a shallow edge gains rows that now carry transitions, so the
    discriminator is the amplitude ceiling together with the existence of partials.
    """
    array = np.asarray(array)
    if array.ndim != 3 or array.shape[2] < 3:
        harness.fail("edge_profile needs an (H, W, 4) uint8 frame, got %s"
                     % (array.shape,))
    lum = array[..., :3].astype(np.float64).mean(axis=2)
    covered = lum[array[..., 3] > 10]
    if covered.size == 0:
        harness.fail(
            "the edge scene drew nothing, so the step metric would describe an empty "
            "frame rather than an antialiased one"
        )
    peak = float(np.median(covered))
    lo, hi = span
    run = lum[:, lo:hi]
    steps = np.abs(np.diff(run, axis=1))
    per_row = steps.max(axis=1) if steps.size else np.zeros(lum.shape[0])
    threshold = peak * fraction
    band_lo, band_hi = peak * PARTIAL_BAND[0], peak * PARTIAL_BAND[1]
    return {
        "peak": peak,
        "max_step": float(steps.max()) if steps.size else 0.0,
        "hard_rows": int(np.count_nonzero(per_row > threshold)),
        "row_step_sum": float(per_row.sum()),
        "intermediate": int(np.count_nonzero((run > band_lo) & (run < band_hi))),
    }


def _describe_edge(profile):
    return "peak=%.1f max_step=%.1f hard_rows=%d row_step_sum=%.1f intermediate=%d" % (
        profile["peak"], profile["max_step"], profile["hard_rows"],
        profile["row_step_sum"], profile["intermediate"],
    )


def _banding_stats(pixels):
    """How posterised a frame looks: solid rows, worst modal row share, distinct colours.

    The same three numbers :mod:`tests.test_render_channels` gates the background ramp on
    (``test_render_channels.py:351``, used by ``test_the_empty_ramp_is_dithered_and_repeats``),
    restated here rather than imported because no suite in this repo imports another and the
    ramp sizes differ. They are per frame, not absolute brightness, so a window or camera
    change moves the numbers and not the verdict -- which is exactly what the old
    "distinct colours must exceed the row count" guess lacked: at 320x240 the dithered ramp
    measures 189 colours against 240 rows, so that bound was unreachable even at one sample.
    """
    rgb = np.rint(np.asarray(pixels[..., :3], dtype=np.float64)).astype(np.int32)
    packed = (rgb[:, :, 0] << 16) | (rgb[:, :, 1] << 8) | rgb[:, :, 2]
    solid_rows = 0
    worst_modal_share = 0.0
    for row in packed:
        counts = np.unique(row, return_counts=True)[1]
        share = float(counts.max()) / float(row.size)
        worst_modal_share = max(worst_modal_share, share)
        if share >= 0.999:
            solid_rows += 1
    return {
        "solid_rows": solid_rows,
        "worst_modal_share": worst_modal_share,
        "distinct_colors": int(np.unique(packed).size),
    }


def _describe_banding(stats):
    return "solid_rows %d, worst row share %.4f, %d distinct colours" % (
        stats["solid_rows"], stats["worst_modal_share"], stats["distinct_colors"],
    )


def _stats_msaa(stats, key):
    """A stats MSAA key, or a failure that names the contract line that is missing it."""
    if key not in stats:
        harness.fail(
            'contract "stats() gains msaa_requested / msaa_samples / msaa_fallback": '
            "stats() has no %r key, it reported %s" % (key, sorted(stats))
        )
    return stats[key]


def _fresh_renderer(case, device=None, degrade=False, edge=True):
    """A private renderer on the shared device, wrapped in a :class:`_DeviceRecorder`.

    The recorder has to be the *constructor* device because ``_build_pipelines`` runs
    inside ``ViewerRenderer.__init__``; a recorder attached afterwards sees only the
    lazily built highlight and overlay pipelines. Returns ``(renderer, recorder)``.

    ``degrade`` builds the single-sample reference described in the module docstring.
    ``edge`` loads the diagonal quad, otherwise the two object fake scene (cube plus
    brick voxels) that the tint and voxel cases need.
    """
    target = device or _STATE["device"]
    recorder = _DeviceRecorder(target, degrade=degrade)
    renderer = ViewerRenderer(recorder, "rgba8unorm", WIDTH, HEIGHT)
    if case is not None:
        case.addCleanup(renderer.dispose)
    if edge:
        renderer.set_materials(
            _fake.material_table(count=2, color=(0.9, 0.9, 0.9, 1.0))
        )
        entry = renderer.geometry_cache.upload(
            _edge_scene(), np.eye(4, dtype=np.float32)
        )
        renderer.set_items([RenderItem(geo=entry, node=1, representation_index=1)])
        _front_camera(renderer)
    else:
        (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
        cube_geo = renderer.geometry_cache.upload(cube, transforms[0])
        voxel_geo = renderer.geometry_cache.upload(voxels, transforms[1])
        renderer.set_materials(materials)
        renderer.set_items([
            RenderItem(geo=cube_geo, node=1, representation_index=1),
            RenderItem(geo=voxel_geo, node=2, representation_index=2),
        ])
        bounds = _fake.transformed_bounds([cube, voxels], transforms)
        renderer.set_camera(*camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3])
        renderer.set_debug_source(_fake.node_table())
    renderer.set_background_enabled(False)
    renderer.set_debug_layers([])
    renderer.set_debug_selection([])
    renderer.set_selection_highlight(False)
    return renderer, recorder


def _frame(renderer):
    """Render once and copy the readback, so the next frame cannot rewrite it."""
    renderer.render()
    return renderer.read_pixels().copy()


def _samples(target):
    """The sample count a renderer reports, naming the contract when it reports none.

    An ``AttributeError`` deep in a case tells a reader nothing about which decision is
    unimplemented, and twenty of them in one run reads like a broken suite. Every read of
    the frozen property goes through here so the first thing a red run says is the contract
    line ``ViewerRenderer: property sample_count -> int``.
    """
    if not hasattr(target, "sample_count"):
        harness.fail(
            'contract "ViewerRenderer: property sample_count -> int": the instance has no '
            "sample_count, so no case that depends on the count in effect can be judged"
        )
    return int(target.sample_count)


# ---------------------------------------------------------------------------
# 1. the requested sample count really is in effect
# ---------------------------------------------------------------------------


class MsaaSurfaceTest(unittest.TestCase):
    """The frozen names, readable without a device wherever a name is enough."""

    def test_device_module_publishes_the_frozen_msaa_surface(self):
        """Contract ``atreeviewer/render/device.py``: ``MSAA_SAMPLES = 4`` plus the probe.

        Decision 1 puts the number in exactly one place. If the constant lived on the
        renderer, a fallback could request a different count than the probe tested for,
        and ``stats()`` would then be describing a request nobody made.
        """
        harness.assert_true(
            hasattr(device_util, "MSAA_SAMPLES"),
            'contract "device.py: MSAA_SAMPLES = 4": the module has no MSAA_SAMPLES',
        )
        harness.assert_equal(
            int(device_util.MSAA_SAMPLES), REQUESTED_SAMPLES,
            'contract "device.py: MSAA_SAMPLES = 4": the constant',
        )
        probe = getattr(device_util, "msaa_sample_count", None)
        harness.assert_true(
            probe is not None and callable(probe),
            'contract "device.py: msaa_sample_count(adapter=None, device=None, '
            'color_format=..., depth_format=...) -> int": the module has no such callable',
        )
        signature = inspect.signature(probe)
        for parameter in ("adapter", "device", "color_format", "depth_format"):
            harness.assert_true(
                parameter in signature.parameters,
                "contract msaa_sample_count signature: parameter %r is missing, the "
                "signature is %s" % (parameter, signature),
            )
            default = signature.parameters[parameter].default
            harness.assert_true(
                default is not inspect.Parameter.empty,
                "contract msaa_sample_count signature: %r has no default, so every "
                "caller would have to name it" % parameter,
            )
        returns = signature.return_annotation
        harness.assert_true(
            returns is int or returns == "int",
            "contract msaa_sample_count returns int: annotated %r" % (returns,),
        )

    def test_msaa_sample_count_never_raises_and_only_answers_four_or_one(self):
        """Contract ``msaa_sample_count(...) -> 4 | 1, never raises``.

        The probe runs on every frame the viewer has ever drawn, from a process that may
        have no adapter, no queue, or a driver that refuses the query. A raise there is a
        crashed viewer, so the honest answer for anything unusable is one sample. Junk
        objects are handed in deliberately: an adapter that is not an adapter must produce
        1, not an exception on the way to the answer.
        """
        probe = getattr(device_util, "msaa_sample_count", None)
        if probe is None:
            harness.fail(
                'contract "device.py: msaa_sample_count(...)": absent, so a probe failure '
                "cannot be distinguished from an unsupported adapter"
            )
        fmt = getattr(renderer_module, "OFFSCREEN_FORMAT", "rgba8unorm")
        depth = "depth24plus"
        for label, call in (
            ("no arguments at all", lambda: probe()),
            ("junk adapter and junk device",
             lambda: probe(object(), object(), fmt, depth)),
            ("None for both with named formats",
             lambda: probe(None, None, color_format=fmt, depth_format=depth)),
            ("an unusable colour format",
             lambda: probe(None, None, color_format="not-a-format",
                           depth_format=depth)),
        ):
            try:
                value = call()
            except Exception as exc:  # noqa: BLE001 - raising is exactly the failure
                harness.fail(
                    "contract \"msaa_sample_count never raises\": %s raised %s (%s)"
                    % (label, type(exc).__name__, exc)
                )
            harness.assert_true(
                int(value) in (1, REQUESTED_SAMPLES),
                "contract \"msaa_sample_count returns 4 or 1\": %s returned %r"
                % (label, value),
            )
            harness.assert_equal(
                type(value), int,
                "contract msaa_sample_count returns an int for %s" % label,
            )

    def test_describe_reports_the_msaa_lanes(self):
        """Contract ``describe()`` gains ``msaa_requested``, ``msaa_samples``, ``msaa_note``.

        ``describe()`` is what the CLI and the status bar read, so this is the lane a
        reader uses to tell "MSAA is on" from "the probe said no". A note of ``""`` and a
        sample count of 1 have to be distinguishable from each other, which is why the
        keys are separate from the renderer's own stats.
        """
        if bool(_STATE.get("skip")):
            self.skipTest("describe() needs a device to report a sample count for")
        description = device_util.describe()
        for key in ("msaa_requested", "msaa_samples", "msaa_note"):
            harness.assert_true(
                key in description,
                'contract "describe() gains msaa_requested, msaa_samples, msaa_note": '
                "the dict has no %r, it reported %s" % (key, sorted(description)),
            )

    def test_renderer_exposes_sample_count_and_no_way_to_set_it(self):
        """Contract ``ViewerRenderer.sample_count -> int`` under decision 1.

        Decision 1 is a negative contract: no runtime switch, no environment variable, no
        public setter. ``sample_count`` therefore has to be a read only property -- a
        writable attribute would be a setter wearing a different name -- and no method on
        the class may take a sample count.

        Three scans do that instead of one. Public names are checked for the two tokens a
        count is spelled with, public callables are checked for a parameter carrying one, and
        the environment is checked for the variable decision 1 forbids. Private machinery such
        as ``_build_msaa_pair`` or ``_msaa_views_for`` is out of scope: those are how the
        frozen count is built, and case 7 already reads ``_msaa_samples`` off the instance.
        """
        prop = getattr(ViewerRenderer, "sample_count", None)
        harness.assert_true(
            isinstance(prop, property),
            'contract "ViewerRenderer: property sample_count -> int": found %r, which is '
            "not a property, so it is writable" % (prop,),
        )
        harness.assert_true(
            prop.fset is None,
            'contract "no public setter": sample_count has a setter %r' % (prop.fset,),
        )
        # ``sample_format`` is deliberately not treated as a door and the next reader must not
        # "repair" that: renderer.py:1218 returns ``self._sample_format``, the offscreen pixel
        # format (a str such as "rgba8unorm"), which collides with ``sample_count`` on the
        # first word and has nothing to do with multisampling. Scanning for the bare substring
        # "sample" flags it, and a filter loosened until the noise stops hides the real door.
        # Rather than excuse the name in a comment only, the check after this one pins what it
        # is, so if it ever grows a setter this case stops letting it through.
        offenders = [
            name for name in dir(ViewerRenderer)
            if not name.startswith("_") and name != "sample_count"
            and ("sample_count" in name.lower() or "msaa" in name.lower())
        ]
        harness.assert_equal(
            offenders, [],
            'contract "no runtime switch for MSAA": these public renderer names carry a '
            "sample count and none of them is the read only property",
        )
        format_prop = getattr(ViewerRenderer, "sample_format", None)
        harness.assert_true(
            isinstance(format_prop, property) and format_prop.fset is None,
            'contract "no runtime switch for MSAA": sample_format is excused above as the '
            "pixel format, so it has to stay read only or it is a second door: found %r"
            % (format_prop,),
        )
        takers = []
        for name in dir(ViewerRenderer):
            if name.startswith("_"):
                continue
            member = getattr(ViewerRenderer, name, None)
            if not callable(member):
                continue
            try:
                parameters = inspect.signature(member).parameters
            except (TypeError, ValueError):
                continue
            hits = [key for key in parameters
                    if "sample_count" in key.lower() or "msaa" in key.lower()]
            if hits:
                takers.append("%s%s" % (name, hits))
        harness.assert_equal(
            takers, [],
            'contract "no runtime switch for MSAA": these public methods take a sample count '
            "as an argument",
        )
        switches = [
            name for name in os.environ
            if "MSAA" in name.upper() or "SAMPLE" in name.upper()
        ]
        harness.assert_equal(
            switches, [],
            'contract "no environment variable for MSAA": these variables are set in '
            "this process",
        )

    def test_msaa_is_actually_running(self):
        """Case 1: the default renderer really draws at four samples.

        Kept in this class because the surface names above are only half the claim: the
        other half is that a frame on this device actually runs at four samples. Skips
        without a device, unlike the descriptor cases beside it.

        Decision 3 says MSAA is on by default, so on a device that supports it the
        property and the two stats lanes have to agree on four and the fallback string has
        to be empty. An empty fallback plus ``msaa_samples == 1`` is the *only* shape that
        means "supported and off", which decision 3 forbids -- that is why both the count
        and the string are asserted here rather than the count alone.
        """
        if bool(_STATE.get("skip")):
            self.skipTest("no wgpu device: %s" % _STATE.get("skip"))
        renderer, _recorder = _fresh_renderer(self)
        harness.assert_equal(
            _samples(renderer), REQUESTED_SAMPLES,
            'contract "sample_count is 4 or 1, the count in effect": the renderer on a '
            "device that answers 4 reported %r" % (_samples(renderer),),
        )
        stats = renderer.stats()
        harness.assert_equal(
            _stats_msaa(stats, "msaa_requested"), REQUESTED_SAMPLES,
            'contract "stats() gains msaa_requested (4)"',
        )
        harness.assert_equal(
            _stats_msaa(stats, "msaa_samples"), REQUESTED_SAMPLES,
            'contract "stats() gains msaa_samples (4|1)"',
        )
        harness.assert_equal(
            _stats_msaa(stats, "msaa_fallback"), "",
            'contract "msaa_fallback is \"\" when nothing fell back": a four sample frame '
            "reported %r" % (stats.get("msaa_fallback"),),
        )
        supported = device_util.msaa_sample_count()
        harness.assert_equal(
            int(supported), REQUESTED_SAMPLES,
            "the device probe and the renderer disagree, so one of them is not reading "
            "the attachment the frame actually used",
        )


# ---------------------------------------------------------------------------
# 2. the edge really got better
# ---------------------------------------------------------------------------


@_gpu
class MsaaEdgeQualityTest(unittest.TestCase):
    """Case 2, the core assertion: diagonal edges resolve instead of stepping.

    A re-frozen pixel table can only prove the picture is the one somebody last saw. This
    class proves the picture improved, against a reference produced by the degraded device
    in :class:`_DeviceRecorder` -- the same renderer, the same scene, one sample per pixel.

    The discriminant was checked against a frame that is known good before any MSAA code
    exists, by rendering the same scene four times at the four sample offsets and averaging
    (sub-pixel supersampling resolves a straight edge to the same coverage set a 4x resolve
    does). That simulated frame reads ``peak=169.7 max_step=85.3 hard_rows=0
    row_step_sum=4138.7 intermediate=144`` through :func:`edge_profile`, while the same
    scene at one sample reads ``peak=169.7 max_step=169.7 hard_rows=47 row_step_sum=7974.3
    intermediate=0``. Every assertion below is true of the first and false of the second,
    which is what makes the case able to go green rather than merely able to fail.
    """

    def setUp(self):
        renderer, _recorder = _fresh_renderer(self)
        if int(_samples(renderer)) != REQUESTED_SAMPLES:
            self.skipTest(
                "MSAA fell back to %r on this device (%s), so there is no antialiased "
                "frame to measure; the fallback contract is tested by "
                "MsaaFallbackTest" % (_samples(renderer),
                                      renderer.stats().get("msaa_fallback"))
            )

    def test_diagonal_edge_beats_the_single_sample_baseline(self):
        harness.assert_equal(
            REQUESTED_SAMPLES, int(device_util.MSAA_SAMPLES),
            "the renderer claims four samples but the device constant is elsewhere",
        )
        reference, _ref_recorder = _fresh_renderer(self, degrade=True)
        baseline = edge_profile(_frame(reference))
        self._assert_reference_is_the_frozen_single_sample_picture(baseline)
        harness.assert_equal(
            int(_samples(reference)), 1,
            "the degraded reference did not come out single sampled, so the comparison "
            "below is two multisampled frames against each other",
        )
        renderer, _recorder = _fresh_renderer(self)
        measured = edge_profile(_frame(renderer))
        ceiling = baseline["peak"] * CLIFF_FRACTION
        harness.assert_true(
            measured["max_step"] < ceiling,
            'contract "4x MSAA softens diagonal edges": the widest single pixel step in '
            "the multisampled frame is %.1f against a shape peak of %.1f, so a boundary "
            "still crosses at full amplitude -- the resolve did not put any partial tone "
            "on the edge (%s)" % (measured["max_step"], measured["peak"],
                                  _describe_edge(measured)),
        )
        harness.assert_true(
            measured["intermediate"] > baseline["intermediate"],
            'contract "4x MSAA softens diagonal edges": the single sample frame has %d '
            "partial tone pixels and the multisampled frame has %d, so nothing about the "
            "boundary changed (%s vs %s)"
            % (baseline["intermediate"], measured["intermediate"],
               _describe_edge(baseline), _describe_edge(measured)),
        )
        harness.assert_true(
            measured["hard_rows"] < baseline["hard_rows"],
            'contract "4x MSAA softens diagonal edges": %d rows still contain a step of '
            "more than %.0f%% of the peak where the single sample picture had %d (%s vs %s)"
            % (measured["hard_rows"], 100.0 * CLIFF_FRACTION, baseline["hard_rows"],
               _describe_edge(baseline), _describe_edge(measured)),
        )
        harness.assert_true(
            measured["row_step_sum"] < 0.9 * baseline["row_step_sum"],
            'contract "4x MSAA softens diagonal edges": the summed worst step per row did '
            "not drop, %.1f against %.1f (%s vs %s)"
            % (measured["row_step_sum"], baseline["row_step_sum"],
               _describe_edge(baseline), _describe_edge(measured)),
        )

    def _assert_reference_is_the_frozen_single_sample_picture(self, baseline):
        """The reference must still be the picture the metric was calibrated on.

        This is the guard that keeps the case honest: if the degraded device stopped
        degrading, or the scene stopped producing a hard diagonal, ``baseline`` would move
        and every comparison above would become vacuous. Asserted against ``main``'s
        measured numbers, with the step tolerance left loose because a different adapter
        rasterises the same triangle at a slightly different subpixel position.
        """
        harness.assert_true(
            abs(baseline["hard_rows"] - FROZEN_SINGLE_SAMPLE_EDGE["hard_rows"]) <= 4,
            'contract "the single sample reference is one hard step per crossed row": the '
            "degraded frame has %d rows with a step above %.0f%% of the peak, frozen value "
            "is %d (%s) -- a different adapter rasterises the same triangle at a different "
            "subpixel phase, but a frame far from one cliff per crossed row is not the "
            "scene this metric was calibrated on; re-measure with python -m unittest "
            "tests.test_render_msaa.MsaaEdgeQualityTest -v"
            % (baseline["hard_rows"], 100.0 * CLIFF_FRACTION,
               FROZEN_SINGLE_SAMPLE_EDGE["hard_rows"], _describe_edge(baseline)),
        )
        harness.assert_equal(
            baseline["intermediate"], FROZEN_SINGLE_SAMPLE_EDGE["intermediate"],
            'contract "one sample per pixel means no partial tones": the degraded frame '
            "holds %d intermediate pixels, frozen value is %d (%s)"
            % (baseline["intermediate"], FROZEN_SINGLE_SAMPLE_EDGE["intermediate"],
               _describe_edge(baseline)),
        )
        harness.assert_close(
            baseline["max_step"], FROZEN_SINGLE_SAMPLE_EDGE["max_step"], 8.0,
            'contract "the single sample reference is the calibrated scene": the widest '
            "step moved off the frozen value (%s)" % _describe_edge(baseline),
        )
        harness.assert_close(
            baseline["peak"], FROZEN_SINGLE_SAMPLE_EDGE["peak"], 4.0,
            'contract "the single sample reference is the calibrated scene": the shape '
            "luminance moved off the frozen value (%s)" % _describe_edge(baseline),
        )

    def test_metric_separates_the_two_frames_and_not_the_noise_floor(self):
        """The discriminant itself, stated as numbers rather than as a comparison.

        Guards against the failure mode where a threshold is loosened until both frames
        pass. The single sample frame must fail the amplitude ceiling and the partial tone
        bound; the multisampled frame must pass both; and the improvement must be more than
        a rounding difference, since a change of one LSB in one pixel is not antialiasing.
        """
        baseline = edge_profile(_frame(_fresh_renderer(self, degrade=True)[0]))
        measured = edge_profile(_frame(_fresh_renderer(self)[0]))
        ceiling = baseline["peak"] * CLIFF_FRACTION
        harness.assert_true(
            baseline["max_step"] > 0.9 * baseline["peak"],
            "the single sample frame should contain a step of nearly the full peak and "
            "does not (%s), so this suite has lost its negative control"
            % _describe_edge(baseline),
        )
        harness.assert_equal(
            baseline["intermediate"], 0,
            "the single sample frame should hold no partial tone at all (%s)"
            % _describe_edge(baseline),
        )
        harness.assert_true(
            baseline["hard_rows"] > 0,
            "the single sample frame should contain full amplitude rows and does not (%s), "
            "so the scene no longer crosses the frame as a shallow diagonal"
            % _describe_edge(baseline),
        )
        harness.assert_true(
            measured["max_step"] < ceiling,
            "the multisampled frame should hold no step above %.0f%% of the peak (%s)"
            % (100.0 * CLIFF_FRACTION, _describe_edge(measured)),
        )
        harness.assert_true(
            measured["intermediate"] >= 2 * (baseline["hard_rows"] or 1),
            "contract \"the edge genuinely improved\": only %d partial tone pixels appeared "
            "where %d rows used to step, which is too few transitions for four samples to "
            "have produced (%s)"
            % (measured["intermediate"], baseline["hard_rows"],
               _describe_edge(measured)),
        )


# ---------------------------------------------------------------------------
# 3. the background must not be washed
# ---------------------------------------------------------------------------


@_gpu
class MsaaBackgroundTest(unittest.TestCase):
    """Case 3: a background only frame is byte identical at four samples.

    The fullscreen triangle covers every sample of every pixel, and
    ``shaders/background.wgsl`` anchors its dither to the pixel centre -- ``ign_noise`` hashes
    ``floor(pixel) + vec2(0.5, 0.5)`` -- so all four samples of a pixel read one offset, the
    resolve average is four copies of one value, and the stored byte cannot move. That makes
    this the probe for the one thing decision 4 and decision 2 nearly got wrong: hashing the
    raw ``@builtin(position).xy`` decorrelates the samples and the average erases the noise,
    which commit e8533fe measured at 19088 of 24000 pixels on a forced per sample stage, and
    which anchoring took back to 0 of 24000 (worst case 15 linear, 48 sRGB, always 1 LSB). A
    resolve that instead ran through a filtering sampler, or a dither keyed on
    ``@builtin(sample_index)``, would blur or brighten the sky and shift every baseline without
    a single line of geometry changing.
    """

    def _background_frame(self, degrade):
        renderer, _recorder = _fresh_renderer(self, degrade=degrade)
        renderer.set_items([])
        renderer.set_background_enabled(True)
        return _frame(renderer), renderer

    def test_background_only_frame_is_byte_identical_under_four_samples(self):
        plain, reference = self._background_frame(degrade=True)
        multisampled, renderer = self._background_frame(degrade=False)
        if int(_samples(renderer)) != REQUESTED_SAMPLES:
            self.skipTest(
                "MSAA fell back to %r, so this compares two single sampled frames and "
                "would prove nothing" % (_samples(renderer),)
            )
        harness.assert_equal(
            int(_samples(reference)), 1,
            "the single sample background reference did not degrade",
        )
        differences = int(np.count_nonzero(np.any(plain != multisampled, axis=-1)))
        harness.assert_equal(
            differences, 0,
            'contract "the resolve must not change a fully covered triangle": the '
            "background only frame differs in %d pixels between 1x and 4x, and the "
            "largest channel movement is %d -- the dither is being averaged or the "
            "background shader is no longer reading per pixel"
            % (differences,
               int(np.abs(plain[..., :3].astype(np.int32)
                          - multisampled[..., :3].astype(np.int32)).max())
               if differences else 0),
        )
        histogram = offscreen.color_histogram(multisampled)
        harness.assert_equal(
            histogram, offscreen.color_histogram(plain),
            "the quantized colour histogram of the two background frames differs even "
            "though the arrays compared equal, which cannot happen and means one of the "
            "two readbacks is not the frame that was drawn",
        )

    def test_background_gradient_and_dither_survive_the_resolve(self):
        """The frame must still be the contract 4 ramp, and still dithered.

        Byte equality against the single sample frame above would pass on a renderer that
        resolved nothing and kept a clear colour, so this reads the picture itself: a vertical
        spread in the row medians says the gradient is there, and the banding statistics -- the
        same three numbers the authoritative ramp gate
        ``test_render_channels.test_the_empty_ramp_is_dithered_and_repeats`` uses -- say the
        per pixel noise is still per pixel rather than one value per row.

        The colour count is now read against a washed twin rather than against the image
        height. Measured on this machine (RTX 4070 SUPER, Vulkan) at this 320x240 frame and
        :func:`_front_pose`: the four sample frame and the degraded single sample reference are
        both ``solid_rows 0, worst row share 0.8656, 189 distinct colours`` with zero differing
        pixels between them, while the CPU model of the same camera with ``dither=False`` is
        ``solid_rows 14, worst row share 1.0000, 166 distinct colours`` and with the dither on
        ``solid_rows 0, worst row share 0.8375, 188``. So the old bound ``colours > rows`` asked
        for 189 > 240 and was unreachable even on a correct single sample frame -- and it stays
        unreachable at the size the ramp gate in ``test_render_channels`` measures, where that
        gate's own printout puts 320 colours over 800 rows. The inequality described nothing:
        switching ``DITHER_STEP`` in ``background.wgsl`` to 0.0 makes this frame
        ``solid_rows 12``, which the checks below read as red, while the old bound was equally
        red on the healthy frame beside it.
        """
        multisampled, renderer = self._background_frame(degrade=False)
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "this case needs the four sample frame",
        )
        medians = np.median(
            multisampled[..., :3].astype(np.float64).mean(axis=2), axis=1
        )
        spread = float(medians.max() - medians.min())
        harness.assert_true(
            spread > 30.0,
            'contract "the resolve must not change a fully covered triangle": the vertical '
            "luminance spread of the background frame is %.1f, which is a flat wash rather "
            "than the camera anchored gradient" % spread,
        )
        view, proj = _front_pose()
        washed = _banding_stats(
            np.round(background_model.expected_bytes(
                HEIGHT, WIDTH, view, proj, dither=False)).astype(np.uint8)
        )
        painted = _banding_stats(multisampled)
        harness.assert_true(
            washed["solid_rows"] > 0,
            "the undithered model of this camera bands in %d rows, so this frame is not a "
            "place where a washed out dither could be told from a working one and the checks "
            "below would be vacuous" % washed["solid_rows"],
        )
        harness.assert_equal(
            painted["solid_rows"], 0,
            'contract "the leaf alpha cutout and the background dither are untouched": %d '
            "rows of the resolved frame are one flat colour where the same camera without the "
            "dither has %d, so the resolve averaged the per pixel noise away (%s)"
            % (painted["solid_rows"], washed["solid_rows"], _describe_banding(painted)),
        )
        harness.assert_true(
            painted["worst_modal_share"] < 0.99,
            'contract "the leaf alpha cutout and the background dither are untouched": a row '
            "of the resolved frame is %.4f one colour, the share an undithered ramp reaches "
            "(%s), so a boundary is holding a byte across the whole row again"
            % (painted["worst_modal_share"], _describe_banding(painted)),
        )
        harness.assert_true(
            painted["distinct_colors"] > washed["distinct_colors"],
            'contract "the leaf alpha cutout and the background dither are untouched": the '
            "frame holds %d distinct colours where the same camera without the dither holds "
            "%d, so the noise is no longer adding tones the 8 bit store could not otherwise "
            "reach" % (painted["distinct_colors"], washed["distinct_colors"]),
        )
        centre = offscreen.pixel_at(multisampled, WIDTH // 2, HEIGHT // 2)
        harness.assert_equal(
            centre[3], 255,
            "the background frame is not opaque at the centre (%r), so the attachment the "
            "readback reads is not the one the resolve wrote",
        )


# ---------------------------------------------------------------------------
# 4. attachment and pipeline sample counts agree inside a pass
# ---------------------------------------------------------------------------

#: Which pass role each pipeline belongs to. The geometry passes render into the
#: multisampled target and are built at its count; the highlight tint and the debug overlay
#: are recorded after the resolve into a single sample attachment, because a per sample
#: stencil would let one leaf stack the tint up to four times inside one pixel
#: (renderer.py:2586-2611 and 2686-2692, docs/CONTRACT.md 10.98). Both the cache keys and the
#: device descriptors are read against this split, so a pipeline built on the wrong side of
#: the resolve is red here rather than somewhere in a pixel comparison.
GEOMETRY_SHADERS = ("background", "mesh", "voxel")
POST_RESOLVE_SHADERS = ("highlight",)

#: The label prefixes the implementation actually uses. ``renderer.py:946`` builds
#: ``atree-pipeline-<shader>-<fmt>-x<samples>``, ``voxel_compute.py:707`` names the resolve
#: ``atree-voxel-resolve`` and ``debug_overlay.py:1015`` names each overlay pipeline
#: ``atree-debug-pipeline-<kind>``. Those three modules own their labels and other suites
#: match on them, so the contract is read off the real strings instead of a guess at new ones.
PIPELINE_ROLES = (
    ("background", "atree-pipeline-background", GEOMETRY_SHADERS),
    ("mesh", "atree-pipeline-mesh", GEOMETRY_SHADERS),
    ("voxel", "atree-pipeline-voxel", GEOMETRY_SHADERS),
    ("voxel resolve", "atree-voxel-resolve", GEOMETRY_SHADERS),
    ("highlight", "atree-pipeline-highlight", POST_RESOLVE_SHADERS),
    ("debug overlay", "atree-debug-pipeline", POST_RESOLVE_SHADERS),
)


def _pipeline_counts(recorder):
    """``{role: set of sample counts}`` for every pipeline this frame built.

    Roles are keyed on the label prefix, so a pipeline nobody recognises is simply absent and
    the caller decides whether that is allowed.
    """
    counts = {}
    for entry in recorder.pipelines:
        label = str(entry["kwargs"].get("label", "")).lower()
        multisample = entry["kwargs"].get("multisample") or {}
        count = int(multisample.get("count") or 1)
        for role, prefix, _group in PIPELINE_ROLES:
            if label.startswith(prefix):
                counts.setdefault(role, set()).add(count)
    return counts


@_gpu
class MsaaPassConsistencyTest(unittest.TestCase):
    """Case 4: nothing is mixed inside one pass outside the sanctioned fallback shape.

    wgpu rejects an attachment whose sample count differs from the bound pipeline, so a
    failure here is never "the driver was lenient": either the frame is consistent or it
    did not submit at all. The value of reading the descriptors is that it separates the
    two ways to be consistent -- the correct multisampled geometry pass plus a single
    sample post resolve pass, from a renderer that quietly gave up on both -- and it is
    the only place the ``resolve_target`` shape of decision 2 is observable at all.
    """

    def test_every_pass_is_internally_consistent_and_resolves_into_one_sample(self):
        """Contract: every attachment, depth plane and bound pipeline of a pass agree.

        Read twice, on purpose. :class:`_DeviceRecorder` normalises the descriptors this suite
        wrote, and :class:`atreeviewer.render._fake.MsaaProbeDevice` underneath it reads the
        sample counts off the live wgpu objects and reports six structural shapes this loop does
        not look at -- a resolve target that is itself multisampled, a size or format mismatch
        between an attachment and its target, one view attached twice, a 4x texture reaching a
        copy. Requiring the two to agree is what says the consistent frame below is the frame
        the device was handed rather than a reading of the recorder's own bookkeeping.
        """
        renderer, recorder = _fresh_renderer(self)
        renderer.render()
        harness.assert_true(
            bool(recorder.passes),
            "the recorder saw no begin_render_pass call, so it cannot vouch for any "
            "attachment -- check that the renderer still draws through its own device",
        )
        effective = int(_samples(renderer))
        for index, record in enumerate(recorder.passes):
            samples = {attachment["samples"] for attachment in record["attachments"]}
            harness.assert_equal(
                len(samples), 1,
                "contract \"all colour attachments of one pass share a sample count\": "
                "pass %d attached views from textures sampled %s" % (index, sorted(samples)),
            )
            attached = samples.pop()
            depth = record["depth"]
            if depth is not None:
                harness.assert_equal(
                    depth["samples"], attached,
                    'contract "a pass attaches the same sample count to colour and depth"'
                    ": pass %d draws colour at %d samples and depth at %d, which wgpu "
                    "rejects outright" % (index, attached, depth["samples"]),
                )
            for bound in record["bound"]:
                count = int(bound["multisample"].get("count") or 1)
                harness.assert_equal(
                    count, attached,
                    'contract "attachment sample_count equals every bound pipeline\'s '
                    'multisample.count": pass %d attaches %d sampled views while binding '
                    "pipeline %r at %d" % (index, attached, bound["label"], count),
                )
            for attachment in record["attachments"]:
                if attachment["resolve"] is None:
                    continue
                harness.assert_equal(
                    attachment["samples"], effective,
                    'contract "the geometry pass resolves its own multisampled target into '
                    "the single sample view\": a resolve_target hangs off a %d sample "
                    "attachment" % attachment["samples"],
                )
                harness.assert_equal(
                    attachment["resolve_samples"], 1,
                    'contract "resolve_target is the existing single sample view": it names '
                    "a %d sample texture" % attachment["resolve_samples"],
                )
        # The second witness. This recorder is a hand written reader of the descriptors, so it
        # can be self consistently wrong; the probe under it reads the counts off the live wgpu
        # objects, which is what the device itself used.
        probe = recorder.probe
        harness.assert_equal(
            len(probe.passes), len(recorder.passes),
            "the shared MSAA probe saw %d passes and this recorder %d, so the two witnesses "
            "did not watch the same frame" % (len(probe.passes), len(recorder.passes)),
        )
        for index, (probe_pass, record) in enumerate(
                zip(probe.passes, recorder.passes)):
            harness.assert_equal(
                [entry["sample_count"] for entry in probe_pass["colors"]],
                [attachment["samples"] for attachment in record["attachments"]],
                "pass %d: the probe reads the live colour views as %s where this recorder "
                "derived %s from the create descriptors"
                % (index, [entry["sample_count"] for entry in probe_pass["colors"]],
                   [attachment["samples"] for attachment in record["attachments"]]),
            )
        harness.assert_equal(
            probe.errors, [],
            'contract "nothing is mixed inside one pass": the shared MSAA probe flagged this '
            "frame while reading it above as consistent, so one of the two readers is wrong "
            "about what the device was handed: %s" % probe.errors,
        )

    def test_the_geometry_pass_is_multisampled_and_the_targets_are_the_renderers_own(self):
        """``_msaa_color_view`` / ``_msaa_depth_view`` carry ``_msaa_samples``.

        The contract names those two attributes, and a resolve that quietly drew into the
        plain colour view would satisfy every pixel assertion above while never
        multisampling anything. Reading the views off the instance is the only way to tell
        the two apart from outside.
        """
        renderer, recorder = _fresh_renderer(self)
        renderer.render()
        effective = int(_samples(renderer))
        for name in ("_msaa_color_view", "_msaa_depth_view"):
            view = getattr(renderer, name, None)
            harness.assert_true(
                view is not None,
                'contract "_msaa_color_view / _msaa_depth_view exist and are sampled at '
                '_msaa_samples": the renderer has no %s' % name,
            )
            record = recorder.texture_of(view)
            if record is None:
                # A view built before the recorder became the device cannot be resolved,
                # which is a construction order problem rather than a contract breach.
                continue
            harness.assert_equal(
                int(record.get("sample_count") or 1), effective,
                "contract %s sample_count == _msaa_samples: %s was created at %r while the "
                "renderer reports %r" % (name, name, record.get("sample_count"), effective),
            )
        resolving = [
            record for record in recorder.passes
            for attachment in record["attachments"]
            if attachment["resolve"] is not None
        ]
        harness.assert_true(
            bool(resolving),
            'contract "the geometry pass resolves into the existing single sample view": '
            "no pass in this frame named a resolve_target, so nothing was ever resolved",
        )

    def test_pipeline_cache_key_is_a_four_tuple_including_the_sample_count(self):
        """Contract ``pipeline cache key is (shader, fmt, two_sided, samples)``.

        A three tuple key is the cheapest way to break this whole design: after a target
        format switch the cache would hand a one sample pipeline to a four sample
        attachment, or the reverse, and wgpu would take the frame down. Asserting on the
        keys themselves is cheap and catches that before any pixel does.

        The set of counts in the cache is therefore NOT supposed to be a singleton. Geometry
        keys carry ``_msaa_samples`` and the highlight keys carry 1, because the two run on
        opposite sides of the resolve -- see ``PIPELINE_ROLES`` -- so a cache holding ``{1, 4}``
        is the key doing its job. The keys a fresh four sample renderer really holds are
        ``('background', 'rgba8unorm', False, 4)``, ``('mesh'/'voxel', 'rgba8unorm',
        False/True, 4)`` and ``('highlight', 'rgba8unorm', False/True, 1)``. The earlier reading
        of this, "every key's samples equals ``renderer.sample_count``", asserted the opposite
        of the frozen split and was red on a correct renderer. What is pinned now is the
        distribution per role, which fails both when the count leaves the key and when a
        pipeline crosses the split; a late fallback is the degenerate case where both sides
        report 1, and the last assertion only asks for separation when there is one to see.
        """
        renderer, _recorder = _fresh_renderer(self)
        keys = list(renderer._pipelines)
        harness.assert_true(
            bool(keys),
            "the renderer's pipeline cache is empty, so this says nothing about its key",
        )
        for key in keys:
            harness.assert_equal(
                len(tuple(key)), 4,
                'contract "pipeline cache key is the 4 tuple (shader, fmt, two_sided, '
                'samples)": key %r has %d members, so a sample count cannot be part of it'
                % (key, len(tuple(key))),
            )
        effective = int(_samples(renderer))
        by_shader = {}
        for key in keys:
            shader, _fmt, _two_sided, samples = tuple(key)
            by_shader.setdefault(str(shader), set()).add(int(samples))
        harness.assert_equal(
            sorted(by_shader), sorted(GEOMETRY_SHADERS + POST_RESOLVE_SHADERS),
            'contract "pipeline cache key is the 4 tuple (shader, fmt, two_sided, '
            'samples)": the cache holds shaders %s, which is not the four the renderer builds'
            % sorted(by_shader),
        )
        for shader in GEOMETRY_SHADERS:
            harness.assert_equal(
                by_shader[shader], {effective},
                'contract "background/mesh/voxel are built at _msaa_samples": the cache keys '
                "for %r hold sample counts %s while the renderer runs at %d"
                % (shader, sorted(by_shader[shader]), effective),
            )
        for shader in POST_RESOLVE_SHADERS:
            harness.assert_equal(
                by_shader[shader], {1},
                'contract "the tint pass runs after the resolve on a single sample pass": the '
                "cache keys for %r hold sample counts %s, so the highlight would be drawn "
                "inside the multisampled target and a per sample stencil could stack the tint "
                "more than once per pixel" % (shader, sorted(by_shader[shader])),
            )
        if effective > 1:
            harness.assert_equal(
                sorted(set().union(*by_shader.values())), [1, effective],
                'contract "the cache key separates sample counts": the 4 tuple keys collapsed '
                "to %s, so one pipeline is shared between the two sides of the resolve"
                % sorted(set().union(*by_shader.values())),
            )

    def test_pipeline_sample_counts_follow_the_frozen_per_pass_split(self):
        """Contract: background/mesh/voxel/voxel_resolve at ``_msaa_samples``, highlight and overlay at 1.

        The split is the design, not an accident of ordering. Decisions 5 and 6 move the
        tint and the glyphs after the resolve precisely so they stay sharp and stack once,
        and the background must multisample because it is the thing behind the geometry.
        One pipeline built at the wrong count is either a blurred glyph run or a hard edge
        the whole exercise was meant to remove.

        Roles are matched on the label prefixes the implementation really uses -- see
        ``PIPELINE_ROLES`` -- because the previous version looked for an "overlay" and a
        "voxel-resolve" substring that no module ever agreed to publish, and a substring
        match on "voxel" also swallows ``atree-voxel-resolve`` into the wrong role. The labels
        this frame actually builds are ``atree-pipeline-background-rgba8unorm``,
        ``atree-pipeline-mesh-rgba8unorm``, ``atree-pipeline-voxel-rgba8unorm``,
        ``atree-voxel-resolve``, ``atree-pipeline-highlight-rgba8unorm`` and
        ``atree-debug-pipeline-lines``. The overlay pipeline is only built once the renderer has
        a debug source, so this frame uses the fake scene rather than the edge quad, which is
        also the scene that has a voxel representation to resolve.
        """
        renderer, recorder = _fresh_renderer(self, edge=False)
        renderer.set_debug_layers(["bvh_box"])
        renderer.set_debug_selection([1])
        renderer.set_selection_highlight(True)
        renderer.set_voxel_backend("compute")
        renderer.render()
        effective = int(_samples(renderer))
        counts = _pipeline_counts(recorder)
        labels = sorted(str(e["kwargs"].get("label", "")) for e in recorder.pipelines)
        missing = sorted(role for role, _prefix, _group in PIPELINE_ROLES
                         if role not in counts)
        harness.assert_equal(
            missing, [],
            "this frame built no pipeline for these pass roles, so the split cannot be read "
            "off it (labels seen: %s)" % labels,
        )
        for role, prefix, group in PIPELINE_ROLES:
            expected = effective if group is GEOMETRY_SHADERS else 1
            harness.assert_equal(
                counts[role], {expected},
                'contract "%s": the pipeline(s) labelled %r were built at %s, so this pass is '
                "on the wrong side of the resolve -- geometry edges lose their antialiasing "
                "at %d samples and a post resolve pass at %d samples blurs glyph runs and "
                "stacks the tint per sample"
                % ("background/mesh/voxel/voxel_resolve pipelines are built at _msaa_samples"
                   if group is GEOMETRY_SHADERS
                   else "highlight and overlay pipelines are built at one sample",
                   prefix, sorted(counts[role]), expected, expected),
            )
        if effective > 1:
            harness.assert_true(
                max(max(counts[r]) for r, _p, g in PIPELINE_ROLES if g is GEOMETRY_SHADERS)
                > min(min(counts[r]) for r, _p, g in PIPELINE_ROLES
                      if g is POST_RESOLVE_SHADERS),
                'contract "the split is real": every role reports %d samples, which means the '
                "renderer stopped distinguishing the two passes" % effective,
            )
        for entry in recorder.pipelines:
            label = str(entry["kwargs"].get("label", ""))
            multisample = entry["kwargs"].get("multisample") or {}
            harness.assert_equal(
                bool(multisample.get("alpha_to_coverage_enabled")), False,
                'contract "alpha_to_coverage_enabled is always False": pipeline %r carries '
                "coverage from alpha, which turns the cutout into a blend on top of the "
                "sample count split this case guards" % label,
            )

    def test_the_frame_is_encoded_in_one_encoder_and_submitted_once(self):
        """Contract ``the two passes live in one command encoder and one queue.submit``.

        Two submits would flush the geometry pass before the tint pass is recorded, which
        costs a full device round trip per frame and, on a tiled GPU, a whole target load
        and store between the passes. Counting the encoder creations and the submitted
        batches around a single frame is the only way to see that from outside.
        """
        renderer, recorder = _fresh_renderer(self)
        renderer.set_debug_layers(["bvh_box"])
        recorder.submits = 0
        recorder.submit_sizes = []
        recorder.encoders = 0
        recorder.passes = []
        renderer.render()
        harness.assert_equal(
            recorder.encoders, 1,
            "contract \"both passes in the same command encoder\": the frame created %d "
            "encoders" % recorder.encoders,
        )
        harness.assert_equal(
            recorder.submits, 1,
            'contract "one queue.submit per frame": the frame submitted %d batches'
            % recorder.submits,
        )
        harness.assert_equal(
            recorder.submit_sizes, [1],
            "the single submit carried %r commands rather than the one finished encoder"
            % recorder.submit_sizes,
        )
        harness.assert_true(
            len(recorder.passes) >= 2,
            "the frame recorded %d render passes, so the post resolve pass the contract "
            "puts the tint and the overlay in is not happening" % len(recorder.passes),
        )


# ---------------------------------------------------------------------------
# 5. the tint still lays exactly one layer per pixel
# ---------------------------------------------------------------------------


@_gpu
class MsaaHighlightTest(unittest.TestCase):
    """Case 5: decision 5 keeps the selection wash at one layer per pixel under MSAA.

    The self intersecting geometry is the fake scene's brick voxel (node 2): the CPU box
    expansion of a solid region stacks several shells along one ray, and the tint pass reads
    depth with ``always`` and writes none, so every shell that covers a pixel can wash it.
    The stencil mark is what stops a second one. Under MSAA the risk is that the tint moves
    *into* the multisampled pass, where the mark is per sample rather than per pixel and four
    layers become reachable again.

    The measurement is the one ``test_render_selection_highlight`` uses and is copied rather
    than imported so this file cannot move that suite: a single src alpha layer of ``a``
    leaves a pixel ``a`` of the way from the plain colour to the accent, k layers
    ``1 - (1-a)**k``, so the residual reads directly as a layer count. Partial coverage
    survives that arithmetic untouched -- it scales both the plain value and the distance to
    the accent -- which is what makes the same bound meaningful on a multisampled frame.
    """

    def _shoot(self, renderer, enabled, selection):
        renderer.set_debug_layers([])
        renderer.set_debug_selection(selection)
        renderer.set_selection_highlight(bool(enabled))
        return _frame(renderer)

    def _layer_fractions(self, plain, tinted):
        accent = np.asarray(channels.ACCENT_RGB, np.float32) * 255.0
        base = plain[..., :3].astype(np.float32)
        have = tinted[..., :3].astype(np.float32)
        changed = np.any(base != have, axis=-1)
        span = accent - base
        usable = changed[..., None] & (np.abs(span) >= FRACTION_MIN_DELTA)
        with np.errstate(invalid="ignore", divide="ignore"):
            fraction = np.where(usable, (have - base) / span, np.nan)
        return fraction[usable], int(np.count_nonzero(changed))

    def test_self_intersecting_voxel_still_tints_exactly_one_layer(self):
        renderer, _recorder = _fresh_renderer(self, edge=False)
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "this case is about the tint under MSAA and the renderer fell back",
        )
        plain = self._shoot(renderer, False, [2])
        tinted = self._shoot(renderer, True, [2])
        alpha = float(channels.HIGHLIGHT_ALPHA)
        fraction, count = self._layer_fractions(plain, tinted)
        harness.assert_true(
            count > 0,
            "turning the tint on changed no pixel of the voxel, so the residual below "
            "describes nothing",
        )
        worst = float(np.max(np.abs(fraction - alpha)))
        harness.assert_true(
            worst <= LAYER_SLACK,
            'contract "the one tint layer per pixel invariant holds under MSAA": selected '
            "voxel shells left pixels between %.3f and %.3f of the way to the accent while "
            "one %.2f layer is %.2f and two would be %.4f -- the tint is being laid inside "
            "the multisampled pass, where the stencil mark is per sample"
            % (float(np.min(fraction)), float(np.max(fraction)), alpha, alpha,
               1.0 - (1.0 - alpha) ** 2),
        )

    def test_the_tint_pass_is_recorded_after_the_resolve_on_a_single_sample_target(self):
        """The mechanism behind the assertion above, read off the frame rather than pixels.

        One layer per pixel follows from the tint drawing into the resolved single sample
        view, and that ordering is the contract. If a later change moves the tint back in
        front of the resolve, the pixel residual can still pass on geometry that happens not
        to overlap, and this cannot.
        """
        renderer, recorder = _fresh_renderer(self, edge=False)
        renderer.set_debug_selection([2])
        renderer.set_selection_highlight(True)
        recorder.passes = []
        renderer.render()
        tint_index = None
        resolve_index = None
        for index, record in enumerate(recorder.passes):
            labels = " ".join(str(bound["label"]).lower() for bound in record["bound"])
            if "highlight" in labels and tint_index is None:
                tint_index = index
            if any(attachment["resolve"] is not None
                   for attachment in record["attachments"]):
                resolve_index = index
        harness.assert_true(
            tint_index is not None,
            "no render pass bound a pipeline labelled highlight, so the tint is not being "
            "recorded at all (labels: %s)"
            % [[str(b["label"]) for b in p["bound"]] for p in recorder.passes],
        )
        harness.assert_true(
            resolve_index is not None,
            "no pass in this frame resolved a multisampled attachment, so decision 2 is "
            "not implemented and ordering cannot be judged",
        )
        harness.assert_true(
            tint_index > resolve_index,
            'contract "the highlight moves to a single sample pass after the resolve": the '
            "tint pass is number %d and the resolving pass is number %d"
            % (tint_index, resolve_index),
        )
        samples = {a["samples"] for a in recorder.passes[tint_index]["attachments"]}
        harness.assert_equal(
            samples, {1},
            'contract "the highlight draws on a single sample pass": the tint pass attached '
            "views sampled %s" % sorted(samples),
        )
        depth = recorder.passes[tint_index]["depth"]
        harness.assert_true(
            depth is not None and depth["samples"] == 1,
            'contract "the stencil mark is per pixel": the tint pass depth attachment is '
            "%r, and a multisampled plane cannot hold a per pixel mark"
            % (None if depth is None else depth["samples"],),
        )

    def test_the_tint_still_reaches_the_same_pixels_it_did_at_one_sample(self):
        """Where the wash lands must not move because a resolve got in the way.

        The stencil mark is cleared per frame and the tint is unfiltered by depth, so the
        reached set is a property of the geometry. A resolve that lost the tint, or a mark
        that leaked between the two passes, moves or dims it; the tolerance is a couple of
        pixels because a multisampled silhouette can differ by one at a boundary.
        """
        reference, _ref = _fresh_renderer(self, degrade=True, edge=False)
        plain_ref = self._shoot(reference, False, [2])
        tint_ref = self._shoot(reference, True, [2])
        reached_ref = np.any(plain_ref != tint_ref, axis=-1)
        renderer, _recorder = _fresh_renderer(self, edge=False)
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "this case needs the four sample frame",
        )
        plain = self._shoot(renderer, False, [2])
        tinted = self._shoot(renderer, True, [2])
        reached = np.any(plain != tinted, axis=-1)
        harness.assert_true(
            int(np.count_nonzero(reached_ref)) > 0,
            "the single sample reference tinted nothing, so the comparison is vacuous",
        )
        moved = int(np.count_nonzero(reached ^ reached_ref))
        harness.assert_true(
            moved <= 4 * int(np.count_nonzero(reached_ref)) // 100 + 8,
            "the tint reached %d pixels at one sample and %d differ between the two frames: "
            "the wash moved, which means the resolve and the tint pass are not describing "
            "the same picture"
            % (int(np.count_nonzero(reached_ref)), moved),
        )


# ---------------------------------------------------------------------------
# 6. the overlay stays sharp
# ---------------------------------------------------------------------------


@_gpu
class MsaaOverlayTest(unittest.TestCase):
    """Case 6: decision 6 puts the debug overlay in the post resolve single sample pass.

    Glyph runs are the thing a coverage average destroys most visibly -- a one pixel stem
    sampled four ways comes back as four half toned stems. The overlay therefore draws after
    the resolve, and ``stats()["gates"]["post_resolves"]`` is the counter that says a second
    pass actually recorded something rather than merely existing.
    """

    def _gates(self, renderer):
        stats = renderer.stats()
        if "gates" not in stats:
            harness.fail('contract "stats().gates.post_resolves": stats() has no gates lane')
        gates = stats["gates"]
        if "post_resolves" not in gates:
            harness.fail(
                'contract "stats().gates.post_resolves records the second pass": the gates '
                "lane has %s and no post_resolves" % sorted(gates)
            )
        return gates

    def test_enabling_a_debug_layer_counts_a_post_resolve_pass(self):
        """Contract ``stats().gates.post_resolves records the second pass``.

        ``post_resolves`` is a lifetime total, incremented once per frame whose post resolve
        pass recorded something, exactly like ``_frames`` behind it. So the gate on an
        cumulative quantity is that it stops moving, not that it falls back: turning every
        layer off has to leave the counter where the last overlay frame left it. A frame that
        draws no overlay and no tint must not add to it either, which is what the first two
        renders pin from the other side.
        """
        renderer, _recorder = _fresh_renderer(self, edge=False)
        renderer.render()
        before = int(self._gates(renderer)["post_resolves"])
        renderer.render()
        idle = int(renderer.stats()["gates"]["post_resolves"])
        harness.assert_equal(
            idle, before,
            "the post resolve counter moved between two frames that draw no overlay, so it "
            "is counting something other than a pass that recorded work (%d then %d)"
            % (before, idle),
        )
        renderer.set_debug_layers(["bvh_box"])
        renderer.render()
        after = int(renderer.stats()["gates"]["post_resolves"])
        harness.assert_true(
            after > before,
            'contract "post_resolves counts second passes that actually recorded something"'
            ": turning on the bvh_box layer left it at %d (was %d)" % (after, before),
        )
        renderer.set_debug_layers([])
        renderer.render()
        settled = int(renderer.stats()["gates"]["post_resolves"])
        harness.assert_equal(
            settled, after,
            "the counter grew from %d to %d on a frame with no overlay and no tint, so the "
            "second pass is still being counted after the layers went off -- either the "
            "overlay flag is not cleared by set_debug_layers([]) or the increment is not "
            "conditional on the pass recording work" % (after, settled),
        )

    def test_a_post_resolve_pass_that_never_closed_is_not_counted(self):
        """Contract ``post_resolves`` means a pass that reached the end of its own recording.

        The increment sits after the ``finally`` that closes whatever is still open, so a
        frame whose post resolve pass throws on ``end`` used to be billed anyway: the
        cleanup swallowed the only evidence that the pass did not finish, and the counter
        then said "a second pass recorded something" about a pass that did not. That is the
        one reading this gate exists to make impossible, so the failure has to suppress the
        increment. The sentence about it is a fact about one frame, so it belongs to the
        frame lane, not to the session notes that 10.71 reserves for sentences that stay
        true.
        """
        renderer, _recorder = _fresh_renderer(self, edge=False)
        renderer.set_debug_layers(["bvh_box"])
        renderer.render()
        before = int(self._gates(renderer)["post_resolves"])

        device = renderer._device
        original = device.create_command_encoder
        opened = []

        class _FailSecondEnd:
            """Hand the frame its own pass, then refuse to close the second one."""

            def __init__(self, inner, fail):
                self._inner = inner
                self._fail = fail

            def end(self):
                if self._fail:
                    raise RuntimeError("injected end failure")
                return self._inner.end()

            def __getattr__(self, name):
                return getattr(self._inner, name)

        class _FailingEncoder:
            """Transparent proxy: only ``begin_render_pass`` differs from the encoder."""

            def __init__(self, inner):
                self._inner = inner

            def begin_render_pass(self, *args, **kwargs):
                pass_object = self._inner.begin_render_pass(*args, **kwargs)
                opened.append(pass_object)
                return _FailSecondEnd(pass_object, len(opened) > 1)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        def patched_encoder(*args, **kwargs):
            return _FailingEncoder(original(*args, **kwargs))

        device.create_command_encoder = patched_encoder
        self.addCleanup(setattr, device, "create_command_encoder", original)
        try:
            renderer.render()
        except Exception:
            # Whether wgpu then refuses to finish the locked encoder is not what this case
            # pins; a pass that never closed must not have been counted either way.
            pass
        device.create_command_encoder = original
        harness.assert_true(len(opened) > 1,
                            "the injected frame never opened a post resolve pass, so it "
                            "tests nothing (render passes opened: %d)" % len(opened))
        after = int(renderer.stats()["gates"]["post_resolves"])
        harness.assert_equal(
            after, before,
            'contract "post_resolves counts only a pass that closed": a frame whose second '
            "pass failed to end still advanced the counter from %d to %d" % (before, after),
        )
        stats = renderer.stats()
        sentence = [text for text in list(stats.get("notes") or [])
                    if "render pass end failed" in text]
        harness.assert_true(
            bool(sentence),
            "the failed end left no frame-scoped note, so the run reports a silent frame "
            "that never closed its second pass",
        )
        carried = [text for text in (renderer.stats().get("runtime_notes") or [])
                   if "render pass end failed" in text]
        harness.assert_equal(
            carried, [],
            "a one frame end failure was written into the session notes (%s), which 10.71 "
            "reserves for sentences that stay true" % (carried,),
        )

    def test_overlay_pipelines_and_glyph_atlas_are_single_sample(self):
        """Contract ``DebugOverlay(..., sample_count: int = 1)`` and "glyph atlas always 1".

        The atlas texture is sampled by the overlay shader rather than drawn to, so its
        sample count is not what keeps text sharp -- but a multisampled atlas would be a
        allocation of four times the glyph bytes for nothing, and the contract froze it at
        one precisely so nobody inherits the count from the target it is drawn into.
        """
        signature = inspect.signature(debug_overlay_module.DebugOverlay.__init__)
        harness.assert_true(
            "sample_count" in signature.parameters,
            'contract "DebugOverlay(..., sample_count: int = 1)": the constructor takes no '
            "sample_count, its signature is %s" % (signature,),
        )
        default = signature.parameters["sample_count"].default
        harness.assert_equal(
            default, 1,
            'contract "DebugOverlay defaults to a single sample pass": the default is %r'
            % (default,),
        )
        renderer, recorder = _fresh_renderer(self, edge=False)
        renderer.set_debug_layers(["bvh_box"])
        renderer.render()
        overlay = recorder.pipelines_built("atree-debug-pipeline")
        harness.assert_true(
            bool(overlay),
            "no overlay pipeline was built, so the layer flag did not reach the device",
        )
        for entry in overlay:
            count = int((entry["kwargs"].get("multisample") or {}).get("count") or 1)
            harness.assert_equal(
                count, 1,
                'contract "overlay pipelines are built at one sample": %r is at %d'
                % (entry["kwargs"].get("label"), count),
            )
        atlases = [
            record for record in recorder.textures
            if "atlas" in str(record.get("label", "")).lower()
        ]
        harness.assert_true(
            bool(atlases),
            "the overlay built no texture labelled as a glyph atlas, so the frozen \"atlas "
            "sample_count is always 1\" cannot be read (textures: %s)"
            % [record.get("label") for record in recorder.textures],
        )
        for record in atlases:
            harness.assert_equal(
                int(record.get("sample_count") or 1), 1,
                'contract "the glyph atlas texture is sampled once per pixel": %r was '
                "created with sample_count %r"
                % (record.get("label"), record.get("sample_count")),
            )

    def test_overlay_pass_follows_the_resolving_pass(self):
        """The mechanism behind sharp glyphs: the overlay draws after the resolve.

        A label run inside a four sample target comes back as four half toned stems, and no
        pixel count of the resolved frame can be undone afterwards. Reading the pass order
        off the recorded descriptors is the direct form of decision 6; the pixel side of it
        is the single sample pipeline and atlas assertions above.
        """
        renderer, recorder = _fresh_renderer(self, edge=False)
        renderer.set_debug_layers(["mip_label"])
        recorder.passes = []
        renderer.render()
        overlay_stats = renderer.stats().get("overlay") or {}
        harness.assert_true(
            int(overlay_stats.get("glyphs", 0) or 0) > 0,
            "the mip_label layer drew no glyph this frame (%r), so the ordering below "
            "describes a pass that never ran" % (overlay_stats,),
        )
        overlay_index = None
        resolve_index = None
        for index, record in enumerate(recorder.passes):
            labels = " ".join(str(bound["label"]).lower() for bound in record["bound"])
            if "atree-debug-pipeline" in labels and overlay_index is None:
                overlay_index = index
            if any(attachment["resolve"] is not None
                   for attachment in record["attachments"]):
                resolve_index = index
        harness.assert_true(
            overlay_index is not None,
            "no pass bound an overlay pipeline, so the layer flag never reached the device",
        )
        harness.assert_true(
            resolve_index is not None,
            "no pass resolved a multisampled attachment, so decision 2 is not implemented "
            "and the ordering cannot be judged",
        )
        harness.assert_true(
            overlay_index > resolve_index,
            'contract "the debug overlay moves to the single sample pass after the resolve": '
            "the overlay pass is number %d and the resolving pass is number %d"
            % (overlay_index, resolve_index),
        )
        samples = {a["samples"] for a in recorder.passes[overlay_index]["attachments"]}
        harness.assert_equal(
            samples, {1},
            'contract "the overlay draws on a single sample pass": it attached views sampled '
            "%s, which is where a glyph stem loses its edge" % sorted(samples),
        )


# ---------------------------------------------------------------------------
# 7. the cutout is untouched
# ---------------------------------------------------------------------------


@_gpu
class MsaaAlphaCoverageTest(unittest.TestCase):
    """Case 7: decision 4 -- coverage is geometric only, every ``discard`` still discards.

    ``alpha_to_coverage_enabled`` is the one multisample knob that would silently change
    what a leaf looks like: with it on, a fragment whose alpha falls below the clip
    threshold stops being rejected and starts being *partly* drawn, so a canopy gains a
    halo of translucent fronds instead of the crisp cutout the asset authored. The two
    assertions below are the two halves of that: nobody enabled the knob, and a below
    threshold material still leaves nothing behind.
    """

    def _low_alpha_frame(self, renderer, alpha):
        """One frame of the edge quad under a material whose alpha is ``alpha``.

        The clip threshold is a per material property, not a module constant on
        ``channels``: ``channels.py:264`` reads ``alpha_clip``/``alpha_threshold`` off the
        material row, and the frame level value a caller sets with ``set_alpha_clip`` is only
        the fallback a silent row inherits. ``_fake.material_table`` stamps
        ``DEFAULT_ALPHA_CLIP`` (0.333, ``materials_gpu.py:57`` mirroring
        ``core.materials.py:42``) on every row it builds, which is the same number
        ``set_alpha_clip`` takes as its own default, so declaring it on the row and pinning
        the fallback keeps both routes agreeing instead of relying on an implicit default.
        ``test_render_channels.py:214`` and ``:545`` set a cutout the same two step way.
        """
        renderer.set_materials(
            _fake.material_table(
                count=2, color=(0.9, 0.9, 0.9, alpha), alpha_clip=DEFAULT_ALPHA_CLIP
            )
        )
        renderer.set_channel("base_color")
        renderer.set_alpha_clip(DEFAULT_ALPHA_CLIP)
        return _frame(renderer)

    def test_no_pipeline_enables_alpha_to_coverage(self):
        renderer, recorder = _fresh_renderer(self, edge=False)
        renderer.set_debug_layers(["bvh_box"])
        renderer.set_debug_selection([1, 2])
        renderer.set_selection_highlight(True)
        renderer.set_voxel_backend("compute")
        renderer.render()
        built = list(recorder.pipelines)
        harness.assert_true(
            bool(built),
            "the recorder saw no pipeline, so it cannot vouch for the multisample block",
        )
        for entry in built:
            multisample = entry["kwargs"].get("multisample") or {}
            label = str(entry["kwargs"].get("label", ""))
            harness.assert_true(
                "alpha_to_coverage_enabled" in multisample,
                'contract "alpha_to_coverage_enabled is always False": pipeline %r was built '
                "without naming the key, so it inherits a default nobody audited" % label,
            )
            harness.assert_equal(
                bool(multisample["alpha_to_coverage_enabled"]), False,
                'contract "alpha_to_coverage_enabled is always False": pipeline %r enabled '
                "it, which turns the leaf alpha cutout into a coverage blend" % label,
            )
        for key in ("_msaa_samples",):
            if key in vars(renderer):
                harness.assert_true(
                    int(getattr(renderer, key)) in (1, REQUESTED_SAMPLES),
                    "the renderer's internal %s is %r, which is neither of the two counts "
                    "the contract allows" % (key, getattr(renderer, key)),
                )
        for source in ("mesh.wgsl", "voxel.wgsl", "voxel_resolve.wgsl"):
            path = os.path.join(_ROOT, "atreeviewer", "render", "shaders", source)
            if not os.path.isfile(path):
                continue
            with open(path, "r") as handle:
                text = handle.read()
            harness.assert_true(
                "discard" in text or "clipped" in text,
                'contract "every discard stays": %r no longer mentions the alpha cutout, '
                "so the clip path was traded for coverage" % source,
            )

    def test_a_clipped_material_leaves_exactly_the_clear_colour(self):
        """Below threshold alpha must clear, not partially cover, at four samples.

        With the background off the attachment clear is ``NO_BACKGROUND_CLEAR``, which the
        readback sees as fully transparent zero bytes. A frame that comes back anything
        else holds pixels the cutout was supposed to reject -- which is the a2c symptom,
        and it is invisible to a comparison against a baseline that was recorded after the
        regression.

        Measured here at four samples with :meth:`_low_alpha_frame`: alpha 1.0 leaves 44128
        non zero pixels in 5 colours, alpha 0.2 against the 0.333 clip leaves 0 pixels and a
        histogram of ``['000000']``. Removing the ``discard`` from ``mesh.wgsl`` puts all
        44128 of them back, which is what this case is for.
        """
        renderer, _recorder = _fresh_renderer(self)
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "this case needs the four sample frame to be meaningful",
        )
        kept = self._low_alpha_frame(renderer, 1.0)
        drawn = int(np.count_nonzero(np.any(kept != 0, axis=-1)))
        harness.assert_true(
            drawn > 0,
            "an opaque material drew nothing at all, so the clipped frame below is not "
            "evidence about the cutout",
        )
        clipped = self._low_alpha_frame(renderer, 0.2)
        leaked = int(np.count_nonzero(np.any(clipped != 0, axis=-1)))
        expected = tuple(int(round(value * 255.0)) for value in NO_BACKGROUND_CLEAR)
        harness.assert_equal(
            leaked, 0,
            'contract "all discards stay, alpha_to_coverage_enabled is always False": '
            "%d pixels survived a material whose alpha is below the clip threshold, where "
            "the clear colour %r leaves none -- a below threshold fragment is being drawn "
            "with partial coverage" % (leaked, expected),
        )
        histogram = offscreen.color_histogram(clipped)
        harness.assert_equal(
            list(histogram), ["000000"],
            "a clipped frame is not a single clear colour, its histogram is %s"
            % sorted(histogram),
        )

    def test_an_unclipped_material_still_covers_the_same_pixels(self):
        """The other direction: raising alpha above the clip must not lose geometry either.

        Without this, a renderer that discarded everything would pass the case above for
        the wrong reason. Measured here at four samples: alpha 1.0 and alpha 0.9 against the
        0.333 clip both leave 44128 non zero pixels, the same mask pixel for pixel, because
        coverage is geometric and 0.9 is simply not below the threshold. A renderer that had
        turned the cutout into an alpha blend would show a *partial* mask here rather than the
        whole one, which is exactly the difference the pair of cases draws.
        """
        renderer, _recorder = _fresh_renderer(self)
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "this case needs the four sample frame",
        )
        opaque = self._low_alpha_frame(renderer, 1.0)
        semi = self._low_alpha_frame(renderer, 0.9)
        opaque_mask = np.any(opaque != 0, axis=-1)
        semi_mask = np.any(semi != 0, axis=-1)
        harness.assert_true(
            int(np.count_nonzero(opaque_mask)) > 0,
            "the opaque frame drew nothing, so coverage cannot be compared",
        )
        harness.assert_equal(
            int(np.count_nonzero(semi_mask)), int(np.count_nonzero(opaque_mask)),
            "an alpha of 0.9 against a clip of %r covers %d pixels where the opaque frame "
            "covers %d, so the cutout is eating geometry it should keep"
            % (DEFAULT_ALPHA_CLIP, int(np.count_nonzero(semi_mask)),
               int(np.count_nonzero(opaque_mask))),
        )


# ---------------------------------------------------------------------------
# 8. readback contract
# ---------------------------------------------------------------------------


@_gpu
class MsaaReadbackTest(unittest.TestCase):
    """Case 8: ``read_pixels()`` still describes the picture, and its memo still works.

    The readback reads the single sample colour view, which is what decision 2 chose so the
    download path never has to learn about samples. The second pass puts a new frame revision
    behind the same memo key, so the interesting risk is the opposite of a wrong shape: a
    second render that no longer invalidates the cache, handing a caller the older of two
    frames as though it were the newer.
    """

    def test_readback_shape_dtype_and_format_are_unchanged(self):
        renderer, _recorder = _fresh_renderer(self)
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "the readback contract is being asserted on the multisampled path",
        )
        pixels = renderer.read_pixels()
        harness.assert_equal(
            tuple(pixels.shape), (HEIGHT, WIDTH, 4),
            'contract "read_pixels keeps its (H, W, 4) shape": got %s after a render at '
            "%d samples" % (tuple(pixels.shape), _samples(renderer)),
        )
        harness.assert_equal(
            pixels.dtype, np.uint8,
            'contract "read_pixels stays uint8": got %s' % (pixels.dtype,),
        )
        harness.assert_equal(
            renderer.sample_format, offscreen.OFFSCREEN_FORMAT,
            'contract "the offscreen target format is untouched": the renderer reports %r '
            "against the module's %r" % (renderer.sample_format,
                                         offscreen.OFFSCREEN_FORMAT),
        )
        stats = renderer.stats()
        harness.assert_equal(
            list(stats["size"]), [WIDTH, HEIGHT],
            'contract "stats().size still describes the readback size": it reports %r for a '
            "%dx%d target whose readback is %s"
            % (stats["size"], WIDTH, HEIGHT, tuple(pixels.shape)),
        )

    def test_the_memo_survives_the_second_pass(self):
        """A second readback of an unchanged frame is served from the cache, not re-downloaded."""
        renderer, _recorder = _fresh_renderer(self)
        renderer.render()
        first = renderer.read_pixels()
        gates = renderer.stats()["gates"]
        harness.assert_true(
            int(gates["readbacks"]) >= 1,
            "no readback was recorded at all, so the gate cannot show a memo working",
        )
        hits_before = int(gates["readback_hits"])
        second = renderer.read_pixels()
        after = renderer.stats()["gates"]
        harness.assert_true(
            np.array_equal(first, second),
            "two readbacks of a frame nobody redrew differ, so the memo is not holding",
        )
        harness.assert_equal(
            int(after["readback_hits"]), hits_before + 1,
            'contract "the readback memo is not broken by the second pass": a repeat read '
            "of the same frame left readback_hits at %d" % int(after["readback_hits"]),
        )
        harness.assert_equal(
            int(after["readbacks"]), int(gates["readbacks"]),
            "the repeat read took a fresh readback submit (%d, was %d), so the second pass "
            "is defeating the memo" % (int(after["readbacks"]), int(gates["readbacks"])),
        )

    def test_a_fresh_frame_reaches_the_readback_and_not_the_previous_one(self):
        """The cache must still notice a change the second pass introduced."""
        renderer, _recorder = _fresh_renderer(self)
        before = _frame(renderer)
        _front_camera(renderer)
        renderer.set_items(list(renderer._items))
        after = _frame(renderer)
        harness.assert_true(
            np.array_equal(before, after),
            "re-issuing the same camera and items changed the frame, so the second pass is "
            "not deterministic across a resolve",
        )
        renderer.set_background_enabled(True)
        moved = _frame(renderer)
        harness.assert_true(
            not np.array_equal(before, moved),
            "switching the background on changed no pixel, so the readback is serving a "
            "frame older than the one just drawn",
        )
        gates = renderer.stats()["gates"]
        harness.assert_true(
            int(gates["scene_revision"]) >= 1,
            "the scene revision gate never moved, so nothing here can tell one frame from "
            "the next",
        )


# ---------------------------------------------------------------------------
# 9. resize semantics
# ---------------------------------------------------------------------------


@_gpu
class MsaaResizeTest(unittest.TestCase):
    """Case 7 of the decisions: MSAA textures are rebuilt on size, and only on size.

    ``_ensure_targets`` caches by ``(width, height)`` and retires the pair it replaces. The
    multisampled pair has to join that cache rather than sit beside it, or every resize leaks
    two four times sized textures -- at four samples a 1600x1200 pair is around 30 MB -- and
    a rebuild on every frame would put two texture allocations in the steady state redraw.
    """

    def _count(self, recorder, needle):
        return [
            record for record in recorder.textures
            if needle in str(record.get("label", "")).lower()
        ]

    def test_sample_count_survives_a_resize_and_targets_follow_the_size(self):
        renderer, recorder = _fresh_renderer(self)
        for width, height in ((WIDTH, HEIGHT), (400, 300), (256, 256), (320, 240)):
            renderer.resize(width, height)
            renderer.render()
            harness.assert_equal(
                int(_samples(renderer)), REQUESTED_SAMPLES,
                "contract \"MSAA textures are rebuilt at the current size\": the renderer "
                "dropped to %r samples after resizing to %dx%d"
                % (_samples(renderer), width, height),
            )
            harness.assert_equal(
                list(renderer.stats()["size"]), [width, height],
                "stats().size did not follow the resize to %dx%d" % (width, height),
            )
        multisampled = [
            record for record in recorder.textures
            if int(record.get("sample_count") or 1) > 1
        ]
        harness.assert_true(
            bool(multisampled),
            "after four resizes the device built no multisampled texture at all",
        )
        for record in multisampled:
            harness.assert_equal(
                int(record.get("sample_count") or 1), REQUESTED_SAMPLES,
                "contract \"a fixed request of 4x\": a multisampled target was built at %r "
                "samples (%r)" % (record.get("sample_count"), record.get("label")),
            )
        sizes = {tuple(record.get("size", ()))[:2] for record in multisampled}
        harness.assert_true(
            (400, 300, 1) in sizes or (400, 300) in sizes,
            "the multisampled targets were never rebuilt at the resized dimensions, they "
            "are still %s and the frame at 400x300 cannot have been drawn into them"
            % sorted(sizes),
        )

    def test_an_unchanged_size_does_not_rebuild_the_multisampled_targets(self):
        renderer, recorder = _fresh_renderer(self)
        renderer.render()
        before = len(self._count(recorder, "msaa")) or len(
            [record for record in recorder.textures
             if int(record.get("sample_count") or 1) > 1]
        )
        harness.assert_true(
            before > 0,
            "the first frame built no multisampled texture, so there is no rebuild to count",
        )
        for _step in range(6):
            renderer.resize(WIDTH, HEIGHT)
            renderer.render()
        after = len(self._count(recorder, "msaa")) or len(
            [record for record in recorder.textures
             if int(record.get("sample_count") or 1) > 1]
        )
        harness.assert_equal(
            after, before,
            'contract "MSAA textures use the existing _ensure_targets size cache": six '
            "resizes to the size the target already was built %d multisampled textures "
            "instead of the %d the first frame needed" % (after, before),
        )

    def test_multisampled_targets_are_retired_on_rebuild_and_on_dispose(self):
        """No leak: a size change retires the old multisampled pair, dispose retires the last.

        A frame that leaves four sample targets alive is invisible in a pixel baseline and
        very visible after a hundred renderer constructions, which is what the viewer does
        every time a viewport tab is reopened. The recorder wraps ``_release`` on every
        texture it sees, so a retirement is an event rather than an absence.
        """
        renderer, recorder = _fresh_renderer(self)
        renderer.render()
        multisampled = [
            record for record in recorder.textures
            if int(record.get("sample_count") or 1) > 1
        ]
        harness.assert_true(
            bool(multisampled),
            "the first frame built no multisampled texture, so there is nothing to retire",
        )
        renderer.resize(400, 300)
        renderer.render()
        retired = sum(1 for record in multisampled if record.get("released"))
        harness.assert_equal(
            retired, len(multisampled),
            'contract "MSAA textures follow the _ensure_targets size cache": a resize '
            "released %d of the %d multisampled textures built for the previous size"
            % (retired, len(multisampled)),
        )
        renderer.dispose()
        still_owned = [
            name for name in ("_msaa_color_texture", "_msaa_depth_texture")
            if getattr(renderer, name, None) is not None
        ]
        harness.assert_equal(
            still_owned, [],
            'contract "MSAA textures are retired with the rest of the targets": after '
            "dispose the renderer still holds %r, which is four times the bytes of the "
            "target it did release" % still_owned,
        )


# ---------------------------------------------------------------------------
# 10. the fallback is honest and equivalent
# ---------------------------------------------------------------------------


@_gpu
class MsaaFallbackTest(unittest.TestCase):
    """Case 3 and case 10: an unsupported device draws today's picture and says so.

    The fallback is the only path on which "no second pass" and "byte identical to main"
    can be checked, and the degraded device gives it to us without waiting for a driver
    that cannot multisample.
    """

    def test_fallback_reports_one_sample_and_names_the_reason(self):
        renderer, _recorder = _fresh_renderer(self, degrade=True)
        harness.assert_equal(
            int(_samples(renderer)), 1,
            'contract "probe or creation failure falls back internally to 1x": the degraded '
            "device produced %r" % (_samples(renderer),),
        )
        stats = renderer.stats()
        harness.assert_equal(
            _stats_msaa(stats, "msaa_samples"), 1,
            'contract "stats().msaa_samples is the count in effect"',
        )
        harness.assert_equal(
            _stats_msaa(stats, "msaa_requested"), REQUESTED_SAMPLES,
            'contract "stats().msaa_requested is always the frozen request of 4": a fallback '
            "must still show what was asked for",
        )
        fallback = _stats_msaa(stats, "msaa_fallback")
        harness.assert_true(
            isinstance(fallback, str) and fallback != "",
            'contract "a reader must distinguish \'asked and fell back\' from \'really '
            "running\", and msaa_fallback is the string that says why\": a one sample frame "
            "reported %r, so stats() offers no reason at all" % (fallback,),
        )
        harness.assert_true(
            any(fallback.strip().lower() in str(note).lower()
                for note in stats.get("notes", []))
            or any(fallback.strip().lower() in str(note).lower()
                   for note in (stats.get("runtime_notes") or [])),
            'contract "the fallback is also disclosed in notes": stats()["notes"] and '
            "runtime_notes carry no copy of the msaa_fallback text %r (notes %r, runtime %r)"
            % (fallback, stats.get("notes"), stats.get("runtime_notes")),
        )

    def test_fallback_leaves_no_second_pass_and_draws_the_single_sample_picture(self):
        """Behaviour at 1x is byte identical to ``main`` and records no post resolve pass.

        Two halves, both necessary. ``post_resolves == 0`` says the renderer did not build a
        second pass and then discover it had nothing to draw in it; byte equality against the
        manually encoded single sample frame -- the pass ``main`` runs, assembled from the
        renderer's own views and encoders -- says the fallback did not merely report 1x while
        still routing the geometry through a resolve, which would leave the picture subtly
        different from the one every other baseline was recorded on.
        """
        renderer, recorder = _fresh_renderer(self, degrade=True)
        harness.assert_equal(
            int(_samples(renderer)), 1, "this is the fallback path case"
        )
        gates = renderer.stats()["gates"]
        if "post_resolves" not in gates:
            harness.fail(
                'contract "stats().gates.post_resolves": absent, so "leaves no second pass" '
                "cannot be shown (gates: %s)" % sorted(gates)
            )
        drawn = _frame(renderer)
        harness.assert_equal(
            int(renderer.stats()["gates"]["post_resolves"]), 0,
            'contract "on fallback no second pass is left behind": the frame recorded %d '
            "post resolve passes at one sample"
            % int(renderer.stats()["gates"]["post_resolves"]),
        )
        reference = self._encode_single_sample_frame(renderer)
        differences = int(np.count_nonzero(np.any(drawn != reference, axis=-1)))
        harness.assert_equal(
            differences, 0,
            'contract "the fallback is byte for byte today\'s main": the renderer\'s own '
            "frame differs from a hand encoded single sample pass in %d pixels (%s)"
            % (differences, _describe_edge(edge_profile(drawn))),
        )
        resolving = [
            record for record in recorder.passes
            for attachment in record["attachments"]
            if attachment["resolve"] is not None
        ]
        harness.assert_equal(
            resolving, [],
            "the fallback frame still asked for a resolve_target, which is what makes the "
            "second pass exist in the first place",
        )

    def _encode_single_sample_frame(self, renderer):
        """One geometry pass straight into the single sample view: the ``main`` shape.

        Built out of the renderer's own pipelines, bind groups and depth view so it is the
        same work, not an approximation of it. Reads the current state, so call it on a
        renderer whose frame you want reproduced.
        """
        renderer._flush_frame()
        encoder = _STATE["device"].create_command_encoder(label="msaa-reference")
        clear = getattr(renderer, "_clear_color", (0.0, 0.0, 0.0, 1.0))
        render_pass = encoder.begin_render_pass(
            color_attachments=[{
                "view": renderer._color_view,
                "resolve_target": None,
                "load_op": wgpu.LoadOp.clear,
                "store_op": wgpu.StoreOp.store,
                "clear_value": clear,
            }],
            depth_stencil_attachment={
                "view": renderer._depth_view_for(renderer.width, renderer.height),
                "depth_load_op": wgpu.LoadOp.clear,
                "depth_store_op": wgpu.StoreOp.store,
                "depth_clear_value": 1.0,
                "stencil_load_op": wgpu.LoadOp.clear,
                "stencil_store_op": wgpu.StoreOp.discard,
                "stencil_clear_value": 0,
            },
        )
        if renderer._background_enabled:
            render_pass.set_pipeline(
                renderer._pipelines[("background", renderer._sample_format, False, 1)]
                if len(next(iter(renderer._pipelines))) == 4
                else renderer._pipelines[
                    ("background", renderer._sample_format, False)]
            )
            render_pass.set_bind_group(0, renderer._frame_group)
            render_pass.draw(3, 1)
        renderer._encode_draws(render_pass, False)
        render_pass.end()
        _STATE["device"].queue.submit([encoder.finish()])
        renderer.invalidate_readback()
        return renderer.read_pixels().copy()

    def test_describe_msaa_lanes_are_none_when_no_device_can_be_reached(self):
        """Contract: ``describe()`` MSAA keys are None, not 0, without a device.

        Zero is a sample count, and a status line that prints 0 for a machine it could not
        query tells the reader the driver refused multisampling. None is the only value that
        separates "no answer" from "one sample".
        """
        original = device_util.get_device
        device_util.get_device = lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("no adapter for this case")
        )
        try:
            try:
                description = device_util.describe()
            except Exception as exc:  # noqa: BLE001 - an unguarded describe() is the breach
                harness.fail(
                    'contract "describe() gains msaa_requested, msaa_samples, msaa_note" on '
                    "a machine where no device can be reached: describe() propagated %s (%s) "
                    "instead of reporting the lanes, so a status line has no None to print"
                    % (type(exc).__name__, exc)
                )
        finally:
            device_util.get_device = original
        for key in ("msaa_requested", "msaa_samples", "msaa_note"):
            if key not in description:
                harness.fail(
                    'contract "describe() gains msaa_requested, msaa_samples, msaa_note": '
                    "no %r key, so there is nothing to check for None" % key
                )
            harness.assert_true(
                description[key] is None,
                'contract "the describe() MSAA keys are None rather than 0 when no device '
                'is reachable": %r reported %r, and a zero reads to a user as "this driver '
                'refuses multisampling"' % (key, description[key]),
            )


# ---------------------------------------------------------------------------
# 11. the voxel resolve stays in the multisampled pass
# ---------------------------------------------------------------------------


@_gpu
class MsaaVoxelComputeTest(unittest.TestCase):
    """Case 11: the compute backend's resolve pass is a geometry pass, so it multisamples.

    ``VoxelComputeRaster.draw_resolve`` is recorded inside the same render pass as the mesh
    draws, which is where decision 2 put the resolve target. That is only safe because the
    raster writes one colour per voxel: the cell a pixel reads is uniform across all four
    samples in the middle of a box, so averaging returns the authored byte. Two things follow
    and both are asserted -- the frame submits without a validation error, and the interior of
    a solid voxel holds exactly the colours a single sample frame held.
    """

    def _voxel_renderer(self, backend):
        target = _STATE["device"]
        recorder = _DeviceRecorder(target)
        renderer = ViewerRenderer(recorder, "rgba8unorm", WIDTH, HEIGHT)
        self.addCleanup(renderer.dispose)
        (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
        voxel_geo = renderer.geometry_cache.upload(voxels, transforms[1])
        renderer.set_materials(materials)
        renderer.set_items([RenderItem(geo=voxel_geo, node=2,
                                       representation_index=2)])
        bounds = _fake.transformed_bounds([voxels], [transforms[1]])
        renderer.set_camera(*camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3])
        renderer.set_background_enabled(False)
        renderer.set_debug_layers([])
        renderer.set_voxel_backend(backend)
        return renderer, recorder

    def _interior(self, array):
        """The eroded solid block of a voxel frame, away from every silhouette pixel."""
        mask = array[..., 3] > 10
        rows, cols = np.nonzero(mask)
        if rows.size < 12 or cols.size < 12:
            harness.fail(
                "the voxel frame covers %d pixels, too little to erode a block from, so "
                "the interior colour set describes the background" % int(mask.sum())
            )
        return array[rows.min() + 3:rows.max() - 2,
                     cols.min() + 3:cols.max() - 2]

    def test_compute_backend_frames_without_a_validation_error(self):
        """The pass shape is legal: a 4 sample resolve pipeline into a 4 sample attachment.

        wgpu raises on the mismatch the moment the resolve pipeline is left at one sample
        while the geometry attachment is not, so "the frame came back" is the assertion. The
        extra checks say the frame is a real one and not an empty clear.
        """
        renderer, recorder = self._voxel_renderer("compute")
        harness.assert_equal(
            renderer.voxel_backend(), "compute",
            "the compute backend was not accepted, so this frame never built a resolve pass",
        )
        try:
            frame = _frame(renderer)
        except Exception as exc:  # noqa: BLE001 - a validation error is the failure
            harness.fail(
                'contract "the voxel resolve pipeline is built at _msaa_samples and stays in '
                'the multisampled pass": the frame raised %s (%s)'
                % (type(exc).__name__, exc)
            )
        resolve = recorder.pipelines_built("atree-voxel-resolve")
        harness.assert_true(
            bool(resolve),
            "no pipeline labelled atree-voxel-resolve was built, so the compute backend "
            "did not reach the device through a name the contract froze",
        )
        for entry in resolve:
            count = int((entry["kwargs"].get("multisample") or {}).get("count") or 1)
            harness.assert_equal(
                count, int(_samples(renderer)),
                'contract "voxel_resolve pipelines are built at _msaa_samples": the resolve '
                "pipeline is at %d while the geometry pass attaches %d sampled views, and "
                "wgpu only accepts that by accident of submission order"
                % (count, _samples(renderer)),
            )
        harness.assert_true(
            int(np.count_nonzero(frame[..., 3] > 10)) > 0,
            "the compute frame covers nothing, so it proves only that a clear is legal",
        )

    def test_voxel_interior_colours_are_still_exact_integers(self):
        """A per pixel written colour must not gain intermediate tones from the average."""
        renderer, _recorder = self._voxel_renderer("compute")
        harness.assert_equal(
            int(_samples(renderer)), REQUESTED_SAMPLES,
            "this case is about the resolve under MSAA and the renderer fell back",
        )
        interior = self._interior(_frame(renderer))
        packed = interior.reshape(-1, 4)
        colours, counts = np.unique(packed, axis=0, return_counts=True)
        solid = sorted(
            tuple(int(value) for value in colour)
            for colour, count in zip(colours, counts)
            if int(colour[3]) > 10 and int(count) >= 50
        )
        frozen = sorted(tuple(int(value) for value in colour)
                        for colour in FROZEN_VOXEL_INTERIOR_COLORS)
        harness.assert_equal(
            solid, frozen,
            'contract "voxel pixels stay exact under MSAA": the eroded interior of the '
            "multisampled compute frame holds %s where the single sample frame held %s -- "
            "an extra entry is a blend the geometry never authored" % (solid, frozen),
        )

    def test_voxel_compute_raster_takes_a_sample_count_and_rebuilds_only_on_change(self):
        """Contract ``VoxelComputeRaster(..., sample_count: int = 1)`` plus ``set_sample_count``.

        The raster is built once and resized many times, so a sample count that forced a
        pipeline rebuild on every resize would compile four render pipelines per layout
        change. The contract therefore froze a setter that rebuilds only when the value
        actually moves, and the only way to see that from outside is to count the pipelines
        a device is asked to build.
        """
        signature = inspect.signature(voxel_compute_module.VoxelComputeRaster.__init__)
        harness.assert_true(
            "sample_count" in signature.parameters,
            'contract "VoxelComputeRaster(..., sample_count: int = 1)": the constructor '
            "takes no sample_count, its signature is %s" % (signature,),
        )
        harness.assert_equal(
            signature.parameters["sample_count"].default, 1,
            'contract "VoxelComputeRaster defaults to one sample": the default is %r, and a '
            "renderer that forgets to say otherwise would be multisampling a raster that "
            "was never asked to",
        )
        if not bool(_STATE.get("skip")):
            self._count_rebuilds()

    def _count_rebuilds(self):
        renderer, recorder = self._voxel_renderer("compute")
        renderer.render()
        raster = renderer._raster
        harness.assert_true(
            raster is not None,
            "the compute backend built no raster, so there is no resolve pipeline to rebuild",
        )
        setter = getattr(raster, "set_sample_count", None)
        harness.assert_true(
            callable(setter),
            'contract "VoxelComputeRaster.set_sample_count(n) rebuilds the resolve pipeline '
            'only when n changes": the raster has no set_sample_count',
        )
        before = len(recorder.pipelines_built("atree-voxel-resolve"))
        harness.assert_true(
            before > 0,
            "the raster built no resolve pipeline, so a rebuild count would be meaningless",
        )
        setter(int(_samples(renderer)))
        harness.assert_equal(
            len(recorder.pipelines_built("atree-voxel-resolve")), before,
            'contract "set_sample_count rebuilds only on a change": setting the count it '
            "already had built %d resolve pipelines instead of none"
            % (len(recorder.pipelines_built("atree-voxel-resolve")) - before),
        )
        setter(1)
        after = len(recorder.pipelines_built("atree-voxel-resolve"))
        harness.assert_true(
            after > before,
            'contract "set_sample_count rebuilds the resolve pipeline when the count moves": '
            "changing it to 1 built nothing, so a stale pipeline is still bound to the old "
            "attachment",
        )

    def test_the_single_sample_voxel_frame_is_the_frozen_one(self):
        """The same interior colours at 1x, so the assertion above has a live reference.

        Reusing :data:`FROZEN_VOXEL_INTERIOR_COLORS` against both frames is deliberate: the
        contract says the interior must not move, and the degraded device gives a real single
        sample frame to check that against rather than trusting the constant alone.
        """
        renderer, _recorder = self._voxel_renderer("compute")
        if int(_samples(renderer)) != REQUESTED_SAMPLES:
            self.skipTest(
                "MSAA fell back to %r, so both frames here are single sampled"
                % (_samples(renderer),)
            )
        reference = self._degraded_voxel_frame()
        interior = self._interior(reference)
        mine = sorted(tuple(int(value) for value in colour)
                      for colour in np.unique(interior.reshape(-1, 4), axis=0)
                      if int(colour[3]) > 10)
        frozen = sorted(tuple(int(value) for value in colour)
                        for colour in FROZEN_VOXEL_INTERIOR_COLORS)
        harness.assert_equal(
            mine, frozen,
            "the degraded single sample voxel frame no longer matches the frozen interior "
            "set (%s against %s), so the comparison above is calibrated against a scene "
            "that has moved" % (mine, frozen),
        )

    def _degraded_voxel_frame(self):
        """The same voxel frame through the degrading device, so one sample per pixel."""
        target = _STATE["device"]
        recorder = _DeviceRecorder(target, degrade=True)
        renderer = ViewerRenderer(recorder, "rgba8unorm", WIDTH, HEIGHT)
        self.addCleanup(renderer.dispose)
        (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
        voxel_geo = renderer.geometry_cache.upload(voxels, transforms[1])
        renderer.set_materials(materials)
        renderer.set_items([RenderItem(geo=voxel_geo, node=2,
                                       representation_index=2)])
        bounds = _fake.transformed_bounds([voxels], [transforms[1]])
        renderer.set_camera(*camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3])
        renderer.set_background_enabled(False)
        renderer.set_debug_layers([])
        renderer.set_voxel_backend("compute")
        return _frame(renderer)


if __name__ == "__main__":
    unittest.main(verbosity=2)
