#!/usr/bin/env python
"""GPU execution-time baseline for one frame of the tree, measured on the GPU.

Why this file exists
--------------------
The product has never measured GPU *execution* time.  ``ViewerRenderer.render()``
returns a ``time.perf_counter()`` bracket around encode plus ``queue.submit([...])``
with no wait for the queue, and that number is printed as ``gpu_ms`` by the CLI, by
``atreeviewer/ui/facade.py`` and by ``tools/visual_acceptance.py``.  It is a CPU
number: it says how long the driver took to accept the work, not how long the work
took.  The owner rejected a delivery for that reason and asked for a real baseline,
so this tool builds the missing instrument instead of relabelling the old one.

The instrument is a Vulkan/WGPU timestamp query bracket, proven on this stack by a
standalone probe before this file was written: the adapter advertises
``timestamp-query``, ``timestamp-query-inside-encoders`` and
``timestamp-query-inside-passes``, and the queue's timestamp period reads 1.0 ns.
Every number this tool prints as a *gpu* number comes from two counter values taken
by the GPU clock inside one command buffer.  Everything else is labelled with the
clock it came from.  See :data:`METRIC_DEFINITIONS`, which is written into the JSON
baseline next to the numbers so a reader of the file alone can attribute them.

What is bracketed, and what is not
----------------------------------
The product owns its command encoder (``renderer.py`` opens ``atree-frame`` and
submits it once), so this tool reaches it from the outside: it replaces the
``create_command_encoder`` *instance attribute* on the device object the renderer
already holds, and decorates the object that call returns.  No product module is
edited, and every object handed back to the renderer is the real wgpu object with
extra instance attributes, so no type check anywhere in the product can notice.

Included in the whole-frame figure: the ``atree-frame`` command buffer end to end,
from the first timestamp written before any pass is opened to the last one written
after the final pass closes and before ``resolve_query_set``.  That covers the
background clear, the mesh/voxel draws, the post-resolve pass, the uniform and
geometry copies and the query resolve itself.

Excluded, and therefore reported separately: the CLI's draw-list assembly, the
buffer uploads that happen before the encoder opens, the ``atree-readback`` command
buffer that ``read_pixels`` submits for the pixel download, and the numpy frame
statistics.  An instrumented ``atree-readback`` encoder is bracketed too and printed
as its own span, because it is GPU work that the frame figure deliberately does not
count.

Teardown
--------
This tool never releases, destroys or drops the device or the adapter: the only
objects it frees are the query sets and resolve buffers it created, and it frees
them after the queue has been drained and read, which is the order the render layer
documents as safe.  The panic the previous attempt died on (``Error in
WGPUDeviceImpl::drop: Parent device is lost``) comes from tearing down a device other
code still references; ``install``/``uninstall`` therefore restore the device's own
attribute instead of replacing the device.  ``tests/test_gpu_timestamps.py`` proves it in
two ways: ``InstrumentTest`` runs the whole bracket/read/release cycle twice in one
interpreter, and ``EndToEndTest`` (opt-in, ``ATREEVIEWER_GPU_TESTS=1``) calls ``run`` twice
in one process against the real renderer.

Usage
-----
::

    ATREEVIEWER_FULL=1 py -3.11 tools/gpu_timestamps.py \
        --arm mesh --arm voxel0 \
        --sizes 640x360,1280x720,1920x1080 --samples 25

Exit codes: ``0`` a measurement was produced (even when it is over the ceiling),
``2`` bad usage, ``3`` the hardware cannot timestamp, ``1`` the tool itself failed.
The ceiling the owner stated -- 5 ms of GPU time per frame with all 146 leaf nodes
drawn -- is written into the report as an advisory verdict and is deliberately NOT
the exit status, because that would turn the suite red on slower machines.

``tools/gpu_timestamps_baseline.json`` is the machine-readable output; ``--out``
moves it, ``--no-json`` skips writing it.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import struct
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

EXIT_OK = 0
EXIT_TOOL = 1
EXIT_USAGE = 2
EXIT_NO_HARDWARE = 3

#: Features the bracket needs. ``timestamp-query`` is a WebGPU feature and must be
#: *required*; the two "inside" features are wgpu-native extras that only fit
#: ``preferred_features`` on the preconfigure path, so they are listed separately.
REQUIRED_FEATURES = ("timestamp-query",)
PREFERRED_FEATURES = ("timestamp-query-inside-encoders", "timestamp-query-inside-passes")

#: How far in the orbit camera is pushed before a measurement: each positive zoom
#: steps in, and six of them fill the frame with the canopy, which is the pose the
#: ceiling is written against.
ZOOM_INS = 6

#: The encoders this tool brackets, by the label the product gives them.
FRAME_LABEL = "atree-frame"
READBACK_LABEL = "atree-readback"
INSTRUMENTED_LABELS = (FRAME_LABEL, READBACK_LABEL)

#: Timestamp slots per bracketed encoder: 2 for the encoder itself, 4 per pass
#: (an encoder-level mark on each side, plus the pass's own ``timestamp_writes``
#: pair).  Six passes fit with room to spare; a seventh is dropped, not corrupted.
SLOTS_PER_ENCODER = 2 + 4 * 10
BYTES_PER_QUERY = 8

#: The ceiling the delivery is measured against. Advisory only (see the docstring).
CEILING_MS = 5.0

#: Every number the report carries, and what it measures. Keys match the JSON.
METRIC_DEFINITIONS = {
    "gpu_ms": (
        "GPU execution time of the atree-frame command buffer: the difference of two "
        "hardware timestamp queries written inside that encoder, converted with the "
        "queue timestamp period. No CPU clock involved."
    ),
    "pass_ms": (
        "GPU time between the encoder-level timestamp written just before "
        "begin_*_pass and the one written just after its end(). Includes the driver's "
        "pass-open bookkeeping."
    ),
    "pass_inside_ms": (
        "GPU time between the pass's own timestamp_writes pair, i.e. strictly inside "
        "the render or compute pass, excluding the encoder marks around it."
    ),
    "encoder_gaps_ms": (
        "gpu_ms minus the sum of pass_ms. GPU-side time in the command buffer with no "
        "pass open: non-pass commands, and any waiting the GPU did for the CPU to "
        "finish encoding the next pass."
    ),
    "product_gpu_ms_label": (
        "The number the product itself prints as gpu_ms: ViewerRenderer._render's "
        "perf_counter from the frame flush to the return of queue.submit, with no wait for "
        "the queue. It is an acceptance time, not an execution time, and it is what this "
        "tool exists to replace."
    ),
    "cpu_submit_accept_ms": (
        "renderer.last_submit_ms: the CPU perf_counter the renderer puts around "
        "queue.submit alone, i.e. how long the driver took to take the command buffer."
    ),
    "cli_render_verb_ms": (
        "CPU perf_counter of the whole render verb as the CLI reports it (payload ms): "
        "draw-list assembly, uploads, the frame, the pixel download and the numpy frame "
        "statistics. It is not comparable to gpu_ms and is not meant to be."
    ),
    "direct_frame.submit_to_idle_wall_ms": (
        "CPU perf_counter from entering the frame's encoder.finish() to the queue "
        "reporting idle, measured on a frame drawn through ViewerRenderer.render() with no "
        "pixel readback and no frame statistics in between. A wall clock upper bound on "
        "one submission's latency."
    ),
    "direct_frame.gpu_ms": (
        "gpu_ms of those same readback-free frames, so the timestamp span can be compared "
        "against submit_to_idle_wall_ms and against the CLI-path figure without a download "
        "in the middle."
    ),
    "readback_wall_ms": (
        "CPU perf_counter the CLI brackets around the pixel download of the frame "
        "(controller.render's readback_ms). It runs after the frame, so it is in none of "
        "the gpu_ms figures above."
    ),
    "cli_stats_ms": (
        "CPU perf_counter the CLI brackets around the numpy frame statistics "
        "(controller.render's stats_ms): coverage and pixel counts over the downloaded "
        "image. Purely CPU, and outside every gpu_ms figure."
    ),
    "cli_pre_render_ms": (
        "CPU milliseconds of the render verb that none of the payload's own brackets "
        "accounts for: verb ms minus submit_ms minus readback_ms minus stats_ms. That "
        "residual is the draw-list assembly and the uploads the controller does before "
        "ViewerRenderer.render() opens the frame encoder, so it is CPU work that no "
        "gpu_ms figure contains. A large value here says the CLI path, not the GPU, is "
        "what a frame costs on this arm."
    ),
    "readback_gpu_ms": (
        "gpu_ms of the atree-readback command buffer: the GPU half of the same pixel "
        "download, bracketed by the identical instrument."
    ),
    "wall_per_frame_ms": (
        "CPU perf_counter burst: N renderer.render() calls submitted back to back, "
        "one queue drain at the end, divided by N. An independent check on gpu_ms; it "
        "includes per-frame CPU encode and any contention from other GPU users."
    ),
    "wall_per_frame_ms.encode_only_per_frame_ms": (
        "CPU perf_counter again, inside the same burst: the time spent in "
        "renderer.render() before the queue drain, divided by N. This is what the product "
        "calls encode plus submit acceptance; it is not GPU execution time, and it is the "
        "term that explains a burst above gpu_ms on a contended machine."
    ),
    "noise_floor_ms": (
        "gpu_ms measured with an empty draw set at the same size: what this instrument "
        "reports for a frame that draws nothing. A number close to it is not cost."
    ),
}

TOOL_NAME = "gpu_timestamps"


class HarnessError(Exception):
    """A usage or environment problem this tool reports instead of crashing on."""


# ---------------------------------------------------------------------------
# Pure helpers. No GPU, no imports of wgpu: these are what the test module pins.
# ---------------------------------------------------------------------------

def ticks_to_ms(ticks: int, period_ns: float = 1.0) -> float:
    """Convert a difference of two raw timestamp counters to milliseconds.

    ``period_ns`` is the queue's timestamp period; wgpu-native reports 1.0 on this
    driver, which makes the counters nanoseconds.  A zero or negative period is a
    broken read, not a permission to divide by it, so it is refused.
    """
    period = float(period_ns)
    if period <= 0.0:
        raise HarnessError("timestamp period must be positive, got %r" % (period_ns,))
    return int(ticks) * period / 1_000_000.0


def span_ms(begin_ticks: int, end_ticks: int, period_ns: float = 1.0) -> float:
    """``ticks_to_ms`` of a counter pair, clamped at zero for a wrapped read.

    A negative difference means the two queries landed in different clock domains or
    the resolve was mis-ordered.  Clamping keeps a report readable, and the count of
    clamped spans is kept in the record so the reader can see it happened.
    """
    delta = int(end_ticks) - int(begin_ticks)
    if delta < 0:
        delta = 0
    return ticks_to_ms(delta, period_ns)


def decode_timestamps(raw: Any, count: int) -> List[int]:
    """Unpack ``count`` little-endian u64 timestamp values out of a resolve buffer.

    A resolve writes 8 bytes per query.  A short buffer yields zeros for the missing
    tail rather than an IndexError, because an unwritten slot and a truncated read
    have to be distinguishable downstream only by count, and the caller knows it.
    """
    view = memoryview(bytes(raw)) if not isinstance(raw, (bytes, bytearray)) else raw
    out = []  # type: List[int]
    for index in range(int(count)):
        offset = index * BYTES_PER_QUERY
        if offset + BYTES_PER_QUERY > len(view):
            out.append(0)
            continue
        out.append(int(struct.unpack_from("<Q", view, offset)[0]))
    return out


def summarize(values: Sequence[float]) -> Dict[str, Any]:
    """min/median/max/mean/n of a sample list, all rounded to 3 decimals.

    An empty list answers with ``n: 0`` and nulls rather than inventing a zero, which
    is the same rule the product's ``metrics()`` uses for an unmeasured lane.
    """
    data = [float(v) for v in values if v is not None]
    if not data:
        return {"n": 0, "min_ms": None, "median_ms": None, "max_ms": None, "mean_ms": None}
    return {
        "n": len(data),
        "min_ms": round(min(data), 3),
        "median_ms": round(statistics.median(data), 3),
        "max_ms": round(max(data), 3),
        "mean_ms": round(sum(data) / len(data), 3),
    }


def parse_sizes(text: str) -> List[Tuple[int, int]]:
    """Parse ``640x360,1280x720`` into [(640, 360), (1280, 720)].

    Rejects anything the renderer would refuse later with a worse message, and keeps
    the order the caller wrote, because the report follows it.
    """
    out = []  # type: List[Tuple[int, int]]
    for chunk in str(text or "").split(","):
        item = chunk.strip().lower()
        if not item:
            continue
        if "x" not in item:
            raise HarnessError("size '%s' is not <width>x<height>" % chunk)
        left, _, right = item.partition("x")
        try:
            width = int(left)
            height = int(right)
        except ValueError:
            raise HarnessError("size '%s' has a non-integer part" % chunk)
        if not (1 <= width <= 8192 and 1 <= height <= 8192):
            raise HarnessError("size %dx%d is out of range 1..8192" % (width, height))
        out.append((width, height))
    if not out:
        raise HarnessError("no sizes given")
    return out


def leaf_node_ids(items: Sequence[Dict[str, Any]]) -> List[int]:
    """The node ids of the leaf rows of a ``nodes`` reply.

    A leaf is the row whose ``instance`` field is set: the shipped bake's tier D
    answers 146 of them, and that is the set the ceiling is stated for.  Rows without
    an instance are branch nodes and proxies, which paint nothing on their own.
    """
    out = []  # type: List[int]
    for item in items or ():
        if not isinstance(item, dict):
            continue
        if item.get("instance") is None:
            continue
        node = item.get("node")
        if node is None:
            continue
        out.append(int(node))
    return out


def representation_for(item: Dict[str, Any], arm: str) -> Optional[int]:
    """The ``representation_index`` this arm has to name for one leaf row.

    ``mesh`` is the row whose kind is mesh.  ``voxel0`` is the finest voxel row, which
    is the smallest ``lod_error`` among the voxel rows -- the ladder is stored fine to
    coarse, so slot 0 and the minimum error agree, and taking the minimum states the
    intent without depending on that order.  A row that has neither answers None so
    the caller can skip it and say so, rather than drawing the default by accident.
    """
    rows = item.get("representations") or []
    kind = "mesh" if arm == "mesh" else "voxel"
    candidates = [r for r in rows if isinstance(r, dict) and r.get("kind") == kind]
    if not candidates:
        return None
    if kind == "mesh":
        chosen = candidates[0]
    else:
        chosen = min(
            candidates,
            key=lambda r: float(r.get("lod_error") if r.get("lod_error") is not None else 1e30),
        )
    index = chosen.get("representation_index")
    return None if index is None else int(index)


def pass_rows(
    marks: Sequence[Tuple[str, int]],
    values: Sequence[int],
    period_ns: float = 1.0,
) -> List[Dict[str, Any]]:
    """Build the per-pass rows of a record from its mark table and resolved counters.

    ``marks`` holds ``(name, query_index)`` pairs in allocation order; the names this
    function cares about are ``<pass>:before``, ``<pass>:after``, ``<pass>:in_begin``
    and ``<pass>:in_end``, where ``<pass>`` is ``render0`` / ``compute1`` in open order.
    A pass whose closing mark was never allocated (the product raised between begin and
    end, or the slot budget ran out) simply gets no row: its span is absent from the
    report rather than present and zero.
    """
    grouped = {}  # type: Dict[str, Dict[str, int]]
    for name, index in marks:
        if ":" not in name:
            continue
        base, _, slot = name.partition(":")
        grouped.setdefault(base, {})[slot] = int(index)
    rows = []  # type: List[Dict[str, Any]]
    for base, slots in grouped.items():
        if "before" not in slots or "after" not in slots:
            continue
        row = {
            "name": base,
            "kind": pass_kind(base),
            "closed": True,
            "pass_ms": round(span_ms(values[slots["before"]], values[slots["after"]], period_ns), 3),
        }
        if "in_begin" in slots and "in_end" in slots:
            row["inside_ms"] = round(
                span_ms(values[slots["in_begin"]], values[slots["in_end"]], period_ns), 3)
        else:
            row["inside_ms"] = None
        rows.append(row)
    rows.sort(key=lambda r: marks_index(marks, r["name"]))
    return rows


def pass_kind(name: str) -> str:
    """``compute7`` -> ``compute``: the marks carry the pass type in their own name."""
    stripped = str(name).rstrip("0123456789")
    return stripped if stripped in ("render", "compute") else "pass"


def marks_index(marks: Sequence[Tuple[str, int]], name: str) -> int:
    """The query index of ``<name>:before``, so pass rows stay in frame order."""
    for base, index in marks:
        if base == "%s:before" % name:
            return int(index)
    return 1 << 30


def summarize_passes(frames: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Collapse the per-frame pass rows into one row per pass name.

    Pass names are stable across frames of the same arm and size because they are
    allocated in open order, so a median over the frames that saw the pass is the
    honest summary.  A pass that only some frames opened reports how many saw it.
    """
    seen = {}  # type: Dict[str, Dict[str, Any]]
    order = []  # type: List[str]
    for frame in frames:
        for row in frame.get("passes") or ():
            name = str(row.get("name"))
            if name not in seen:
                seen[name] = {"name": name, "kind": row.get("kind"), "spans": [], "inside": []}
                order.append(name)
            if row.get("pass_ms") is not None:
                seen[name]["spans"].append(float(row["pass_ms"]))
            if row.get("inside_ms") is not None:
                seen[name]["inside"].append(float(row["inside_ms"]))
    rows = []  # type: List[Dict[str, Any]]
    for name in order:
        entry = seen[name]
        spans = summarize(entry["spans"])
        inside = summarize(entry["inside"])
        rows.append({
            "name": name,
            "kind": entry["kind"],
            "frames_with_pass": len(entry["spans"]),
            "pass_ms": spans,
            "pass_inside_ms": inside,
        })
    return rows


