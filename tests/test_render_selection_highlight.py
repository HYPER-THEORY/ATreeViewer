"""Selection highlight tests for atreeviewer.render.

Runnable three ways, no pytest:

    python tests/test_render_selection_highlight.py
    python tests/test_render_selection_highlight.py -v
    python -m unittest tests.test_render_selection_highlight

Feature (frozen interface, the three dev layers implement to this): a checkable
``Render > Render Settings`` switch tints the *selected* nodes' own representations
-- the record whose ``node`` is in the selection set, never its descendants -- with a
translucent theme-green ``channels.ACCENT_RGB`` (``#00E5A0``) at a fixed
``channels.HIGHLIGHT_ALPHA == 0.75``, composited a second time over every pixel with
``depth_compare = always`` + ``depth_write = False`` + src-alpha blending so occluded
geometry still shows the tint. The selected ids travel on the existing
``set_debug_selection`` carrier; the highlight is completely independent of the
``selection_hull`` debug layer and the six ``DEBUG_LAYER_NAMES`` are unchanged. The switch
is off by default and not remembered across sessions.

Why the assertions are shaped this way (mirrors ``tests/test_render_debug.py``):

* The depth state of the *highlight* pipeline and the *main* geometry pipeline is read
  off the ``create_render_pipeline`` descriptor, not off a bound object (a wgpu pipeline
  exposes no Python-readable depth field), so a ``_SpyDevice`` installed as the constructor's
  device captures every descriptor
  the frame builds and keys it by ``id(pipeline)``. This is the same "watch one renderer
  through a forwarder" trick ``test_render_channels.py`` uses, and it is what lets us pin
  "blend + always + no-write" for the tint without trusting a label string the interface
  never froze.
* Node filtering, the empty-selection note, the released-record skip and the compute
  redraw are driven with a recording render pass against the private
  ``_encode_highlight(render_pass)`` -- exactly how ``DrawStateCallTest`` in
  ``test_render_channels.py`` drives ``_encode_draws`` -- so the *call sequence* is the
  assertion, which a timing or pixel check on shared hardware cannot make exact.
* The "off by default, pixel baseline not re-recorded" decision is pinned as a strong
  claim: a frame with the switch off has a render-pass op sequence identical to a frame
  that was never asked to highlight, and no blended pipeline is ever bound in it.

The GPU cases skip with a reason when wgpu cannot build a device (same guard as
``test_render_debug``). The three render-side names this file pins -- ``channels.HIGHLIGHT_ALPHA``,
``shaders/highlight.wgsl`` and ``ViewerRenderer._encode_highlight`` -- plus the UI and CLI
doors landed on ``main`` together with these tests, so nothing here is an expected red: a
failure names a regression in the feature, not a branch that has not merged.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import wgpu  # noqa: E402

from atreeviewer.render import _fake, camera_util, channels  # noqa: E402
from atreeviewer.render import device as device_util  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.geometry import RenderItem  # noqa: E402
from atreeviewer.render.renderer import ViewerRenderer  # noqa: E402

WIDTH, HEIGHT = 320, 200
#: The frozen tint colour and alpha. ACCENT_RGB exists on main (channels.py:704); the
#: alpha is the constant the tint pass reads, frozen not per-call.
FROZEN_ACCENT_RGB = (0.0, 229.0 / 255.0, 160.0 / 255.0)
FROZEN_HIGHLIGHT_ALPHA = 0.75
#: How far a tinted pixel may sit from exactly one ``HIGHLIGHT_ALPHA`` layer, expressed as
#: the layer fraction rather than LSB: rounding in the fixed point target moves a fraction
#: by well under a percent, while a second stacked layer moves it from 0.75 to 0.9375.
LAYER_SLACK = 0.06
#: A channel narrower than this many LSB between the plain pixel and the accent carries no
#: usable signal, because dividing rounding into a difference of a few LSB invents a layer.
FRACTION_MIN_DELTA = 12.0
_STATE = {}


# ---------------------------------------------------------------------------
# harness: a render pass that records calls, and a device that records pipeline
# descriptors. Both are used exactly the way ``test_render_channels.py`` drives the
# private encode methods: no submission, just the ordered calls / built pipelines.
# ---------------------------------------------------------------------------


class _RecordingPass:
    """Records every ``render_pass`` call ``_encode_highlight`` (or ``_encode_draws``) makes.

    The attribute set is the same surface ``_encode_draws`` uses plus
    ``set_stencil_reference``, so a highlight encoder built on any of ``draw`` /
    ``draw_indexed`` is captured. ``draws`` is the ordered list
    of rasterized calls only -- that is the list the node-filter and skip assertions count.
    """

    def __init__(self):
        self.calls = []
        self.draws = []
        self.pipelines = []

    def set_pipeline(self, pipeline):
        self.calls.append(("pipeline", id(pipeline)))
        self.pipelines.append(id(pipeline))

    def set_stencil_reference(self, value):
        self.calls.append(("stencil_reference", int(value)))

    def set_bind_group(self, slot, group):
        self.calls.append(("bind%d" % int(slot), id(group)))

    def set_vertex_buffer(self, slot, buffer, *rest):
        self.calls.append(("vertex", id(buffer)))

    def set_index_buffer(self, buffer, fmt, offset=0, *rest):
        self.calls.append(("index", id(buffer), str(fmt)))

    def draw(self, vertex_count, instance_count=1, first_vertex=0, first_instance=0):
        self.calls.append(("draw", int(vertex_count)))
        self.draws.append(("draw", int(vertex_count)))

    def draw_indexed(
        self,
        index_count,
        instance_count=1,
        first_index=0,
        base_vertex=0,
        first_instance=0,
    ):
        self.calls.append(("draw_indexed", int(index_count), int(first_index)))
        self.draws.append(("draw_indexed", int(index_count), int(first_index)))


class _SpyDevice:
    """A device forwarder that must be the renderer's *constructor* device.

    ``_build_pipelines`` runs inside ``ViewerRenderer.__init__`` (renderer.py:836-841): the
    background, mesh and voxel pipelines (both ``two_sided`` variants) are created before any
    test can reach the instance, so a spy swapped in afterwards captures none of them and the
    main-geometry depth state is unreadable. Installing this as the constructor's device records
    every ``create_render_pipeline`` descriptor -- the construction-time main pipelines and any
    highlight pipeline built lazily -- keyed by ``id(pipeline)``. A wgpu ``RenderPipeline``
    exposes no Python-readable depth field, so the descriptor kwargs are the only place the
    ``always``/no-write/src-alpha contract is checkable.

    Assigning one of these to ``ViewerRenderer(device=...)`` keeps the shared device clean (the
    ``_CallForwarder`` idiom from ``test_render_channels.py``): every attribute that is not
    ``create_render_pipeline`` or ``create_command_encoder`` is forwarded untouched, and
    ``device.queue`` resolves on the real device, so ``self._queue`` is real.

    While ``ops`` is a list (armed by :func:`_frame_ops`) it also wraps the frame's render pass so
    one ``render()`` call yields an ordered ``[(op, tag), ...]`` sequence; when ``ops`` is ``None``
    the encoder is passed through unrecorded.
    """

    def __init__(self, target):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "descriptors", {})
        object.__setattr__(self, "creation_order", [])
        object.__setattr__(self, "ops", None)

    def _record(self, pipeline, kwargs):
        depth = kwargs.get("depth_stencil") or {}
        fragment = kwargs.get("fragment") or {}
        targets = fragment.get("targets") or [{}]
        blend = targets[0].get("blend") if targets else None
        desc = {
            "label": str(kwargs.get("label", "")),
            "depth": depth,
            "targets": targets,
            "blend": blend,
        }
        object.__getattribute__(self, "descriptors")[id(pipeline)] = desc
        object.__getattribute__(self, "creation_order").append((id(pipeline), desc))

    def _tag(self, pipeline):
        """Name a bound pipeline from its recorded descriptor: tint / background / geometry."""
        desc = object.__getattribute__(self, "descriptors").get(id(pipeline)) or {}
        compare, write, src_alpha = _depth_tuple(desc)
        if _is_highlight_desc(desc):
            return "tint"
        if compare == "always":
            return "background"
        if desc:
            return "geometry"
        # A pipeline with no captured descriptor should not happen (the spy is the
        # constructor device), but fall back to the label so an unexpected pass is still tagged.
        label = str(getattr(pipeline, "label", "")).lower()
        return "background" if "background" in label else "geometry"

    def __getattr__(self, name):
        target = object.__getattribute__(self, "_target")
        value = getattr(target, name)
        if name == "create_render_pipeline" and callable(value):
            real = value

            def wrapped(*args, **kwargs):
                pipeline = real(*args, **kwargs)
                self._record(pipeline, kwargs)
                return pipeline

            return wrapped
        if name == "create_command_encoder":
            ops = object.__getattribute__(self, "ops")
            if ops is None:
                return value
            real_create = value

            def create_encoder(*a, **k):
                encoder = real_create(*a, **k)
                real_begin = encoder.begin_render_pass

                def begin(*ba, **bk):
                    rp = real_begin(*ba, **bk)
                    for pname in ("set_pipeline", "draw", "draw_indexed"):
                        real_fn = getattr(rp, pname)

                        def rec(*ca, _fn=real_fn, _name=pname, **ck):
                            if _name == "set_pipeline":
                                ops.append(("pipeline", self._tag(ca[0])))
                            else:
                                ops.append((_name, int(ca[0])))
                            return _fn(*ca, **ck)

                        setattr(rp, pname, rec)
                    return rp

                encoder.begin_render_pass = begin
                return encoder

            return create_encoder
        return value


def _depth_tuple(desc):
    """(compare_lower, depth_write_enabled, blend_is_src_alpha) for one descriptor.

    ``blend_is_src_alpha`` is True only when a blend dict is present AND its colour source
    factor is the frozen ``src-alpha`` (the interface says the tint composites with
    src_alpha), so a pipeline that enabled some other blend still fails the highlight match.
    """
    depth = desc.get("depth") or {}
    compare = str(depth.get("depth_compare", "")).lower()
    write = bool(depth.get("depth_write_enabled", False))
    blend = desc.get("blend")
    src_alpha = False
    if isinstance(blend, dict):
        color = blend.get("color") or {}
        src = str(color.get("src_factor", "")).lower().replace("_", "-")
        src_alpha = "src-alpha" in src
    return (compare, write, src_alpha)


def _is_highlight_desc(desc):
    """True when a pipeline descriptor is the tint pass: always + no depth write + src-alpha."""
    compare, write, src_alpha = _depth_tuple(desc)
    return compare == "always" and write is False and src_alpha


def _is_main_geometry_desc(desc):
    """True when a pipeline descriptor is a main geometry pass: less + depth write, no src-alpha tint."""
    compare, write, src_alpha = _depth_tuple(desc)
    return compare == "less" and write is True and not src_alpha


def _identity():
    return np.eye(4, dtype=np.float32)


def _gpu(case):
    """Skip a whole GPU test class with a reason when there is no device (test_render_debug idiom)."""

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
    renderer = ViewerRenderer(device, "rgba8unorm", WIDTH, HEIGHT)
    (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
    cube_geo = renderer.geometry_cache.upload(cube, transforms[0])
    voxel_geo = renderer.geometry_cache.upload(voxels, transforms[1])
    renderer.set_materials(materials)
    renderer.set_items(
        [
            RenderItem(geo=cube_geo, node=1, representation_index=1),
            RenderItem(geo=voxel_geo, node=2, representation_index=2),
        ]
    )
    bounds = _fake.transformed_bounds([cube, voxels], transforms)
    camera = camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3]
    renderer.set_camera(*camera)
    renderer.set_background_enabled(False)
    renderer.set_debug_source(_fake.node_table())
    _STATE["camera"] = camera
    _STATE["renderer"] = renderer
    _STATE["materials"] = materials
    _STATE["scene"] = ((cube, voxels), transforms)
    _STATE["node_table"] = renderer.debug_source()


def tearDownModule():
    renderer = _STATE.get("renderer")
    if renderer is not None:
        renderer.dispose()
    _STATE.clear()


def _fresh_renderer(case=None, voxel_only=False, device=None):
    """A private renderer on the shared device, mirroring BackgroundRecordCostTest.

    A pipeline is built once per renderer (the expensive part is the shader compile), so a
    test that needs its own lazily-created highlight pipeline gets a fresh instance and never
    disturbs the module renderer's cached pipelines. ``case`` is the ``TestCase`` to register
    cleanup on, so each test disposes its own renderer.

    ``device`` is handed to the constructor (default the shared device); :func:`_spied_renderer`
    passes a :class:`_SpyDevice` here so ``_build_pipelines`` runs under it.

    ``voxel_only`` drops the CUBE and keeps the voxel. The compute-resolve contrast needs a frame
    holding only the record the resolve owns: under ``resolve`` the main pass drops the voxel
    record, so a cube in the list would still draw and ``main_rec.draws == []`` could not prove
    the resolve skipped it. The uploaded geometry is stashed on the instance as ``_hl_entries`` so
    a caller can release one and watch the encoder skip it.
    """
    renderer = ViewerRenderer(device or _STATE["device"], "rgba8unorm", WIDTH, HEIGHT)
    if case is not None:
        case.addCleanup(renderer.dispose)
    (cube, voxels), transforms, materials, _flags = _fake.fake_scene()
    cube_geo = renderer.geometry_cache.upload(cube, transforms[0])
    voxel_geo = renderer.geometry_cache.upload(voxels, transforms[1])
    renderer.set_materials(materials)
    if voxel_only:
        items = [RenderItem(geo=voxel_geo, node=2, representation_index=2)]
    else:
        items = [
            RenderItem(geo=cube_geo, node=1, representation_index=1),
            RenderItem(geo=voxel_geo, node=2, representation_index=2),
        ]
    renderer.set_items(items)
    bounds = _fake.transformed_bounds([cube, voxels], transforms)
    camera = camera_util.fit_view(bounds, WIDTH / HEIGHT)[:3]
    renderer.set_camera(*camera)
    renderer.set_background_enabled(False)
    renderer.set_debug_source(_fake.node_table())
    renderer._hl_entries = {"cube": cube, "voxels": voxels, "transforms": transforms}
    return renderer


def _spied_renderer(case=None, voxel_only=False):
    """A renderer built ON a :class:`_SpyDevice`, so construction pipelines are captured.

    Returns ``(renderer, spy)``. The spy is the constructor device: it records the mesh/voxel/
    background depth descriptors ``__init__`` builds eagerly and any highlight pipeline
    creates later, which is the only way to read the tint's always/no-write/src-alpha state and
    to prove the main geometry pass is untouched.
    """
    spy = _SpyDevice(_STATE["device"])
    renderer = _fresh_renderer(case, voxel_only=voxel_only, device=spy)
    return renderer, spy


def _frame_ops(renderer, spy):
    """Ordered (op, tag) list of one ``render()`` frame's render-pass calls.

    Arms the already-installed constructor spy with a fresh ``ops`` list, renders once, then
    disarms it; because the spy is the constructor device, every bound pipeline (main geometry,
    background, lazily built tint) has a descriptor and tags correctly.
    """
    ops = []
    object.__setattr__(spy, "ops", ops)
    try:
        renderer.render()
    finally:
        object.__setattr__(spy, "ops", None)
    return ops


# ---------------------------------------------------------------------------
# Frozen surface: the two constants and the shader file, asserted without a device.
# ---------------------------------------------------------------------------


class HighlightSurfaceTest(unittest.TestCase):
    """The constants and the shader source the interface froze for ``render/``.

    These three names are the whole frozen surface on the ``render/`` side: the reused
    theme colour, the tint alpha the shader mirrors, and the shader file itself. They are
    asserted without a device so a machine with no wgpu adapter still catches a rename.
    """

    def test_accent_rgb_is_the_theme_green(self):
        # Pins the frozen colour reused from channels.py:704; passes on main.
        self.assertEqual(
            tuple(round(float(c), 6) for c in channels.ACCENT_RGB),
            tuple(round(float(c), 6) for c in FROZEN_ACCENT_RGB),
            "the highlight reuses channels.ACCENT_RGB, not a private copy of #00E5A0",
        )

    def test_highlight_alpha_constant_is_frozen(self):
        # contract: channels.HIGHLIGHT_ALPHA == 0.75, a constant and not an argument.
        self.assertTrue(
            hasattr(channels, "HIGHLIGHT_ALPHA"),
            "channels carries no HIGHLIGHT_ALPHA: the tint alpha has no single source",
        )
        self.assertAlmostEqual(
            float(channels.HIGHLIGHT_ALPHA), FROZEN_HIGHLIGHT_ALPHA, places=6,
            msg="the tint alpha is frozen at 0.75, not a per-call parameter",
        )

    def test_highlight_shader_is_pure_ascii_and_assembles(self):
        # contract 7.1: a new shaders/highlight.wgsl, ASCII, readable through read_shader
        # (which prepends common.wgsl).
        source = renderer_module.read_shader("highlight")
        self.assertIsInstance(source, str)
        self.assertTrue(
            source.isascii(),
            "assembled highlight shader must be pure ASCII (contract 7.1)",
        )
        # read_shader concatenates common.wgsl + highlight.wgsl; require an entry point so
        # an empty or comment-only file cannot pass.
        for entry in ("vs_main", "fs_main"):
            self.assertIn(
                "fn %s(" % entry, source,
                "highlight.wgsl must declare a %s entry point" % entry,
            )
        # The raw file on disk is also ASCII, checked the same way the debug shader is.
        body = renderer_module.read_source_file("highlight")
        self.assertTrue(body.isascii(), "highlight.wgsl on disk must be pure ASCII")


# ---------------------------------------------------------------------------
# The shader mirrors Python values and the mesh pass's decisions. WGSL has no include,
# so these three pins are the only thing keeping the two sides of each claim together.
# ---------------------------------------------------------------------------


class HighlightShaderMirrorTest(unittest.TestCase):
    """highlight.wgsl's tint literal, its clip inheritance, and its mesh ABI."""

    #: ``finalize(vec4<f32>(r, g, b, a), ...)`` -- the one place the flat colour exists.
    _TINT_RE = re.compile(
        r"finalize\(\s*vec4<f32>\(\s*([-0-9.eE+,\s]+?)\s*\)\s*,", re.M)

    def _tint_literal(self):
        body = renderer_module.read_source_file("highlight")
        found = self._TINT_RE.findall(body)
        self.assertEqual(
            len(found), 1,
            "highlight.wgsl must tint from exactly one vec4 literal, found %d" % len(found),
        )
        parts = [float(p.strip()) for p in found[0].split(",")]
        self.assertEqual(
            len(parts), 4, "the tint literal is not four components: %r" % (found[0],))
        return parts

    def test_tint_rgb_is_channels_accent(self):
        r, g, b, _alpha = self._tint_literal()
        accent = [float(c) for c in channels.ACCENT_RGB]
        self.assertEqual(
            len(accent), 3, "channels.ACCENT_RGB is an rgb triple, got %r" % (accent,))
        for got, want, name in zip((r, g, b), accent, ("red", "green", "blue")):
            self.assertAlmostEqual(
                got, want, delta=1e-9,
                msg="highlight.wgsl %s is %r but channels.ACCENT_RGB says %r -- the shader "
                    "mirrors the Python constant because WGSL has no include" % (name, got, want),
            )

    def test_tint_alpha_is_channels_highlight_alpha(self):
        _r, _g, _b, alpha = self._tint_literal()
        self.assertAlmostEqual(
            alpha, float(channels.HIGHLIGHT_ALPHA), delta=1e-9,
            msg="the shader's alpha %r and channels.HIGHLIGHT_ALPHA %r must not drift apart"
            % (alpha, channels.HIGHLIGHT_ALPHA),
        )

    def test_tint_pass_inherits_the_alpha_clip_instead_of_copying_it(self):
        """The holes in a leaf map stay holes because the rule is read, not repeated.

        The pass runs the shared ``shade_fragment`` purely to read ``clipped`` and discards
        on it, and declares no threshold of its own. A copied rule is the way this shader
        ends up tinting punched-out texels, so both halves are pinned: the call that reads
        the decision and the absence of a second one.
        """
        body = renderer_module.read_source_file("highlight")
        self.assertIn("shade_fragment(", body)
        self.assertIn("shaded.clipped", body)
        self.assertIn("discard", body)
        self.assertNotIn(
            "alpha_clip", body,
            "highlight.wgsl restates the clip threshold instead of reading the decision out "
            "of shade_fragment's clipped flag",
        )

    def test_tint_pass_declares_the_mesh_bindings_and_vertex_slots(self):
        """One shader serves mesh and voxel records because its interface is the mesh pass's.

        ``_encode_highlight`` re-binds the main pipeline's bind groups without rebuilding
        them, so a binding that drifts from mesh.wgsl is a validation error at draw time,
        not a red test -- unless it is pinned here.
        """
        highlight = renderer_module.read_source_file("highlight")
        mesh = renderer_module.read_source_file("mesh")

        def declarations(body):
            return [
                line.split("{")[0].strip()
                for line in body.splitlines()
                if line.strip().startswith("@group(")
            ]

        self.assertEqual(
            declarations(highlight), declarations(mesh),
            "the tint pass bind groups no longer match the mesh pass it reuses",
        )

        def locations(body):
            struct = re.search(r"struct \w+Vertex \{(.*?)\n\};", body, re.S)
            self.assertIsNotNone(struct, "no *Vertex struct found")
            return re.findall(r"@location\((\d+)\)", struct.group(1))

        self.assertEqual(
            locations(highlight), locations(mesh),
            "the tint vertex layout no longer matches the 128 byte mesh record",
        )


