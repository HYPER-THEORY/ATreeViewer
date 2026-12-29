#!/usr/bin/env python
"""Reproduce the ARP frame catalogue against a real asset, and make "I did not look" visible.

This is the tool the picture check was supposed to have all along.  A render change was
accepted on numbers -- ``coverage``, ``signature``, a frame mean -- and the numbers were true
about a picture nobody opened.  The rescued catalogue of the previous attempt shows what that
buys: eleven of its eighteen arms report ``coverage: 1.0`` while the PNG written beside the
report is a black rectangle over a black background, because ``pixels.coverage`` counts every
pixel that is not the shipped gradient, and an ARP frame that cleared to black is "not the
gradient" everywhere.  One look at the file says so; no arithmetic in the report did.

So this tool does two things and refuses a third.

* It drives the real headless session through ``atreeviewer.cli.controller`` and writes one
  PNG per named arm plus ``frames.json`` describing every arm, so anyone -- a person or an
  agent -- can re-run the picture instead of trusting a stat.
* It records, per arm, whether the frame was *opened*.  :data:`PNG_READ_FIELD` starts at
  ``false`` and only :meth:`mark_read` turns it on, which a caller has to ask for by arm id.
  A machine decode of the file is not that: the decode is reported separately in
  ``png_pixels`` and says what the bytes hold, never that a person saw them.
* It does not decide whether a frame is correct.  There is no threshold, no golden hash and no
  gate here: the exit code answers "did the catalogue complete", and the judgement about a
  picture is a string in the JSON that a reader writes after looking.  Making the exit code
  assert visual correctness is the mistake this file replaces.

Arms
----

The arm ids, kinds and numbering are kept from the rescued catalogue so a new run can be read
against it row by row: ``01_mesh_all``, ``01b_mesh_all_basecolor``, ``02_vox_hw``,
``03_vox_cmp``, ``04_mesh_arp``, ``05_vox_hw_arp``, ``06_vox_cmp_arp``,
``07_arp_off_<feature>_enable`` for each of shadow, gtao, contact, dfao and taa,
``09_single_leaf``, ``10_single_leaf_arp``, ``11_parent_subtree``, ``12_parent_subtree_arp``,
``13_arp_max_exposure`` and ``14_arp_bright_light``.  There is deliberately no ``08``: the
rescued run had none, and inventing an id to fill the hole would make the two catalogues
unreadable side by side.

Each arm starts from a **fresh controller session**.  A pick is sticky for the life of a session
(ruling 10.70 records it per node, outside the selection), so one shared session would make
``09_single_leaf`` inherit whatever representation ``01_mesh_all`` had chosen for that leaf, and
the arm id would stop naming a state.  A session costs about 0.13 s to load tier D against the
2-16 s the frame costs, and it is the only way ``--only 04`` means the same frame as a full run.

One naming note, because the rescued rows are ambiguous about it: ``07_arp_off_<feature>_enable``
is built here as the ARP master switch on, every other effect group off, and the named group on.
``arp_off`` lists the keys this arm set to false, so the row states its own construction instead
of relying on what the reader assumed the file name meant.

Timing
------

``ms`` is the CPU wall clock of the ``render`` verb -- encode, submit, pixel download and frame
statistics -- exactly as the rescued catalogue used it, and ``ms_kind`` says so in the file.
``gpu_ms`` is ``null`` in every arm, on purpose.  What is true: ``ViewerRenderer.render()``
returns CPU milliseconds ("``Draw the current scene and return CPU milliseconds``",
``renderer.py:2233``), and the CLI reply carries that number as ``cpu_ms`` -- the lane named
``gpu_ms`` until ``2e06f70`` retired it, splitting it from the device-side ``gpu_wait_ms``.
What is not true, and used to be written here: that wgpu-py has no timestamp query wrapper,
and that a ruling defines a ``gpu_ms`` lane holding the CPU number.  :mod:`render.gpu_time`
wraps both mechanisms -- ``CompletionSentinel`` for a completion wait and ``timestamp_probe``
for a real device timestamp.  Neither puts a span in this table: the sentinel waits on
completion rather than naming a duration, the timestamp lane needs a device asked for
``timestamp-query``, and the shared product device is asked only for
``device.PREFERRED_FEATURES``.  So copying a CPU number into a field named ``gpu_ms`` would
be the same category of error as calling a black frame fully covered: the lane stays blank
and :data:`GPU_MS_NOTE` says who has to fill it.

Usage
-----
::

    py -3.11 tools/repro_catalogue.py
    py -3.11 tools/repro_catalogue.py --quick
    py -3.11 tools/repro_catalogue.py --sizes 1280x720,640x360 --zoom 1
    py -3.11 tools/repro_catalogue.py --asset path/to/x.atree --out elsewhere
    py -3.11 tools/repro_catalogue.py --only 01_mesh_all,04_mesh_arp
    py -3.11 tools/repro_catalogue.py --mark-read 01_mesh_all,04_mesh_arp --seen-by dev2
    py -3.11 tools/repro_catalogue.py --mark-read all --seen-by dev2 \\
        --verdict 04_mesh_arp::tree geometry intact, unlit and no background

``--verdict`` is the only way a judgement enters the file, and it is a string: nothing in this
tool reads it back, and no exit code depends on it.

Exit codes: ``0`` the catalogue completed and both files were written -- arms that refused are
recorded with their refusal and still answer ``0``, because a frame that failed to draw is
evidence, not a broken tool.  ``2`` bad usage.  ``3`` the asset is not there.  ``4`` the render
layer or the device is unusable, so nothing could be framed.  ``5`` the catalogue did not
complete: a raised arm, the budget, or the JSON or a PNG missing at the end.

Nothing here is committed evidence: the default output lives under ``cache/``, which is
gitignored and which other runs rewrite and clean.  A frame worth keeping has to be moved out of
it (or written with ``--out``) before it is cited.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
for _entry in (REPO_ROOT, os.path.join(REPO_ROOT, "tests", "fixtures")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NO_ASSET = 3
EXIT_NO_RENDERER = 4
EXIT_INCOMPLETE = 5

#: The field whose whole job is to say whether anybody opened the picture.  Named here so the
#: tool, the manifest and the test suite all read the same spelling.
PNG_READ_FIELD = "png_read"
PNG_READ_NOTE = (
    "false means nobody opened this frame with an image reader; the tool decoded the PNG and "
    "that is not the same claim. Set it with --mark-read after looking."
)
#: The honest label for the blank GPU lane.  See the Timing section of the module docstring.
GPU_MS_NOTE = (
    "no GPU span for these arms: ViewerRenderer.render() returns CPU encode+submit "
    "milliseconds and the CLI reply names that number cpu_ms (the reply's gpu_ms lane was "
    "retired by 2e06f70), while the timestamp lane in render/gpu_time.py wants a device asked "
    "for timestamp-query, which the shared product device is not; this field stays null "
    "instead of restating a CPU number as GPU time"
)
#: ``ms`` is kept as the rescued key so the two catalogues line up, but a bare ``ms`` in a
#: report is exactly how a CPU number came to be read as a GPU one.
MS_KIND = "cpu wall clock of the render verb: encode, submit, pixel download, frame statistics"

DEFAULT_SIZE = (1280, 720)
QUICK_SIZE = (640, 360)
#: The default output root.  Under ``cache/`` because that is the tree this repository uses for
#: regenerable working output -- which is also why the tool prints that it is not durable.
DEFAULT_OUT = os.path.join(REPO_ROOT, "cache", "repro_catalogue")
CATALOGUE_NAME = "frames.json"
TIER = "D"
#: A whole catalogue is 18 frames of a real tree; the ARP arms alone reach 16 s each on the
#: measured machine.  The guard exists so a wedged driver leaves a readable manifest instead of
#: a silent process, and it is generous by design: this tool is not inside the self test budget.
DEFAULT_BUDGET_S = 1800.0

#: The ARP effect groups the ``07_arp_off_*`` arms isolate.  Declaration order is the rescued
#: run's order, which is the order the printed table and the JSON rows keep.
ARP_FEATURE_KEYS = ("shadow.enable", "gtao.enable", "contact.enable", "dfao.enable", "taa.enable")

#: The keys the rescued catalogue carried per arm.  ``arp_enabled`` is the one it does not get
#: back: it restated ``arp`` from the other side of the same switch, and the full table this
#: tool writes in ``arp_state`` answers the question it was pointing at.
RESCUE_KEYS = (
    "arm", "kind", "note", "png", "arp", "arp_off", "voxel_backend", "channel", "ok",
    "drawn_count", "nodes_without_row", "ms", "items", "vertices", "renderer_notes",
    "signature", "coverage", "covered_pixels", "foreground_levels", "top_row_rgb",
    "bottom_row_rgb", "background_top", "background_bottom", "max_background_deviation",
    "mean_rgb", "voxel_backend_reported", "camera", "error",
)

#: Fallback ceilings for the two arms that push a parameter to its declared top.  Read from
#: ``atreeviewer.render.advrender.params`` when that module is importable; these are only what
#: the run records when it is not, and ``*_value_source`` states which of the two was used.
ARP_CEILINGS = {
    "tone.exposure": 8.0,
    "light.intensity": 8.0,
    "light.ambient_intensity": 4.0,
}


class Arm(object):
    """One row of the catalogue: a state, a frame, and the commands that got there."""

    __slots__ = ("arm", "kind", "note", "scope", "channel", "voxel_backend", "arp",
                 "arp_feature", "arp_sets", "quick")

    def __init__(self, arm, kind, note, scope="all", channel="vertex_normal",
                 voxel_backend=None, arp=False, arp_feature=None, arp_sets=None,
                 quick=False):
        # type: (str, str, str, str, str, object, bool, object, object, bool) -> None
        self.arm = arm
        self.kind = kind
        self.note = note
        #: "all" = every node that stores geometry, "leaf" = one instanced leaf,
        #: "subtree" = one branch with everything under it.
        self.scope = scope
        self.channel = channel
        self.voxel_backend = voxel_backend
        self.arp = bool(arp)
        #: The single ARP effect group left on for an ``07_arp_off_*`` arm.
        self.arp_feature = arp_feature
        #: Explicit value sets, as ``(key, ceiling_key)`` pairs, for the 13/14 arms.
        self.arp_sets = arp_sets or {}
        self.quick = bool(quick)


def _arms():
    # type: () -> tuple
    """The arm table, in the rescued catalogue's numbering."""
    return (
        Arm("01_mesh_all", "mesh",
            "mesh-only, every node that stores geometry, shipped pipeline", quick=True),
        Arm("01b_mesh_all_basecolor", "mesh",
            "mesh-only, base_color channel, shipped pipeline", channel="base_color"),
        Arm("02_vox_hw", "voxel0",
            "voxel LOD0-only, hardware backend, shipped pipeline",
            voxel_backend="hardware", quick=True),
        Arm("03_vox_cmp", "voxel0",
            "voxel LOD0-only, compute backend, shipped pipeline", voxel_backend="compute"),
        Arm("04_mesh_arp", "mesh",
            "mesh-only with ARP enabled at its declared defaults", arp=True, quick=True),
        Arm("05_vox_hw_arp", "voxel0",
            "voxel LOD0 hardware with ARP enabled at its declared defaults",
            voxel_backend="hardware", arp=True, quick=True),
        Arm("06_vox_cmp_arp", "voxel0",
            "voxel LOD0 compute with ARP enabled at its declared defaults",
            voxel_backend="compute", arp=True),
    ) + tuple(
        Arm("07_arp_off_%s_enable" % key.split(".")[0], "voxel0",
            "voxel LOD0 hardware, ARP on with only %s enabled on an otherwise-off effect stack"
            % key, voxel_backend="hardware", arp=True, arp_feature=key,
            quick=(key == "shadow.enable"))
        for key in ARP_FEATURE_KEYS
    ) + (
        Arm("09_single_leaf", "default",
            "one instanced leaf node only, shipped pipeline", scope="leaf", quick=True),
        Arm("10_single_leaf_arp", "default",
            "one instanced leaf node only, ARP enabled", scope="leaf", arp=True),
        Arm("11_parent_subtree", "default",
            "one branch node and its subtree, shipped pipeline", scope="subtree"),
        Arm("12_parent_subtree_arp", "default",
            "one branch node and its subtree, ARP enabled", scope="subtree", arp=True),
        Arm("13_arp_max_exposure", "voxel0",
            "ARP on with tone.exposure pushed to the top of its declared range",
            voxel_backend="hardware", arp=True,
            arp_sets={"tone.exposure": "tone.exposure"}, quick=True),
        Arm("14_arp_bright_light", "voxel0",
            "ARP on with light.intensity and light.ambient_intensity at the top of their ranges",
            voxel_backend="hardware", arp=True,
            arp_sets={"light.intensity": "light.intensity",
                      "light.ambient_intensity": "light.ambient_intensity"}),
    )


