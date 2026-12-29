"""Real-window frame cost: where the wall clock of one on-screen frame goes.

Opens a genuine MainWindow on the native Qt platform (:func:`claim_environment` removes
QT_QPA_PLATFORM for the run, and nothing else in this file touches the process environment),
loads tier D, names one representation for every node of the framing, enables ARP, drives a
continuous orbit with real QMouseEvents through the widget's own event route, and times every door
between "pump timer fired" and "the widget repainted".  Everything is a runtime
monkeypatch in this process; no repository file is modified.

Usage:
  $PY tools/window_frame_time.py --arp on --arm mesh --seconds 3 --tag mesh_on
  $PY tools/window_frame_time.py --arp on --arm mesh --seconds 6 --settle 4 --inline-converge
  $PY tools/window_frame_time.py --arp off --arm mesh --seconds 6            # plain reference
  $PY tools/window_frame_time.py --arp on --arm mesh --target 1280x720       # certified extent A/B
  $PY tools/window_frame_time.py --arp off --arm mesh --pump-ms 8           # paced or cost-bound?
  $PY tools/window_frame_time.py --arm mesh --node-set all                   # refuses, see below
Writes cache/lag/win3_<tag>.json, plus the two PNGs under --shot when given (and two more grabs
after --settle, the picture before and after a further quarter second of a still camera).

THE FRAMING IS THE OFFSCREEN INSTRUMENT'S FRAMING.  ``--node-set`` defaults to ``leaves``, which is
tier D's 146 leaf nodes -- the same 146 the owner's ceiling is stated over, the same set
``tools/gpu_frame_time.py`` pins with ``ACCEPTANCE_NODE_SET`` and ``tools/arp_visual_check.py`` draws
for its ``mesh_leaves`` states -- and the arm rows come from ``gpu_frame_time.arm_rows`` itself, so
one framing is measured by both instruments instead of two nearly-identical ones being compared.
Every node of the set is armed, and only those nodes are drawn.  This replaces the earlier route,
which ran ``node draw all`` (296 storing nodes) and then armed only the 146 nodes that own a mesh
row: the run labelled ``mesh`` was 146 mesh leaf cards plus 150 nodes left on their default voxel
cubes, i.e. a mixed-representation frame published under a mesh name, and its milliseconds were
attributed to a picture nobody certifies the GPU ceiling on.

:func:`audit_drawn_rows` reads the draw set back off the container -- row kinds, distinct nodes, and
rows belonging to nodes outside the armed set -- both before the window opens and again after the
last presented frame, and a run whose frame does not match its arm label exits 4 rather than writing
a record and a screenshot that say one thing while the pixels say another.  ``--allow-mixed`` draws
such a frame on purpose and labels it ``mixed``.

What the run reports as "presented": frames the tab drew and pushed to the widget
(``ViewportTab._frame_count``), with ``wall_ms_per_presented`` as their period.  The widget's own
paint events are counted separately in ``paints_per_presented`` and ``pacing_median_ms``, because
Qt coalesces: on this box two presented frames shared one repaint, so the interval the eye sees is
the pacing figure and the interval the hand feels sits between it and the presented one.  Both are
published rather than one being rounded up.

THE WINDOW IS BIGGER THAN THE TARGET THE CEILING IS CERTIFIED ON, AND THAT IS SAID OUT LOUD.  The
window is sized 1280x720 in *logical* pixels and :meth:`ViewportTab.physical_size` hands the renderer
the *device* extent -- logical times the display's device pixel ratio, 2240x1124 at 1.75 on this box,
because the chrome eats the rows a title bar, a tab bar and a status bar occupy.  Every record carries
both numbers plus ``extent.texel_ratio_vs_certified``, where the certified side is read from
``tools.gpu_frame_time.ACCEPTANCE_SIZES`` rather than restated here: 2240x1124 is 2.73 the texels of
1280x720 and 1.21 of 1920x1080, so a millisecond certified at the acceptance extent is not the
millisecond the window pays, and a resolution-dependent term is expected to move by about that ratio.

This is stated, not fixed, and the reason is that the product path needs the device extent.  Rendering
at logical size and letting the widget upscale 1.75x is the visible-quality change the owner has to
approve, not a speed-up an instrument can slip in; ``--target WxH`` measures that alternative without
choosing it (it patches ``physical_size`` for the run only, records ``extent.mode = "forced"`` and
refuses to let a forced run be quoted as the product's frame cost).

``--pump-ms`` is the other half of the pacing question: :data:`viewport_tab.DEFAULT_PUMP_MS` is 16.0,
so an ARP-off presented interval of 16.6 ms is a cadence, not a cost.  Halving the interval and watching
the interval move (or not) is what tells an idle-paced baseline from a cost-bound one, and
``attribution.limiter`` records that verdict instead of leaving it to the reader.

``--inline-converge`` is the A/B arm: it makes the tab's presentation read look like a frame source
that has no convergence door, so the renderer draws the rest of the history inside the paint again.
Nothing in the repository is modified either way -- but note that the timing wrappers must keep the
wrapped function's signature (``functools.wraps`` in :func:`mark`), because the tab decides whether
to decline the catch-up by reading that signature.  Wrapping without it silently measures the old
route and the lag it is supposed to have removed.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
# The asset tree lives in the main checkout while a worktree only holds code, so the
# exported ATREEVIEWER_ASSETS wins and ROOT/assets is the fallback for a run from the
# checkout itself.  Both the Qt pops and the asset default are an act of the run, not of
# the import: see :func:`claim_environment`.
ASSETS = os.environ.get("ATREEVIEWER_ASSETS") or os.path.join(ROOT, "assets", "yoshino_cherry_01")
ASSET = os.path.join(ASSETS, "Tree_Yoshino_Cherry_01_D.atree")
OUT = os.path.join(ROOT, "cache", "lag")


def claim_environment():
    # type: () -> None
    """Set the process environment this instrument needs -- for a CLI run only.

    Called from :func:`main`, never at import, because both of its edits poison a process that
    merely wanted to read a helper out of this file.  The Qt pops exist because the instrument
    opens a *native* window, so an exported ``QT_QPA_PLATFORM=offscreen`` has to go for the run;
    done at import, they hand every later test of the same process a real platform.  The asset
    default exists because ``assets/`` is gitignored, and advertising ``<worktree>/assets`` to the
    package makes :func:`atreeviewer._deps.assets_dir` answer with a directory that does not
    exist, which is a choice the caller never made.  Measured on ``task-arp3``: the instrument is
    loaded in ``setUpClass`` of ``tests.test_advrender_viewport_pump``, that suite runs before
    ``tests.test_core_format`` inside one selftest process, and two asset cases that pass alone
    turned into ``False is not true`` and ``0 != 4`` for the whole run.
    """
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ.pop("QT_QPA_PLATFORM_OFFSCREEN", None)
    os.environ.setdefault("ATREEVIEWER_ASSETS", ASSETS)

REC = {}       # label -> [total_ms, calls, max_ms, [per-call ms]]
EV = {}        # event lists (paint times, tick starts, present latency)
CNT = {}       # plain counters (wgpu object churn, submits, encodes)
OPT = {}


class ScopingError(RuntimeError):
    """The frame this run is about to time is not the frame its arm label names.

    Raised before the window opens, so a mis-armed run cannot leave a screenshot or a JSON record
    behind that says "mesh" over a picture of cubes.  Single line ASCII, like every other refusal
    in this repository.
    """


def med(v):
    return round(statistics.median(v), 3) if v else None


def add(label, ms):
    row = REC.setdefault(label, [0.0, 0, 0.0, []])
    row[0] += ms
    row[1] += 1
    if ms > row[2]:
        row[2] = ms
    if len(row[3]) < 4000:
        row[3].append(round(ms, 3))


def bump(label, n=1):
    CNT[label] = CNT.get(label, 0) + n


def mark(name, fn, depth=0):
    """Wrap fn so every call records its self+children wall time.

    The wrapper is a ``*args, **kwargs`` shim, and the viewport tab decides what to send to a
    frame source by reading that source's *signature* (``inspect.signature`` in
    ``ViewportTab._converge_honored`` and ``_evidence_kwargs``).  A shim without ``functools.wraps``
    hides the ``converge`` keyword, the tab then concludes the source cannot take it, and the
    instrumented window measures the old inline catch-up instead of the pump it was meant to be
    testing.  Preserving the signature is what keeps this tool's own presence neutral.
    """
    def inner(*a, **k):
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            add(name, (time.perf_counter() - t) * 1e3)
    functools.wraps(fn)(inner)
    inner.__wrapped_mark = True
    inner.__name__ = getattr(fn, "__name__", name)
    return inner


def wrap(cls, name, label):
    raw = getattr(cls, name, None)
    if raw is None or getattr(raw, "__wrapped_mark", False):
        return False
    setattr(cls, name, mark(label, raw))
    return True


def gpu_state():
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,clocks.sm,memory.used",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10)
        return p.stdout.strip() or "no reply"
    except Exception as exc:
        return "nvidia-smi failed: %s" % exc


#: Falls back for the certified extent when ``tools/gpu_frame_time.py`` is not importable.  Kept as a
#: constant and named so :func:`certified_extents` can say which of the two it used: a copied number
#: that is quietly wrong is exactly how a 1280x720 ceiling came to be quoted for a 2240x1124 window.
CERTIFIED_FALLBACK = ("1280x720",)


def certified_extents():
    """The extents the offscreen instrument certifies GPU milliseconds at, and where that came from.

    Read off ``tools.gpu_frame_time.ACCEPTANCE_SIZES`` instead of being typed in here.  The two
    instruments are supposed to be describing one framing -- the node set half of that is already
    imported from the same file -- and an extent written twice is an extent that drifts.
    """
    try:
        from tools import gpu_frame_time as gft
        named = [str(s) for s in (getattr(gft, "ACCEPTANCE_SIZES") or ()) if "x" in str(s)]
        if named:
            return named, "gpu_frame_time.ACCEPTANCE_SIZES"
    except Exception:  # noqa: BLE001 - a missing instrument is not a reason to lose the extent
        pass
    return list(CERTIFIED_FALLBACK), "local copy"


def parse_extent(text):
    """``"2240x1124"`` -> ``(2240, 1124)``, or ``None`` for anything that is not an extent."""
    try:
        w, h = str(text).lower().split("x", 1)
        w, h = int(w), int(h)
    except (TypeError, ValueError):
        return None
    if w < 8 or h < 8:
        return None
    return (w, h)


def extent_block(tab, window, forced=None):
    """What one presented frame covers in texels, next to what the ceiling was certified over.

    ``tab.physical_size()`` is the number the renderer was told to draw into, which is the only extent
    that matters to a frame cost; the logical window size and the device pixel ratio are recorded
    beside it because their product is how a "1280x720" run turns into 2240x1124.

    ``forced`` is set by ``--target``, which patches :meth:`ViewportTab.physical_size` for this process
    only.  A forced extent is an experiment, never a product figure, and ``mode`` is how a reader of
    the JSON tells the two apart.
    """
    dpr = 1.0
    getter = getattr(window, "devicePixelRatioF", None)
    if callable(getter):
        try:
            dpr = float(getter())
        except Exception:  # noqa: BLE001 - Qt detail
            dpr = 1.0
    width, height = [int(v) for v in tab.physical_size()]
    surface = None
    canvas = getattr(tab, "_canvas", None)
    reader = getattr(canvas, "get_physical_size", None)
    if callable(reader):
        try:
            got = reader()
            surface = [int(got[0]), int(got[1])]
        except Exception:  # noqa: BLE001 - the widget box is the fallback and it is fine
            surface = None
    named, source = certified_extents()
    cw, ch = parse_extent(named[0]) or (1280, 720)
    texels = int(width) * int(height)
    certified_texels = int(cw) * int(ch)
    block = {
        "mode": "forced" if forced else "dpr-native",
        "width": int(width), "height": int(height), "texels": texels,
        "forced": ("%dx%d" % forced) if forced else "",
        "logical_window": [int(window.width()), int(window.height())],
        "dpr": round(dpr, 3),
        "canvas_surface": surface,
        "certified_sizes": named,
        "certified_from": source,
        "certified_extent": "%dx%d" % (cw, ch),
        "certified_texels": certified_texels,
        "texel_ratio_vs_certified": round(texels / float(certified_texels), 3),
    }
    if forced:
        block["claim"] = ("extent forced to %dx%d for this run only; the product path renders the "
                          "device extent, so this frame cost is NOT the window's cost"
                          % (int(width), int(height)))
    else:
        block["claim"] = ("the product window renders %dx%d device pixels (logical %dx%d at dpr "
                          "%s), which is %s the texels of the %s target the GPU ceiling is certified "
                          "on and %s of %s"
                          % (int(width), int(height), int(window.width()), int(window.height()),
                             round(dpr, 3), block["texel_ratio_vs_certified"], "%dx%d" % (cw, ch),
                             round(texels / float(parse_extent(named[-1])[0] *
                                                   parse_extent(named[-1])[1]), 3)
                             if parse_extent(named[-1]) else "n/a", named[-1]))
    return block


#: ``parent -> doors observed inside it``, for the labels this file installs.  Self time is published
#: so a stage's milliseconds can be added up without counting the stage that called it twice; a door
#: left out of a child list lands in its parent's self time, which reads as "the parent did something
#: this instrument cannot name" rather than hiding it.
NEST = {
    "T._tick_body": ("T._draw", "T._present_frame", "T.frame_notes", "T._idle_elapsed"),
    "T._draw": ("T._draw_once", "T._apply_frame", "T._present_now", "T._blit_bitmap"),
    "T._present_now": ("C.force_draw",),
    "C.force_draw": ("C.draw_and_present",),
    "C.draw_and_present": ("C.time_to_draw",),
    "C.time_to_draw": ("T._present_frame",),
    "T._present_frame": ("T._draw_once", "T._apply_frame"),
    "T._draw_once": ("R.render_to_canvas", "R._render_shipped", "R.read_pixels"),
    "T._apply_frame": ("T._blit_bitmap", "T._pump_conv", "T.frame_notes"),
    "T._blit_bitmap": ("T._readback_array", "T._presentation_array",
                       "T._drain_pipelined_readback", "X.set_bitmap"),
    "T._readback_array": ("R.read_pixels",),
    "T._presentation_array": ("R.read_pixels_pipelined", "R.drain_readback", "T._readback_array"),
    "T._drain_pipelined_readback": ("R.drain_readback",),
    "R.read_pixels": ("R._arp_converge", "R._ensure_targets", "R._readback_buffer",
                      "B.map_sync", "B.read_mapped"),
    "R.read_pixels_pipelined": ("R._arp_converge", "R._harvest_slot", "R._issue_copy"),
    "R.drain_readback": ("R._harvest_slot", "R._readback_buffer"),
    "R._issue_copy": ("Q.submit.other",),
    "R._arp_converge": ("R._render_shipped",),
    "R._render_shipped": ("R._render_arp", "R._arp_context", "R.set_materials", "R.set_camera",
                          "R._ensure_targets"),
    "R._render_arp": ("Q.submit.arp_frame",),
    "R.render_to_canvas": ("R._render_shipped",),
    "X.set_bitmap": ("W.present_bitmap",),
}

#: The four doors the owner's question is actually asked against: what the CPU spent encoding, what
#: the readback and the bitmap conversion cost, what Qt's paint cost, and what is left over.
ATTRIBUTION_GROUPS = (
    ("arp_encode_cpu_ms", ("R._render_arp", "Q.submit.arp_frame")),
    ("renderer_other_cpu_ms", ("R._render_shipped", "R.render_to_canvas", "R._arp_context",
                               "R.set_materials", "R.set_camera", "R._ensure_targets",
                               "R._readback_buffer", "Q.submit.other")),
    ("arp_converge_bookkeeping_ms", ("R._arp_converge",)),
    ("bitmap_conversion_ms", ("R.read_pixels", "B.map_sync", "B.read_mapped",
                              "R.read_pixels_pipelined", "R.drain_readback", "R._harvest_slot")),
    ("bitmap_push_ms", ("X.set_bitmap", "W.present_bitmap")),
    ("qt_paint_ms", ("W.paintEvent", "C.finish_present")),
    ("qt_schedule_ms", ("W.update", "W.request_paint", "C.request_draw")),
    ("tab_bookkeeping_ms", ("T._tick_body", "T._draw", "T._draw_once", "T._apply_frame",
                            "T._blit_bitmap", "T._readback_array", "T._presentation_array",
                            "T._drain_pipelined_readback", "T._pump_conv",
                            "T._present_now", "T._present_frame", "T.frame_notes",
                            "T._idle_elapsed")),
)


def self_ms_per_presented(label, presented):
    """Wall milliseconds a door spent on its own work, per presented frame."""
    row = REC.get(label)
    if not row:
        return 0.0
    total = float(row[0])
    for child in NEST.get(label, ()):
        crow = REC.get(child)
        if crow:
            total -= float(crow[0])
    if total < 0.0:
        # A negative self time means a child this file does not know about, or a door called from a
        # route whose parent was not wrapped this run.  Publishing 0 and naming it is better than
        # publishing a negative that quietly cancels a real cost in the bucket sum.
        return 0.0
    return round(total / max(1, int(presented)), 3)


def attribution(presented, wall_ms, pump_ms, tab_ms, arp_frames):
    """Where the wall clock of one presented frame went, and what is limiting the frame rate.

    The buckets are sums of *self* times, so they cannot double count a stage and the frame that
    called it.  Whatever is left after every bracketed door is not nothing: it is the time between
    two pump ticks that this instrument never entered a door for, and on an idle-paced baseline that
    remainder is most of the frame.  That is the difference between "ARP costs 11 ms more" and "the
    pump fires every 16 ms and an ARP frame needs 26 ms of the 16", so the verdict is computed here
    rather than left to be inferred from the table.
    """
    per_door = {}
    buckets = {}
    for name, labels in ATTRIBUTION_GROUPS:
        value = 0.0
        for label in labels:
            ms = self_ms_per_presented(label, presented)
            per_door[label] = ms
            value += ms
        buckets[name] = round(value, 3)
    top_level = []
    for label in ("T._tick_body", "T._present_frame", "C.draw_and_present"):
        row = REC.get(label)
        if row:
            top_level.append(float(row[0]) / max(1, int(presented)))
    in_doors = round(max(top_level), 3) if top_level else 0.0
    tick = float(REC.get("T._tick_body", [0.0, 0])[0]) / max(1, int(presented))
    limiter = "unknown"
    if wall_ms and pump_ms:
        if tick and tick <= pump_ms * 0.8:
            limiter = ("pump-paced: the tab finishes %.2f ms of work inside a %.0f ms timer interval, "
                       "so the interval and not the frame sets the cadence" % (tick, float(pump_ms)))
        elif wall_ms <= pump_ms * 1.35:
            limiter = ("at the pump interval: %.2f ms of work against a %.0f ms tick, so this baseline "
                       "cannot separate a cost-bound frame from a paced one -- halve --pump-ms and "
                       "re-read attribution.limiter" % (tick, float(pump_ms)))
        else:
            limiter = ("cost-bound: one tick needs %.2f ms, which is %.1fx the %.0f ms pump interval, "
                       "so the frame and not the timer sets the cadence"
                       % (tick, tick / float(pump_ms), float(pump_ms)))
    out = dict(buckets)
    # The wall clock of one presented frame, less the top-level door the tab owns.  Paints are a
    # separate callback, so what is left here is event-loop and compositor time -- the pacing floor
    # the pump interval buys and the frame cost does not.
    out["outside_bracketed_ms"] = round(float(wall_ms) - in_doors, 3) if wall_ms else None
    out["buckets_sum_ms"] = round(sum(buckets.values()), 3)
    out["per_door_self_ms"] = per_door
    out["top_level_door_ms"] = in_doors
    out["work_ms_per_tick"] = round(tick, 3)
    out["pump_interval_ms"] = round(float(pump_ms), 3) if pump_ms else None
    out["tab_presented_frame_ms"] = round(float(tab_ms), 3) if tab_ms else None
    out["arp_encodes_per_presented"] = round(float(arp_frames) / max(1, int(presented)), 2)
    out["limiter"] = limiter
    return out


def pass_cpu(stats_by_time):
    """Per-pass ARP encode CPU, averaged over the ARP frames the run drew.

    ``stats()["arp"]["pipeline"]["passes"][name]["cpu_ms"]`` describes the LAST frame, which on a
    contended card is one sample; ``cpu_ms_total`` and ``encodes`` are cumulative, so the difference
    between the two ends of the measured window divided by the encodes in it is the honest mean.
    """
    start, end, frames = stats_by_time
    rows = {}
    a = (start.get("arp") or {}).get("pipeline") or {}
    b = (end.get("arp") or {}).get("pipeline") or {}
    pa, pb = a.get("passes") or {}, b.get("passes") or {}
    for name in sorted(pb):
        total = float((pb[name] or {}).get("cpu_ms_total") or 0.0) - \
            float((pa.get(name) or {}).get("cpu_ms_total") or 0.0)
        encodes = int((pb[name] or {}).get("encodes") or 0) - \
            int((pa.get(name) or {}).get("encodes") or 0)
        last = float((pb[name] or {}).get("cpu_ms") or 0.0)
        rows[name] = {
            "cpu_ms_per_encode": (round(total / encodes, 4) if encodes else None),
            "encodes": encodes,
            "cpu_ms_last_frame": round(last, 4),
            "encoded": bool((pb[name] or {}).get("encoded")),
            "contributed": bool((pb[name] or {}).get("contributed")),
        }
    whole = float(b.get("cpu_ms_total") or 0.0) - float(a.get("cpu_ms_total") or 0.0)
    frames = max(1, int(frames or 0))
    return {
        "arp_frames": frames,
        "pipeline_cpu_ms_per_frame": round(whole / frames, 3),
        "passes": rows,
        "ranked": sorted(((n, r["cpu_ms_per_encode"]) for n, r in rows.items()
                          if r["cpu_ms_per_encode"] is not None),
                         key=lambda kv: -kv[1])[:6],
        "note": ("pass cpu is the thread time inside the pipeline's own encode of that pass; it "
                 "excludes the renderer's seam work around it and excludes the GPU span"),
    }


def churn(stats_by_time, presented):
    """Object-creation counts per presented frame, from the renderer's own counters.

    The ledger carries a claim from another lane that the ARP frame rebuilds on the order of 1,859
    bind groups on every tick.  That is a claim about a device call, so the project's own rule
    applies (``renderer.py`` calls it contract 10.32: "an absolute frame time on shared hardware is
    a report, a device call count is an assertion").  The renderer and each raster stage already
    publish those assertions as cumulative counters -- ``gates`` for the shipped side,
    ``arp.stages`` for the ARP side -- so the honest instrument is the difference across the timed
    window, not a monkeypatched device that a future refactor silently stops seeing.

    ``draw_set_switches`` is the one the suspect route feeds: ``ArpShadeStage`` re-derives its
    uniform and ``g3`` bind groups only when the draw-set identity changes
    (``raster.py:_input_key``), and it counts every such change.  A camera memo defect that makes
    the draw set look new each frame therefore shows up here as about one switch per frame, with
    the bind-group churn right behind it.
    """
    start, end, frames = stats_by_time
    frames = max(1, int(frames or 0))
    presented = max(1, int(presented or 0))
    ga = start.get("gates") or {}
    gb = end.get("gates") or {}
    gates = {}
    for key in sorted(gb):
        try:
            delta = int(gb[key]) - int(ga.get(key) or 0)
        except (TypeError, ValueError):
            continue
        gates[key] = delta
    sa = start.get("arp") or {}
    sb = end.get("arp") or {}
    stage_keys = ("draw_set_switches", "resets", "uniform_buffers", "pipelines",
                  "indexed_pipelines", "draws", "draws_skipped", "frames")
    stages = {}
    for name in sorted(sb.get("stages") or {}):
        ra = (sa.get("stages") or {}).get(name) or {}
        rb = (sb.get("stages") or {}).get(name) or {}
        if not isinstance(rb, dict):
            continue
        row = {}
        for key in stage_keys:
            if key not in rb:
                continue
            try:
                row[key] = int(rb[key]) - int(ra.get(key) or 0)
            except (TypeError, ValueError):
                continue
        if row:
            stages[name] = row
    arp = sb.get("frames", 0) - sa.get("frames", 0)
    out = {
        "arp_frames": int(arp),
        "presented_frames": presented,
        "gates_delta": gates,
        "gates_per_arp_frame": {k: round(v / frames, 4) for k, v in gates.items()},
        "stages_delta": stages,
        "stage_counters_per_arp_frame": {
            n: {k: round(v / frames, 3) for k, v in row.items()
                if k in ("draw_set_switches", "resets", "uniform_buffers")}
            for n, row in stages.items()},
        "claim": ("the renderer publishes no per-frame bind-group counter for the ARP side; "
                  "what it publishes is the draw-set switch count, and a switch is the event "
                  "that would rebuild those groups, so switches per frame bound the churn"),
    }
    return out


def alpha_lane(r):
    """What the fourth lane of the presented image actually holds.

    This app has no swapchain: a frame reaches the screen as a uint8 ``(H, W, 4)`` array handed to
    rendercanvas' bitmap context, so whatever the alpha lane carries is a statement about opacity on
    the way to the widget, whoever wrote it.  The post chain is being rewritten (``task-arp5``) to put
    accumulated *coverage* there instead of colour, which is right for the pipeline and an open
    question for the presentation -- an image the compositor thinks is half empty is a dark tree, not
    a statistics table.  Read once off the last frame after the timed window, so it costs the
    measurement nothing and every run answers the question anyway.
    """
    if r is None:
        return None
    try:
        import numpy
        try:
            array = r.read_pixels(converge=False)
        except TypeError:
            array = r.read_pixels()
    except Exception as exc:  # noqa: BLE001 - a readback the source refuses is reported, not fatal
        return {"error": "readback refused: %s" % type(exc).__name__}
    arr = numpy.asarray(array)
    out = {"shape": [int(x) for x in arr.shape]}
    if arr.ndim != 3 or arr.shape[2] < 4:
        out["note"] = "the readback has no alpha lane to read"
        return out
    lane = arr[..., 3]
    out.update({
        "min": int(lane.min()), "max": int(lane.max()),
        "mean": round(float(lane.mean()), 3),
        "texels_below_255": int((lane < 255).sum()),
        "fraction_below_255": round(float((lane < 255).mean()), 6),
        "texels_zero": int((lane == 0).sum()),
    })
    return out


def load_shared_scoping():
    """The node-set and arm-row rules of :mod:`tools.gpu_frame_time`, or a local copy.

    The window and the offscreen instrument are meant to measure ONE framing, so the framing is not
    restated here: ``leaf_nodes`` (``child0`` clears to the invalid index), ``storing_nodes`` (exactly
    what ``node draw all`` names) and ``arm_rows`` (``mesh`` takes a node's mesh row, ``voxel0`` its
    stored FIRST voxel row, and a node the arm cannot name is *skipped*, never silently left on the
    representation it already wore) are imported from the timing tool itself.  The fallback keeps this
    instrument usable if that file is missing, and :func:`audit_drawn_rows` is the guard that says out
    loud when a hand-written copy has drifted from the picture.
    """
    try:
        from tools import gpu_frame_time as gft
        if all(hasattr(gft, name) for name in ("leaf_nodes", "storing_nodes", "arm_rows")):
            return (gft.leaf_nodes, gft.storing_nodes, gft.arm_rows, "gpu_frame_time")
    except Exception:  # noqa: BLE001 - a missing instrument is not a reason to stop the window
        pass

    def leaf_nodes(controller):
        from atreeviewer.core.container import K_INVALID_INDEX
        import numpy as np
        child0 = np.asarray(controller.resource.nodes["child0"])
        return [int(i) for i in range(controller.node_count())
                if int(child0[int(i)]) == int(K_INVALID_INDEX)]

    def storing_nodes(controller):
        return [int(node) for node in range(controller.node_count())
                if controller._row_stores_geometry(int(node))]

    def arm_rows(controller, nodes, arm):
        chosen, skipped = {}, []
        for node in nodes:
            pick = None
            for row in controller.representations(int(node)):
                if arm == "mesh" and str(row.get("kind")) == "mesh":
                    pick = row
                    break
                if arm != "mesh" and bool(row.get("is_voxel")):
                    pick = row
                    break
            if pick is None:
                skipped.append(int(node))
            else:
                chosen[int(node)] = int(pick["representation_index"])
        return chosen, skipped
    return leaf_nodes, storing_nodes, arm_rows, "local copy"


def audit_drawn_rows(controller, arm, items, planned, armed, named, allow_mixed):
    """What the rows the frame now holds actually ARE, against the arm label it is filed under.

    ``record["arm"]`` is a name this tool wrote, and a name is not evidence: the run whose numbers
    were published as the window's ``mesh`` arm drew 296 storing nodes and armed 146 of them with a
    mesh row, so the picture was 146 mesh leaf cards plus 150 nodes still on their default voxel
    cubes -- a mixed-representation frame wearing a mesh label.  ``tools/gpu_frame_time.py`` has long
    refused exactly this (``draw_set_defects``: "the cell is labelled mesh but N of its rows are
    voxel rows"), and the window instrument is corrected here to refuse it too, before the window
    opens and while it still costs nothing to refuse.

    ``planned`` is the node set the run asked the controller to draw, ``armed`` how many of them an
    ``pick <node> rep:<i>`` actually named for this arm, and ``named`` how many the framing holds.
    Every number is read back off ``controller.render_items()`` and the container's own row records,
    so a label that the draw set contradicts becomes a refusal (or, under ``--allow-mixed``, the
    honest word ``mixed``) instead of a claim in a JSON file.
    """
    resource = controller.resource
    out = {"arm": arm, "items": len(items), "nodes": 0, "mesh_items": 0,
           "voxel_items": 0, "other_items": 0,
           "voxel_rows": [], "foreign_nodes": [], "complete": True}
    node_ids = set()
    for item in items:
        try:
            node = int(item["node"])
            rep = int(item["representation_index"])
        except (KeyError, TypeError, ValueError):
            out["complete"] = False
            continue
        node_ids.add(node)
        try:
            record = resource.representation(rep)
            tris = int(record["num_tris"])
            voxels = int(record["num_voxels"])
            verts = int(record["num_verts"])
        except Exception:  # noqa: BLE001 - an unreadable row is an unauditable frame
            out["complete"] = False
            continue
        if tris <= 0 and voxels <= 0 and verts <= 0:
            out["other_items"] += 1
            continue
        rows = controller.representations(node) or []
        match = [r for r in rows if int(r.get("representation_index", -1)) == rep]
        if not match:
            out["other_items"] += 1
            continue
        is_voxel = bool(match[0].get("is_voxel"))
        if str(match[0].get("kind")) == "mesh" and not is_voxel:
            out["mesh_items"] += 1
        elif is_voxel:
            out["voxel_items"] += 1
            if len(out["voxel_rows"]) < 8:
                out["voxel_rows"].append(node)
        else:
            out["other_items"] += 1
        if node not in planned and len(out["foreign_nodes"]) < 8:
            out["foreign_nodes"].append(node)
    out["nodes"] = len(node_ids)
    planned = set(int(n) for n in planned)
    problems = []
    if not items:
        problems.append("the draw set holds no row at all, so there is no frame to time")
    if not out["complete"]:
        problems.append("the draw set could not be read row by row, so its arm claim is unproven")
    if out["nodes"] != len(planned):
        problems.append("%d nodes were asked onto the frame and %d are on it, so the run timed a "
                        "different draw set than the one it planned"
                        % (len(planned), out["nodes"]))
    if out["foreign_nodes"]:
        problems.append("rows of nodes outside the planned set are on the frame (nodes %s)"
                        % ", ".join(str(n) for n in out["foreign_nodes"][:6]))
    if armed != out["nodes"]:
        problems.append("%d of the %d drawn nodes were armed with a row of this arm, so the frame "
                        "carries %d node(s) still wearing whatever representation they had"
                        % (armed, out["nodes"], out["nodes"] - armed))
    if arm == "mesh" and out["voxel_items"]:
        problems.append("the run is labelled mesh but %d of its rows are voxel rows (nodes %s): "
                        "no mesh representation was picked for them, so this is a mixed frame under "
                        "a mesh name -- there is no 'voxel_granularity mesh' to ask for"
                        % (out["voxel_items"], ", ".join(str(n) for n in out["voxel_rows"][:6])))
    if arm == "voxel0" and out["mesh_items"]:
        problems.append("the run is labelled voxel0 but %d of its rows are mesh rows, so the frame "
                        "is not a voxel LOD0 frame" % out["mesh_items"])
    if out["other_items"]:
        problems.append("%d drawn rows are neither mesh nor voxel, so the arm label does not "
                        "describe the draw set" % out["other_items"])
    if named and len(planned) != named:
        problems.append("the framing names %d nodes and %d were put on the frame, so this run is "
                        "a subset of the framing it claims" % (named, len(planned)))
    if problems and not allow_mixed:
        raise ScopingError("draw set does not match the arm label: " + "; ".join(problems))
    if problems:
        out["refused_label"] = arm
        out["arm"] = arm = "mixed"
        out["problems"] = problems
    out["label"] = arm
    out["armed"] = armed
    out["planned"] = len(planned)
    out["named"] = named
    return out


def build_controller(arm, zoom, node_set="leaves", allow_mixed=False):
    """Load tier D, name one row per node for ``arm``, and draw EXACTLY that node set.

    This used to run ``node draw all`` -- all 296 storing nodes -- and then arm the 146 that happen
    to own a mesh row, which published a mixed-representation frame under a mesh name.  The set is
    now the one the offscreen instruments use (``node_set`` ``leaves`` is tier D's 146, the same 146
    the owner's ceiling is stated over), the arm names a row for every node of it, and the frame is
    audited against its label before the window opens: see :func:`audit_drawn_rows`.

    ``allow_mixed`` keeps the old route reachable for an A/B: the nodes the arm cannot name are drawn
    anyway on their default row, and the audit files the run under ``mixed`` rather than under the arm.
    """
    from atreeviewer.cli import controller as cm

    leaf_nodes, storing_nodes, arm_rows, scoping_from = load_shared_scoping()
    c = cm.HeadlessController()
    for line in ("arp enable off", "load %s" % ASSET):
        ok = c.run_line(line)[0][0]
        assert ok, line
    c.run_line("material autoload")
    c.run_line("channel base_color")
    storing = storing_nodes(c)
    leaves = [n for n in leaf_nodes(c) if c._row_stores_geometry(int(n))]
    named = leaves if node_set == "leaves" else storing
    chosen, skipped = arm_rows(c, named, arm)
    for node in sorted(chosen):
        ok = c.run_line("pick %d rep:%d" % (int(node), int(chosen[node])))[0][0]
        assert ok, "pick %d" % node
    planned = sorted(int(n) for n in chosen)
    if allow_mixed and node_set == "all":
        planned = sorted(set(planned) | set(int(n) for n in skipped))
    if planned:
        ok = c.run_line("node draw " + " ".join(str(n) for n in planned))[0][0]
        assert ok, "node draw"
    if arm == "voxel0":
        c.run_line("voxel_backend hardware")
    c.run_line("camera fit")
    for _ in range(int(zoom)):
        c.run_line("camera zoom 1")
    items = list(c.render_items() or [])
    audit = audit_drawn_rows(c, arm, items, planned, len(chosen), len(named), allow_mixed)
    print("[arm %s] node set %s: %d named, %d armed, %d of %d planned nodes drawn, "
          "%d rows, %d mesh / %d voxel (scoping from %s)"
          % (audit["label"], node_set, len(named), len(chosen), audit["nodes"], len(planned),
             audit["items"], audit["mesh_items"], audit["voxel_items"], scoping_from))
    audit["scoping_from"] = scoping_from
    audit["node_set"] = node_set
    audit["skipped"] = skipped[:12]
    audit["skipped_count"] = len(skipped)
    audit["storing_nodes"] = len(storing)
    audit["leaf_nodes"] = len(leaves)
    audit["drawn_nodes"] = int(len(c.drawn_nodes() or []))
    return c, audit, planned


def instrument():
    from atreeviewer.render.renderer import ViewerRenderer as VR
    from atreeviewer.ui.viewport_tab import ViewportTab as VT

    for nm, lbl in (("_render", "R._render_shipped"),
                    ("_render_arp", "R._render_arp"),
                    ("render_to_canvas", "R.render_to_canvas"),
                    ("read_pixels", "R.read_pixels"),
                    ("read_pixels_pipelined", "R.read_pixels_pipelined"),
                    ("drain_readback", "R.drain_readback"),
                    ("_harvest_slot", "R._harvest_slot"),
                    ("_issue_copy", "R._issue_copy"),
                    ("_arp_converge", "R._arp_converge"),
                    ("_arp_context", "R._arp_context"),
                    ("_ensure_targets", "R._ensure_targets"),
                    ("_readback_buffer", "R._readback_buffer"),
                    ("set_materials", "R.set_materials"),
                    ("set_camera", "R.set_camera"),
                    ("convergence_frames_needed", "R.conv_needed")):
        wrap(VR, nm, lbl)
    for nm, lbl in (("_draw", "T._draw"), ("_draw_once", "T._draw_once"),
                    ("_apply_frame", "T._apply_frame"),
                    ("_blit_bitmap", "T._blit_bitmap"),
                    ("_readback_array", "T._readback_array"),
                    ("_presentation_array", "T._presentation_array"),
                    ("_drain_pipelined_readback", "T._drain_pipelined_readback"),
                    ("_pump_arp_convergence", "T._pump_conv"),
                    ("_tick_body", "T._tick_body"),
                    ("_present_now", "T._present_now"),
                    ("_present_frame", "T._present_frame"),
                    ("frame_notes", "T.frame_notes"),
                    ("_idle_elapsed", "T._idle_elapsed")):
        wrap(VT, nm, lbl)

    # split inside the ARP seam from the renderer's own brackets, per frame
    real_arp = VR._render_arp

    def arp_timed(self, view, width, height):
        OPT["in_arp_frame"] = True
        try:
            out = real_arp(self, view, width, height)
        finally:
            OPT["in_arp_frame"] = False
        row = EV.setdefault("arp_frames", [])
        if len(row) < 4000:
            row.append((float(self._last_frame_ms), float(self._last_submit_ms),
                        float(getattr(self, "_arp_encode_ms", 0.0))))
        bump("arp_encode_calls")
        return out
    VR._render_arp = arp_timed
    setattr(arp_timed, "__wrapped_mark", True)
    return None


def hook_renderer(r):
    """Time queue.submit, map_sync and count wgpu object creation on this device."""
    q = r._queue
    if not getattr(q, "_lag_hooked", False):
        raw_submit = q.submit

        def submit(*a, **k):
            t = time.perf_counter()
            try:
                return raw_submit(*a, **k)
            finally:
                ms = (time.perf_counter() - t) * 1e3
                lbl = "Q.submit.arp_frame" if OPT.get("in_arp_frame") else "Q.submit.other"
                add(lbl, ms)
                bump("submits")
        q.submit = submit
        q._lag_hooked = True
    d = r._device
    if not getattr(d, "_lag_hooked", False):
        for nm in ("create_buffer", "create_texture", "create_bind_group",
                   "create_render_pipeline", "create_compute_pipeline",
                   "create_sampler", "create_shader_module"):
            raw = getattr(d, nm, None)
            if raw is None:
                continue

            def mk(raw=raw, nm=nm):
                def inner(*a, **k):
                    t = time.perf_counter()
                    try:
                        return raw(*a, **k)
                    finally:
                        add("DEV." + nm, (time.perf_counter() - t) * 1e3)
                        bump("dev_creates")
                        bump("create_" + nm)
                return inner
            setattr(d, nm, mk())
        d._lag_hooked = True
    raw_rb = r._readback_buffer

    def readback_buffer(*a, **k):
        buf, owns = raw_rb(*a, **k)
        if getattr(buf, "_lag_hooked", False):
            return buf, owns
        raw_map = buf.map_sync
        raw_read = buf.read_mapped
        raw_copy = getattr(buf, "destroy", None)

        def map_sync(*aa, **kk):
            t = time.perf_counter()
            try:
                return raw_map(*aa, **kk)
            finally:
                add("B.map_sync", (time.perf_counter() - t) * 1e3)

        def read_mapped(*aa, **kk):
            t = time.perf_counter()
            try:
                return raw_read(*aa, **kk)
            finally:
                add("B.read_mapped", (time.perf_counter() - t) * 1e3)
        buf.map_sync = map_sync
        buf.read_mapped = read_mapped
        buf._lag_hooked = True
        return buf, owns
    r._readback_buffer = readback_buffer

    # converge returns the number of frames it drew inside one readback
    real_conv = type(r)._arp_converge

    def conv_timed(self, limit=None):
        t = time.perf_counter()
        out = real_conv(self, limit)
        ms = (time.perf_counter() - t) * 1e3
        add("R._arp_converge_self", ms)
        bump("conv_frames", int(out or 0))
        if out:
            bump("conv_calls")
        return out
    type(r)._arp_converge = conv_timed
    setattr(conv_timed, "__wrapped_mark", True)
    return r


def instrument_canvas():
    """Hook the rendercanvas side: bitmap upload, paint, and the draw scheduler."""
    try:
        from rendercanvas.qt import QRenderWidget
        from rendercanvas import base as rc_base
    except Exception as exc:
        print("rendercanvas hooks refused:", exc)
        return
    for nm, lbl in (("paintEvent", "W.paintEvent"),
                    ("_rc_present_bitmap", "W.present_bitmap"),
                    ("_rc_request_paint", "W.request_paint"),
                    ("update", "W.update")):
        wrap(QRenderWidget, nm, lbl)
    for nm, lbl in (("_time_to_draw", "C.time_to_draw"),
                    ("_draw_and_present", "C.draw_and_present"),
                    ("_finish_present", "C.finish_present"),
                    ("request_draw", "C.request_draw"),
                    ("force_draw", "C.force_draw")):
        wrap(rc_base.BaseRenderCanvas, nm, lbl)
    # paintEvent needs event times as well as a duration, so it is wrapped by hand
    raw_paint = QRenderWidget.paintEvent

    def paintEvent(self, ev):
        t = time.perf_counter()
        EV.setdefault("paint_start", []).append(t)
        push = OPT.get("last_push")
        if push:
            EV.setdefault("push_to_paint", []).append((t - push) * 1e3)
        try:
            return raw_paint(self, ev)
        finally:
            add("W.paintEvent", (time.perf_counter() - t) * 1e3)
            bump("paints")
    QRenderWidget.paintEvent = paintEvent
    setattr(paintEvent, "__wrapped_mark", True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arp", default="on")
    ap.add_argument("--arm", default="mesh")
    ap.add_argument("--node-set", dest="node_set", default="leaves", choices=("leaves", "all"),
                    help="the framing to time: 'leaves' is tier D's 146 leaf nodes and is what "
                         "tools/gpu_frame_time.py and tools/arp_visual_check.py call the acceptance "
                         "framing (ACCEPTANCE_NODE_SET); 'all' is every node that stores geometry "
                         "(296), which the mesh arm cannot name a row for and therefore refuses")
    ap.add_argument("--allow-mixed", action="store_true",
                    help="draw a frame the arm only partly names and label it 'mixed' instead of "
                         "refusing; the arm word may not be used for such a frame")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--zoom", type=int, default=6)
    ap.add_argument("--idle", action="store_true")
    ap.add_argument("--static", action="store_true",
                    help="keep the pump alive with a still camera (memo-hit baseline)")
    ap.add_argument("--no-converge", action="store_true")
    ap.add_argument("--settle", type=float, default=0.0,
                    help="after the drag, hold the camera still up to N seconds and prove the "
                         "accumulation finishes and the picture stops changing")
    ap.add_argument("--inline-converge", action="store_true",
                    help="A/B: put the old inline catch-up back on the presentation read")
    ap.add_argument("--target", default="",
                    help="force the render extent to WxH DEVICE pixels for this run (e.g. 1280x720, "
                         "the extent tools/gpu_frame_time.py certifies at). An experiment only: the "
                         "product window renders the device extent, so a forced run records "
                         "extent.mode=forced and may not be quoted as the window's frame cost")
    ap.add_argument("--pump-ms", dest="pump_ms", type=float, default=0.0,
                    help="re-interval the tab's pump (viewport_tab.DEFAULT_PUMP_MS is 16.0); set it "
                         "below the frame's own cost to tell an idle-paced baseline from a cost-bound "
                         "one, which is what attribution.limiter reports")
    ap.add_argument("--gpu-wait", action="store_true",
                    help="turn on the completion sentinel so last_gpu_wait_ms is real")
    ap.add_argument("--shot", default="")
    ap.add_argument("--tag", default="run")
    args = ap.parse_args()
    claim_environment()
    arp = args.arp == "on"

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QPointF

    app = QApplication.instance() or QApplication(sys.argv[:1])
    from atreeviewer.ui.main_window import MainWindow
    from atreeviewer.render.renderer import ViewerRenderer as VR

    if args.no_converge:
        VR._arp_converge = lambda self, limit=None: 0
    if args.inline_converge:
        # The pre-fix route: making the tab's presentation read look like a source that has
        # no convergence door, so it calls read_pixels() with the default and the renderer
        # draws the rest of the history inside the paint.  Nothing in the repository changes.
        from atreeviewer.ui.viewport_tab import ViewportTab as VT
        VT._converge_honored = lambda self, holder, door: False

    forced = parse_extent(args.target) if args.target else None
    if args.target and forced is None:
        print("window_frame_time: --target wants WxH in device pixels, got %r" % args.target,
              file=sys.stderr)
        return 4
    if forced:
        # An extent experiment, held inside this process.  Every route that sizes the renderer reads
        # this one door (``set_renderer``, ``_bind_canvas``, ``_draw``), so patching it moves the whole
        # frame -- colour target, ARP pyramid, readback buffer -- to the extent the offscreen
        # instrument certifies at, which is the comparison the ceiling claim has to be made against.
        from atreeviewer.ui.viewport_tab import ViewportTab as VT
        VT.physical_size = lambda self: (int(forced[0]), int(forced[1]))

    try:
        c, scene, planned = build_controller(args.arm, args.zoom, args.node_set, args.allow_mixed)
    except ScopingError as exc:
        print("window_frame_time: %s" % exc, file=sys.stderr)
        return 4
    arm_label = str(scene["label"])
    if arp:
        assert c.run_line("arp enable on")[0][0], "arp enable refused"

    instrument()
    instrument_canvas()
    w = MainWindow(controller=c, restore_layout=False)
    w.attach_viewport_canvas()
    w.resize(1280, 720)
    w.show()
    for _ in range(60):
        app.processEvents()
        time.sleep(0.002)
    tab = w._viewport
    canvas = tab._canvas
    r = tab._renderer or getattr(c, "renderer", None)
    print("route:", tab._canvas_present, "canvas:", type(canvas).__name__,
          "renderer:", type(r).__name__)
    OPT["visibility"] = {
        "window_visible": bool(w.isVisible()),
        "canvas_visible": bool(canvas is not None and canvas.isVisible()),
        "canvas_mapped": bool(canvas is not None and canvas.isVisibleTo(w)),
        "has_last_image": bool(canvas is not None and getattr(canvas, "_last_image", None) is not None),
        "dpr": round(float(w.devicePixelRatioF()), 3),
        "present": tab._canvas_present,
        "canvas_hooked": bool(tab._canvas_hooked),
        "physical_size": [int(x) for x in tab.physical_size()],
    }
    print("visibility:", OPT["visibility"])
    OPT["extent"] = extent_block(tab, w, forced)
    print("extent:", OPT["extent"]["claim"])
    if args.pump_ms:
        # Asked for, not assumed: the pump interval is what an idle-paced baseline hides.  Reading it
        # back after the set is the guard, because a tab that refused the new interval would make the
        # pacing verdict in attribution.limiter a lie about a run that never happened.
        tab.set_pump_interval_ms(args.pump_ms)
        OPT["pump_interval_asked_ms"] = float(args.pump_ms)
    OPT["pump_interval_ms"] = float(tab.pump_interval_ms())
    print("pump interval:", OPT["pump_interval_ms"], "ms")
    if r is not None:
        hook_renderer(r)
        if args.gpu_wait:
            print("gpu wait armed:", r.set_gpu_wait_measurement(True))
        if arp:
            print("arp active:", bool(getattr(r, "_arp_enabled", False)),
                  "pipeline:", getattr(r, "_arp", None) is not None,
                  "err:", getattr(r, "_arp_error", ""))

    # --- bitmap push timing ---------------------------------------------
    bctx = tab._bitmap_context
    if bctx is not None and not getattr(bctx, "_lag_set", False):
        raw_set = bctx.set_bitmap

        def set_bitmap(*a, **k):
            t = time.perf_counter()
            try:
                return raw_set(*a, **k)
            finally:
                add("X.set_bitmap", (time.perf_counter() - t) * 1e3)
                OPT["last_push"] = time.perf_counter()
        bctx.set_bitmap = set_bitmap
        bctx._lag_set = True

    # --- event loop / frame pacing probe --------------------------------
    lat = []
    last = [time.perf_counter()]

    def probe():
        now = time.perf_counter()
        lat.append((now - last[0]) * 1e3)
        last[0] = now
    pt = QTimer()
    pt.setTimerType(Qt.PreciseTimer)
    pt.setInterval(16)
    pt.timeout.connect(probe)
    pt.start()

    def send_press(pos):
        ev = QMouseEvent(QMouseEvent.MouseButtonPress, QPointF(pos, 360.0),
                         QPointF(pos, 360.0), Qt.MouseButton.LeftButton,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(canvas, ev)

    def send_move(pos, prev):
        ev = QMouseEvent(QMouseEvent.MouseMove, QPointF(pos, 360.0),
                         QPointF(prev, 360.0), Qt.MouseButton.LeftButton,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(canvas, ev)
        return pos

    def spin(seconds):
        end = time.perf_counter() + seconds
        pos = 300.0
        prev = 300.0
        send_press(300.0)
        while time.perf_counter() < end:
            app.processEvents()
            prev = send_move(300.0 + (pos % 500.0), prev)
            pos += 6.0
            time.sleep(0.001)

    # warm the card with the same work we are about to time
    spin(2.0)
    if args.static:
        tab.set_idle_stop_enabled(False)
    gpu_pre = gpu_state()

    REC.clear()
    EV.clear()
    CNT.clear()
    OPT["last_push"] = None
    f0 = tab._frame_count
    stats_start = (r.stats() or {}) if r else {}
    arp0 = int((stats_start.get("arp") or {}).get("frames") or 0) if r else 0
    lat.clear()
    last[0] = time.perf_counter()
    n = 0
    prev = 320.0
    if not args.static:
        send_press(320.0)
    t_end = time.perf_counter() + args.seconds
    # One presented frame is a step of ``tab._frame_count``, and the honest period of that frame is
    # the wall clock between two steps -- not the mean of the whole window, and not a per-stage sum.
    # Sampling the counter in the loop (rather than wrapping the door that moves it) keeps the
    # instrument's own signature work out of the measured interval.
    seen_count = tab._frame_count
    seen_at = time.perf_counter()
    intervals = []
    while time.perf_counter() < t_end:
        app.processEvents()
        now = time.perf_counter()
        count = tab._frame_count
        if count > seen_count:
            step = (now - seen_at) * 1e3 / float(count - seen_count)
            if len(intervals) < 4000:
                intervals.append(step)
            seen_count = count
            seen_at = now
        if not args.idle and not args.static:
            x = 320.0 + (n * 6.0) % 560.0
            prev = send_move(x, prev)
            n += 1
        time.sleep(0.001)
    dur = args.seconds
    gpu_post = gpu_state()
    frames = tab._frame_count - f0
    stats_end = (r.stats() or {}) if r else {}
    arp_frames = int((stats_end.get("arp") or {}).get("frames") or 0) - arp0 if r else 0

    paints = EV.get("paint_start", [])
    pacing = [(paints[i] - paints[i - 1]) * 1e3 for i in range(1, len(paints))]

    # The label has to still be true at the moment the last frame was presented.  The CLI owns the
    # draw set (ruling 10.42) and any verb, a cache refusal or a resize can move it under the run, so
    # an arm word taken before the window opened is only a plan.  A disagreement is reported as the
    # arm the picture actually was and the run leaves non-zero: an arm label the screenshot
    # contradicts is the defect this instrument published once already.
    try:
        scene_after = audit_drawn_rows(c, args.arm, list(c.render_items() or []), planned,
                                       scene["armed"], scene["named"], True)
    except ScopingError as exc:  # pragma: no cover - allow_mixed cannot raise
        scene_after = {"label": "unreadable", "error": str(exc)}
    scene["after"] = scene_after
    arm_valid = bool(scene_after.get("label") == scene.get("label"))
    out_arm = str(scene_after.get("label") or args.arm)
    try:
        scene["camera"] = {k: v for k, v in sorted((c.camera_state() or {}).items())
                           if isinstance(v, (int, float, str, bool))}
    except Exception:  # noqa: BLE001 - the camera row is context, not evidence
        pass

    def arp_brackets():
        rows = EV.get("arp_frames") or []
        if not rows:
            return None
        n = len(rows)
        a = [r[0] for r in rows]
        b = [r[1] for r in rows]
        c = [r[2] for r in rows]
        d = [x - y - z for x, y, z in rows]
        return {
            "frames": n,
            "last_frame_ms": {"median": med(a), "mean": round(sum(a) / n, 3),
                              "max": round(max(a), 3)},
            "submit_only_ms": {"median": med(b), "mean": round(sum(b) / n, 3),
                               "max": round(max(b), 3)},
            "pipeline_render_ms": {"median": med(c), "mean": round(sum(c) / n, 3),
                                   "max": round(max(c), 3)},
            "python_other_ms": {"median": med(d), "mean": round(sum(d) / n, 3),
                                "max": round(max(d), 3)},
        }

    def stats_of(label, presented):
        row = REC.get(label)
        if not row:
            return None
        return {"total_ms": round(row[0], 2), "calls": row[1],
                "ms_per_presented": round(row[0] / max(1, presented), 3),
                "calls_per_presented": round(row[1] / max(1, presented), 2),
                "mean_per_call": round(row[0] / row[1], 3),
                "median_per_call": med(row[3]), "max_call": round(row[2], 3)}

    hud = {
        "tab_last_frame_ms": round(tab.last_frame_ms(), 3),
        "renderer_last_frame_ms": round(float(r.last_frame_ms()), 3) if r else None,
        "renderer_last_frame_ms_median": (round(float(r.last_frame_ms_median), 3)
                                         if r and hasattr(r, "last_frame_ms_median") else None),
        "arp_last_frame_ms": (round(float((r.stats().get("arp") or {}).get("last_frame_ms") or 0.0), 3)
                              if r else None),
        "arp_last_submit_ms": (round(float((r.stats().get("arp") or {}).get("last_submit_ms") or 0.0), 3)
                               if r else None),
        "arp_last_encode_ms": (round(float((r.stats().get("arp") or {}).get("last_encode_ms") or 0.0), 3)
                               if r else None),
        "last_gpu_wait_ms": tab.last_gpu_wait_ms(),
        "tab_presented_frame_ms": round(tab.presented_frame_ms(), 3),
        "conv_needed": int(r.convergence_frames_needed()) if r else None,
    }
    # Which readback route the presentation actually took.  Without these two blocks a run that
    # silently fell back to the inline catch-up is indistinguishable from one that used the pump:
    # the counters below can only say "32 arp frames per presented frame", not who drew them.
    hud["arp_pump"] = tab.arp_pump_state()
    hud["arp_convergence"] = tab.arp_convergence_state()
    if r:
        arp_stats = r.stats().get("arp") or {}
        hud["arp_stats"] = {k: v for k, v in sorted(arp_stats.items())
                            if not isinstance(v, (list, dict, tuple))}
        hud["arp_pipeline"] = {k: v for k, v in sorted((arp_stats.get("pipeline") or {}).items())
                               if not isinstance(v, (list, dict, tuple))}
    out = {
        "tag": args.tag, "arp": arp, "arm": out_arm, "arm_asked": args.arm,
        "arm_valid": arm_valid, "zoom": args.zoom,
        "route": tab._canvas_present, "size": [int(w.width()), int(w.height())],
        "physical_size": [int(x) for x in tab.physical_size()],
        "logical_size_hint": [1280, 720],
        # The extent, spelled the way tools/gpu_frame_time.py spells a cell, next to the ratio this
        # window is over that cell.  A millisecond without its texel count is not comparable to
        # another millisecond, and the two instruments have been quoting each other's numbers.
        "extent": OPT.get("extent") or extent_block(tab, w, forced),
        "render_extent": {"width": int(tab.physical_size()[0]), "height": int(tab.physical_size()[1])},
        "pump_interval_ms": OPT.get("pump_interval_ms"),
        "scene": scene,
        "nodes_drawn": scene["nodes"], "armed": scene["armed"],
        "node_set": scene["node_set"],
        "no_converge": args.no_converge,
        "inline_converge": bool(args.inline_converge),
        "static": bool(args.static),
        "highdpi_env": os.environ.get("QT_ENABLE_HIGHDPI_SCALING", "unset"),
        "drag": {
            "seconds": dur, "presented_frames": frames,
            "fps": round(frames / dur, 2),
            "arp_encoder_frames": arp_frames,
            "arp_frames_per_presented": round(arp_frames / max(1, frames), 2),
            "paint_events": CNT.get("paints", 0),
            "paints_per_second": round(CNT.get("paints", 0) / dur, 2),
            "paints_per_presented": round(CNT.get("paints", 0) / max(1, frames), 2),
            "wall_ms_per_presented": round(dur * 1e3 / max(1, frames), 2),
            "presented_median_ms": med(intervals),
            "presented_min_ms": (round(min(intervals), 2) if intervals else None),
            "presented_max_ms": (round(max(intervals), 2) if intervals else None),
            # The HUD row is the number the acceptance is argued from, so its agreement with the
            # counter-derived median is part of the measurement, not a detail: a card that paints a
            # different interval than the one the run measured is the 28x-wrong HUD this wave opened
            # with, in whichever direction the gap runs now.
            "hud_vs_measured_ratio": (round(float(hud["tab_presented_frame_ms"])
                                            / med(intervals), 3)
                                      if intervals and med(intervals) else None),
            "pacing_median_ms": med(pacing), "pacing_max_ms": (round(max(pacing), 2) if pacing else None),
            "pacing_min_ms": (round(min(pacing), 2) if pacing else None),
            "push_to_paint_median_ms": med(EV.get("push_to_paint", [])),
            "push_to_paint_max_ms": (round(max(EV.get("push_to_paint", [])), 2)
                                     if EV.get("push_to_paint") else None),
            "event_loop_gap_median_ms": med(lat[3:]),
            "event_loop_gap_max_ms": (round(max(lat), 2) if lat else None),
            "submits": CNT.get("submits", 0),
            "submits_per_presented": round(CNT.get("submits", 0) / max(1, frames), 2),
            "wgpu_objects_created": CNT.get("dev_creates", 0),
            "wgpu_objects_per_presented": round(CNT.get("dev_creates", 0) / max(1, frames), 2),
            "converge_frames_drawn": CNT.get("conv_frames", 0),
            "converge_frames_per_readback": round(
                CNT.get("conv_frames", 0) / max(1, CNT.get("conv_calls", 0)), 2),
            "converge_calls": CNT.get("conv_calls", 0),
            "hud": hud,
        },
        "per_presented_ms": {k: stats_of(k, frames) for k in sorted(REC)},
        "arp_frame_brackets": arp_brackets(),
        # Where the wall clock of one presented frame went, and what set its cadence.  Buckets are
        # self times, so the row a reader adds up cannot count a pass and the frame that called it.
        "attribution": attribution(
            frames, dur * 1e3 / max(1, frames), OPT.get("pump_interval_ms") or 0.0,
            tab.presented_frame_ms(), arp_frames),
        "arp_pass_cpu": pass_cpu((stats_start, stats_end, arp_frames)) if arp else None,
        # The ledger's bind-group claim is a claim about device calls, so it is answered with the
        # renderer's own device-call counters rather than with a patched device.
        "churn": churn((stats_start, stats_end, arp_frames), frames),
        "alpha_lane": alpha_lane(r),
        "create_counts": {k: v for k, v in sorted(CNT.items()) if k.startswith("create_")},
        "visibility": OPT.get("visibility"),
        "gpu_pre": gpu_pre, "gpu_post": gpu_post,
    }
    if args.settle > 0:
        # The question a drag cannot answer: with the camera held still, does the accumulation
        # the pump owns actually finish, and does the picture then stop changing?  "Frames are
        # being presented" is not convergence, and a pump that never catches up looks like a
        # smeared or noisy image rather than like a failed counter, so the check is both the
        # countdown and two grabs of the widget a quarter second apart.
        s_needed = int(r.convergence_frames_needed()) if r else 0
        s_frames0 = int((r.stats().get("arp") or {}).get("frames") or 0) if r else 0
        f0s = tab._frame_count
        t0 = time.perf_counter()
        settled_ms = None
        while time.perf_counter() - t0 < args.settle:
            app.processEvents()
            if r is not None and int(r.convergence_frames_needed()) == 0:
                settled_ms = round((time.perf_counter() - t0) * 1e3, 1)
                break
            time.sleep(0.002)
        still_ticks = tab._frame_count - f0s
        # Drain the paint that the last accumulation frame scheduled before grabbing anything:
        # breaking out of the wait the instant the countdown reaches zero leaves that frame's
        # repaint pending, and a first grab taken then shows the picture from one accumulation
        # step behind.  That race reads as "the image is still creeping" on a picture that has
        # in fact stopped, so the comparison has to start from a settled event loop.
        p0 = time.perf_counter()
        while time.perf_counter() - p0 < 0.25:
            app.processEvents()
            time.sleep(0.002)
        g1 = canvas.grab()
        a = args.shot.replace(".png", "_settled.png") if args.shot else ""
        b = args.shot.replace(".png", "_settled_b.png") if args.shot else ""
        p1 = time.perf_counter()
        f1 = tab._frame_count
        while time.perf_counter() - p1 < 0.25:
            app.processEvents()
            time.sleep(0.002)
        ticks_after_settle = tab._frame_count - f1
        g2 = canvas.grab()
        # The pipelined route delivers its last copy when the idle stop drains the door, and
        # that stop can fall anywhere in the window between the two grabs: a pair that
        # straddles it differs by one accumulation step even though nothing is creeping.
        # The honest "same final bytes one tick later" claim is a grab taken after the last
        # delivery against one taken a second later -- with the stop, the drain and any
        # re-render debt behind, one more delivery cannot happen, so this pair must match.
        p2 = time.monotonic()
        f2 = tab._frame_count
        while time.monotonic() - p2 < 1.0:
            app.processEvents()
            time.sleep(0.002)
        ticks_after_grab_b = tab._frame_count - f2
        g3 = canvas.grab()
        # canvas.grab() hands back a QPixmap, which has no readable buffer of its own; the PNG
        # bytes of an unchanging image are stable, so hashing an encoded copy is both portable
        # across PySide builds and the cheaper thing to trust.
        from PySide6.QtCore import QBuffer, QIODevice

        def png_hash(img):
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "PNG")
            return hashlib.sha256(bytes(buf.data())).hexdigest()
        h1, h2 = png_hash(g1), png_hash(g2)
        h3 = png_hash(g3)
        # "Identical or not" is not enough: an image that is still creeping toward its settled
        # state is not identical either, and a smear trail is not identical either.  The sampled
        # channel distance says how much the two grabs disagree and where the change sits.
        i1, i2 = g1.toImage(), g2.toImage()
        diff = None
        if not i1.isNull() and i1.size() == i2.size():
            step = 29
            tot = 0.0
            cnt = 0
            moved = 0
            worst = 0.0
            for y in range(0, i1.height(), step):
                for x in range(0, i1.width(), step):
                    c1 = i1.pixelColor(x, y)
                    c2 = i2.pixelColor(x, y)
                    d = (abs(c1.red() - c2.red()) + abs(c1.green() - c2.green())
                         + abs(c1.blue() - c2.blue())) / 3.0
                    tot += d
                    cnt += 1
                    if d > 0.5:
                        moved += 1
                    if d > worst:
                        worst = d
            diff = {"samples": cnt, "mean_abs": round(tot / max(1, cnt), 4),
                    "max_abs": round(worst, 1), "moved_samples": moved,
                    "moved_fraction": round(moved / float(max(1, cnt)), 4)}
        if args.shot:
            g1.save(a)
            g2.save(b)
            c_shot = args.shot.replace(".png", "_settled_c.png")
            g3.save(c_shot)
        else:
            c_shot = ""
        settle_stats = (r.stats().get("arp") or {}) if r else {}
        settle_pipe = settle_stats.get("pipeline") or {}
        out["settle"] = {
            "seconds_allowed": args.settle,
            "needed_at_start": s_needed,
            "settled_in_ms": settled_ms,
            "ticks_while_still": still_ticks,
            "arp_frames_drew": int(settle_stats.get("frames") or 0) - s_frames0,
            "history_frames": int(settle_pipe.get("history_frames") or 0),
            "conv_needed_after": int(r.convergence_frames_needed()) if r else None,
            "grab_identical": bool(h1 and h1 == h2),
            "grab_a": h1[:16], "grab_b": h2[:16],
            "grab_c": h3[:16],
            "final_stable": bool(h2 and h2 == h3),
            "ticks_after_grab_b": int(ticks_after_grab_b),
            "pixel_diff": diff,
            "ticks_after_converged": int(ticks_after_settle),
            "shot": a, "shot_b": b, "shot_c": c_shot,
            "pump": tab.arp_pump_state(),
            "convergence": tab.arp_convergence_state(),
        }
        print("settle:", json.dumps(out["settle"], default=str))
    if args.idle:
        REC.clear()
        CNT.clear()
        fi = tab._frame_count
        t_end = time.perf_counter() + 2.0
        while time.perf_counter() < t_end:
            app.processEvents()
            time.sleep(0.002)
        out["idle"] = {"frames_2s": tab._frame_count - fi,
                       "pump_active": bool(tab._pump.isActive()),
                       "paints": CNT.get("paints", 0),
                       "totals": {k: [round(v[0], 1), v[1]] for k, v in REC.items()}}
    if args.shot:
        pm = w.grab()
        pm.save(args.shot)
        out["shot"] = args.shot
        out["shot_size"] = [pm.width(), pm.height()]
        cp = canvas.grab()
        name = args.shot.replace(".png", "_canvas.png")
        cp.save(name)
        out["shot_canvas"] = name
        out["shot_canvas_size"] = [cp.width(), cp.height()]
        ok, err = tab.capture_png(args.shot.replace(".png", "_renderer.png"))
        out["shot_renderer"] = [ok, err]

    name = os.path.join(OUT, "win3_%s.json" % args.tag)
    with open(name, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, default=str)
    keep = {k: v for k, v in out.items() if k != "per_presented_ms"}
    keep["stages"] = out["per_presented_ms"]
    print(json.dumps(keep, indent=1, default=str))
    print("framing: arm %s over node set %s -- %d named, %d armed, %d rows drawn, %d mesh / %d "
          "voxel; label valid at the last frame: %s"
          % (out["arm"], scene["node_set"], scene["named"], scene["armed"], scene["items"],
             scene["mesh_items"], scene["voxel_items"], arm_valid))
    print("extent: %dx%d device pixels in mode %s -- %s the texels of the certified %s; %s"
          % (out["extent"]["width"], out["extent"]["height"], out["extent"]["mode"],
             out["extent"]["texel_ratio_vs_certified"], out["extent"]["certified_extent"],
             out["attribution"]["limiter"]))
    print("attribution ms per presented frame: " + " ".join(
        "%s=%s" % (k.rstrip("_ms"), out["attribution"][k]) for k in
        ("arp_encode_cpu_ms", "renderer_other_cpu_ms", "bitmap_conversion_ms", "bitmap_push_ms",
         "qt_paint_ms", "tab_bookkeeping_ms", "outside_bracketed_ms")
        if out["attribution"].get(k) is not None))
    ch = out["churn"]
    print("churn per arp frame: " + (" ".join(
        "%s=%s" % (k, v) for k, v in sorted(ch["gates_per_arp_frame"].items())
        if k in ("params_groups", "draw_rebuilds", "frame_repacks", "readbacks",
                 "material_syncs")) + " | " + " ".join(
        "%s.%s=%s" % (n, k, v) for n, row in sorted(ch["stage_counters_per_arp_frame"].items())
        for k, v in sorted(row.items()))).strip(" |") or "none")
    w.close()
    return 0 if arm_valid else 4


if __name__ == "__main__":
    sys.exit(main())