# ---------------------------------------------------------------------------
# GPU: depth/blend state of the pipelines, read off the create descriptors.
# ---------------------------------------------------------------------------


@_gpu
class HighlightPipelineStateTest(unittest.TestCase):
    """The tint pass is always/no-write/src-alpha; the main geometry pass stays less/write."""

    def tearDown(self):
        renderer = _STATE.get("renderer")
        if renderer is not None:
            renderer.set_debug_selection([])
            if hasattr(renderer, "set_selection_highlight"):
                renderer.set_selection_highlight(False)

    def test_no_main_pipeline_is_always_or_no_write(self):
        """A plain frame (highlight never asked for) has only less+write geometry pipelines.

        This is the "you did not break the main pipeline" guard: it runs with the feature
        off, so it is the guard against relaxing the geometry depth to satisfy the tint, and
        geometry depth to satisfy the tint. It is the harness anchor -- the one GPU case that
        is green on ``main`` -- proving the file imports, the constructor-time spy captures the
        eager ``_build_pipelines`` output, and the descriptor depth read works.
        """
        renderer, spy = _spied_renderer(self)
        renderer.render()
        geometry = [
            desc
            for _pid, desc in spy.creation_order
            if desc["label"].startswith("atree-pipeline-mesh")
            or desc["label"].startswith("atree-pipeline-voxel")
        ]
        self.assertTrue(geometry, "no mesh/voxel pipeline was captured at construction")
        for desc in geometry:
            self.assertTrue(
                _is_main_geometry_desc(desc),
                "a main geometry pipeline lost its less+write depth: %s" % (_depth_tuple(desc),),
            )

    def test_highlight_pipeline_binds_always_no_write_src_alpha(self):
        """With the switch on and a selected node, a second src-alpha/always pass exists.

        Captures the highlight pipeline the same way
        ``test_no_main_pipeline_is_always_or_no_write`` does and checks it against the frozen
        depth/blend contract, plus the stencil mark that keeps a pixel to one layer.

        The mark half matters as much as the blend half. One render pass owns one depth-stencil
        attachment, so the plane the tint marks is the same plane the geometry and the overlay
        share: a main pipeline that also wrote it would hide the selected node behind whatever
        drew there first, and a tint pipeline without it blends a fresh layer for every surface
        that crosses the ray. Neither slip crashes, so both are read off the descriptor.
        """
        renderer, spy = _spied_renderer(self)
        renderer.set_debug_selection([1, 2])
        # contract: ViewerRenderer.set_selection_highlight(enabled) -> bool.
        applied = renderer.set_selection_highlight(True)
        self.assertTrue(renderer.selection_highlight_enabled(), "switch did not turn on")
        renderer.render()
        captured = spy.creation_order
        highlight = [desc for _pid, desc in captured if _is_highlight_desc(desc)]
        self.assertTrue(
            highlight,
            "no pipeline with depth_compare=always, depth_write=False and a src-alpha blend "
            "was created for the tint (frozen depth/blend contract): %s"
            % [(_d["label"], _depth_tuple(_d)) for _pid, _d in captured],
        )
        self.assertTrue(applied in (True, False), "set_selection_highlight returned a non-bool")
        for desc in highlight:
            depth = desc["depth"]
            for face in ("stencil_front", "stencil_back"):
                state = depth.get(face) or {}
                self.assertIn("equal", str(state.get("compare", "")).lower(),
                              "the tint %s does not test the mark with equal: %s" % (face, state))
                self.assertIn("increment", str(state.get("pass_op", "")).lower(),
                              "the tint %s does not raise the mark on a pass: %s" % (face, state))
                for op in ("fail_op", "depth_fail_op"):
                    self.assertIn("keep", str(state.get(op, "")).lower(),
                                  "the tint %s clobbers the mark on a %s: %s" % (face, op, state))
            self.assertEqual(int(depth.get("stencil_read_mask", 0)), 1,
                             "the tint reads more of the stencil plane than the one mark bit")
            self.assertEqual(int(depth.get("stencil_write_mask", 0)), 1,
                             "the tint writes more of the stencil plane than the one mark bit")
        others = [desc for _pid, desc in captured if not _is_highlight_desc(desc)]
        self.assertTrue(others, "only the tint pipeline was captured, so the sweep proved nothing")
        for desc in others:
            leaked = sorted(k for k in desc["depth"] if "stencil" in k)
            self.assertEqual(
                leaked, [],
                "%s carries stencil state and would fight the tint for the plane" % desc["label"],
            )

    def test_highlight_pipeline_is_the_one_the_encoder_binds(self):
        """``_encode_highlight`` binds the always/no-write/src-alpha pipeline, not a main one.

        This ties the descriptor to ``_encode_highlight(render_pass) -> int``, the
        private-encode entry the interface froze.
        """
        renderer, spy = _spied_renderer(self)
        renderer.set_debug_selection([1])
        renderer.set_selection_highlight(True)
        recording = _RecordingPass()
        issued = renderer._encode_highlight(recording)
        self.assertIsInstance(issued, int)
        self.assertGreater(issued, 0, "no highlight draw was issued for a selected node")
        self.assertGreater(len(recording.draws), 0, "encoder bound but issued no draw call")
        bound = [spy.descriptors.get(pid) for pid in set(recording.pipelines)]
        bound = [d for d in bound if d is not None]
        self.assertTrue(
            any(_is_highlight_desc(d) for d in bound),
            "_encode_highlight bound a pipeline that is not the always/no-write/src-alpha tint: %s"
            % [_depth_tuple(d) for d in bound],
        )
        # Same recording, one more claim: the pass names the reference its face state tests
        # against before it draws. WebGPU opens a pass with the reference at 0, so this is
        # belt and braces today -- it is pinned because the whole dedup rests on that value
        # matching what the plane was cleared to, and an encoder that later binds another one
        # has to trip here rather than quietly tint nothing.
        ops = [call[0] for call in recording.calls]
        refs = [call[1] for call in recording.calls if call[0] == "stencil_reference"]
        self.assertEqual(refs, [0], "the tint pass did not state a single stencil reference of 0")
        drawn = [i for i, name in enumerate(ops) if name in ("draw", "draw_indexed")]
        self.assertTrue(drawn, "the tint pass drew nothing, so the ordering proved nothing")
        self.assertLess(
            ops.index("stencil_reference"), min(drawn),
            "the tint drew before naming its stencil reference: %s" % ops[:6],
        )