ARMS = _arms()
ARM_IDS = tuple(row.arm for row in ARMS)
QUICK_ARM_IDS = tuple(row.arm for row in ARMS if row.quick)


# ---------------------------------------------------------------------------
# the session
# ---------------------------------------------------------------------------


class Refused(Exception):
    """A session command the tool needs and the product refused."""


class Session(object):
    """One headless controller, driven by command lines, with the refusals kept."""

    def __init__(self, asset):
        # type: (str) -> None
        from atreeviewer.cli import controller as controller_module
        self.controller = controller_module.HeadlessController()
        self.refusals = []  # type: list

    def send(self, line, allow_refusal=False):
        # type: (str, bool) -> dict
        """Run one command line and hand back its reply payload.

        ``allow_refusal`` is how an arm states an expectation the product is allowed to decline:
        a node with no mesh row refuses ``pick <node> mesh``, and counting those refusals *is*
        the ``nodes_without_row`` measurement.  Anything else that refuses raises, because a
        catalogue built on a command that never took effect would describe a state nobody set.
        """
        rows = self.controller.run_line(line)
        if not rows:
            raise Refused("'%s' answered nothing" % line)
        ok, _name, data, _seconds, error = rows[-1]
        if not ok:
            if allow_refusal:
                self.refusals.append("%s: %s" % (_name, error))
                return {}
            raise Refused("'%s' refused: %s" % (line, error))
        return data if isinstance(data, dict) else {}

    def camera(self):
        # type: () -> dict
        state = {}
        try:
            state = self.controller.camera_state()
        except Exception:
            state = {}
        keep = ("target", "distance", "near", "far", "yaw", "pitch")
        return dict((key, state.get(key)) for key in keep)

    def dispose(self):
        # type: () -> None
        try:
            self.controller.dispose()
        except Exception:
            pass


