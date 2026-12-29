"""ARP per-frame CPU probe: dev3b's window methodology plus the two views he lacked.

``tools/window_frame_time.py`` publishes the wall clock and the door labels, but not the
per-pass CPU table (its HUD flattens the pipeline lanes away) and not the inside of the
encode path.  This probe runs the SAME framing -- real MainWindow, continuous orbit, mesh
arm over the 146-leaf set, the shared scoping -- and adds:

* the per-pass table, from ``stats()["arp"]["pipeline"]["passes"]`` ``cpu_ms_total``
  deltas taken around the measured drag (the same cumulative counters dev3b quoted,
  so the two instruments answer with one voice);
* a cProfile slice over a chosen window of ``ViewerRenderer._render_arp`` calls, so
  the top Python costs inside the encode path are named rather than guessed.

Everything is a runtime monkeypatch; no repository file is modified.  The cProfile
overhead inflates absolute numbers roughly two-fold, so the profile slice is used for
ATTRIBUTION only -- the per-pass table and the door labels carry the quotable figures.

Usage:
  $PY tools/arp_cpu_probe.py --arp on --arm mesh --seconds 6 --tag dev6c_base
  $PY tools/arp_cpu_probe.py --arp on --arm mesh --seconds 6 --profile-from 40 --profile-to 140
Writes ``cache/lag/arp_cpu_<tag>.json`` plus ``.profile.txt`` beside it.
"""
from __future__ import annotations

import argparse
import cProfile
import io
import json
import os
import pstats
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
os.environ.pop("QT_QPA_PLATFORM", None)
os.environ.pop("QT_QPA_PLATFORM_OFFSCreen".replace("een", "EEN"), None)

import tools.window_frame_time as wft  # noqa: E402  (shares the framing, not the run)


def med(v):
    return round(statistics.median(v), 3) if v else None