# ---------------------------------------------------------------------------
# GPU: node filtering, empty-selection note, released-record skip, compute redraw.
# ---------------------------------------------------------------------------


@_gpu
class HighlightEncodeTest(unittest.TestCase):
    """The per-record decisions of ``_encode_highlight``, driven with a recording pass."""

    def tearDown(self):
        renderer = _STATE.get("renderer")
        if renderer is not None:
            renderer.set_debug_selection([])
            if hasattr(renderer, "set_selection_highlight"):
                renderer.set_selection_highlight(False)
            renderer.set_voxel_backend("hardware")

    def _records_for(self, renderer, node):
        return [d for d in renderer._draws if int(d.node) == int(node)]

    def test_only_selected_nodes_are_redrawn(self):
        """Node filter: a selected node's records draw, an unselected one's do not.

        The highlight draws the node itself, never descendants; here the fake scene has two
        nodes (1 cube mesh, 2 voxel). Selecting 1 must draw exactly node 1's records. RED on
        main (no ``set_selection_highlight`` / ``_encode_highlight``).
        """
        renderer = _fresh_renderer(self)
        node1 = self._records_for(renderer, 1)
        self.assertTrue(node1, "the fixture built no cube records for node 1")
        renderer.set_debug_selection([1])
        renderer.set_selection_highlight(True)
        recording = _RecordingPass()
        renderer._encode_highlight(recording)
        self.assertGreater(
            len(recording.draws), 0, "selected node 1 produced no highlight draw"
        )
        # Selecting a node that has no records at all draws nothing.
        empty_rec = _RecordingPass()
        renderer.set_debug_selection([9999])
        renderer._encode_highlight(empty_rec)
        self.assertEqual(
            empty_rec.draws, [], "a node with no geometry record was highlight-drawn"
        )

    def test_empty_selection_draws_nothing_and_says_so(self):
        """Switch on + empty selection: zero highlight draws, and a disclosure note.

        Contract 10.3 -- a switch that produced no visible change must be explainable. The
        exact sentence is the renderer's to choose, so the assertion is wording independent:
        on with an empty selection adds at least one note that the same renderer with the
        switch off did not have.
        """
        renderer = _fresh_renderer(self)
        renderer.set_debug_selection([])
        if hasattr(renderer, "set_selection_highlight"):
            renderer.set_selection_highlight(False)
        renderer.render()
        base_notes = set(renderer.stats()["notes"])
        renderer.set_selection_highlight(True)
        recording = _RecordingPass()
        renderer._encode_highlight(recording)
        self.assertEqual(
            recording.draws, [], "an empty selection still issued a highlight draw"
        )
        state = renderer.selection_highlight_state()
        self.assertEqual(
            set(state), {"enabled", "records", "matched", "skipped"},
            "selection_highlight_state key set drifted from the frozen contract: %s" % sorted(state),
        )
        self.assertEqual(int(state["matched"]), 0, "empty selection matched records")
        renderer.render()
        on_notes = set(renderer.stats()["notes"])
        self.assertGreater(
            len(on_notes - base_notes), 0,
            "highlight on with an empty selection added no disclosure note (contract 10.3)",
        )

    def test_released_record_is_skipped_not_submitted(self):
        """A record whose buffers were released counts as skipped, never drawn.

        renderer.py:2030-2040 records why: naming a destroyed buffer to ``queue.submit``
        aborts the process in a Rust panic with no Python exception, so the encoder must drop
        such a record and count it in ``skipped``.
        """
        renderer = _fresh_renderer(self)
        renderer.set_debug_selection([1])
        renderer.set_selection_highlight(True)
        # Sanity: before release the node has records and would draw.
        self.assertTrue(self._records_for(renderer, 1))
        # Release the cube geometry: ``GpuGeometry.release`` nulls the buffers the records
        # read through ``geo``.
        entries = renderer._hl_entries
        renderer.geometry_cache.release(entries["cube"], entries["transforms"][0])
        for record in self._records_for(renderer, 1):
            self.assertIsNone(record.vertex_buffer, "release must null the vertex buffer")
        recording = _RecordingPass()
        renderer._encode_highlight(recording)
        self.assertEqual(
            recording.draws, [], "a released-buffer record was still named to the pass"
        )
        state = renderer.selection_highlight_state()
        self.assertGreaterEqual(
            int(state["skipped"]), 1, "released records were not counted as skipped: %s" % state
        )

    def test_unmatched_selection_reports_zero_and_discloses(self):
        """A selection that names no drawn record tints nothing and says so.

        The switch being on is not evidence anything was tinted, and contract 10.3 wants the
        gap explained rather than left for a reader to guess. This is the branch after a
        selection survives a tree edit: the ids are real, none of them owns a draw record, so
        ``matched`` stays 0 and a frame lane note has to appear that the off frame did not have.
        """
        renderer = _fresh_renderer(self)
        renderer.set_debug_selection([9999])
        renderer.set_selection_highlight(False)
        renderer.render()
        quiet = set(renderer.fidelity_notes()["frame"])
        renderer.set_selection_highlight(True)
        renderer.render()
        state = renderer.selection_highlight_state()
        self.assertTrue(bool(state["enabled"]), "the switch did not turn on")
        self.assertGreater(state["records"], 0, "the fixture drew no records at all")
        self.assertEqual(
            (state["matched"], state["skipped"]), (0, 0),
            "an unmatched selection still reached the tint: %s" % (state,),
        )
        loud = set(renderer.fidelity_notes()["frame"])
        new = loud - quiet
        self.assertTrue(
            new, "switching the tint on with nothing to tint added no disclosure note")
        self.assertTrue(
            any("highlight" in text.lower() for text in new),
            "the notes the tint added never name the switch: %s" % (sorted(new),))

    def test_compute_backend_still_redraws_selected_voxel(self):
        """Compute resolve must not make the tint forget the voxel (the easy mistake).

        Under ``resolve`` the main pass drops the voxel records (the compute resolve owns
        them), yet ``_encode_highlight`` must still draw the selected voxel via the
        CPU-expanded box triangles. Contrasting the two encoders on one resolving frame is
        what catches a highlight that copies the main pass's resolve skip;
        skipped if the adapter has no compute backend.
        """
        renderer = _fresh_renderer(self, voxel_only=True)
        try:
            renderer.set_voxel_backend("compute")
        except (RuntimeError, ValueError) as exc:
            self.skipTest("no compute voxel backend: %s" % exc)
        if renderer.voxel_backend() != "compute":
            self.skipTest("adapter refused the compute backend")
        self.assertTrue(self._records_for(renderer, 2), "no voxel record was built")
        renderer.set_debug_selection([2])
        renderer.set_selection_highlight(True)
        # A real frame establishes the resolving state the encoder reads.
        renderer.render()
        main_rec = _RecordingPass()
        skipped = renderer._encode_draws(main_rec, True)  # resolve=True drops the voxel
        self.assertIsInstance(skipped, int)
        self.assertEqual(
            main_rec.draws, [],
            "the resolving main pass drew the voxel record it is supposed to hand to the resolve",
        )
        # The highlight pass, same scene, same selection, MUST still draw the voxel.
        hl_rec = _RecordingPass()
        issued = renderer._encode_highlight(hl_rec)
        self.assertGreater(
            len(hl_rec.draws), 0,
            "the highlight pass skipped the voxel under compute resolve -- the tint must be "
            "redrawn by the hardware triangle path even when the main pass resolved it",
        )
        self.assertGreater(issued, 0, "_encode_highlight reported zero draws but issued some")
        renderer.set_voxel_backend("hardware")


