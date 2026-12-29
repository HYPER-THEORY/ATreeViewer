"""Real-window frame cost: where the wall clock of one on-screen frame goes.

Opens a genuine MainWindow on the native Qt platform (QT_QPA_PLATFORM removed),
loads tier D, arms a representation, enables ARP, drives a continuous orbit with
real QMouseEvents through the widget's own event route, and times every door
between "pump timer fired" and "the widget repainted".  Everything is a runtime
monkeypatch in this process; no repository file is modified.

Usage:
  $PY tools/window_frame_time.py --arp on --arm mesh --seconds 3 --tag mesh_on
Writes cache/lag/win3_<tag>.json, plus the two PNGs under --shot when given.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
ASSET = os.path.join(ROOT, "assets", "yoshino_cherry_01", "Tree_Yoshino_Cherry_01_D.atree")
OUT = os.path.join(ROOT, "cache", "lag")

os.environ.pop("QT_QPA_PLATFORM", None)
os.environ.pop("QT_QPA_PLATFORM_OFFSCREEN", None)
os.environ.setdefault("ATREEVIEWER_ASSETS", os.path.join(ROOT, "assets", "yoshino_cherry_01"))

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
    """Wrap fn so every call records its self+children wall time."""
    def inner(*a, **k):
        t = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            add(name, (time.perf_counter() - t) * 1e3)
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
        "conv_needed": int(r.convergence_frames_needed()) if r else None,
    }
    out = {
        "tag": args.tag, "arp": arp, "arm": args.arm, "zoom": args.zoom,
        "route": tab._canvas_present, "size": [1280, 720],
        "nodes_drawn": ndraw, "armed": named, "no_converge": args.no_converge,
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