def lane_snapshot(r):
    """Per-pass cumulative CPU, as the pipeline itself clocks it."""
    try:
        passes = ((r.stats().get("arp") or {}).get("pipeline") or {}).get("passes") or {}
        return dict((name, (float(row.get("cpu_ms_total") or 0.0),
                            int(row.get("encodes") or 0)))
                    for name, row in passes.items())
    except Exception as exc:  # noqa: BLE001 - a probe must not kill the run
        print("lane snapshot failed: %r" % exc)
        return {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arp", default="on")
    ap.add_argument("--arm", default="mesh")
    ap.add_argument("--node-set", dest="node_set", default="leaves")
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--zoom", type=int, default=6)
    ap.add_argument("--profile-from", type=int, default=40,
                    help="first _render_arp call the profiler covers")
    ap.add_argument("--profile-to", type=int, default=160,
                    help="call after which the profiler stops")
    ap.add_argument("--profile-top", type=int, default=45)
    ap.add_argument("--tag", default="probe")
    args = ap.parse_args()

    from PySide6.QtCore import Qt, QTimer, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])
    from atreeviewer.ui.main_window import MainWindow
    from atreeviewer.render.renderer import ViewerRenderer as VR

    c, scene, planned = wft.build_controller(args.arm, args.zoom, args.node_set, False)
    if args.arp == "on":
        assert c.run_line("arp enable on")[0][0], "arp enable refused"

    wft.instrument()
    wft.instrument_canvas()

    # The attribution wrap: cProfile over a chosen window of ARP frames, accumulated
    # into ONE profile.  Sits OUTSIDE wft's own ``arp_timed`` wrap, so the door labels
    # stay untouched; ``functools.wraps`` semantics are kept the same way ``mark`` keeps
    # them (the tab reads the signature).
    prof_state = {"n": 0, "prof": None}
    raw_after_instrument = VR._render_arp

    def profiled_arp(self, view, width, height):
        prof_state["n"] += 1
        if args.profile_from <= prof_state["n"] <= args.profile_to:
            if prof_state["prof"] is None:
                prof_state["prof"] = cProfile.Profile()
            prof = prof_state["prof"]
            prof.enable()
            try:
                return raw_after_instrument(self, view, width, height)
            finally:
                prof.disable()
        return raw_after_instrument(self, view, width, height)

    VR._render_arp = profiled_arp
    if not getattr(raw_after_instrument, "__wrapped_mark", False):
        raise RuntimeError("the instrument's arp wrap is missing; attribution would be blind")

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
    if r is None:
        print("no renderer; cannot probe")
        return 4
    wft.hook_renderer(r)
    print("route:", tab._canvas_present, "dpr:", round(float(w.devicePixelRatioF()), 3),
          "phys:", [int(x) for x in tab.physical_size()])

    # warm the card and every cache with the same work the measured window does
    end = time.perf_counter() + 2.0
    pos = 300.0
    prev = 300.0

    def send_press(p):
        ev = QMouseEvent(QMouseEvent.MouseButtonPress, QPointF(p, 360.0),
                         QPointF(p, 360.0), Qt.MouseButton.LeftButton,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(canvas, ev)

    def send_move(p, prev_p):
        ev = QMouseEvent(QMouseEvent.MouseMove, QPointF(p, 360.0),
                         QPointF(prev_p, 360.0), Qt.MouseButton.LeftButton,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(canvas, ev)
        return p

    send_press(300.0)
    while time.perf_counter() < end:
        app.processEvents()
        prev = send_move(300.0 + (pos % 500.0), prev)
        pos += 6.0
        time.sleep(0.001)

    lanes0 = lane_snapshot(r)
    wft.REC.clear()
    wft.EV.clear()
    wft.CNT.clear()
    f0 = tab._frame_count
    t_end = time.perf_counter() + args.seconds
    seen_count = tab._frame_count
    seen_at = time.perf_counter()
    intervals = []
    n = 0
    prev = 320.0
    send_press(320.0)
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
        x = 320.0 + (n * 6.0) % 560.0
        prev = send_move(x, prev)
        n += 1
        time.sleep(0.001)
    frames = tab._frame_count - f0
    lanes1 = lane_snapshot(r)

    deltas = {}
    for name, (total0, enc0) in sorted(lanes0.items()):
        total1, enc1 = lanes1.get(name, (0.0, 0))
        deltas[name] = {"cpu_ms_total_delta": round(total1 - total0, 3),
                        "encodes": enc1 - enc0,
                        "ms_per_encode": round((total1 - total0) / max(1, enc1 - enc0), 4)}

    out = {
        "tag": args.tag, "arm": args.arm, "presented": frames,
        "wall_ms_per_presented": round(args.seconds * 1e3 / max(1, frames), 2),
        "presented_median_ms": med(intervals),
        "dpr": round(float(w.devicePixelRatioF()), 3),
        "physical_size": [int(x) for x in tab.physical_size()],
        "per_pass": deltas,
        "per_label": {k: {"total_ms": round(v[0], 2), "calls": v[1],
                          "ms_per_presented": round(v[0] / max(1, frames), 3),
                          "calls_per_presented": round(v[1] / max(1, frames), 2)}
                      for k, v in sorted(wft.REC.items())},
        "brackets": (lambda rows: None if not rows else {
            "frames": len(rows),
            "frame_ms_mean": round(sum(x[0] for x in rows) / len(rows), 3),
            "submit_ms_mean": round(sum(x[1] for x in rows) / len(rows), 3),
            "pipeline_ms_mean": round(sum(x[2] for x in rows) / len(rows), 3),
            "python_other_mean": round(sum(x[0] - x[1] - x[2] for x in rows) / len(rows), 3),
        })(wft.EV.get("arp_frames") or []),
        "gpu_state": wft.gpu_state(),
    }

    prof = prof_state["prof"]
    if prof is not None:
        buf = io.StringIO()
        stats = pstats.Stats(prof, stream=buf)
        stats.sort_stats("tottime")
        stats.print_stats(args.profile_top)
        buf.write("\n=== by cumulative ===\n")
        stats.sort_stats("cumulative")
        stats.print_stats(args.profile_top)
        txt = buf.getvalue()
        out["profile_calls"] = stats.total_calls
        out["profile_frames"] = max(0, min(args.profile_to, prof_state["n"])
                                    - max(0, args.profile_from) + 1)
        path_txt = os.path.join(wft.OUT, "arp_cpu_%s.profile.txt" % args.tag)
        with open(path_txt, "w", encoding="ascii", errors="backslashreplace") as fh:
            fh.write(txt)
        print("profile written:", path_txt)

    path = os.path.join(wft.OUT, "arp_cpu_%s.json" % args.tag)
    with open(path, "w", encoding="ascii", errors="backslashreplace") as fh:
        json.dump(out, fh, indent=1, default=str)
    print("record written:", path)
    print(json.dumps({k: out[k] for k in ("presented", "wall_ms_per_presented",
                                          "presented_median_ms", "per_pass", "brackets")},
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