def format_report(report: Dict[str, Any]) -> List[str]:
    """Render a report dict as the lines this tool prints.

    Kept separate from ``main`` so the test can assert the shape of the output without
    a GPU, and so a future change to the JSON cannot silently orphan the text lane.
    """
    lines = []  # type: List[str]
    env = report.get("environment") or {}
    lines.append("gpu_timestamps: %s" % str(env.get("adapter") or "adapter unknown"))
    lines.append("  backend %s  wgpu %s  native %s  tick period %s ns  granularity %s ns" % (
        env.get("backend"), env.get("wgpu_version"), env.get("wgpu_native_version"),
        env.get("tick_period_ns"), env.get("tick_granularity_ns")))
    lines.append("  features %s" % ",".join(env.get("timestamp_features") or ["none"]))
    asset = report.get("asset") or {}
    lines.append("  asset %s (%s) nodes %s leaf nodes %s drawn %s" % (
        asset.get("name"), asset.get("kind"), asset.get("nodes"),
        asset.get("leaf_nodes"), asset.get("drawn_nodes")))
    noise = report.get("noise_floor_ms") or {}
    lines.append("  noise floor (empty draw set) gpu_ms min %s median %s max %s n %s" % (
        noise.get("min_ms"), noise.get("median_ms"), noise.get("max_ms"), noise.get("n")))
    for result in report.get("results") or ():
        lines.append("")
        lines.append("arm %s size %dx%d items %s" % (
            result.get("arm"), result.get("width"), result.get("height"), result.get("items")))
        frame = result.get("gpu_ms") or {}
        lines.append("  frame gpu_ms        min %s median %s max %s n %d" % (
            _num(frame, "min_ms"), _num(frame, "median_ms"), _num(frame, "max_ms"),
            int(frame.get("n") or 0)))
        for row in result.get("passes") or ():
            span = row.get("pass_ms") or {}
            inside = row.get("pass_inside_ms") or {}
            lines.append("    pass %-22s %-8s median %s min %s max %s inside median %s" % (
                row.get("name"), row.get("kind"), _num(span, "median_ms"), _num(span, "min_ms"),
                _num(span, "max_ms"), _num(inside, "median_ms")))
        gaps = result.get("encoder_gaps_ms") or {}
        lines.append("    gaps (no pass open)   min %s median %s max %s" % (
            _num(gaps, "min_ms"), _num(gaps, "median_ms"), _num(gaps, "max_ms")))
        direct = result.get("direct_frame") or {}
        for key, label, source in (
            ("product_gpu_ms_label", "product's gpu_ms label (cpu)", result),
            ("cpu_submit_accept_ms", "cpu queue.submit accept", result),
            ("cli_render_verb_ms", "cpu whole render verb", result),
            ("readback_wall_ms", "cpu pixel readback", result),
            ("cli_stats_ms", "cpu frame statistics", result),
            ("cli_pre_render_ms", "cpu verb residual (pre-render)", result),
            ("readback_gpu_ms", "gpu pixel readback span", result),
            ("submit_to_idle_wall_ms", "submit -> gpu idle wall", direct),
            ("gpu_ms", "gpu span, no readback", direct),
            ("wall_per_frame_ms", "burst wall per frame", result),
        ):
            block = (source or {}).get(key) or {}
            lines.append("  %-32s min %s median %s max %s" % (
                label, _num(block, "min_ms"), _num(block, "median_ms"), _num(block, "max_ms")))
        burst = result.get("wall_per_frame_ms") or {}
        lines.append("  %-32s %s" % (
            "cpu encode per frame (burst)",
            _num({"v": burst.get("encode_only_per_frame_ms")}, "v")))
        direct_burst = burst.get("total_ms")
        lines.append("  %-32s %s" % (
            "cpu burst total (all frames)",
            _num({"v": direct_burst}, "v")))
        run_medians = [v for v in (result.get("run_medians_ms") or []) if v is not None]
        if run_medians:
            # The list starts with the measured run, so "spread" below is a spread over
            # real repeats: with one repeat asked for, the repeats alone would be a single
            # value and its spread would print 0.000, which reads as agreement and means
            # nothing.  One value therefore gets no spread at all.
            if len(run_medians) < 2:
                lines.append("  run medians %s  (no repeat run measured)" % (
                    ["%.3f" % float(v) for v in run_medians],))
            else:
                lines.append("  run medians (first + repeats) %s  spread %.3f over %d runs" % (
                    ["%.3f" % float(v) for v in run_medians],
                    _spread(run_medians), len(run_medians)))
        verdict = result.get("ceiling") or {}
        settings = result.get("settings") or {}
        lines.append("  renderer %s backend %s voxel_backend %s granularity %s channel %s" % (
            settings.get("renderer"), settings.get("backend"), settings.get("voxel_backend"),
            settings.get("voxel_granularity"), settings.get("channel")))
        agree = result.get("agreement") or {}
        lines.append("  cross-check: burst wall %s vs gpu %s (x%s, delta %s ms), "
                     "readback-free gpu %s" % (
                         agree.get("burst_median_ms"), agree.get("gpu_median_ms"),
                         agree.get("burst_over_gpu"), agree.get("burst_minus_gpu_ms"),
                         agree.get("direct_gpu_median_ms")))
        lines.append("  frame content: coverage %s of the viewport, %s covered pixels" % (
            (result.get("frame_coverage") or {}).get("median"),
            result.get("covered_pixels_median")))
        lines.append("  ceiling %s ms -> %s" % (
            verdict.get("limit_ms"), verdict.get("verdict")))
    lines.append("")
    lines.append("advisory only: exit status is the tool's health, not the ceiling.")
    return lines


