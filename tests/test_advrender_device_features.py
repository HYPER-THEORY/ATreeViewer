"""The shared device's preferred-feature door (owner: dev2, ``render/device.py``).

Runnable two ways, no pytest:

    ATREEVIEWER_FULL=1 py -3.11 -u -m unittest tests.test_advrender_device_features
    py -3.11 -u tests/test_advrender_device_features.py

What this file is
-----------------

``atreeviewer/render/advrender/raster.py`` builds the ARP indexed visibility arm only when
``device.features`` carries ``primitive-index``, and the device the renderer hands it is the one
:func:`atreeviewer.render.device.get_device` returns with no arguments -- the wgpu global
default device, shared with rendercanvas. A required feature cannot be expressed on that door
at all (it hands back a device wgpu built, with no feature list consulted), and a hard
requirement would turn a machine without the feature into a ``RenderDeviceError`` before the
first frame. So :data:`device.PREFERRED_FEATURES` goes through wgpu's own soft door,
``preconfigure_default_device(preferred_features=...)``, whose documented meaning is "features
you want but do not strictly need", filtered against ``adapter.features`` inside
``get_default_device``.

The cases below pin the three properties neither the WGSL nor the stage code can show:

1. **The shared device stays the shared device.** The no-argument call still returns the object
   ``wgpu.utils.get_default_device`` hands out -- same identity, same adapter -- so a feature
   ask cannot split a session across two devices that cannot bind each other's buffers, and
   cannot change which adapter a session lands on.
2. **Absence is a no-op, never a failure.** With the adapter's feature set monkeypatched to
   empty, the shipped call still succeeds, the device advertises nothing, the report reads
   "asked, granted nothing, no error", and what comes back is the device this product rendered
   with before the ask existed. That is the ARP-off path on a machine without the feature.
3. **An explicit call gets only what it asked for.** ``get_device(required_features=...)``
   never picks up the preferred list on its own. ``render/gpu_time.py``'s probe therefore keeps
   its one-feature device, and ``tools/gpu_frame_time.py`` keeps whatever contract it states --
   which since the indexed visibility arm shipped is its timestamp features plus
   ``primitive-index`` when the adapter offers it, asked for by name and not inherited here.
   The hard-door behaviour stays as ``tests/test_render_channels.py::DeviceFeatureRequestTest``
   states it, and ``test_an_explicit_call_gets_only_what_it_asked_for`` keeps its meaning: it
   pins the leak, not the harness's list.

The fake helper re-implements the one line of ``wgpu.utils.device.DefaultDeviceHelper`` this
design leans on -- ``preferred & adapter.features`` -- rather than a guess about it, and
``SharedDeviceFeatureTest`` repeats the claims against a live device so a change in wgpu's own
semantics shows up here instead of in a frame. The live class skips, in the established ARP-suite
way, when the tier is not ``full`` or wgpu cannot build a device: the fake class is what runs on a
machine with no backend.
"""

from __future__ import annotations

import os
import sys
import unittest
import wgpu

# Make the package importable when run as a script from the worktree root or
# from the tests directory.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import device as device_util  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: The feature the ARP indexed arm needs to read its builtin. Spelled here instead of imported
#: from ``advrender/raster.py`` so this file reads on a tree where that arm has not landed, and
#: so a rename in either owner shows up as a diff rather than a silent pass.
PRIMITIVE_INDEX = "primitive-index"

#: The other half of the same ask, used by the leak case so the sentence "an explicit call
#: gets only what it asked for" is about two features, not one.
TIMESTAMP_QUERY = "timestamp-query"


class _Adapter(object):
    """Enough of ``GPUAdapter`` for both doors and for ``device.adapter``."""

    def __init__(self, features):
        self.features = list(features)
        self.summary = "atree-fake-adapter"
        self.info = {"name": "atree-fake-adapter", "backend_type": "Vulkan",
                     "device": "fake", "vendor": "fake", "description": "fake",
                     "adapter_type": "DiscreteGPU"}
        self.requested = None
        self.device = None

    def request_device_sync(self, label, required_features):
        # Recorded, not consumed: "the ask reached the adapter unchanged" is one of the claims.
        self.requested = list(required_features)
        self.device = _Device(self, sorted(required_features))
        return self.device


