"""Real-window frame cost: where the wall clock of one on-screen frame goes.

Opens a genuine MainWindow on the native Qt platform (QT_QPA_PLATFORM removed),
loads tier D, arms a representation, enables ARP, drives a continuous orbit with
real QMouseEvents through the widget's own event route, and times every door
between "pump timer fired" and "the widget repainted".  Everything is a runtime
monkeypatch in this process; no repository file is modified.

Usage:
  $PY tools/window_frame_time.py --arp on --arm mesh --seconds 3 --tag mesh_on
  $PY tools/window_frame_time.py --arp on --arm mesh --seconds 6 --settle 4 --inline-converge
  $PY tools/window_frame_time.py --arp off --arm mesh --seconds 6            # plain reference
Writes cache/lag/win3_<tag>.json, plus the two PNGs under --shot when given (and two more grabs
after --settle, the picture before and after a further quarter second of a still camera).

What the run reports as "presented": frames the tab drew and pushed to the widget
(``ViewportTab._frame_count``), with ``wall_ms_per_presented`` as their period.  The widget's own
paint events are counted separately in ``paints_per_presented`` and ``pacing_median_ms``, because
Qt coalesces: on this box two presented frames shared one repaint, so the interval the eye sees is
the pacing figure and the interval the hand feels sits between it and the presented one.  Both are
published rather than one being rounded up.

The window is sized 1280x720 in *logical* pixels; the render target is that times the display's
device pixel ratio (2240x1124 at 1.75 here), and both numbers are written to the JSON, since a
frame cost quoted without its extent is not a reproducible measurement.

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
os.environ.pop("QT_QPA_PLATFORM", None)
os.environ.pop("QT_QPA_PLATFORM_OFFSCREEN", None)
# The asset tree lives in the main checkout while a worktree only holds code, so the
# exported ATREEVIEWER_ASSETS wins and ROOT/assets is the fallback for a run from the
# checkout itself.  Resolved before the setdefault, otherwise the fallback is advertised
# to the package as if it were the caller's choice.
ASSETS = os.environ.get("ATREEVIEWER_ASSETS") or os.path.join(ROOT, "assets", "yoshino_cherry_01")
os.environ.setdefault("ATREEVIEWER_ASSETS", ASSETS)
ASSET = os.path.join(ASSETS, "Tree_Yoshino_Cherry_01_D.atree")
OUT = os.path.join(ROOT, "cache", "lag")

REC = {}       # label -> [total_ms, calls, max_ms, [per-call ms]]
EV = {}        # event lists (paint times, tick starts, present latency)
CNT = {}       # plain counters (wgpu object churn, submits, encodes)
OPT = {}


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


def build_controller(arm, zoom):
    from atreeviewer.cli import controller as cm

    c = cm.HeadlessController()
    for line in ("arp enable off", "load %s" % ASSET):
        ok = c.run_line(line)[0][0]
        assert ok, line
    c.run_line("node draw all")
    c.run_line("material autoload")
    c.run_line("channel base_color")
    nodes = sorted(int(n) for n in getattr(c, "_drawn", set()))
    named = 0
    for n in nodes:
        rows = c.representations(int(n)) or []
        hit = None
        if arm == "mesh":
            hit = next((r for r in rows if str(r.get("kind")) == "mesh"), None)
        elif arm == "voxel0":
            hit = next((r for r in rows if bool(r.get("is_voxel"))), None)
        if hit is not None:
            c.run_line("pick %d rep:%d" % (int(n), int(hit["representation_index"])))
            named += 1
    if arm == "voxel0":
        c.run_line("voxel_backend hardware")
    c.run_line("camera fit")
    for _ in range(int(zoom)):
        c.run_line("camera zoom 1")
    print("[arm %s] %d of %d drawn nodes named a row" % (arm, named, len(nodes)))
    return c, len(nodes), named


def instrument():
    from atreeviewer.render.renderer import ViewerRenderer as VR
    from atreeviewer.ui.viewport_tab import ViewportTab as VT

    for nm, lbl in (("_render", "R._render_shipped"),
                    ("_render_arp", "R._render_arp"),
                    ("render_to_canvas", "R.render_to_canvas"),
                    ("read_pixels", "R.read_pixels"),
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
    ap.add_argument("--gpu-wait", action="store_true",
                    help="turn on the completion sentinel so last_gpu_wait_ms is real")
    ap.add_argument("--shot", default="")
    ap.add_argument("--tag", default="run")
    args = ap.parse_args()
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

    c, ndraw, named = build_controller(args.arm, args.zoom)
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
    arp0 = int((r.stats().get("arp") or {}).get("frames") or 0) if r else 0
    lat.clear()
    last[0] = time.perf_counter()
    n = 0
    prev = 320.0
    if not args.static:
        send_press(320.0)
    t_end = time.perf_counter() + args.seconds
    while time.perf_counter() < t_end:
        app.processEvents()
        if not args.idle and not args.static:
            x = 320.0 + (n * 6.0) % 560.0
            prev = send_move(x, prev)
            n += 1
        time.sleep(0.001)
    dur = args.seconds
    gpu_post = gpu_state()
    frames = tab._frame_count - f0
    arp_frames = int((r.stats().get("arp") or {}).get("frames") or 0) - arp0 if r else 0

    paints = EV.get("paint_start", [])
    pacing = [(paints[i] - paints[i - 1]) * 1e3 for i in range(1, len(paints))]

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
        "tag": args.tag, "arp": arp, "arm": args.arm, "zoom": args.zoom,
        "route": tab._canvas_present, "size": [int(w.width()), int(w.height())],
        "physical_size": [int(x) for x in tab.physical_size()],
        "logical_size_hint": [1280, 720],
        "nodes_drawn": ndraw, "armed": named, "no_converge": args.no_converge,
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
            "pixel_diff": diff,
            "ticks_after_converged": int(ticks_after_settle),
            "shot": a, "shot_b": b,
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
    w.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