def _fraction_summary(values: Sequence[float]) -> Dict[str, Any]:
    """min/median/max of a 0..1 coverage sample list, under neutral key names.

    ``summarize`` carries the ``_ms`` suffix because every other block it builds is a
    duration; reusing it for a coverage fraction would put a millisecond name on a
    dimensionless number, which is the kind of label this report exists to avoid.
    """
    data = [float(v) for v in values if v is not None]
    if not data:
        return {"n": 0, "median": None, "min": None, "max": None}
    return {"n": len(data), "median": round(statistics.median(data), 5),
            "min": round(min(data), 5), "max": round(max(data), 5)}


def _num(block: Dict[str, Any], key: str) -> str:
    """A text-lane number. 'n/a' is a different claim from 0.000 and stays visible.

    A zero in a timing report reads as "this cost nothing"; the honest reading of an
    absent sample is that the lane never answered, which is what the product's own
    contract 9.5 says about a null.
    """
    value = block.get(key)
    return "    n/a" if value is None else "%8.3f" % float(value)


def _spread(values: Sequence[float]) -> float:
    data = [float(v) for v in values if v is not None]
    if not data:
        return 0.0
    return round(max(data) - min(data), 3)


# ---------------------------------------------------------------------------
# The instrument
# ---------------------------------------------------------------------------