def pick_ceiling(key):
    # type: (str) -> tuple
    """The top of one ARP parameter's declared range, read from the owner table when possible."""
    try:
        from atreeviewer.render.advrender import params as arp_params
        for item in arp_params.ARP_PARAMS:
            if item.name == key:
                return (float(item.maximum), "atreeviewer.render.advrender.params.ARP_PARAMS")
    except Exception:
        pass
    return (float(ARP_CEILINGS[key]), "tools/repro_catalogue.py ARP_CEILINGS fallback constant")


def choose_nodes(items):
    # type: (list) -> tuple
    """The leaf and the branch this asset offers the single-node arms.

    A leaf is an item whose ``instance`` is not None -- the row an .atree instance owns -- and the
    branch is the smallest subtree that still reaches a leaf, which is the shape that separates
    "drew the node" from "drew the node and everything under it".  Both choices are the lowest
    matching node id, so the same asset gives the same arm on every machine.
    """
    children = dict((int(row["node"]), [int(c) for c in (row.get("children") or [])])
                    for row in items)
    leaves = sorted(int(row["node"]) for row in items if row.get("instance") is not None)
    leaf_set = set(leaves)

    def subtree(node, seen):
        out = [node]
        for child in children.get(node, ()):
            if child in seen:
                continue
            seen.add(child)
            out.extend(subtree(child, seen))
        return out

    best = None  # type: object
    for node in sorted(children):
        if node in leaf_set:
            continue
        members = subtree(node, set([node]))
        if not any(member in leaf_set for member in members):
            continue
        if len(members) < 2:
            continue
        rank = (len(members), node)
        if best is None or rank < best[0]:
            best = (rank, node, members)
    #: ``(leaf, branch, branch_members)``: the arm draws the branch id and records how many nodes
    #: the subtree statement is claiming, so a reader can see that "subtree" meant more than one.
    return (leaves[0] if leaves else None,
            best[1] if best else None,
            len(best[2]) if best else 0)