# ---------------------------------------------------------------------------
# GPU: "off by default" is a hard claim -- no extra pass, no op sequence change.
# ---------------------------------------------------------------------------


@_gpu
class HighlightOffBaselineTest(unittest.TestCase):
    """With the switch off the frame is byte-for-byte the un-highlighted frame.

    This is the argument behind "the pixel baseline is not re-recorded": an off frame binds
    no blended pipeline and its render-pass ops match a renderer that was never asked to
    highlight. It runs the real ``render()`` loop, so it does not depend on the private
    encoder being merged -- only on ``set_selection_highlight`` existing.
    """

    def test_off_frame_binds_no_tint_pipeline(self):
        renderer, spy = _spied_renderer(self)
        renderer.set_debug_selection([1, 2])
        renderer.set_selection_highlight(False)
        self.assertFalse(renderer.selection_highlight_enabled())
        ops = _frame_ops(renderer, spy)
        self.assertNotIn(
            ("pipeline", "tint"), ops,
            "a highlight-off frame bound the tint pipeline",
        )
        self.assertIn(("pipeline", "geometry"), ops, "the plain frame drew no geometry")

    def test_off_then_empty_on_matches_pure_frame(self):
        """Off and on-with-nothing-to-draw produce an identical op sequence."""
        renderer, spy = _spied_renderer(self)
        renderer.set_debug_selection([])
        renderer.set_selection_highlight(False)
        off_ops = _frame_ops(renderer, spy)
        renderer.set_selection_highlight(True)
        on_empty_ops = _frame_ops(renderer, spy)
        self.assertEqual(
            off_ops, on_empty_ops,
            "an on-but-empty selection changed the frame's call sequence; the pixel baseline "
            "re-record claim depends on this being identical",
        )
        self.assertNotIn(("pipeline", "tint"), on_empty_ops)

    def test_on_with_selection_adds_a_tint_pass(self):
        """A selected node makes the tint pipeline show up in the frame ops."""
        renderer, spy = _spied_renderer(self)
        renderer.set_debug_selection([1])
        renderer.set_selection_highlight(True)
        ops = _frame_ops(renderer, spy)
        self.assertIn(
            ("pipeline", "tint"), ops,
            "the tint pipeline never bound for a selected drawn node",
        )