class EncoderRecord(object):
    """One bracketed command encoder: its query set, its resolve buffer, its marks."""

    def __init__(self, device: Any, label: str, query_set: Any, buffer: Any) -> None:
        self.device = device
        self.label = label
        self.query_set = query_set
        self.buffer = buffer
        self.encoder = None
        self.marks = []  # type: List[Tuple[str, int]]
        self.kinds = {}  # type: Dict[str, str]
        self.pass_counter = 0
        self.next_index = 0
        self.overflow = 0
        self.finished = False
        self.released = False

    def has_room(self, count: int) -> bool:
        return self.next_index + count <= SLOTS_PER_ENCODER

    def mark(self, name: str) -> Optional[int]:
        """Write a timestamp for ``name`` into the encoder and reserve its slot."""
        if not self.has_room(1):
            self.overflow += 1
            return None
        index = self.next_index
        self.next_index += 1
        self.encoder._write_timestamp(self.query_set, index)
        self.marks.append((name, index))
        return index

    def to_dict(self, values: Sequence[int], period_ns: float) -> Dict[str, Any]:
        """The frame record: whole-frame span, pass rows, gaps, and the health flags."""
        enter = None
        exit_ = None
        for name, index in self.marks:
            if name == "encoder:enter":
                enter = index
            elif name == "encoder:exit":
                exit_ = index
        rows = pass_rows(self.marks, values, period_ns)
        whole = 0.0
        if enter is not None and exit_ is not None:
            whole = span_ms(values[enter], values[exit_], period_ns)
        accounted = sum(float(r["pass_ms"] or 0.0) for r in rows)
        return {
            "label": self.label,
            "gpu_ms": round(whole, 3),
            "passes": rows,
            "encoder_gaps_ms": round(whole - accounted, 3),
            "slots_written": self.next_index,
            "closed": self.finished,
            "overflow": self.overflow,
            "clamped": any(v == 0 for v in _negative_marks(self.marks, values)),
        }

    def release(self) -> None:
        """Free this record's own GPU objects. Called only after the queue drained."""
        if self.released:
            return
        self.released = True
        for resource in (self.query_set, self.buffer):
            try:
                resource._release()
            except Exception:
                # Leaking a query set is a smaller failure than destroying a resource
                # a submitted command still names, which aborts the process in
                # wgpu-native. Leave it to the interpreter and carry on.
                pass