# ---------------------------------------------------------------------------
# the picture, read back off the file
# ---------------------------------------------------------------------------


def _sha256(path):
    # type: (str) -> str
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(1 << 20)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def read_png(path, quantise=8):
    # type: (str, int) -> dict
    """Decode the PNG this arm wrote and describe what the bytes actually hold.

    The numbers come from the file, not from the render reply, which is the point: the reply's
    ``coverage`` lane is what an accepted delivery mistook for a picture, and a reader of this
    block can see ``nonblack_fraction`` and ``black_fraction`` for the same frame.  Nothing here
    is a verdict -- ``uniform`` says one colour fills the frame, it does not say whether that is
    correct for the arm.

    ``quantise`` folds each channel into a bucket so antialiasing does not read as a new colour,
    the way the rescued run's ``distinct_colours_quantised`` did.
    """
    out = {"readable": False, "error": ""}
    if not os.path.isfile(path):
        out["error"] = "no png at %s" % path.replace("\\", "/")
        return out
    out["bytes"] = int(os.path.getsize(path))
    out["sha256"] = _sha256(path)
    try:
        import numpy as np
        from PIL import Image
    except Exception as exc:
        out["error"] = "png decoder unavailable: %s: %s" % (type(exc).__name__, exc)
        return out
    try:
        handle = Image.open(path)
        handle.load()
        array = np.asarray(handle.convert("RGB"), dtype=np.int32)
    except Exception as exc:
        out["error"] = "unreadable image: %s: %s" % (type(exc).__name__, exc)
        return out
    if array.ndim != 3 or array.shape[2] != 3 or array.shape[0] < 5 or array.shape[1] < 3:
        out["error"] = "unexpected png shape %s" % (list(array.shape),)
        return out
    height, width = int(array.shape[0]), int(array.shape[1])
    flat = array.reshape(height * width, 3)
    rows = (1, max(1, height // 2), height - 2)
    means = [tuple(int(round(float(value))) for value in flat.reshape(height, width, 3)[y].mean(axis=0))
             for y in rows]
    buckets = (array // int(quantise)).reshape(height * width, 3)
    distinct = int(len({tuple(int(c) for c in key) for key in buckets}))
    luma = (flat[:, 0] * 299 + flat[:, 1] * 587 + flat[:, 2] * 114) // 1000
    black = int(np.count_nonzero(np.all(flat == 0, axis=1)))
    out.update({
        "readable": True,
        "size": [width, height],
        "mean_rgb": [int(round(float(value))) for value in flat.mean(axis=0)],
        "max_rgb": [int(value) for value in flat.max(axis=0)],
        "top_row_rgb": list(means[0]),
        "middle_row_rgb": list(means[1]),
        "bottom_row_rgb": list(means[2]),
        "row_span": round(float(sum(abs(means[0][c] - means[2][c]) for c in range(3)) / 3.0), 2),
        "distinct_colours_quantised": distinct,
        "quantise": int(quantise),
        "mean_luma": round(float(luma.mean()) / 1000.0, 4),
        "max_luma": round(float(luma.max()) / 1000.0, 4),
        "black_pixels": black,
        "black_fraction": round(float(black) / float(height * width), 5),
        "nonblack_fraction": round(1.0 - float(black) / float(height * width), 5),
        "uniform": distinct <= 1,
        "method": "PIL+numpy",
    })
    return out


# ---------------------------------------------------------------------------
# one arm
# ---------------------------------------------------------------------------


def blank_record(arm, width, height, png_path):
    # type: (Arm, int, int, str) -> dict
    """Every key an arm can report, present from the start.

    A row that died before the frame has ``ok: false`` and an ``error``, and the measurement
    lanes still exist as ``None`` -- an absent key and an unmeasured one are different claims, and
    a reader of the JSON should be able to tell them apart without reading this file.
    """
    record = {
        "arm": arm.arm,
        "kind": arm.kind,
        "note": arm.note,
        "png": png_path.replace("\\", "/"),
        "width": int(width),
        "height": int(height),
        "size_label": "%dx%d" % (int(width), int(height)),
        "camera_zoom": 0.0,
        "arp": bool(arm.arp),
        "arp_feature": arm.arp_feature,
        "arp_off": [],
        "arp_sets": {},
        "arp_value_sources": {},
        "arp_state": None,
        "voxel_backend": arm.voxel_backend,
        "voxel_backend_reported": None,
        "channel": arm.channel,
        "channel_reported": None,
        "scope": arm.scope,
        "draw_nodes": [],
        "subtree_members": None,
        "ok": False,
        "error": None,
        "trace_tail": "",
        "steps": [],
        "drawn_count": None,
        "nodes_without_row": None,
        "ms": None,
        "ms_kind": MS_KIND,
        "submit_ms": None,
        "readback_ms": None,
        "stats_ms": None,
        "gpu_ms": None,
        "gpu_ms_note": GPU_MS_NOTE,
        "items": None,
        "vertices": None,
        "renderer_notes": None,
        "signature": None,
        "coverage": None,
        "covered_pixels": None,
        "foreground_levels": None,
        "top_row_rgb": None,
        "bottom_row_rgb": None,
        "background_top": None,
        "background_bottom": None,
        "max_background_deviation": None,
        "mean_rgb": None,
        "png_pixels": None,
        "camera": None,
        "seconds": None,
        PNG_READ_FIELD: False,
        "png_read_note": PNG_READ_NOTE,
        "picture_verdict": "",
        "picture_verdict_at": "",
        "picture_verdict_by": "",
    }
    for key in RESCUE_KEYS:
        if key not in record:
            record[key] = None
    return record


def run_arm(arm, asset, width, height, png_path, deadline, zoom=0.0):
    # type: (Arm, str, int, int, str, Deadline, float) -> dict
    """Drive one arm in its own session and return its catalogue record."""
    record = blank_record(arm, width, height, png_path)
    record["camera_zoom"] = float(zoom)
    started = time.perf_counter()
    session = None
    try:
        session = Session(asset)
        reply = session.send("load %s" % asset.replace("\\", "/"))
        total = int(reply.get("nodes") or 0)
        record["steps"].append("load answered %d nodes" % total)
        # The limit is the asset's own node count, so a bigger tree still lists every row and
        # "nodes 400" stays a fact about tier D rather than a constant in the driver.
        items = session.send("nodes %d" % max(1, total)).get("items") or []
        if not items:
            raise Refused("the asset answered with no node rows")
        if arm.scope == "all":
            session.send("node draw all")
        else:
            leaf, branch, branch_members = choose_nodes(items)
            if arm.scope == "leaf":
                if leaf is None:
                    raise Refused("the asset has no instanced leaf node to draw alone")
                record["draw_nodes"] = [int(leaf)]
                session.send("node draw %d" % int(leaf))
            else:
                if branch is None:
                    raise Refused("the asset has no branch node with a subtree to draw")
                record["draw_nodes"] = [int(branch)]
                record["subtree_members"] = int(branch_members)
                session.send("node draw %d subtree" % int(branch))
                record["steps"].append("subtree of node %d claims %d nodes"
                                       % (int(branch), int(branch_members)))
        drawn = list(session.controller.drawn_nodes())
        record["drawn_count"] = len(drawn)
        if arm.kind == "mesh":
            # A node with no mesh row refuses the pick, and the count of those refusals is the
            # arm's own measurement of how much of the draw set the mesh lane cannot paint.
            for node in drawn:
                session.send("pick %d mesh" % int(node), allow_refusal=True)
            record["nodes_without_row"] = len(session.refusals)
        elif arm.kind == "voxel0":
            for node in drawn:
                session.send("pick %d 0" % int(node), allow_refusal=True)
            record["nodes_without_row"] = len(session.refusals)
        else:
            record["nodes_without_row"] = 0
        if arm.voxel_backend:
            session.send("voxel_backend %s" % arm.voxel_backend)
        session.send("channel %s" % arm.channel)
        if arm.arp:
            session.send("arp enable on")
            if arm.arp_feature:
                off = [key for key in ARP_FEATURE_KEYS if key != arm.arp_feature]
                for key in off:
                    session.send("arp %s false" % key)
                record["arp_off"] = off
            for key, ceiling_key in arm.arp_sets.items():
                value, source = pick_ceiling(ceiling_key)
                session.send("arp %s %s" % (key, _number(value)))
                record["arp_sets"][key] = value
                record["arp_value_sources"][key] = source
            record["arp_state"] = session.send("arp").get("state")
        session.send("camera fit")
        if zoom:
            # A fit frames the whole asset, which at 1280x720 leaves the tree about a fifth of
            # the width.  A positive zoom is the closer look a material or occlusion check needs;
            # the default of 0 keeps the camera the rescued catalogue sat at.
            session.send("camera zoom %s" % _number(float(zoom)))
        record["camera"] = session.camera()
        if deadline.expired():
            raise Refused("budget exhausted before the frame was asked for")
        reply = session.send("render %d %d %s" % (int(width), int(height),
                                                  png_path.replace("\\", "/")))
        record["voxel_backend_reported"] = reply.get("voxel_backend")
        record["channel_reported"] = reply.get("channel")
        record["items"] = reply.get("items")
        record["vertices"] = reply.get("vertices")
        record["ms"] = reply.get("ms")
        record["submit_ms"] = reply.get("submit_ms")
        record["readback_ms"] = reply.get("readback_ms")
        record["stats_ms"] = reply.get("stats_ms")
        record["renderer_notes"] = reply.get("renderer_notes")
        pixels = reply.get("pixels") or {}
        for key in ("signature", "coverage", "covered_pixels", "foreground_levels",
                    "top_row_rgb", "bottom_row_rgb", "background_top", "background_bottom",
                    "max_background_deviation", "mean_rgb"):
            record[key] = pixels.get(key)
        record["ok"] = os.path.isfile(png_path)
        record["error"] = reply.get("error") or None
    except Refused as exc:
        record["error"] = str(exc)
    except Exception as exc:
        record["error"] = "%s: %s" % (type(exc).__name__, _one_line(exc))
        record["trace_tail"] = " | ".join(traceback.format_exc().splitlines()[-4:])
    finally:
        record["seconds"] = round(time.perf_counter() - started, 3)
        if session is not None:
            session.dispose()
    record["png_pixels"] = read_png(png_path)
    return record


def _number(value):
    # type: (float) -> str
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


def _one_line(exc):
    # type: (object) -> str
    return " ".join(str(exc).split())[:300]


# ---------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------


class Deadline(object):
    """A wall clock the whole run shares, so a wedged driver still leaves a manifest."""

    def __init__(self, seconds):
        # type: (float) -> None
        self.limit = float(seconds)
        self.started = time.perf_counter()

    def elapsed(self):
        # type: () -> float
        return time.perf_counter() - self.started

    def expired(self):
        # type: () -> bool
        return self.elapsed() > self.limit


def resolve_asset(explicit):
    # type: (object) -> tuple
    """The .atree to frame, with the route it came by recorded in the manifest."""
    if explicit:
        path = os.path.abspath(str(explicit))
        if not os.path.isfile(path):
            return (None, "explicit --asset path is not a file", path.replace("\\", "/"))
        return (path, "--asset", path.replace("\\", "/"))
    try:
        from tests import harness
    except Exception as exc:
        return (None, "tests/harness.py is not importable: %s" % type(exc).__name__, "")
    try:
        path = os.path.abspath(harness.asset_file(TIER))
    except Exception as exc:
        return (None, "tier %s is not under the located assets directory: %s"
                % (TIER, _one_line(exc)), harness.assets_dir().replace("\\", "/"))
    if not os.path.isfile(path):
        return (None, "tier %s resolved to a path that is not a file" % TIER,
                path.replace("\\", "/"))
    return (path, "tests.harness.asset_file('%s') via %s" % (TIER, "assets_dir()"),
            path.replace("\\", "/"))


def parse_size(text):
    # type: (str) -> tuple
    """One ``WxH`` token; raises ValueError with the shape it wanted."""
    parts = str(text).strip().lower().replace("*", "x").split("x")
    if len(parts) != 2:
        raise ValueError("size %r is not WxH" % text)
    width, height = int(parts[0]), int(parts[1])
    if not (8 <= width <= 8192 and 8 <= height <= 8192):
        raise ValueError("size %dx%d is outside 8..8192" % (width, height))
    return (width, height)


def build_parser():
    # type: () -> argparse.ArgumentParser
    parser = argparse.ArgumentParser(
        prog="repro_catalogue",
        description="reproduce the ARP frame catalogue: one PNG per arm plus frames.json")
    parser.add_argument("--asset", default=None,
                        help=".atree to frame; the default is tests.harness.asset_file('%s')" % TIER)
    parser.add_argument("--out", default=DEFAULT_OUT,
                        help="output directory (default under the gitignored cache/)")
    parser.add_argument("--json", dest="json_path", default=None,
                        help="catalogue path, default <out>/frames.json")
    parser.add_argument("--sizes", default=None,
                        help="comma separated WxH list, default %dx%d (%dx%d with --quick)"
                             % (DEFAULT_SIZE[0], DEFAULT_SIZE[1], QUICK_SIZE[0], QUICK_SIZE[1]))
    parser.add_argument("--quick", action="store_true",
                        help="small frames and the %d-arm subset, for iterating"
                             % len(QUICK_ARM_IDS))
    parser.add_argument("--only", default=None,
                        help="comma separated arm ids out of: %s" % ", ".join(ARM_IDS))
    parser.add_argument("--zoom", type=float, default=0.0,
                        help="extra camera zoom steps after the fit; 1 fills the frame more")
    parser.add_argument("--budget", type=float, default=DEFAULT_BUDGET_S,
                        help="total wall clock seconds before the run stops and writes what it has")
    parser.add_argument("--mark-read", dest="mark_read", default=None,
                        help="record that these arms were opened by eye, then exit; 'all' for every arm")
    parser.add_argument("--verdict", dest="verdicts", action="append", default=None,
                        help="arm::what the picture shows, repeatable, used with --mark-read; "
                             "this is the judgement the exit code refuses to make")
    parser.add_argument("--seen-by", dest="seen_by", default="",
                        help="who opened the frames, for --mark-read")
    return parser


def catalogue_path(args, out_dir):
    # type: (argparse.Namespace, str) -> str
    return os.path.abspath(args.json_path or os.path.join(out_dir, CATALOGUE_NAME))


def mark_read(args):
    # type: (argparse.Namespace) -> int
    """Record that named arms were opened by eye, and what the reader says the picture shows.

    :data:`PNG_READ_FIELD` only turns on for an arm handed to this function by name, and a
    ``--verdict`` needs the same naming, so neither annotation can be produced by a run that never
    looked.  The verdict is a string in the JSON and nothing else: no code path reads it.
    """
    out_dir = os.path.abspath(args.out)
    path = catalogue_path(args, out_dir)
    if not os.path.isfile(path):
        print("repro_catalogue: no catalogue at %s to mark" % path.replace("\\", "/"))
        return EXIT_USAGE
    with open(path, "r", encoding="utf-8") as handle:
        catalogue = json.load(handle)
    rows = catalogue.get("arms", [])
    have = set(row.get("arm") for row in rows)
    wanted = str(args.mark_read).strip()
    ids = sorted(have) if wanted == "all" else [
        piece.strip() for piece in wanted.split(",") if piece.strip()]
    verdicts = {}
    for entry in (args.verdicts or []):
        arm_id, sep, text = str(entry).partition("::")
        if not sep or not text.strip():
            print("repro_catalogue: --verdict %r is not arm::text" % entry)
            return EXIT_USAGE
        verdicts[arm_id.strip()] = " ".join(text.split())[:400]
    unknown = sorted(set(name for name in list(ids) + list(verdicts) if name not in have))
    if unknown:
        print("repro_catalogue: --mark-read names arms the catalogue does not have: %s"
              % ", ".join(unknown))
        return EXIT_USAGE
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    reader = str(args.seen_by or "")
    changed = 0
    for row in rows:
        name = row.get("arm")
        if name not in ids and name not in verdicts:
            continue
        row[PNG_READ_FIELD] = True
        row["png_read_at"] = stamp
        row["png_read_by"] = reader
        if name in verdicts:
            row["picture_verdict"] = verdicts[name]
            row["picture_verdict_at"] = stamp
            row["picture_verdict_by"] = reader
        changed += 1
    catalogue["reading"] = describe_reading(rows)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(catalogue, handle, indent=1, sort_keys=False)
        handle.write("\n")
    print("repro_catalogue: marked %d arm(s) read in %s, %d of them with a written verdict"
          % (changed, path.replace("\\", "/"), len(verdicts)))
    return EXIT_OK


def describe_reading(arms):
    # type: (list) -> dict
    """How much of this catalogue somebody has actually looked at."""
    seen = [row.get("arm") for row in arms if row.get(PNG_READ_FIELD)]
    return {
        "arms": len(arms),
        "png_read": len(seen),
        "unread": [row.get("arm") for row in arms if not row.get(PNG_READ_FIELD)],
        "note": ("every frame is still unopened" if not seen else
                 "opened: %s; unopened: %s" % (", ".join(seen),
                                               ", ".join(str(row.get("arm")) for row in arms
                                                         if not row.get(PNG_READ_FIELD)))),
    }


def print_table(arms, sizes):
    # type: (list, list) -> None
    """The arm table.  It is the report a run leaves on the terminal, so it prints the picture
    lanes rather than only the frame count."""
    #: ``top`` is a triple, so it needs the width of "[115,128,139]" or the columns after it
    #: slide off their headers, and a table nobody can line up is not evidence.
    head = ("%-26s %-8s %-4s %6s %9s %7s %5s %8s %14s %6s %6s %5s"
            % ("arm", "kind", "ok", "items", "verts", "cov", "lev", "black%", "top", "gpu_ms",
               "seen", "secs"))
    print(head)
    print("-" * len(head))
    for row in arms:
        png = row.get("png_pixels") or {}
        top = row.get("top_row_rgb") or png.get("top_row_rgb") or []
        print("%-26s %-8s %-4s %6s %9s %7s %5s %8s %14s %6s %6s %5s" % (
            row.get("arm"), row.get("kind"),
            "yes" if row.get("ok") else "NO",
            row.get("items"), row.get("vertices"),
            ("%.4f" % row["coverage"]) if isinstance(row.get("coverage"), float) else "-",
            row.get("foreground_levels"),
            ("%.1f" % (100.0 * png["black_fraction"])) if png.get("readable") else "-",
            "[" + ",".join(str(value) for value in top) + "]" if top else "-",
            "null", "yes" if row.get(PNG_READ_FIELD) else "NO",
            ("%.1f" % row["seconds"]) if row.get("seconds") is not None else "-"))
    print("frames: %d at %s" % (len(arms), ", ".join("%dx%d" % size for size in sizes)))


def preflight(asset):
    # type: (str) -> str
    """Frame one throwaway thumbnail and answer "" or the reason nothing can be framed.

    A missing wgpu backend or an unloadable asset is a tool failure rather than a row of the
    catalogue: eighteen arms that each report "no device" describe the machine, and a run that
    could never have drawn a frame should not leave a JSON that looks like a picture record.
    """
    try:
        session = Session(asset)
    except Exception as exc:
        return "the headless controller is not usable: %s: %s" % (type(exc).__name__, _one_line(exc))
    try:
        session.send("load %s" % asset.replace("\\", "/"))
        session.send("node draw all")
        reply = session.send("render 16 16")
        if not isinstance(reply.get("pixels"), dict):
            return "the render verb answered with no pixel measurements"
    except Exception as exc:
        return "the first frame failed: %s: %s" % (type(exc).__name__, _one_line(exc))
    finally:
        session.dispose()
    return ""


def main(argv=None):
    # type: (object) -> int
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:  # argparse already printed the reason
        return EXIT_USAGE if exc.code else EXIT_OK
    out_dir = os.path.abspath(args.out)
    if args.verdicts and not args.mark_read:
        print("repro_catalogue: --verdict needs --mark-read, which is what names the arms it "
              "judges")
        return EXIT_USAGE
    if args.mark_read:
        return mark_read(args)
    asset, route, looked = resolve_asset(args.asset)
    if asset is None:
        print("repro_catalogue: no asset (%s); looked in %s" % (route, looked))
        return EXIT_NO_ASSET
    blocked = preflight(asset)
    if blocked:
        print("repro_catalogue: %s" % blocked)
        return EXIT_NO_RENDERER
    try:
        if args.sizes:
            sizes = [parse_size(piece) for piece in str(args.sizes).split(",") if piece.strip()]
        elif args.quick:
            sizes = [QUICK_SIZE]
        else:
            sizes = [DEFAULT_SIZE]
    except ValueError as exc:
        print("repro_catalogue: %s" % exc)
        return EXIT_USAGE
    if not sizes:
        print("repro_catalogue: --sizes named nothing")
        return EXIT_USAGE
    if args.only:
        wanted = [piece.strip() for piece in str(args.only).split(",") if piece.strip()]
        unknown = [name for name in wanted if name not in ARM_IDS]
        if unknown:
            print("repro_catalogue: --only names unknown arms: %s" % ", ".join(unknown))
            return EXIT_USAGE
        table = [row for row in ARMS if row.arm in wanted]
        table.sort(key=lambda row: ARM_IDS.index(row.arm))
    else:
        table = [row for row in ARMS if not args.quick or row.quick]
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        print("repro_catalogue: output directory unusable: %s" % _one_line(exc))
        return EXIT_USAGE
    deadline = Deadline(args.budget)
    print("repro_catalogue: asset=%s via %s" % (asset.replace("\\", "/"), route))
    print("repro_catalogue: out=%s sizes=%s arms=%d quick=%s budget=%.0fs"
          % (out_dir.replace("\\", "/"),
             ", ".join("%dx%d" % size for size in sizes), len(table), bool(args.quick),
             deadline.limit))
    print("repro_catalogue: cache/ is gitignored scratch; move what must survive out of it")
    arms = []  # type: list
    missing = []  # type: list
    for width, height in sizes:
        folder = out_dir if len(sizes) == 1 else os.path.join(out_dir, "%dx%d" % (width, height))
        os.makedirs(folder, exist_ok=True)
        for arm in table:
            if deadline.expired():
                missing.append("%s@%dx%d: budget exhausted" % (arm.arm, width, height))
                continue
            png_path = os.path.join(folder, "%s.png" % arm.arm)
            record = run_arm(arm, asset, width, height, png_path, deadline, args.zoom)
            arms.append(record)
            print("  %-26s ok=%-5s cov=%-8s black%%=%-6s secs=%s%s" % (
                record["arm"], record["ok"], record["coverage"],
                round(100.0 * (record["png_pixels"] or {}).get("black_fraction", -1), 1)
                if (record["png_pixels"] or {}).get("readable") else "-",
                record["seconds"],
                "" if record["ok"] else "  error=%s" % record["error"]))
    code = EXIT_OK
    if missing:
        code = EXIT_INCOMPLETE
    broken = [row["arm"] for row in arms if not row["png_pixels"] or not row["png_pixels"].get("readable")]
    if broken:
        # A frame the tool cannot decode is a tool failure, not a picture verdict: the whole
        # reason this file exists is that an unread frame was once reported as a read one.
        print("repro_catalogue: %d arm(s) wrote no decodable png: %s"
              % (len(broken), ", ".join(broken)))
        code = EXIT_INCOMPLETE
    catalogue = {
        "tool": "tools/repro_catalogue.py",
        "schema": 1,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "python": sys.version.split()[0],
        "asset": {"path": asset.replace("\\", "/"), "resolved_via": route,
                  "bytes": int(os.path.getsize(asset))},
        "out_dir": out_dir.replace("\\", "/"),
        "sizes": [[int(w), int(h)] for (w, h) in sizes],
        "quick": bool(args.quick),
        "zoom": float(args.zoom),
        "budget_s": float(args.budget),
        "elapsed_s": round(deadline.elapsed(), 3),
        "arm_ids": [row.arm for row in table],
        "gpu_ms_note": GPU_MS_NOTE,
        "ms_kind": MS_KIND,
        "arms": arms,
        "missing": missing,
        "reading": describe_reading(arms),
    }
    path = catalogue_path(args, out_dir)
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(catalogue, handle, indent=1, sort_keys=False)
            handle.write("\n")
    except OSError as exc:
        print("repro_catalogue: cannot write the catalogue: %s" % _one_line(exc))
        return EXIT_INCOMPLETE
    print("")
    print_table(arms, sizes)
    print("catalogue: %s" % path.replace("\\", "/"))
    print("png_read: %d of %d arms opened by eye -- %s"
          % (catalogue["reading"]["png_read"], catalogue["reading"]["arms"],
             catalogue["reading"]["note"]))
    print("gpu_ms: null in every arm (%s)" % "no GPU span on the shared device")
    if code == EXIT_OK:
        print("repro_catalogue: catalogue completed; the picture verdict is not this exit code")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