class _Device(object):
    def __init__(self, adapter, features=()):
        self.adapter = adapter
        self.queue = object()
        self.features = list(features)
        self.limits = {}


class _SharedHelper(object):
    """A stand-in for ``wgpu.utils.device.helper`` carrying the line this design leans on.

    wgpu-py 0.33's ``get_default_device`` does, in order: refuse configuration once the device
    exists, resolve the adapter, then ``extra = kwargs.pop("preferred_features", set()) &
    adapter.features`` and ``required = required_features | extra``. Only the last two lines
    matter here -- the preferred set is filtered against the very adapter the device comes
    from, which is what makes an absent feature a no-op instead of an error -- and they are
    reproduced rather than paraphrased, so a change in wgpu's semantics fails this fake's
    callers in the same direction it would fail the product.
    """

    def __init__(self, adapter_features=()):
        self.adapter = _Adapter(list(adapter_features))
        self.device_kwargs = {}
        self.calls = []
        self.device = None
        self.default_calls = 0

    def preconfigure(self, caller_info, **kwargs):
        if self.device is not None:
            # The real helper's sentence, because its shape is what the product has to handle.
            raise RuntimeError(
                "preconfigure_default_device (%s): default device cannot be configured after "
                "it is created; only call this at import-time." % caller_info)
        self.calls.append((str(caller_info), dict(kwargs)))
        for name in ("preferred_features", "required_features"):
            value = kwargs.get(name)
            if value is not None:
                self.device_kwargs.setdefault(name, set()).update(set(value))

    def get_default_device(self):
        self.default_calls += 1
        if self.device is None:
            kwargs = dict(self.device_kwargs)
            kwargs.pop("label", None)
            required = set(kwargs.get("required_features", ()))
            extra = set(kwargs.pop("preferred_features", set())) & set(self.adapter.features)
            self.device = _Device(self.adapter, sorted(required | extra))
        return self.device


class _DoorBase(unittest.TestCase):
    """Saves every module and wgpu global the door touches, because the door is global state."""

    def setUp(self):
        self.saved = {
            "cache": dict(device_util._CACHE),
            "forced": list(device_util._FORCED_BACKEND),
            "selections": dict(device_util._selections),
            "last": dict(device_util._last_selection),
            "preferred": dict(device_util._preferred),
            "probes": dict(device_util._MSAA_PROBES),
            "last_msaa": dict(device_util._last_msaa),
            "pick": device_util.pick_adapter,
            "default": wgpu.utils.get_default_device,
            "preconfigure": getattr(wgpu.utils, "preconfigure_default_device", None),
            "env": os.environ.get("ATREEVIEWER_BACKEND"),
        }

    def tearDown(self):
        saved = self.saved
        device_util._CACHE.clear()
        device_util._CACHE.update(saved["cache"])
        device_util._FORCED_BACKEND[:] = saved["forced"]
        device_util._selections.clear()
        device_util._selections.update(saved["selections"])
        device_util._last_selection.clear()
        device_util._last_selection.update(saved["last"])
        device_util._preferred.clear()
        device_util._preferred.update(saved["preferred"])
        device_util._MSAA_PROBES.clear()
        device_util._MSAA_PROBES.update(saved["probes"])
        device_util._last_msaa.clear()
        device_util._last_msaa.update(saved["last_msaa"])
        device_util.pick_adapter = saved["pick"]
        wgpu.utils.get_default_device = saved["default"]
        if saved["preconfigure"] is None:
            try:
                delattr(wgpu.utils, "preconfigure_default_device")
            except AttributeError:
                pass
        else:
            wgpu.utils.preconfigure_default_device = saved["preconfigure"]
        if saved["env"] is None:
            os.environ.pop("ATREEVIEWER_BACKEND", None)
        else:
            os.environ["ATREEVIEWER_BACKEND"] = saved["env"]

    def _install(self, adapter_features=()):
        """Wire a fake shared helper in, and arm the explicit door as a tripwire."""
        helper = _SharedHelper(adapter_features)
        wgpu.utils.get_default_device = helper.get_default_device
        wgpu.utils.preconfigure_default_device = helper.preconfigure

        def tripwire(backend=None, power_preference=None, fallback=False):
            raise AssertionError("the shared door stopped returning the global default device")

        device_util.pick_adapter = tripwire
        device_util._CACHE.clear()
        device_util._FORCED_BACKEND[0] = ""
        os.environ.pop("ATREEVIEWER_BACKEND", None)
        return helper

    def _explicit(self, helper):
        """Put the fake adapter behind the explicit door too (``_install`` guards it off)."""
        adapter = helper.adapter

        def fake_pick(backend=None, power_preference=None, fallback=False):
            device_util.remember_selection(adapter, {"path": "fake explicit door"})
            return adapter

        device_util.pick_adapter = fake_pick
        return adapter