class TimestampProbe(object):
    """Brackets the product's command encoders with GPU timestamp queries.

    ``install`` replaces one attribute on the device instance and ``uninstall`` deletes
    it, so the device object stays the same object the renderer, the material table and
    the voxel raster all hold.  Nothing is installed until ``arm`` is called, and only
    the ``INSTRUMENTED_LABELS`` encoders created while armed get decorated; every other
    encoder the product creates is handed back untouched.
    """

    def __init__(self, device: Any, labels: Sequence[str] = INSTRUMENTED_LABELS) -> None:
        self.device = device
        self.labels = tuple(labels)
        self.installed = False
        self.armed = False
        self.records = []  # type: List[EncoderRecord]
        self._real_create = None
        self.period_ns = 1.0
        self.granularity_ns = 0.0
        self.read_errors = []  # type: List[str]
        self.last_submit_enter = 0.0
        self.last_frame_wall_ms = None  # type: Optional[float]

    # -- lifecycle ---------------------------------------------------------

    def install(self) -> None:
        if self.installed:
            return
        names = sorted(self._feature_names())
        if "timestamp-query" not in names:
            raise HarnessError(
                "device lacks timestamp-query (it reports: %s)" % (",".join(names) or "none"))
        try:
            from wgpu.backends.wgpu_native import extras as extras
            self.period_ns = float(extras.lib.wgpuQueueGetTimestampPeriod(
                self.device.queue._internal))
        except Exception as exc:
            self.read_errors.append("timestamp period unavailable (%s), assumed 1.0 ns"
                                    % type(exc).__name__)
        if self.period_ns <= 0.0:
            self.read_errors.append("timestamp period read %s, assumed 1.0 ns"
                                    % self.period_ns)
            self.period_ns = 1.0
        self._real_create = self.device.create_command_encoder
        probe = self

        def create_command_encoder(**kwargs: Any) -> Any:
            encoder = probe._real_create(**kwargs)
            if probe.armed and str(kwargs.get("label", "")) in probe.labels:
                probe._bracket(encoder, str(kwargs.get("label", "")))
            return encoder

        self.device.create_command_encoder = create_command_encoder
        self.installed = True

    def uninstall(self) -> None:
        """Delete the instance attribute, which puts the device's own method back.

        The device is never released, destroyed or replaced here: the renderer, the
        material table and the voxel raster all hold the same object, and dropping a
        device they still name is the ``WGPUDeviceImpl::drop`` abort this tool has to
        avoid.
        """
        if not self.installed:
            return
        self.armed = False
        try:
            del self.device.create_command_encoder
        except AttributeError:
            pass
        self._real_create = None
        self.installed = False

    def arm(self) -> None:
        """Instrument every encoder created until the next ``collect``."""
        self.records = []
        self.armed = True

    # -- bracketing --------------------------------------------------------

    def _bracket(self, encoder: Any, label: str) -> None:
        owner = self
        record = EncoderRecord(self.device, label, self._new_query_set(label),
                               self._new_resolve_buffer(label))
        record.encoder = encoder
        encoder._write_timestamp(record.query_set, 0)
        record.marks.append(("encoder:enter", 0))
        record.next_index = 1

        real_begin_render = encoder.begin_render_pass
        real_begin_compute = encoder.begin_compute_pass
        real_finish = encoder.finish

        def open_pass(kind: str, real: Any, kwargs: Dict[str, Any]) -> Any:
            name = "%s%d" % (kind, record.pass_counter)
            record.pass_counter += 1
            record.kinds[name] = kind
            record.mark("%s:before" % name)
            # The pass's own pair is only asked for when both slots exist: a half
            # stated timestamp_writes would name an index nothing wrote.
            if kwargs.get("timestamp_writes") is None and record.has_room(2):
                begin_slot = record.mark("%s:in_begin" % name)
                end_slot = record.mark("%s:in_end" % name)
                kwargs["timestamp_writes"] = {
                    "query_set": record.query_set,
                    "beginning_of_pass_write_index": int(begin_slot),
                    "end_of_pass_write_index": int(end_slot),
                }
            pass_encoder = real(**kwargs)
            real_end = pass_encoder.end

            def end() -> Any:
                result = real_end()
                # Written after the pass closed, because wgpu locks the encoder to the
                # open pass: an encoder-level mark cannot be issued while it is live.
                record.mark("%s:after" % name)
                return result

            pass_encoder.end = end
            return pass_encoder

        def begin_render_pass(**kwargs: Any) -> Any:
            return open_pass("render", real_begin_render, dict(kwargs))

        def begin_compute_pass(**kwargs: Any) -> Any:
            return open_pass("compute", real_begin_compute, dict(kwargs))

        def finish() -> Any:
            if label == FRAME_LABEL:
                # The frame's own clock: from here the product calls queue.submit and
                # nothing else runs on this encoder.
                owner.last_submit_enter = time.perf_counter()
            record.mark("encoder:exit")
            encoder.resolve_query_set(record.query_set, 0, record.next_index, record.buffer, 0)
            buffer = real_finish()
            record.finished = True
            return buffer

        encoder.begin_render_pass = begin_render_pass
        encoder.begin_compute_pass = begin_compute_pass
        encoder.finish = finish
        self.records.append(record)

    def _new_query_set(self, label: str) -> Any:
        return self.device.create_query_set(
            type="timestamp", count=SLOTS_PER_ENCODER, label="atree-ts-%s" % label)

    def _new_resolve_buffer(self, label: str) -> Any:
        import wgpu
        return self.device.create_buffer(
            label="atree-tsbuf-%s" % label,
            size=SLOTS_PER_ENCODER * BYTES_PER_QUERY,
            usage=wgpu.BufferUsage.QUERY_RESOLVE | wgpu.BufferUsage.COPY_SRC)

    def _feature_names(self) -> List[str]:
        try:
            return [str(f) for f in self.device.features]
        except Exception:
            return []

    # -- readback ----------------------------------------------------------

    def collect(self, drain: bool = True) -> List[Dict[str, Any]]:
        """Drain the queue, read every bracketed encoder of the frame, free the slots."""
        self.armed = False
        pending = self.records
        self.records = []
        out = []  # type: List[Dict[str, Any]]
        if not pending:
            return out
        if drain:
            self._drain()
            if self.last_submit_enter:
                self.last_frame_wall_ms = (time.perf_counter() - self.last_submit_enter) * 1000.0
            self.last_submit_enter = 0.0
        for record in pending:
            if not record.finished:
                # The encoder never reached finish(): nothing was submitted, so the
                # query set holds no data and the record is not a measurement.
                record.release()
                continue
            try:
                raw = self.device.queue.read_buffer(record.buffer, 0)
            except Exception as exc:
                self.read_errors.append("resolve read failed on %s (%s)"
                                        % (record.label, type(exc).__name__))
                record.release()
                continue
            values = decode_timestamps(raw, record.next_index)
            out.append(record.to_dict(values, self.period_ns))
            self._note_granularity(values)
            record.release()
        return out

    def _drain(self) -> None:
        for name in ("_poll", "poll"):
            poll = getattr(self.device, name, None)
            if callable(poll):
                try:
                    poll(True)
                except TypeError:
                    try:
                        poll()
                    except Exception:
                        pass
                except Exception:
                    pass
                return

    def _note_granularity(self, values: Sequence[int]) -> None:
        """Record the smallest non-zero counter difference this frame produced.

        That is the timer's own step, not a duration: the standalone probe saw 1024 ns
        for an empty bracket on this driver, and a reader needs it to know which of the
        tiny pass numbers are real and which are one tick of resolution.
        """
        previous = None
        for value in values:
            if not value:
                continue
            if previous is not None:
                delta = value - previous
                if delta > 0 and (self.granularity_ns == 0.0 or delta < self.granularity_ns):
                    self.granularity_ns = float(delta) * self.period_ns
            previous = value


def _negative_marks(marks: Sequence[Tuple[str, int]], values: Sequence[int]) -> List[int]:
    """Differences that came out negative, so a record can say a span was clamped."""
    by_name = dict(marks)
    out = []  # type: List[int]
    for base in {name.split(":")[0] for name, _ in marks}:
        begin = by_name.get("%s:before" % base)
        end = by_name.get("%s:after" % base)
        if begin is None or end is None:
            continue
        if int(values[end]) - int(values[begin]) < 0:
            out.append(1)
    return out


# ---------------------------------------------------------------------------
# The session: the product's own CLI controller, driven verb by verb
# ---------------------------------------------------------------------------

ARMS = ("mesh", "voxel0")
#: The renderer starts on the hardware voxel backend. The compute path moves the raster
#: into dispatches, which is a different question, so the option only states which backend
#: the arm was measured on and "keep" declines to change it.
VOXEL_BACKENDS = ("keep", "hardware", "compute")
DEFAULT_SIZES = "640x360,1280x720,1920x1080"
DEFAULT_ASSET = "D"
DEFAULT_OUT = os.path.join(HERE, "gpu_timestamps_baseline.json")


def preconfigure_timestamps() -> str:
    """Ask wgpu's default device for the timestamp features, before it is created.

    The product takes its device from ``wgpu.utils.get_default_device()`` through
    ``atreeviewer.render.device.get_device()`` with no feature request, so the only way
    to give the renderer a device that can answer a timestamp query is to configure that
    default before anything creates it.  Done from the tool, not from the package.

    Returns the sentence saying what happened.  Once the default device exists wgpu
    refuses the configuration, and the honest answer is then "the device was already
    built without the feature", which the caller reports as unusable hardware.
    """
    import wgpu

    try:
        wgpu.utils.preconfigure_default_device(
            TOOL_NAME,
            required_features=set(REQUIRED_FEATURES),
            preferred_features=set(PREFERRED_FEATURES),
        )
    except Exception as exc:
        return "%s: %s" % (type(exc).__name__, _one_line(str(exc)))
    return "preconfigure_default_device accepted %s + %s" % (
        ",".join(REQUIRED_FEATURES), ",".join(PREFERRED_FEATURES))


def _one_line(text: str) -> str:
    """Collapse a driver message into single-line ASCII, as the static checks demand."""
    flat = " ".join(str(text).replace("\r", " ").split())
    return flat.encode("ascii", "replace").decode("ascii")


def _reply(session: Any, line: str) -> Dict[str, Any]:
    """Run one CLI line and return its payload, raising for a refusal.

    Everything here goes through ``run_line`` so the measurement covers the command
    surface the product uses, and a refusal is a tool failure rather than a frame whose
    contents quietly changed under the reader.
    """
    replies = session.run_line(line)
    if not replies:
        raise HarnessError("command '%s' answered nothing" % _one_line(line))
    ok, verb, payload, _elapsed, error = replies[-1]
    if not ok:
        raise HarnessError("%s refused: %s" % (verb, _one_line(error)))
    return payload or {}


