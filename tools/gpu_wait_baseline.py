"""One command for the honest GPU millisecond of a loaded tree frame.

The problem this tool exists for (CONTRACT.md section 9.5's timing lane, ruling 10.104): a
frame reply used to carry one field called ``gpu_ms``, and it was the wall clock of
``ViewerRenderer.render`` -- building the command encoder and handing it to the queue.  On the
shipped tier D tree at 1280x720 that number reads a few milliseconds while the device is still
chewing on the frame; the field has been renamed to ``cpu_ms`` and the device side reading is
``gpu_wait_ms``, which the render layer gets by ending the frame's own encoder with a four byte
buffer copy and blocking on mapping it (``atreeviewer/render/gpu_time.py``).

So this tool asks one question and prints the answer per frame::

    py -3.11 tools/gpu_wait_baseline.py --asset assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree \
        --arm mesh --size 1280x720

``--arm`` picks the representation every drawn node uses: ``mesh`` is the leaf's triangle mesh
(the shipped bake carries one per leaf: 146 of tier D's 296 nodes), ``voxel0`` is the finest
level of each node's voxel ladder (every node has one, 296 rows, 19 432 136 vertices resident
against the mesh arm's 6 503 891).  A node that has nothing of the asked kind keeps the row the
loader picked for it, which is what the viewer itself draws.

The ceiling is the project's stated frame budget: a tree frame should retire inside 5 ms on the
GPU.  :data:`CEILING_MS` is the default and ``--ceiling`` names another; the run grades the
median of the warm frames, because the cold one pays the first upload of every geometry (a warm
mesh frame is 4 ms and the frame after an arm switch is a second), and a number that depends on
what happened before it cannot gate anything -- the same reasoning
``tools/visual_acceptance.py`` gives for rendering twice and grading the second.

Exit codes: ``0`` the median is at or under the ceiling, ``1`` it is over, ``2`` the arguments
cannot be honoured (no such asset, no such size, an arm the asset does not carry), ``3`` no wgpu
device or a renderer that will not wait (``ATREEVIEWER_GPU_WAIT=0``), ``4`` a frame came back
without a GPU number at all.  A missing number is never read as a fast frame: that is contract
9.5, and it is the whole reason the tool exists.

``--json`` writes the same numbers as a record, with the adapter that produced them, and
``--png`` saves the last graded frame so a person can open the picture and confirm that what was
timed is a tree.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys

#: The frame budget this tool grades against, in device milliseconds.
CEILING_MS = 5.0
#: Warm frames rendered after the first.  Five is what makes the median a reading rather than a
#: single sample: this machine shows +-15 per cent between consecutive warm frames of one arm.
DEFAULT_FRAMES = 5
#: The size the acceptance question is asked at, and the size the contract's 5 ms budget names.
DEFAULT_SIZE = "1280x720"
#: The shipped bake, by the name ``tools/visual_acceptance.py`` also resolves.
DEFAULT_ASSET_NAME = "Tree_Yoshino_Cherry_01_D.atree"
ARMS = ("mesh", "voxel0")

EXIT_OK = 0
EXIT_OVER = 1
EXIT_USAGE = 2
EXIT_ENVIRONMENT = 3
EXIT_NO_NUMBER = 4

#: The package root, so the tool runs from any working directory (same bootstrap as
#: ``tools/visual_acceptance.py``, which is the file a reader of this one already knows).
HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def parse_size(text: str):
    # type: (str) -> tuple
    """``1280x720`` as ``(1280, 720)``, or ``None`` when it is not a size."""
    match = re.match(r"^\s*(\d{1,5})\s*[xX*]\s*(\d{1,5})\s*$", str(text or ""))
    if not match:
        return None
    width = int(match.group(1))
    height = int(match.group(2))
    if not (1 <= width <= 8192 and 1 <= height <= 8192):
        return None
    return (width, height)


def resolve_asset(explicit: str):
    # type: (str) -> str
    """The ``.atree`` to load: ``--asset``, then the harness's shipped asset directory.

    No absolute path is written into this file.  ``tests/harness.py`` is the owner of the
    question "where are the reference assets", and its answer honours ``ATREEVIEWER_ASSETS`` and
    walks up from the repository root, which is how a worktree finds the same bake the main
    checkout has.
    """
    if explicit:
        return os.path.abspath(explicit)
    candidates = []
    override = os.environ.get("ATREEVIEWER_ASSETS")
    if override:
        candidates.append(os.path.join(override, DEFAULT_ASSET_NAME))
    current = REPO_ROOT
    for _ in range(6):
        candidates.append(os.path.join(current, "assets", "yoshino_cherry_01",
                                       DEFAULT_ASSET_NAME))
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return ""


def set_arm(session, arm: str) -> dict:
    # type: (object, str) -> dict
    """Point every drawn node at one arm of its representation ladder.

    Returns the census the run reports: how many nodes moved to the arm, how many kept the
    loader's row because the arm has nothing for them, and what the draw set is after the
    switch.  ``choose`` is the controller's documented door for this and it is the only one:
    the alternative (reaching into the pick table) would bypass the notify the UI listens for.
    """
    moved = 0
    kept = 0
    for node in session.drawn_nodes():
        rows = session.representations(node)
        if arm == "mesh":
            match = [row for row in rows if row.get("kind") == "mesh"]
            if not match:
                kept += 1
                continue
            session.choose(node, "mesh")
        else:
            voxels = [row for row in rows if row.get("kind") == "voxel"]
            if not voxels:
                kept += 1
                continue
            finest = min(voxels, key=lambda row: float(row.get("lod_error") or 0.0))
            session.choose(node, int(finest["index"]))
        moved += 1
    return {"nodes": moved, "kept": kept, "items": len(session.render_items())}


def frame_lines(session, width: int, height: int, frames: int):
    # type: (object, int, int, int) -> list
    """Render ``frames`` frames and return one dict of clocks per frame, cold one first."""
    replies = []
    for index in range(frames):
        reply = session.render(width, height)
        replies.append({
            "frame": index,
            "gpu_wait_ms": reply.get("gpu_wait_ms"),
            "cpu_ms": reply.get("cpu_ms"),
            "submit_ms": reply.get("submit_ms"),
            "readback_ms": reply.get("readback_ms"),
            "ms": reply.get("ms"),
            "items": reply.get("items"),
        })
    return replies


def main(argv=None) -> int:
    # type: (list) -> int
    parser = argparse.ArgumentParser(
        prog="gpu_wait_baseline",
        description="Print the honest GPU completion milliseconds of a loaded tree frame.")
    parser.add_argument("--asset", default="", help="path to a .atree file")
    parser.add_argument("--arm", default="mesh", choices=ARMS,
                        help="which representation every drawn node uses (default mesh)")
    parser.add_argument("--size", default=DEFAULT_SIZE, help="frame size, e.g. 1280x720")
    parser.add_argument("--frames", type=int, default=DEFAULT_FRAMES,
                        help="warm frames to grade after the cold one (default %d)"
                             % DEFAULT_FRAMES)
    parser.add_argument("--ceiling", type=float, default=CEILING_MS,
                        help="device millisecond budget the median is graded against (default %.1f)"
                             % CEILING_MS)
    parser.add_argument("--png", default="", help="write the last frame here as a PNG")
    parser.add_argument("--json", default="", help="write the run record here as JSON")
    args = parser.parse_args(argv)

    size = parse_size(args.size)
    if size is None:
        print("usage error: --size %r is not WxH within 1..8192" % args.size)
        return EXIT_USAGE
    if args.frames < 1:
        print("usage error: --frames has to be at least 1")
        return EXIT_USAGE
    path = resolve_asset(args.asset)
    if not path or not os.path.isfile(path):
        print("usage error: no .atree to load (pass --asset, or set ATREEVIEWER_ASSETS); "
              "looked for %s" % DEFAULT_ASSET_NAME)
        return EXIT_USAGE
    if str(os.environ.get("ATREEVIEWER_GPU_WAIT", "1")).strip().lower() in (
            "0", "off", "no", "false", ""):
        print("environment: ATREEVIEWER_GPU_WAIT is off, so no frame is waited on and this tool "
              "has nothing to measure")
        return EXIT_ENVIRONMENT

    from atreeviewer.cli.controller import HeadlessController
    from atreeviewer.cli.protocol import CommandError
    from atreeviewer.render import device as device_module

    try:
        _adapter, _dev, _queue = device_module.get_device()
    except Exception as exc:
        print("environment: no wgpu device (%s)" % " ".join(str(exc).split())[:160])
        return EXIT_ENVIRONMENT

    session = HeadlessController()
    try:
        try:
            session.load(path)
        except CommandError as exc:
            print("usage error: the asset would not load: %s" % " ".join(str(exc).split())[:200])
            return EXIT_USAGE
        session.draw_all()
        census = set_arm(session, args.arm)
        if not census["nodes"]:
            print("environment: the loaded asset has no drawn node carrying the %r arm" % args.arm)
            return EXIT_ENVIRONMENT
        width, height = size
        replies = frame_lines(session, width, height, args.frames + 1)
        cold = replies[0]
        warm = replies[1:] or replies
        waits = [row["gpu_wait_ms"] for row in warm if row["gpu_wait_ms"] is not None]
        if not waits:
            print("frame: the renderer answered no GPU number at all, so nothing was measured "
                  "(probe: %s)" % str(session.stats()["metrics"].get("gpu_wait_probe"))[:160])
            return EXIT_NO_NUMBER
        median = statistics.median(waits)
        adapter = str(session.stats()["metrics"].get("adapter") or "")
        print("asset %s" % path.replace("\\", "/"))
        print("arm %s nodes %d kept %d items %d size %dx%d adapter %s"
              % (args.arm, census["nodes"], census["kept"], census["items"], width, height,
                 adapter or "unknown"))
        print("ceiling %.3f ms on the median of %d warm frames" % (args.ceiling, len(waits)))
        for row in replies:
            wait = row["gpu_wait_ms"]
            print("frame %-2d gpu_wait_ms %-9s cpu_ms %-9s submit_ms %-9s ms %-9s %s"
                  % (row["frame"], "none" if wait is None else "%.3f" % wait,
                     "none" if row["cpu_ms"] is None else "%.3f" % row["cpu_ms"],
                     "%.3f" % row["submit_ms"], "%.3f" % row["ms"],
                     "cold" if row is cold else "warm"))
        verdict = "PASS" if median <= args.ceiling else "OVER"
        print("median gpu_wait_ms %.3f against %.3f -> %s (%d of %d warm frames under)"
              % (median, args.ceiling, verdict,
                 sum(1 for value in waits if value <= args.ceiling), len(waits)))
        if args.png:
            reply = session.render(width, height, png_path=args.png)
            print("png %s (%s)" % (args.png.replace("\\", "/"),
                                   "gpu_wait_ms %.3f" % reply["gpu_wait_ms"]
                                   if reply.get("gpu_wait_ms") is not None else "no number"))
        if args.json:
            record = {"asset": path.replace("\\", "/"), "arm": args.arm,
                      "size": [width, height], "ceiling_ms": args.ceiling,
                      "adapter": adapter, "median_gpu_wait_ms": round(median, 3),
                      "verdict": verdict, "cold": cold, "warm": warm,
                      "metrics": {key: value for key, value in
                                  session.stats()["metrics"].items()
                                  if "gpu" in key or "wait" in key or key in
                                  ("adapter", "frames", "last_frame_ms", "last_submit_ms")}}
            with open(args.json, "w", encoding="ascii") as handle:
                json.dump(record, handle, indent=2, sort_keys=True)
            print("json %s" % args.json.replace("\\", "/"))
        return EXIT_OK if median <= args.ceiling else EXIT_OVER
    finally:
        dispose = getattr(session, "dispose", None)
        if callable(dispose):
            dispose()


if __name__ == "__main__":
    sys.exit(main())