class PreferredFeatureDoorTest(_DoorBase):
    """``get_device()`` with no arguments asks for the preferred list and keeps its object."""

    def test_the_shared_door_asks_for_the_preferred_list_as_a_wish(self):
        helper = self._install([PRIMITIVE_INDEX])
        device_util.get_device()
        self.assertEqual(len(helper.calls), 1,
                         "the shared door asked %d times; it asks once per device"
                         % len(helper.calls))
        caller_info, kwargs = helper.calls[0]
        self.assertTrue(caller_info, "the ask carried no caller_info for wgpu's own log")
        self.assertIn("preferred_features", kwargs,
                      "the ask was not a preferred (soft) one: %s" % sorted(kwargs))
        self.assertNotIn("required_features", kwargs,
                         "the preferred list went out as a hard requirement, which is the shape "
                         "that fails a machine without the feature instead of ignoring it")
        self.assertIn(PRIMITIVE_INDEX, set(kwargs["preferred_features"]))

    def test_the_shared_device_is_still_the_shared_device(self):
        """Identity, not equality: one session, one device, one set of buffers."""
        helper = self._install([PRIMITIVE_INDEX])
        adapter, device, queue = device_util.get_device()
        self.assertIs(device, helper.device,
                      "get_device() returned something other than the global default device")
        self.assertIs(adapter, helper.adapter,
                      "the feature ask changed which adapter the session renders on")
        self.assertEqual(helper.default_calls, 1, "the wgpu default door was not the one taken")
        self.assertEqual(sorted(device.features), [PRIMITIVE_INDEX])
        self.assertIs(queue, device.queue)

    def test_an_adapter_without_the_feature_is_a_no_op(self):
        """The failure mode this change exists to avoid, run with the feature set emptied.

        The adapter advertises nothing, so wgpu's own intersection drops the wish before
        ``request_device`` is reached: the call succeeds, the device carries nothing, and what
        the shipped path gets is the device it got before the ask existed. No raise, no second
        device, no different adapter -- the legacy viewport path cannot observe this change.
        """
        helper = self._install([])
        adapter, device, _queue = device_util.get_device()
        self.assertIs(device, helper.device)
        self.assertIs(adapter, helper.adapter)
        self.assertEqual(device.features, [],
                         "a preferred feature materialised on an adapter that never had it")
        report = device_util.preferred_feature_report()
        self.assertIn(PRIMITIVE_INDEX, report["asked"])
        self.assertEqual(report["granted"], [],
                         "the report claimed a grant the device does not carry: %s" % report)
        self.assertEqual(report["error"], "",
                         "an adapter without the feature has to be silence, not an error")

    def test_a_device_that_already_exists_leaves_the_path_unchanged(self):
        """rendercanvas can win the race; losing it must cost nothing but the fast path.

        This is the state a real session reaches when the canvas creates the global device
        before the product asks. The refusal is a ``RuntimeError`` from wgpu, and the shipped
        call has to walk past it and hand back that same device.
        """
        helper = self._install([PRIMITIVE_INDEX])
        first = helper.get_default_device()          # somebody else got there first
        _adapter, device, _queue = device_util.get_device()
        self.assertIs(device, first,
                      "a refused configuration changed which device the app renders on")
        self.assertEqual(device.features, [],
                         "the device gained a feature nobody was still able to ask for")
        report = device_util.preferred_feature_report()
        self.assertTrue(report["error"], "the refusal was swallowed: %s" % report)
        self.assertIn("cannot be configured", report["error"])
        self.assertEqual(report["granted"], [])

    def test_a_missing_hook_is_a_recorded_no_op(self):
        """A wgpu wheel without ``preconfigure_default_device`` must not cost a frame."""
        helper = _SharedHelper([PRIMITIVE_INDEX])
        wgpu.utils.get_default_device = helper.get_default_device
        delattr(wgpu.utils, "preconfigure_default_device")
        device_util._CACHE.clear()
        device_util._FORCED_BACKEND[0] = ""
        os.environ.pop("ATREEVIEWER_BACKEND", None)
        _adapter, device, _queue = device_util.get_device()
        self.assertIs(device, helper.device)
        self.assertEqual(device.features, [])
        report = device_util.preferred_feature_report()
        self.assertEqual(report["granted"], [])
        self.assertIn("not available", report["error"])

    def test_the_ask_is_not_repeated_for_a_cached_device(self):
        helper = self._install([PRIMITIVE_INDEX])
        device_util.get_device()
        device_util.get_device()
        self.assertEqual(len(helper.calls), 1,
                         "the second call re-preconfigured a device that already exists")
        self.assertEqual(helper.default_calls, 1)

    def test_reset_device_cache_clears_the_report(self):
        self._install([PRIMITIVE_INDEX])
        device_util.get_device()
        self.assertTrue(device_util.preferred_feature_report()["granted"])
        device_util.reset_device_cache()
        self.assertEqual(device_util.preferred_feature_report(),
                         {"asked": [], "granted": [], "error": ""},
                         "a dropped device left its feature verdict behind")

    def test_an_explicit_call_gets_only_what_it_asked_for(self):
        """``gpu_time`` must not acquire a feature it never requested.

        The preferred list belongs to the shared device, which is the one ARP renders on. The
        explicit door already consults the adapter and builds its own ``missing`` report, so
        widening it would silently change a device whose timings are baselines elsewhere.
        """
        helper = self._install([PRIMITIVE_INDEX, TIMESTAMP_QUERY])
        adapter = self._explicit(helper)
        _a, device, _q = device_util.get_device(required_features=(TIMESTAMP_QUERY,))
        self.assertEqual(adapter.requested, [TIMESTAMP_QUERY],
                         "the preferred list leaked into an explicit device: %s"
                         % adapter.requested)
        self.assertEqual(sorted(device.features), [TIMESTAMP_QUERY])
        self.assertEqual(helper.calls, [],
                         "an explicit call touched the shared device's configuration")

    def test_an_unavailable_required_feature_still_raises(self):
        """The hard door keeps the behaviour ``test_render_channels.py`` pins for it."""
        helper = self._install([PRIMITIVE_INDEX])
        self._explicit(helper)
        with self.assertRaises(device_util.RenderDeviceError) as caught:
            device_util.get_device(required_features=("not-a-feature",))
        self.assertIn("lacks required feature", str(caught.exception))
        self.assertIn("not-a-feature", str(caught.exception))

    def test_describe_reports_the_lane_and_nothing_without_a_device(self):
        """``stats`` has to show the ask, and show no claim on a machine that gave no device."""
        self._install([PRIMITIVE_INDEX])
        description = device_util.describe()
        self.assertIn("preferred_features", description,
                      "describe() reports features but not what this module asked for")
        report = description["preferred_features"]
        self.assertEqual(report["asked"], [PRIMITIVE_INDEX])
        self.assertEqual(report["granted"], [PRIMITIVE_INDEX])
        self.assertEqual(report["error"], "")

        # Now the same call with no device reachable at all: Contract 9.5, an unmeasured
        # answer is never a number, and here it is never someone else's verdict either.
        def no_device(*args, **kwargs):
            raise RuntimeError("no adapter for this case")

        wgpu.utils.get_default_device = no_device
        device_util._CACHE.clear()
        device_util._preferred.clear()
        description = device_util.describe()
        self.assertEqual(description["preferred_features"],
                         {"asked": [], "granted": [], "error": ""},
                         "an unreachable device was reported with a stale ask")

    def test_preferred_features_are_kebab_case_names_wgpu_accepts(self):
        """A misspelled wish is refused silently and forever, so the spelling is pinned."""
        self.assertIsInstance(device_util.PREFERRED_FEATURES, tuple)
        self.assertTrue(device_util.PREFERRED_FEATURES, "the preferred list is empty")
        self.assertTrue(all(isinstance(f, str) and f == f.lower() and "_" not in f
                            for f in device_util.PREFERRED_FEATURES),
                        "wgpu spells feature names kebab-case: %s"
                        % (device_util.PREFERRED_FEATURES,))
        self.assertIn(PRIMITIVE_INDEX, device_util.PREFERRED_FEATURES)
        known = {str(f) for f in wgpu.FeatureName}
        for name in device_util.PREFERRED_FEATURES:
            self.assertIn(name, known,
                          "%r is not a wgpu feature name, so it can never be granted" % name)