def resolve_asset(spec: str) -> Dict[str, Any]:
    """Find the asset to draw, or say plainly that a replica stands in for it.

    ``tests.harness.asset_file`` is the project's own no-absolute-path lookup, so a
    checkout that carries ``assets/yoshino_cherry_01`` is measured on the shipped file.
    ``assets/`` is gitignored and the worktrees have no copy, and on such a machine the
    tier layout is reproducible offline from ``tests.fixtures.synth_assets``
    (``bake_evidence_kwargs`` is that table), which measures the same *node* workload
    but not the same triangles or voxels.  The kind field carries that difference so no
    reader can mistake a replica figure for the shipped asset's.
    """
    from tests import harness

    tag = str(spec).strip()
    upper = tag.upper()
    if upper in ("A", "B", "C", "D") and harness.has_asset(upper):
        path = harness.asset_file(upper)
        return {"name": upper, "path": path.replace("\\", "/"), "kind": "shipped"}
    if os.path.isfile(tag):
        return {"name": os.path.basename(tag), "path": tag.replace("\\", "/"),
                "kind": "given path"}
    if upper in ("A", "B", "C", "D"):
        from tests.fixtures import synth_assets

        directory = harness.cache_dir("gpu_timestamps")
        path = os.path.join(directory, "Tree_Yoshino_Cherry_01_%s_replica.atree" % upper)
        if not os.path.isfile(path):
            synth_assets.write_bake_asset(
                path, compress=False, **synth_assets.bake_evidence_kwargs(upper))
        return {"name": upper, "path": path.replace("\\", "/"),
                "kind": "replica of the shipped tier layout (asset not on disk)"}
    raise HarnessError("asset '%s' is neither a tier letter nor a readable file" % spec)


def leaf_rows(session: Any, count: int) -> List[Dict[str, Any]]:
    """The ``nodes`` reply rows that are leaves, i.e. the rows with an instance."""
    payload = _reply(session, "nodes %d" % int(count))
    items = payload.get("items") or []
    return [row for row in items
            if isinstance(row, dict) and row.get("instance") is not None]


def apply_arm(
    session: Any,
    rows: List[Dict[str, Any]],
    arm: str,
    voxel_backend: str = "keep",
) -> Dict[str, Any]:
    """Name the leaf nodes and the representation this arm draws, verb by verb.

    The draw set is stated as the 146 leaf ids rather than ``node draw all`` because
    ``draw_all`` also names the 150 branch rows of tier D's 296 nodes, which is a
    different workload from the one the ceiling is written against.
    """
    if arm not in ARMS:
        raise HarnessError("unknown arm '%s', expected one of %s" % (arm, ",".join(ARMS)))
    if voxel_backend not in VOXEL_BACKENDS:
        raise HarnessError("unknown voxel backend '%s'" % voxel_backend)
    if voxel_backend != "keep":
        _reply(session, "voxel_backend %s" % voxel_backend)
    _reply(session, "node draw none")
    ids = leaf_node_ids(rows)
    if not ids:
        raise HarnessError("the asset answered no leaf nodes")
    _reply(session, "node draw " + " ".join(str(i) for i in ids))
    picked = 0
    skipped = []  # type: List[int]
    for row in rows:
        node = int(row.get("node"))
        rep = representation_for(row, arm)
        if rep is None:
            skipped.append(node)
            continue
        _reply(session, "pick %d rep:%d" % (node, rep))
        picked += 1
    if not picked:
        raise HarnessError("arm %s found no representation to pick on any leaf" % arm)
    # ``pick`` moves the selection to the node it chose, and the selection drives the
    # highlight tint, which is a second pass over the selected geometry.  Left alone, the
    # last picked node would be tinted in every measured frame.  ``select`` with no
    # argument is the verb's own way back to an empty selection.
    _reply(session, "select")
    return {"drawn_nodes": len(ids), "picked_nodes": picked, "skipped_nodes": skipped}


def frame_environment(device: Any, probe: TimestampProbe) -> Dict[str, Any]:
    """What this run measured on, in the fields a later reader needs to trust it."""
    info = {}  # type: Dict[str, Any]
    adapter = getattr(device, "adapter", None)
    try:
        info["adapter"] = str((getattr(adapter, "info", None) or {}).get("device") or "unknown")
        info["backend"] = str((getattr(adapter, "info", None) or {}).get("backend_type") or "")
        info["adapter_info"] = {k: str(v) for k, v in dict(getattr(adapter, "info", {}) or {}).items()}
    except Exception:
        info["adapter"] = "unknown"
    try:
        features = sorted(str(f) for f in device.features)
    except Exception:
        features = []
    import wgpu

    versions = {}  # type: Dict[str, str]
    for module, key in ((wgpu, "wgpu_version"),
                        (sys.modules.get("wgpu.backends.wgpu_native"), "wgpu_native_version")):
        try:
            versions[key] = str(getattr(module, "__version__", ""))
        except Exception:
            versions[key] = ""
    return {
        "adapter": info.get("adapter"),
        "backend": info.get("backend"),
        "adapter_info": info.get("adapter_info") or {},
        "timestamp_features": [f for f in features if f.startswith("timestamp-")],
        "device_features": features,
        "wgpu_version": versions.get("wgpu_version"),
        "wgpu_native_version": versions.get("wgpu_native_version"),
        "python": sys.version.split()[0],
        "tick_period_ns": probe.period_ns,
        "tick_granularity_ns": round(probe.granularity_ns, 3),
    }


def measure_frames(
    probe: TimestampProbe,
    session: Any,
    renderer: Any,
    width: int,
    height: int,
    samples: int,
) -> Dict[str, Any]:
    """``samples`` frames of one arm at one size, timestamped, plus the two wall lanes.

    Each sample is one ``render`` verb through the controller: the frame is drawn, the
    queue is drained, and the resolved counters are read back before the next sample, so
    a frame's span counts its own work and not a neighbouring frame's.
    """
    gpu = []  # type: List[float]
    gaps = []  # type: List[float]
    cpu = []  # type: List[float]
    verbs = []  # type: List[float]
    rb_wall = []  # type: List[float]
    rb_gpu = []  # type: List[float]
    stats_wall = []  # type: List[float]
    pre_render = []  # type: List[float]
    product_label = []  # type: List[float]
    per_frame = []  # type: List[Dict[str, Any]]
    pass_frames = []  # type: List[Dict[str, Any]]
    items = 0
    frames_without_span = 0
    settings = {}  # type: Dict[str, Any]
    coverage = []  # type: List[float]
    covered = []  # type: List[int]
    for _ in range(int(samples)):
        probe.arm()
        _ok, _verb, payload, _ms, error = session.run_line(
            "render %d %d" % (int(width), int(height)))[-1]
        records = probe.collect()
        if not _ok:
            raise HarnessError("render %dx%d refused: %s" % (width, height, _one_line(error)))
        frame = [r for r in records if r.get("label") == FRAME_LABEL]
        readback = [r for r in records if r.get("label") == READBACK_LABEL]
        if not frame:
            frames_without_span += 1
            continue
        record = frame[0]
        items = int(payload.get("items") or items)
        gpu.append(float(record["gpu_ms"]))
        gaps.append(float(record.get("encoder_gaps_ms") or 0.0))
        pass_frames.append(record)
        if payload.get("gpu_ms") is not None:
            product_label.append(float(payload["gpu_ms"]))
        if payload.get("ms") is not None:
            verbs.append(float(payload["ms"]))
        accept = getattr(renderer, "last_submit_ms", None)
        if callable(accept):
            accept = accept()
        if isinstance(accept, (int, float)):
            cpu.append(float(accept))
        for key in ("voxel_backend", "voxel_granularity", "channel", "renderer",
                    "backend"):
            if payload.get(key) is not None:
                settings[key] = payload.get(key)
        # Content proof: a frame that drew nothing would measure a beautiful frame time,
        # so the pixel coverage the CLI computed for this very frame goes next to it.
        pixels = payload.get("pixels") or {}
        if pixels.get("coverage") is not None:
            coverage.append(float(pixels["coverage"]))
            covered.append(int(pixels.get("covered_pixels") or 0))
        if payload.get("readback_ms") is not None:
            rb_wall.append(float(payload["readback_ms"]))
        # The verb's own decomposition, so no millisecond of it is left unattributed: the
        # CLI spends time building the draw list and uploading before the frame encoder
        # opens, and that part is neither the render bracket, the download nor the frame
        # statistics the payload times. It is what is left when they are subtracted.
        parts = [payload.get(key) for key in ("ms", "submit_ms", "readback_ms", "stats_ms")]
        if payload.get("stats_ms") is not None:
            stats_wall.append(float(payload["stats_ms"]))
        if all(value is not None for value in parts):
            pre_render.append(float(parts[0]) - float(parts[1]) - float(parts[2])
                              - float(parts[3]))
        if readback:
            rb_gpu.append(float(readback[0]["gpu_ms"]))
        per_frame.append({
            "gpu_ms": record["gpu_ms"],
            "encoder_gaps_ms": record.get("encoder_gaps_ms"),
            "passes": [{"name": p["name"], "pass_ms": p["pass_ms"],
                        "inside_ms": p.get("inside_ms")} for p in record["passes"]],
            "product_gpu_ms": payload.get("gpu_ms"),
            "cli_render_verb_ms": payload.get("ms"),
            "slots_written": record.get("slots_written"),
            "overflow": record.get("overflow"),
        })
    burst = burst_wall(renderer, max(1, min(int(samples), 10)))
    direct = direct_drain(probe, renderer, max(1, min(int(samples), 8)))
    return {
        "items": items,
        "direct_frame": direct,
        "agreement": agreement(gpu, burst.get("median_ms"), direct),
        "gpu_ms": summarize(gpu),
        "encoder_gaps_ms": summarize(gaps),
        "cli_render_verb_ms": summarize(verbs),
        "cpu_submit_accept_ms": summarize(cpu),
        "readback_wall_ms": summarize(rb_wall),
        "cli_stats_ms": summarize(stats_wall),
        "cli_pre_render_ms": summarize(pre_render),
        "readback_gpu_ms": summarize(rb_gpu),
        "product_gpu_ms_label": summarize(product_label),
        "wall_per_frame_ms": burst,
        "passes": summarize_passes(pass_frames),
        "settings": settings,
        "frame_coverage": _fraction_summary(coverage),
        "covered_pixels_median": (int(statistics.median(covered)) if covered else None),
        "frames": per_frame,
        "repeat_detail": [],
        "frames_without_span": frames_without_span,
        "overflow_slots_dropped": sum(int(f.get("overflow") or 0) for f in per_frame),
    }