# ---------------------------------------------------------------------------
# GPU: report shapes and the real pixel evidence.
# ---------------------------------------------------------------------------


@_gpu
class HighlightReportTest(unittest.TestCase):
    """``stats()["selection_highlight"]`` and ``fidelity_notes()`` lane key sets."""

    def tearDown(self):
        renderer = _STATE.get("renderer")
        if renderer is not None and hasattr(renderer, "set_selection_highlight"):
            renderer.set_selection_highlight(False)
            renderer.set_debug_selection([])

    def test_stats_selection_highlight_key_set(self):
        renderer = _fresh_renderer(self)
        renderer.set_debug_selection([1])
        renderer.set_selection_highlight(True)
        renderer.render()
        block = renderer.stats()["selection_highlight"]
        self.assertEqual(
            set(block), {"enabled", "records", "matched", "skipped"},
            "stats()[selection_highlight] key set drifted from selection_highlight_state()",
        )
        state = renderer.selection_highlight_state()
        self.assertEqual(dict(block), dict(state), "stats and the state accessor disagree")

    def test_fidelity_notes_frame_lane_names_the_switch(self):
        """The empty-selection disclosure is reachable from the fidelity frame lane too.

        The precise lane name is not frozen, so this asserts the frame lane (which is
        where a per-frame disclosure lives, see renderer.py:_note_frame) carries the same
        sentence set as ``stats()["notes"]``. It is RED only for want of ``set_selection_highlight``.
        """
        renderer = _fresh_renderer(self)
        renderer.set_debug_selection([])
        renderer.set_selection_highlight(True)
        renderer.render()
        notes = renderer.fidelity_notes()
        self.assertIn("frame", notes, "fidelity_notes lost its frame lane")
        self.assertEqual(
            set(notes["frame"]) & set(renderer.stats()["notes"]),
            set(notes["frame"]),
            "stats()[notes] is not the merged frame lane fidelity_notes reports",
        )


