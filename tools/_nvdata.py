"""Scratch: compare the stored voxel axis with the mesh normal it came from.

    python tools/_nvdata.py [asset] [node]

CPU only, no device. For every voxel of every voxel representation of a node it
finds the nearest mesh vertex of the same node's mesh representation and reports
how the two directions agree -- raw, as an unsigned axis, and after the viewer's
turn toward the eye.

Round 3 repair (reviewer1 R3): this probe reads the *current* v4 API, not a retired
layout, so the rename pass had to move its attribute reads with the dataclass. The
field is ``RepresentationId.representation_index``; leaving the old name here made
the file raise ``AttributeError`` instead of measuring anything, which is how a
wrong conclusion gets recorded as a number.

"""

from __future__ import annotations

import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from atreeviewer.core.resource import AtreeResource  # noqa: E402


def unit(v):
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-12)


def nearest(src, dst):
    """Nearest dst row index for each src row, chunked to keep memory sane."""
    out = []
    chunk = max(1, int(2_000_000 // max(1, dst.shape[0])))
    for start in range(0, src.shape[0], chunk):
        d = ((src[start:start + chunk, None, :] - dst[None, :, :]) ** 2).sum(axis=2)
        out.append(d.argmin(axis=1))
    return np.concatenate(out, axis=0)


def report(name, dots):
    dots = np.asarray(dots, np.float64)
    print("   %-22s mean=%+.3f  mean|.|=%.3f  >0.9 %.3f  <-0.9 %.3f  |.|<0.5 %.3f" % (
        name, float(dots.mean()), float(np.abs(dots).mean()),
        float((dots > 0.9).mean()), float((dots < -0.9).mean()),
        float((np.abs(dots) < 0.5).mean())))


def main() -> int:
    asset = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        _ROOT, "assets", "yoshino_cherry_01", "Tree_Yoshino_Cherry_01_A.atree"
    )
    res = AtreeResource.load(asset)
    node = int(sys.argv[2]) if len(sys.argv) > 2 else -1
    if node < 0:
        for n in range(res.node_count()):
            kinds = {r.kind for r in res.representations(int(n))}
            if "mesh" in kinds and "voxel" in kinds:
                node = int(n)
                break
    reps = res.representations(node)
    mesh = [r for r in reps if r.kind == "mesh"][0]
    voxels = [r for r in reps if r.kind == "voxel"]
    # A representation is named by its table row (model.py RepresentationId), and
    # ``AtreeResource.geometry`` takes exactly that row (resource.py:495), so every
    # read below goes through ``representation_index``.
    print("asset", os.path.basename(asset), "node", node,
          "mesh representation", mesh.representation_index)
    mgeo = res.geometry(int(mesh.representation_index))
    mpos = np.asarray(mgeo.positions, np.float64)
    mnrm = unit(np.asarray(mgeo.normals, np.float64))
    print("  mesh verts", mpos.shape, "normals", mnrm.shape)
    # A representative view direction for the turn-toward-the-eye rule: the
    # camera direction the A/B tool frames the node with.
    view = unit(np.array([[0.65, 0.45, 0.62]]))[0]
    for rep in voxels:
        vgeo = res.geometry(int(rep.representation_index))
        vpos = np.asarray(vgeo.positions, np.float64)
        vnrm = unit(np.asarray(vgeo.normals, np.float64))
        aniso = np.asarray(vgeo.colors, np.float64)[:, 3] if vgeo.colors is not None else None
        idx = nearest(vpos, mpos)
        pair = np.einsum("ij,ij->i", vnrm, mnrm[idx])
        print(" voxel representation %d  lod %.5f  voxels %d" % (
            rep.representation_index, float(vgeo.voxel_size), vpos.shape[0]))
        report("stored dot", pair)
        report("stored abs dot", np.abs(pair))
        turned = np.where(np.einsum("ij,j->i", vnrm, view) > 0, -pair, pair)
        report("turned toward eye", turned)
        if aniso is not None:
            strong = aniso > 0.5
            print("   anisotropy mean=%.3f  strong share=%.3f" % (
                float(aniso.mean()), float(strong.mean())))
            if strong.any():
                report("dot where aniso>0.5", pair[strong])
            if (~strong).any():
                report("dot where aniso<=0.5", pair[~strong])
    asset_bytes = []
    wanted = {int(r.representation_index) for r in reps if r.kind == "voxel"}
    for rep_index in sorted(wanted):
        colors = res.geometry(rep_index).colors
        if colors is not None:
            asset_bytes.append(np.asarray(colors, np.float32)[:, 3])
    if asset_bytes:
        allb = np.concatenate(asset_bytes)
        print("  every voxel of this node's voxel representations: n=%d mean=%.3f" % (
            allb.size, float(allb.mean())))
        for cut in (0.10, 0.25, 0.50, 0.75, 0.85):
            print("   below %.2f %.3f   above %.2f %.3f" % (
                cut, float((allb < cut).mean()), cut, float((allb > cut).mean())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