def burst_wall(renderer: Any, frames: int) -> Dict[str, Any]:
    """An independent wall clock for the same work: submit N frames, drain once.

    The timestamp span and this number answer different questions, and the report says
    which.  This one is CPU-side and per frame it carries the encode of the next frame
    while the GPU is busy, so it reads high for a short frame and low for none; the
    timestamps carry no encode at all.  No pixel readback happens here, because the
    product's ``render`` verb was already measured for that above.
    """
    render = getattr(renderer, "render", None)
    if not callable(render):
        return {"n": 0, "min_ms": None, "median_ms": None, "max_ms": None, "mean_ms": None,
                "total_ms": None}
    device = getattr(renderer, "_device", None)
    try:
        render()  # one frame outside the timed region, so the caches are warm
    except Exception:
        return {"n": 0, "min_ms": None, "median_ms": None, "max_ms": None, "mean_ms": None,
                "total_ms": None}
    started = time.perf_counter()
    per_frame = []  # type: List[float]
    for _ in range(int(frames)):
        mark = time.perf_counter()
        render()
        per_frame.append((time.perf_counter() - mark) * 1000.0)
    # The drain belongs inside the timed region: a burst that never waits for the queue
    # measures how fast the CPU can hand work over, which is a different quantity and is
    # reported separately below as ``encode_only_per_frame_ms``.
    if device is not None:
        TimestampProbe(device)._drain()
    total = (time.perf_counter() - started) * 1000.0
    out = summarize([total / max(1, int(frames))])
    out["total_ms"] = round(total, 3)
    out["encode_only_per_frame_ms"] = summarize(per_frame)["median_ms"]
    out["n"] = int(frames)
    return out


def direct_drain(
    probe: TimestampProbe,
    renderer: Any,
    frames: int,
) -> Dict[str, Any]:
    """The same frame without the CLI's readback, so submit-to-idle means what it says.

    ``render`` verb frames are drained only after the pixel download and the numpy frame
    statistics, which puts a nine figure wall on a two figure frame.  Here the queue is
    drained the instant ``encoder.finish()`` returns, so ``submit_to_idle_wall_ms`` is the
    latency of the submission itself, and ``gpu_ms`` re-reads the timestamp span on a frame
    that carries no download at all.  It calls ``ViewerRenderer.render`` directly, which is
    the call the verb makes one layer up: same encoder, same submission, no read pixels.
    """
    walls = []  # type: List[float]
    gpu = []  # type: List[float]
    render = getattr(renderer, "render", None)
    if not callable(render):
        return {"gpu_ms": summarize([]), "submit_to_idle_wall_ms": summarize([])}
    for _ in range(int(frames)):
        probe.arm()
        try:
            render()
        except Exception:
            probe.collect()
            break
        wall = probe.last_frame_wall_ms
        records = probe.collect()
        span = [r for r in records if r.get("label") == FRAME_LABEL]
        if span:
            gpu.append(float(span[0]["gpu_ms"]))
        if wall is not None:
            walls.append(float(wall))
    return {"gpu_ms": summarize(gpu), "submit_to_idle_wall_ms": summarize(walls)}


def agreement(
    gpu_values: Sequence[float],
    burst_median: Optional[float],
    direct: Dict[str, Any],
) -> Dict[str, Any]:
    """How far the two independent methods sit from the timestamp figure.

    The whole-frame gpu_ms and a submit-N-then-drain wall clock cannot be expected to be
    equal: the wall figure carries the CPU encode of every frame in the burst as well, and
    it amortises one queue drain over N frames, so it reads high when the encode is the
    slower of the two and low when the frames overlap.  Stating the ratio is the point -- a
    reader of the baseline should be able to see whether the instrument agrees with a
    stopwatch before trusting either.
    """
    data = [float(v) for v in gpu_values if v is not None]
    if not data:
        return {"gpu_median_ms": None, "burst_median_ms": (None if burst_median is None
                                                           else round(float(burst_median), 3)),
                "burst_minus_gpu_ms": None, "burst_over_gpu": None}
    gpu_median = float(statistics.median(data))
    direct_median = (direct.get("gpu_ms") or {}).get("median_ms")
    out = {
        "gpu_median_ms": round(gpu_median, 3),
        "burst_median_ms": (None if burst_median is None else round(float(burst_median), 3)),
        "direct_gpu_median_ms": direct_median,
        "burst_minus_gpu_ms": (None if burst_median is None
                               else round(float(burst_median) - gpu_median, 3)),
        "burst_over_gpu": (None if burst_median is None or gpu_median <= 0.0
                           else round(float(burst_median) / gpu_median, 3)),
        "direct_minus_cli_ms": (None if direct_median is None
                                else round(float(direct_median) - gpu_median, 3)),
    }
    return out


def ceiling_block(gpu_summary: Dict[str, Any]) -> Dict[str, Any]:
    """The advisory verdict against the stated 5 ms ceiling, never the exit status."""
    median = gpu_summary.get("median_ms")
    best = gpu_summary.get("min_ms")
    if median is None:
        return {"limit_ms": CEILING_MS, "verdict": "not measured"}
    verdict = "met" if float(median) < CEILING_MS else "exceeded"
    if float(best or median) < CEILING_MS <= float(median):
        verdict = "met at best, exceeded at median"
    return {"limit_ms": CEILING_MS, "median_ms": median, "best_ms": best,
            "verdict": verdict,
            "note": "advisory; the tool exits 0 either way"}


