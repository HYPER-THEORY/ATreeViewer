"""Dump the DFAO box table and the three AO lane pictures for the D bake.

Same scene recipe as tools/_arp_probe.py, including its asset fallback: the shipped
bake when the checkout has it, the ``bake_evidence_kwargs("D")`` replica when it does
not.  Rebuilds the ARP frame context through ``renderer._arp_context`` and reads back
what the AO stage produced.  ``ARP_OUT`` moves the pictures.
"""
from __future__ import annotations
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import wgpu
from atreeviewer.cli import controller as C
from _arp_probe import resolve_asset

ASSET, ASSET_KIND = resolve_asset()
OUT = os.environ.get("ARP_OUT") or os.path.join(ROOT, "cache", "arp")
W = H = 400


def run(session, line):
    rows = session.run_line(line)
    bad = [(r[4] or r[1]) for r in rows if not r[0]]
    if bad:
        return None, str(bad[0])[:200]
    return (rows[0][2] if rows else {}), None


def read_texture(device, texture, width, height, fmt):
    bytes_per = {"rgba16float": 8, "rgba8unorm": 4}[fmt]
    pitch = ((width * bytes_per) + 255) // 256 * 256
    buf = device.create_buffer(
        size=pitch * height,
        usage=wgpu.BufferUsage.MAP_READ | wgpu.BufferUsage.COPY_DST)
    enc = device.create_command_encoder()
    enc.copy_texture_to_buffer(
        {"texture": texture, "mip_level": 0, "origin": (0, 0, 0)},
        {"buffer": buf, "bytes_per_row": pitch, "rows_per_image": height},
        (width, height, 1))
    device.queue.submit([enc.finish()])
    buf.map_sync(wgpu.MapMode.READ)
    data = np.frombuffer(buf.read_mapped(), dtype=np.uint8).copy()
    buf.unmap()
    buf.destroy()
    arr = data.reshape(height, pitch // bytes_per, bytes_per)[:, :width, :]
    if fmt == "rgba16float":
        return arr.view(np.float16).astype(np.float32)
    return arr.astype(np.float32) / 255.0


def save(name, scalar):
    from PIL import Image
    q = np.clip(np.asarray(scalar) * 255.0, 0, 255).astype(np.uint8)
    Image.fromarray(q, mode="L").save(os.path.join(OUT, name))
    print("   wrote %s min %.4f max %.4f mean %.4f black_frac %.4f under_0.9 %.4f under_0.98 %.4f"
          % (name, float(np.min(scalar)), float(np.max(scalar)),
             float(np.mean(scalar)), float(np.mean(np.asarray(scalar) < 0.02)),
             float(np.mean(np.asarray(scalar) < 0.9)),
             float(np.mean(np.asarray(scalar) < 0.98))))


def main():
    session = C.HeadlessController()
    _r, err = run(session, "load %s" % ASSET)
    if err:
        print("LOAD FAIL", err)
        return
    nodes = (run(session, "nodes 400")[0] or {}).get("items") or []
    leaves = [int(n["node"]) for n in nodes if n.get("instance") is not None]
    run(session, "node draw none")
    for chunk in range(0, len(leaves), 40):
        run(session, "node draw " + " ".join(str(n) for n in leaves[chunk:chunk + 40]))
    for node in leaves:
        run(session, "select %d" % node)
        run(session, "pick mesh")
    run(session, "camera fit")
    for _ in range(int(os.environ.get("ARP_ZOOM", "6"))):
        run(session, "camera zoom 1")
    run(session, "arp enable on")
    extra = [x for x in (os.environ.get("ARP_EXTRA") or "").split(";") if x.strip()]
    for line in ["arp shadow.enable off", "arp taa.enable off",
                 "arp ground.enable on", "arp gtao.enable on",
                 "arp contact.enable on", "arp dfao.enable on"] + extra:
        _r, e = run(session, line)
        if e:
            print("refused", line, e)
    run(session, "render %d %d %s" % (W, H, os.path.join(OUT, "lane_scene.png")))
    renderer = session.renderer
    pipeline = getattr(renderer, "_arp", None)
    if pipeline is None:
        print("no arp pipeline")
        return
    ao = getattr(pipeline.stage("gtao"), "inner", None)
    state = renderer._arp_state or {}
    ctx = renderer._arp_context(None, W, H)
    radius = float(getattr(ctx, "scene_radius", 1.0) or 1.0)
    print("scene_radius", radius)
    print("scene_aabb", np.asarray(ctx.scene_aabb, np.float32).reshape(-1))
    from atreeviewer.render.advrender import ao as AO
    boxes, census, _owners = AO._box_records(ctx.draws)
    print("box count:", len(boxes))
    print("census:", census)
    lo = np.array([b[0] for b in boxes], np.float32)
    hi = np.array([b[1] for b in boxes], np.float32)
    size = hi - lo
    print("union lo", np.round(np.min(lo, 0), 3), "hi", np.round(np.max(hi, 0), 3))
    print("box size median", np.round(np.median(size, 0), 4),
          "min", np.round(np.min(size, 0), 4), "max", np.round(np.max(size, 0), 4))
    ground_y = float(np.min(lo, 0)[1]) + float(state.get("ground.offset", 0.002)) * radius
    print("ground y approx", ground_y, "radius", radius)
    print("boxes with min.y <= ground:", int(np.sum(lo[:, 1] <= ground_y)))
    print("boxes with min.y within 5pct of ground:",
          int(np.sum(lo[:, 1] <= ground_y + 0.05 * radius)))
    order = np.argsort(lo[:, 1])
    for i in order[:6]:
        print("  box %d lo %s hi %s size %s" % (int(i), np.round(lo[i], 3),
                                                np.round(hi[i], 3), np.round(size[i], 3)))
    dev = renderer._device
    for lane in ("gtao", "dfao", "contact"):
        entry = getattr(ao, "_targets", {}).get(lane)
        if entry is None:
            print("   lane %s absent" % lane)
            continue
        arr = read_texture(dev, entry["texture"], W, H, "rgba16float")
        save("%slane_%s.png" % (os.environ.get("ARP_TAG", ""), lane), arr[:, :, 0])
    field = None
    if False:
        pass
    try:
        renderer.dispose()
    except Exception:
        pass


if __name__ == "__main__":
    main()
