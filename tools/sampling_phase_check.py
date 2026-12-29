"""The sampling-phase pairs, on pictures: fresh vs reopened vs re-applied vs run position.

One unchanged ARP state, one camera, one scene, rendered several ways; every way ends in
one grab that pumps to convergence through ``read_pixels``. The arms differ in exactly one
thing: where the accumulation the grab resolves was allowed to open in the temporal
sampling sequences -- the TAA Halton jitter and the GTAO/DFAO rotation index the camera
block carries as ``jitter.z``.

The defect this measures: ``ids.temporal_sampling`` used to take both sequences from the
renderer's global, never-reset frame counter, so a fresh entry opened them at index 0 and
every other entry opened mid-sequence. Three independent measurements corroborated it:
dev1's re-apply delta (300,314 bytes / 105,596 texels between two shots of one identical
state), dev7's reopen canary (``test_the_reopened_frame_moves_no_more_than_an_untouched_one_does``,
10.4978% against untouched 10.2023/10.0642, bound 10.3403), dev2's run-position pair
(11.31%); ``ids.py``'s own docstring had measured the shear at 17.6% of texels and the
AO-rotation remainder at 4.9%. The fix is the pipeline's per-accumulation sampling clock:
every accumulation opens at the sequence's first term.

Arms (all TAA on unless ``--frozen-jitter`` says otherwise):

``fresh``
    A renderer's first accumulation: k bare renders, then the grab.
``reopen``
    j bare renders, the ARP pipeline disposed and rebuilt (the close-tab/reopen route at
    renderer level: ``_dispose_arp`` releases the pipeline, the next frame rebuilds it),
    k bare renders, then the grab.
``reapply``
    j bare renders, the ARP state re-applied changed and then restored (the panel's
    ``apply`` route: each re-apply hands the renderer a new state dict), k bare renders,
    then the grab.
``runpos_a`` / ``runpos_b``
    j_a (resp. j_b, a different length, so a different global frame count) bare renders,
    a camera jump away and back, k bare renders, then the grab.
``frozen``
    The fresh arm at ``taa.jitter 0``: the identity control. A fresh entry's sequence is
    at index 0 on both sides of the fix, so this arm must stay byte-identical across it.

``--tag NAME`` prefixes every output file so two processes can be compared; two fresh
processes at the same frame path must be byte-identical (the determinism control). The
identities become an exit code only under ``--expect-equal``: fresh == reopen ==
reapply == runpos_a == runpos_b. Without it the tool only reports, so the same script
measures the tree before the fix and after it.

Scene and state follow ``tests/test_advrender_determinism.py``'s driver (three
interpenetrating cubes on the tinted two-row table) so the numbers here and the suite's
numbers describe the same formation. Runs against a live wgpu device; the tier D asset is
not needed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.render import _fake, camera_util, device as device_util  # noqa: E402
from atreeviewer.render import offscreen  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402

WIDTH, HEIGHT = 480, 300
WARM_FRAMES = 3
RUN_FRAMES = 6


def _scene():
    ident = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
    cube = _fake.cube_geometry(representation_index=11, half=0.7)
    materials = _fake.material_table(count=2, color=(0.85, 0.55, 0.35, 1.0))
    aspect = float(WIDTH) / float(HEIGHT)
    camera = camera_util.fit_view(cube.bounds, aspect)[:3]
    return cube, materials, ident, camera


def _renderer(device, cube, materials, ident, camera):
    """The three-cube formation the determinism suite drives, with its camera."""
    from atreeviewer.render.geometry import RenderItem

    renderer = offscreen.make_renderer(WIDTH, HEIGHT, device=device)
    renderer.set_materials(materials)
    items = []
    for index, offset in enumerate((-0.45, 0.0, 0.45)):
        transform = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        transform[0][3] = offset
        transform[1][3] = offset * 0.6
        transform[2][3] = -abs(offset) * 0.5
        items.append(RenderItem(
            geo=renderer.geometry_cache.upload(cube, transform),
            node=200 + index, representation_index=11))
    renderer.set_items(items)
    renderer.set_camera(*camera)
    return renderer


def _state(**over):
    state = arp_params.defaults()
    state["enable"] = True
    state["taa.enable"] = True
    state.update(over)
    return state


def _frames(renderer, count):
    """``count`` bare renders: no readback, so no convergence pump between them."""
    for _ in range(count):
        renderer.render()


def _grab(renderer):
    """One pumped readback: the frame the current accumulation resolves to."""
    renderer.render()
    return renderer.read_pixels(refresh=True)


def _arm_fresh(renderer):
    _frames(renderer, RUN_FRAMES)
    return _grab(renderer)


def _arm_reopen(renderer):
    _frames(renderer, WARM_FRAMES)
    renderer._dispose_arp()
    _frames(renderer, RUN_FRAMES)
    return _grab(renderer)


def _arm_reapply(renderer, state):
    # Each apply renders once: the pipeline's invalidation rules run per frame, so a
    # state that is replaced and replaced back between two renders never resets
    # anything, and the arm would measure nothing.
    _frames(renderer, WARM_FRAMES)
    changed = dict(state)
    changed["gtao.enable"] = False
    renderer.set_arp_params(changed)
    renderer.render()
    renderer.set_arp_params(state)
    renderer.render()
    _frames(renderer, RUN_FRAMES)
    return _grab(renderer)


def _arm_runpos(renderer, camera, warm):
    _frames(renderer, warm)
    eye = np.asarray(camera[2], np.float64)
    renderer.set_camera(*camera[:2],
                        (float(eye[0]) * 0.8, float(eye[1]) * 0.8,
                         float(eye[2]) * 0.8))
    renderer.render()
    renderer.set_camera(*camera)
    _frames(renderer, RUN_FRAMES)
    return _grab(renderer)


def _diff(a, b):
    if a.shape != b.shape:
        return {"texels": -1, "bytes": -1, "max": -1, "shape": "%s vs %s"
                % (list(a.shape), list(b.shape))}
    moved = np.any(a != b, axis=2)
    return {"texels": int(np.count_nonzero(moved)),
            "bytes": int(np.count_nonzero(a != b)),
            "max": int(np.abs(a.astype(np.int16) - b.astype(np.int16)).max())}


def _save(array, path):
    from PIL import Image
    Image.fromarray(array[:, :, :3]).save(path)
    np.save(path[:-4] + ".npy", array)
    return hashlib.sha256(array.tobytes()).hexdigest()[:16]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--png-dir", default="cache/lag/dev3c")
    parser.add_argument("--tag", default="", help="output file prefix, for two-process runs")
    parser.add_argument("--frozen-jitter", action="store_true",
                        help="run the frozen control instead of the five arms")
    parser.add_argument("--expect-equal", action="store_true",
                        help="exit 2 unless fresh == reopen == reapply == runpos_a == runpos_b")
    args = parser.parse_args(argv)

    _adapter, device, _queue = device_util.get_device()
    if device is None:
        print("no wgpu device: the sampling-phase pairs cannot render")
        return 1
    cube, materials, ident, camera = _scene()
    out = os.path.join(_ROOT, args.png_dir)
    os.makedirs(out, exist_ok=True)
    prefix = (args.tag + "_") if args.tag else ""

    hashes = {}
    if args.frozen_jitter:
        state = _state(**{"taa.jitter": 0.0})
        renderer = _renderer(device, cube, materials, ident, camera)
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        pixels = _arm_fresh(renderer)
        renderer.dispose()
        hashes["frozen"] = _save(pixels, os.path.join(out, prefix + "frozen.png"))
    else:
        state = _state()
        arms = {}
        for name, build in (
                ("fresh", lambda r: _arm_fresh(r)),
                ("reopen", lambda r: _arm_reopen(r)),
                ("reapply", lambda r: _arm_reapply(r, state)),
                ("runpos_a", lambda r: _arm_runpos(r, camera, WARM_FRAMES)),
                ("runpos_b", lambda r: _arm_runpos(r, camera, WARM_FRAMES + 4)),
        ):
            renderer = _renderer(device, cube, materials, ident, camera)
            renderer.set_arp_params(state)
            renderer.set_arp_enabled(True)
            arms[name] = build(renderer)
            renderer.dispose()
        for name, pixels in arms.items():
            hashes[name] = _save(pixels, os.path.join(out, prefix + name + ".png"))
        pairs = [("fresh", "reopen"), ("fresh", "reapply"), ("fresh", "runpos_a"),
                 ("fresh", "runpos_b"), ("runpos_a", "runpos_b")]
        report = {}
        equal = True
        for left, right in pairs:
            d = _diff(arms[left], arms[right])
            report["%s vs %s" % (left, right)] = d
            equal = equal and d["texels"] == 0
            print("%-9s vs %-9s  texels %7d   bytes %7d   max %4d   sha %s %s"
                  % (left, right, d["texels"], d["bytes"], d["max"],
                     hashes[left], hashes[right]))
    for name, digest in sorted(hashes.items()):
        print("sha %-9s %s   -> %s%s.png" % (name, digest, prefix, name))
    record = os.path.join(out, prefix + "record.json")
    with open(record, "w", encoding="utf-8") as handle:
        json.dump({"sha256_16": hashes, "diffs": report if not args.frozen_jitter else {},
                   "width": WIDTH, "height": HEIGHT,
                   "warm": WARM_FRAMES, "run": RUN_FRAMES}, handle, indent=1)
    print("record: %s" % record)
    if args.expect_equal:
        if not equal:
            print("the arms are not one picture; the sampling phase still depends on "
                  "how the session was entered")
            return 2
        print("all five arms are one picture")
    return 0


if __name__ == "__main__":
    sys.exit(main())
