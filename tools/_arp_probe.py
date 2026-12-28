"""Reproduce the owner's ARP arms on the Yoshino Cherry D bake.

Scene recipe: every leaf instance is drawn, the camera is fitted and zoomed six
clicks, the ground plane is on for the arms that show it, and one fresh session
runs each arm.  Writes one PNG per arm plus a machine readable row per arm in
``cache/arp/arms_<names>.json``.

The asset is ``Tree_Yoshino_Cherry_01_D.atree`` from ``_deps.assets_dir()``, which
is gitignored and therefore not present in every checkout.  When it is missing this
script falls back to ``tests.fixtures.synth_assets.write_bake_asset`` with
``bake_evidence_kwargs("D")`` -- the instance count, archetype ladders and LOD error
runs measured off the shipped bytes -- so the arms stay runnable on a machine that
lost the bake.  The replica is 146 cube instances, not branch meshes, and every line
it produces says which of the two is in play.  ``ARP_ASSET`` overrides both.
"""
from __future__ import annotations
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from atreeviewer.cli import controller as C
from atreeviewer import _deps

OUT = os.environ.get("ARP_OUT") or os.path.join(ROOT, "cache", "arp")
W = H = 700


def resolve_asset():
    # type: () -> tuple
    """``(path, kind)`` for the asset the arms will load, building a replica if needed."""
    shipped = os.path.join(str(_deps.assets_dir()), "Tree_Yoshino_Cherry_01_D.atree")
    pick = os.environ.get("ARP_ASSET") or shipped
    if os.path.isfile(pick):
        return pick, ("shipped" if pick == shipped else "custom")
    from tests.fixtures import synth_assets as synth
    copy = os.path.join(ROOT, "cache", "arp", "replica_D.atree")
    if not os.path.isfile(copy):
        os.makedirs(OUT, exist_ok=True)
        synth.write_bake_asset(copy, compress=False, **synth.bake_evidence_kwargs("D"))
    return copy, "replica_D"


ASSET, ASSET_KIND = resolve_asset()

OFF = ["arp shadow.enable off", "arp gtao.enable off", "arp contact.enable off",
       "arp dfao.enable off", "arp taa.enable off"]

ARMS = {
    "default": [],
    "bare": OFF + ["arp ground.enable on"],
    "lit": OFF + ["arp ground.enable on", "arp light.intensity 3",
                  "arp light.ambient_intensity 1.5"],
    "shadow": OFF + ["arp ground.enable on", "arp shadow.enable on"],
    "ao": OFF + ["arp ground.enable on", "arp gtao.enable on",
                 "arp contact.enable on", "arp dfao.enable on"],
    # one AO lane at a time, so the black rectangles can be attributed
    "gtao_only": OFF + ["arp ground.enable on", "arp gtao.enable on"],
    "contact_only": OFF + ["arp ground.enable on", "arp contact.enable on"],
    "dfao_only": OFF + ["arp ground.enable on", "arp dfao.enable on"],
    "ao_noground": OFF + ["arp gtao.enable on", "arp contact.enable on",
                          "arp dfao.enable on"],
    # tone chain alone: same lit frame, one operator each
    "tone_reinhard": OFF + ["arp ground.enable on", "arp tone.operator reinhard"],
    "tone_filmic": OFF + ["arp ground.enable on", "arp tone.operator filmic"],
}


def run(session, line):
    rows = session.run_line(line)
    bad = [(r[4] or r[1]) for r in rows if not r[0]]
    if bad:
        return None, str(bad[0])[:200]
    return (rows[0][2] if rows else {}), None


def build(arm, lines):
    session = C.HeadlessController()
    reply, err = run(session, "load %s" % ASSET)
    if err:
        print("LOAD FAIL", err)
        return None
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
    for line in lines:
        _r, e = run(session, line)
        if e:
            print("  refused %s -> %s" % (line, e))
    reply, err = run(session, "render %d %d %s" % (W, H, os.path.join(OUT, "%s.png" % arm)))
    px = (reply or {}).get("pixels") or {}
    hist = px.get("foreground_histogram") or {}
    row = {
        "arm": arm,
        "asset": ASSET_KIND,
        "leaves": len(leaves),
        "err": err,
        "png": (reply or {}).get("png"),
        "coverage": px.get("coverage"),
        "mean_rgb": px.get("mean_rgb"),
        "levels": px.get("foreground_levels"),
        "black_px": hist.get("0_0_0"),
        "hist": hist,
        # The retired "gpu_ms" reply key was a wall clock. gpu_wait_ms is the
        # device-side completion wait, and is None when nobody asked for one.
        "gpu_wait_ms": (reply or {}).get("gpu_wait_ms"),
    }
    notes = (run(session, "stats")[0] or {})
    lane = notes.get("arp_notes") or notes.get("arp") or {}
    row["notes"] = str(lane)[:600]
    print("ARM %-12s cov %-7s mean %-14s levels %-4s black %-7s gpu_wait %-7s err %s" % (
        arm, row["coverage"], row["mean_rgb"], row["levels"], row["black_px"],
        row["gpu_wait_ms"], row["err"]))
    print("   hist: %s" % json.dumps(hist)[:300])
    print("   notes: %s" % row["notes"])
    renderer = getattr(session, "renderer", None)
    if renderer is not None:
        try:
            fn = getattr(renderer, "fidelity_notes", None)
            if fn is not None:
                print("   fidelity arp: %s" % str(fn().get("arp"))[:500])
        except Exception as exc:
            print("   fidelity failed: %s" % exc)
        try:
            renderer.dispose()
        except Exception:
            pass
    return row


def main():
    os.makedirs(OUT, exist_ok=True)
    print("ASSET %s [%s]" % (ASSET, ASSET_KIND))
    want = sys.argv[1:] or list(ARMS)
    rows = []
    for arm in want:
        row = build(arm, ARMS[arm])
        if row:
            rows.append(row)
    with open(os.path.join(OUT, "arms_%s.json" % ("_".join(want) or "all")), "w",
             encoding="ascii") as fh:
        json.dump(rows, fh, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