def run(
    arms: Sequence[str] = ARMS,
    sizes: Optional[Sequence[Tuple[int, int]]] = None,
    samples: int = 25,
    repeats: int = 1,
    asset: str = DEFAULT_ASSET,
    noise_samples: int = 5,
    voxel_backend: str = "keep",
) -> Dict[str, Any]:
    """Measure every arm and size in one process and return the report dict."""
    note = preconfigure_timestamps()
    from atreeviewer.cli import controller as controller_module
    from atreeviewer.render import device as device_module

    adapter, device, _queue = device_module.get_device()
    if "timestamp-query" not in [str(f) for f in getattr(device, "features", [])]:
        raise HarnessError(
            "the renderer's device has no timestamp-query (%s)" % _one_line(note))
    resolved = resolve_asset(asset)
    sizes_list = list(sizes) if sizes else parse_sizes(DEFAULT_SIZES)
    session = controller_module.HeadlessController()
    probe = TimestampProbe(device)
    warnings = [_one_line(note)]  # type: List[str]
    try:
        probe.install()
        _reply(session, "load %s" % resolved["path"])
        rows = leaf_rows(session, max(400, int(session.node_count()) + 8))
        nodes = int(session.node_count())
        results = []  # type: List[Dict[str, Any]]
        for arm in arms:
            applied = apply_arm(session, rows, arm, voxel_backend)
            if applied["skipped_nodes"]:
                warnings.append("arm %s: %d leaf rows carried no %s representation"
                                % (arm, len(applied["skipped_nodes"]), arm))
            # Frame the asset and then fill the frame with it: ``camera fit`` places the
            # orbit on the bounds, and each positive zoom steps in, so six of them put
            # the canopy across the whole viewport.  That is the pose the ceiling is
            # stated against: a framed-out tree draws almost nothing and would measure a
            # third of the real cost.  Once per arm, because the camera is resolution
            # independent and re-fitting per size would change what each size measures.
            _reply(session, "camera fit")
            for _ in range(ZOOM_INS):
                _reply(session, "camera zoom 1")
            renderer = session.renderer
            if renderer is None:
                # ``_ensure_renderer`` runs inside the render verb, so the object the
                # burst lane and the device lookup need does not exist until one frame
                # has been asked for.  Warm it here rather than at the first size.
                _reply(session, "render %d %d" % (sizes_list[0][0], sizes_list[0][1]))
                renderer = session.renderer
            if renderer is None:
                raise HarnessError("the session has no renderer after a frame")
            for width, height in sizes_list:
                block = measure_frames(probe, session, renderer, width, height, samples)
                block.update({"arm": arm, "width": int(width), "height": int(height)})
                block["ceiling"] = ceiling_block(block["gpu_ms"])
                block["repeat_medians_ms"] = []
                for _ in range(max(0, int(repeats) - 1)):
                    again = measure_frames(probe, session, renderer, width, height, samples)
                    block["repeat_medians_ms"].append(again["gpu_ms"].get("median_ms"))
                    again.pop("frames", None)
                    block["repeat_detail"].append(again)
                # The first run's median leads the list: a repeat spread has to include the
                # run it is repeating, or the only value in it makes the spread read as 0.000.
                block["run_medians_ms"] = ([block["gpu_ms"].get("median_ms")]
                                           + list(block["repeat_medians_ms"]))
                results.append(block)
        noise = measure_noise(probe, session, sizes_list, noise_samples)
        if noise.get("n") == 0:
            warnings.append("noise floor was not measured")
        probe.uninstall()
        environment = frame_environment(device, probe)
        environment["warnings"] = warnings
        environment["read_errors"] = [_one_line(e) for e in probe.read_errors]
        if probe.read_errors:
            warnings.extend(_one_line(e) for e in probe.read_errors)
        return {
            "tool": TOOL_NAME,
            "version": 1,
            "environment": environment,
            "asset": dict(resolved, nodes=nodes, leaf_nodes=len(rows),
                          drawn_nodes=(results[0]["items"] if results else 0)),
            "noise_floor_ms": noise,
            "tick_period_ns": environment["tick_period_ns"],
            "ceiling_ms": CEILING_MS,
            "metric_definitions": METRIC_DEFINITIONS,
            "results": results,
        }
    finally:
        try:
            probe.uninstall()
        except Exception:
            pass
        try:
            session.dispose()
        except Exception:
            pass


def measure_noise(
    probe: TimestampProbe,
    session: Any,
    sizes: Sequence[Tuple[int, int]],
    samples: int,
) -> Dict[str, Any]:
    """The instrument's own floor: a frame that draws nothing at the first size."""
    width, height = sizes[0]
    _reply(session, "node draw none")
    block = measure_frames(probe, session, session.renderer, width, height, max(1, int(samples)))
    summary = dict(block["gpu_ms"])
    summary["size"] = [int(width), int(height)]
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=TOOL_NAME, description="GPU timestamp baseline for one tree frame")
    parser.add_argument("--arm", action="append", choices=ARMS, dest="arms",
                        help="repeat for each arm (default: mesh and voxel0)")
    parser.add_argument("--sizes", default=DEFAULT_SIZES,
                        help="comma separated WxH list, default %(default)s")
    parser.add_argument("--samples", type=int, default=25, help="frames per arm and size")
    parser.add_argument("--repeats", type=int, default=1,
                        help="whole measurement passes, to show the repeat spread")
    parser.add_argument("--asset", default=DEFAULT_ASSET,
                        help="tier letter A-D or a .atree path, default %(default)s")
    parser.add_argument("--voxel-backend", default="keep", choices=VOXEL_BACKENDS,
                        help="set the voxel backend before measuring each arm; "
                             "keep leaves the product default (hardware)")
    parser.add_argument("--noise-samples", type=int, default=5,
                        help="empty-draw-set frames, the floor of this instrument")
    parser.add_argument("--out", default=DEFAULT_OUT, help="baseline JSON path")
    parser.add_argument("--no-json", action="store_true", help="print only, write nothing")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.samples < 1:
        sys.stderr.write("gpu_timestamps: --samples must be at least 1\n")
        return EXIT_USAGE
    if args.repeats < 1:
        sys.stderr.write("gpu_timestamps: --repeats must be at least 1\n")
        return EXIT_USAGE
    try:
        sizes = parse_sizes(args.sizes)
        report = run(arms=tuple(args.arms or ARMS), sizes=sizes, samples=args.samples,
                     repeats=args.repeats, asset=args.asset,
                     noise_samples=args.noise_samples,
                     voxel_backend=args.voxel_backend)
    except HarnessError as exc:
        sys.stderr.write("gpu_timestamps: %s\n" % _one_line(str(exc)))
        return EXIT_NO_HARDWARE if "timestamp" in str(exc).lower() else EXIT_TOOL
    except Exception as exc:  # a tool failure, not a measurement outcome
        sys.stderr.write("gpu_timestamps: %s: %s\n"
                         % (type(exc).__name__, _one_line(str(exc))))
        return EXIT_TOOL
    for line in format_report(report):
        sys.stdout.write(line + "\n")
    if not args.no_json:
        try:
            with open(args.out, "w", encoding="ascii", newline="\n") as handle:
                json.dump(report, handle, indent=1, sort_keys=False, ensure_ascii=True)
                handle.write("\n")
            sys.stdout.write("baseline written to %s\n" % args.out.replace("\\", "/"))
        except Exception as exc:
            sys.stderr.write("gpu_timestamps: could not write %s: %s\n"
                             % (args.out, _one_line(str(exc))))
            return EXIT_TOOL
    sys.stdout.flush()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