class SharedDeviceFeatureTest(_DoorBase):
    """The same claims against the real device, so the fake above stays honest."""

    def setUp(self):
        super().setUp()
        if not FULL:
            self.skipTest("shared device case: ATREEVIEWER_FULL=1 required")
        try:
            self.probe = wgpu.gpu.request_adapter_sync()
        except Exception as exc:  # pragma: no cover - a machine with no backend
            self.skipTest("no wgpu adapter to consult: %s: %s" % (type(exc).__name__, exc))
        # The door has to be the one that builds this process's device, so the module cache
        # goes; wgpu's own global device cannot be dropped and its presence is a branch below.
        device_util.reset_device_cache()
        wgpu.utils.get_default_device = self.saved["default"]
        wgpu.utils.preconfigure_default_device = self.saved["preconfigure"]
        os.environ.pop("ATREEVIEWER_BACKEND", None)
        device_util._FORCED_BACKEND[0] = ""

    def test_the_shipped_device_answers_its_own_adapter(self):
        """Either the fast path is on, or the report says why it is not. Never a guess.

        Two orders are possible in a real process and both are legal: this module configured
        the device before it existed (the shipped first touch, so the feature lands whenever
        the adapter offers it), or something else created it first and the ask was refused, in
        which case the product renders exactly as it did before the ask existed.
        """
        adapter, device, _queue = device_util.get_device()
        offered = {str(f) for f in (getattr(adapter, "features", None) or ())}
        carried = {str(f) for f in (getattr(device, "features", None) or ())}
        report = device_util.preferred_feature_report()
        self.assertIn(PRIMITIVE_INDEX, report["asked"],
                      "the shipped door never asked: %s" % report)
        self.assertTrue(
            PRIMITIVE_INDEX not in carried or PRIMITIVE_INDEX in offered,
            "a device carries %r that its own adapter never advertised: %s"
            % (PRIMITIVE_INDEX, report))
        if report["error"]:
            self.assertIn(
                "cannot be configured", report["error"],
                "the ask failed for a reason other than an existing device: %s" % report)
            return
        self.assertEqual(
            PRIMITIVE_INDEX in offered, PRIMITIVE_INDEX in carried,
            "this module configured the device and the feature answer disagrees with the "
            "adapter: offered %s carried %s report %s"
            % (PRIMITIVE_INDEX in offered, PRIMITIVE_INDEX in carried, report))
        if PRIMITIVE_INDEX in offered:
            self.assertIn(PRIMITIVE_INDEX, report["granted"],
                          "the device carries the feature and the report lost it: %s" % report)

    def test_describe_publishes_a_lane_the_device_agrees_with(self):
        description = device_util.describe()
        if description.get("summary") is None:
            self.skipTest("describe() needs a device")
        report = description["preferred_features"]
        carried = set(description["requested_features"])
        offered = set(description["features"])
        self.assertEqual(report["granted"], [f for f in report["asked"] if f in carried],
                         "describe() grants what the device does not carry: %s vs %s"
                         % (report, sorted(carried)))
        self.assertEqual([f for f in report["asked"] if f not in offered], [],
                         "describe() asked a feature this adapter does not advertise: %s" % report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