@_gpu
class HighlightRealPixelsTest(unittest.TestCase):
    """Open the switch on a selected drawn node and theme green appears; close it, it goes.

    Runs only in the new (switch-on) branch: the feature is off by default, so the plain
    frame must not change (asserted by HighlightOffBaselineTest), and this class proves the
    on frame actually paints tint. The tint is a ``HIGHLIGHT_ALPHA`` blend over whatever
    colour is already in the pixel, so the assertion is the exact one layer residual against
    the plain frame -- the same "compare to the plain frame" strategy ``test_render_debug``
    uses, and stronger than a hue band because it also catches a second layer.
    """

    def _shoot(self, enabled, selection):
        """Render one frame with this switch and selection and hand back its pixels.

        ``read_pixels`` always reads the internal color target; a frame that went to an
        attached view is redrawn into it first (``stats()["gates"]["readback_repaints"]``),
        and that repaint carries the tint pass with it, so a canvas-less renderer measures
        the same pixels an attached one would. The array is the renderer's read cache, so it
        is copied before the next frame replaces the memo. Whether the frame tinted anything
        is each test's own claim, made off ``selection_highlight_state``.
        """
        renderer = _STATE["renderer"]
        renderer.set_debug_layers([])
        renderer.set_debug_selection(selection)
        renderer.set_selection_highlight(bool(enabled))
        renderer.render()
        return renderer.read_pixels().copy()

    def _layer_fractions(self, plain, tinted):
        """How far each changed pixel moved from the plain frame toward the accent.

        One src-alpha layer of alpha ``a`` leaves a pixel at ``plain + a * (accent - plain)``,
        and a second identical layer at ``plain + (1 - (1-a)**2) * (accent - plain)``, so the
        fraction ``(tinted - plain) / (accent - plain)`` reads directly as a layer count:
        ``a`` for one layer, ``1 - 0.65**k`` for k. Channels where the plain pixel already
        sits near the accent carry no signal (dividing by a difference of a few LSB turns
        rounding into a huge fraction), so only channels at least ``FRACTION_MIN_DELTA`` away
        are read.
        """
        accent = np.asarray(FROZEN_ACCENT_RGB, np.float32) * 255.0
        base = plain[..., :3].astype(np.float32)
        have = tinted[..., :3].astype(np.float32)
        changed = np.any(base != have, axis=-1)
        span = accent - base
        usable = changed[..., None] & (np.abs(span) >= FRACTION_MIN_DELTA)
        with np.errstate(invalid="ignore", divide="ignore"):
            fraction = np.where(usable, (have - base) / span, np.nan)
        return fraction[usable], int(np.count_nonzero(changed))

    def _shoot_without_the_mark(self, selection):
        """Render with the stencil test forced to ``always``: the picture before the plane was used.

        Only a guard, never a claim. The module constant is read when a pipeline is built, so two
        tint pipelines are built under it and swapped back out afterwards -- a swap, not a rebuild
        of the whole cache, because every built pipeline drags a pipeline layout with it and a
        discarded one is only freed when the collector gets round to it. That is not pedantry:
        rebuilding the cache here put some 370 ms of deferred teardown into whichever unrelated
        case ran next, and it landed inside ``test_model_strings``' census guard often enough to
        fail it.
        """
        renderer = _STATE["renderer"]
        fmt = renderer._sample_format
        # The trailing 1 is the pipeline's sample count, not a selection: the tint binds
        # in the post-resolve pass, so it stays 1 even on a 4x frame. Keying these on the
        # frame's count would swap out entries no frame ever binds and leave the real ones
        # holding the marked stencil state.
        keys = [("highlight", fmt, two_sided, 1) for two_sided in (False, True)]
        saved = dict(renderer_module.HIGHLIGHT_STENCIL_FACE)
        originals = {}
        temps = []
        try:
            renderer_module.HIGHLIGHT_STENCIL_FACE = dict(
                saved, compare=wgpu.CompareFunction.always
            )
            for key in keys:
                originals[key] = renderer._pipelines.get(key)
                renderer._pipelines.pop(key, None)
                temps.append(renderer._pipeline("highlight", fmt, key[2], 1))
            return self._shoot(True, selection)
        finally:
            renderer_module.HIGHLIGHT_STENCIL_FACE = saved
            for key in keys:
                if originals.get(key) is not None:
                    renderer._pipelines[key] = originals[key]
                else:
                    renderer._pipelines.pop(key, None)
            for pipeline in temps:
                try:
                    pipeline._release()
                except Exception:
                    pass

    def test_selected_mesh_tints_exactly_one_layer(self):
        plain = self._shoot(False, [1])
        tinted = self._shoot(True, [1])
        state = _STATE["renderer"].selection_highlight_state()
        self.assertGreater(
            int(state["matched"]), 0,
            "node 1 matched no draw record, so the pixels below prove nothing: %s" % (state,),
        )
        fraction, count = self._layer_fractions(plain, tinted)
        self.assertGreater(count, 0, "turning the tint on changed no pixel")
        alpha = float(channels.HIGHLIGHT_ALPHA)
        worst = float(np.max(np.abs(fraction - alpha)))
        self.assertLessEqual(
            worst, LAYER_SLACK,
            "the cube left pixels %r to %r of the way to the accent, and one %r layer is %r: "
            "the tint is not a single layer over the plain frame"
            % (round(float(np.min(fraction)), 3), round(float(np.max(fraction)), 3),
               alpha, alpha),
        )
        # Switching back off restores the plain frame at the same pixels.
        again = self._shoot(False, [1])
        self.assertTrue(
            np.array_equal(plain, again), "switching the tint off did not restore the frame"
        )

    def test_an_unmatched_selection_changes_no_pixel(self):
        """The tint reaches the selected representation or it reaches nothing at all.

        A ``depth_compare=always`` pass is one typo away from a flat green frame: bind the
        background triangle, or drop the node filter, and every pixel takes the layer. The
        encoder tests prove the call sequence; this proves the picture. Selecting an id that
        owns no record must leave the frame byte for byte alone.
        """
        plain = self._shoot(False, [1])
        unmatched = self._shoot(True, [9999])
        self.assertEqual(
            int(_STATE["renderer"].selection_highlight_state()["matched"]), 0,
            "the unmatched selection matched a record after all, so this proved nothing",
        )
        self.assertTrue(
            np.array_equal(plain, unmatched),
            "an unmatched selection tinted %d pixels"
            % int(np.count_nonzero(np.any(plain != unmatched, axis=-1))),
        )

    def test_stacked_voxel_shells_tint_exactly_one_layer(self):
        """The voxel record is the case the stencil plane exists to settle.

        ``depth_compare=always`` with no depth write means every surface of the selected node
        that covers a pixel can tint it, and the tint pass redraws a voxel as its CPU expanded
        box shells, so a ray through a solid region crosses several. The highlight pipeline
        therefore claims the pixel in the stencil plane of the frame's depth attachment first,
        and a later surface landing on a claimed pixel fails the test and is dropped. One layer
        at the worst pixel, not just the median, is the whole claim -- and the claim is only
        worth reading if these shells still overlap, so the same frame is rendered a second time
        with the mark disabled to show that it does.
        """
        plain = self._shoot(False, [2])
        tinted = self._shoot(True, [2])
        fraction, count = self._layer_fractions(plain, tinted)
        self.assertGreater(count, 0, "the voxel record tinted no pixel")
        alpha = float(channels.HIGHLIGHT_ALPHA)
        worst = float(np.max(np.abs(fraction - alpha)))
        self.assertLessEqual(
            worst, LAYER_SLACK,
            "stacked voxel shells tinted pixels between %r and %r of the way to the accent while "
            "one %r layer is %r: the region is brightening where the shells overlap instead of "
            "washing evenly"
            % (round(float(np.min(fraction)), 3), round(float(np.max(fraction)), 3), alpha, alpha),
        )
        stacked, _n = self._layer_fractions(plain, self._shoot_without_the_mark([2]))
        self.assertGreater(
            float(np.max(np.abs(stacked - alpha))), LAYER_SLACK,
            "these shells no longer overlap along any ray, so the frame above proves nothing "
            "about the mark: with the test disabled pixels stayed %r to %r"
            % (round(float(np.min(stacked)), 3), round(float(np.max(stacked)), 3)),
        )

    def test_the_mark_does_not_survive_into_the_next_frame(self):
        """The plane is cleared per frame, so an earlier frame's marks cannot veto a later tint.

        The dedup only holds if the mark dies with the frame: a stencil that is loaded instead of
        cleared carries every pixel the previous frame's tint reached, and the selection moving on
        still reads the old marks. Two orders that end on the same frame must land on the same
        pixels, which is what the cube selection in the middle is for.
        """
        plain = self._shoot(False, [2])
        voxels = self._shoot(True, [2])
        cube = self._shoot(True, [1])
        after_cube = self._shoot(True, [2])
        voxel_touched = np.any(plain != voxels, axis=-1)
        cube_touched = np.any(plain != cube, axis=-1)
        shared = int(np.count_nonzero(voxel_touched & cube_touched))
        self.assertGreater(
            shared, 0,
            "the cube and the voxel tint share no pixel, so this order proved nothing about a "
            "stale mark",
        )
        drift = int(np.count_nonzero(np.any(voxels != after_cube, axis=-1)))
        self.assertEqual(
            drift, 0,
            "a frame that tinted the cube first changed %d pixels of the voxel tint -- the "
            "stencil plane is surviving the frame that marked it" % drift,
        )

    def test_overlapping_selections_still_share_one_layer(self):
        """The mark is per pixel, not per node, so two selected nodes cannot double up.

        Selecting the cube and the voxel together lays two representations across the pixels
        where their silhouettes meet, and the region has to read as even as everywhere else.
        The single-node frames are shot only to prove the pair really does overlap: without
        that the assertion above would pass on two disjoint shapes.
        """
        plain = self._shoot(False, [1, 2])
        one = np.any(plain != self._shoot(True, [1]), axis=-1)
        two = np.any(plain != self._shoot(True, [2]), axis=-1)
        shared = int(np.count_nonzero(one & two))
        self.assertGreater(
            shared, 0, "the two nodes share no tinted pixel, so this proved nothing")
        both = self._shoot(True, [1, 2])
        fraction, count = self._layer_fractions(plain, both)
        self.assertGreater(count, 0, "selecting both nodes tinted no pixel")
        alpha = float(channels.HIGHLIGHT_ALPHA)
        worst = float(np.max(np.abs(fraction - alpha)))
        self.assertLessEqual(
            worst, LAYER_SLACK,
            "with both nodes selected pixels sit %r to %r of the way to the accent while one "
            "%r layer is %r: a second node on the same pixel laid a second layer"
            % (round(float(np.min(fraction)), 3), round(float(np.max(fraction)), 3), alpha, alpha),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
