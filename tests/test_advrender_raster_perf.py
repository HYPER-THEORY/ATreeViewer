"""The visibility lane's own accounting: what its milliseconds are allowed to be made of.

``tools/gpu_frame_time.py`` prints one number per render pass, and it gets the name it prints
from the pass's own ``label`` -- an unlabelled pass is numbered by submission order, so the
ARP visibility raster reported as ``pass_0`` and its slot moved whenever a stage above it
started or stopped opening a pass. A lane that cannot be named cannot be attributed, and the
measurements behind ``cache/handoff/dev1.md`` are all attributions. What this file pins:

* every pass the ARP side opens names itself, so no ARP lane can fall back to a position;
* the visibility pass submits every row it was handed, exactly once, with all its slots --
  the pass' cost is linear in the index slots it submits, so a dropped row would read as a
  speed-up and a batched row would read as a cost. With ``vis.cells`` on -- which is the
  shipped default -- a VOXEL row is handed to the box cull instead and this bullet describes
  the indexed form the cull leaves behind, so the cases here ask for it with the switch off;
* one ``set_bind_group`` and one draw per GROUP, because rows that share an index range, a
  payload and a cull answer are one call carrying one instance per placement. The per-draw
  bracket (about 0.7 microseconds of GPU time for each of the reference asset's 292 rows) priced
  those calls near 0.15 ms; measured across the change, 292 calls becoming 6 moved the lane from
  0.9359 ms to 0.9185 ms -- p10 over 245 timed frames per side, tier D leaves at 1280x720, a card
  sampled at 2520 MHz. The host cost is real and the GPU span does not wait for it, so this file
  pins the commands and only ``tools/gpu_frame_time.py`` may say the milliseconds.

The CPU-level cases run against the recorder ``tests/test_advrender_visibility.py`` already
uses, so no device is needed and no GPU frame is timed here.
"""

from __future__ import annotations

import os
import re
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_advrender_visibility as visibility_cases  # noqa: E402

from atreeviewer.render.advrender import raster as raster_module  # noqa: E402

ADVRENDER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "atreeviewer", "render", "advrender")
_OPEN = re.compile(r"\.begin_(render|compute)_pass\(")


class _Recorder(object):
    """A render pass that keeps every call, in order, with its arguments."""

    def __init__(self, bound, kwargs):
        # type: (list, dict) -> None
        self.bound = bound
        self.kwargs = kwargs
        self.ops = []
        self.current = None

    def set_viewport(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_viewport", args))

    def set_scissor_rect(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_scissor_rect", args))

    def set_bind_group(self, group, bundle, offsets=None):
        # type: (object, object, object) -> None
        self.ops.append(("set_bind_group", (int(group), bundle, tuple(offsets or ()))))

    def set_pipeline(self, pipeline):
        # type: (object) -> None
        self.current = pipeline
        self.ops.append(("set_pipeline", pipeline))
        self.bound.append(pipeline)

    def set_vertex_buffer(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_vertex_buffer", args))

    def set_index_buffer(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_index_buffer", args))

    def draw(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("draw", args))

    def draw_indexed(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("draw_indexed", args))

    def draw_indirect(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("draw_indirect", args))

    def end(self):
        # type: () -> None
        pass


class _ComputeRecorder(object):
    """The cull dispatch's ledger: the grid it was asked for, in the encoder's own order."""

    def __init__(self, label, ops):
        # type: (object, list) -> None
        self.label = label
        self.ops = ops

    def set_pipeline(self, pipeline):
        # type: (object) -> None
        self.ops.append(("set_compute_pipeline", (pipeline,)))

    def set_bind_group(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("set_compute_bind_group", args))

    def dispatch_workgroups(self, *args, **kwargs):
        # type: (*object, **object) -> None
        self.ops.append(("dispatch_workgroups", args))

    def end(self):
        # type: () -> None
        self.ops.append(("end_compute_pass", (self.label,)))


class _RecordingEncoder(object):
    """``_CpuEncoder`` that keeps the ``begin_render_pass`` keyword set.

    It also has to answer the three calls the box cull makes -- ``clear_buffer``,
    ``begin_compute_pass`` and the compute pass' ``dispatch_workgroups`` -- because the
    default parameter state offers every voxel row to that cull, and an encoder that cannot
    follow the encode raises instead of recording. ``ops`` is the whole submission in order,
    render passes and compute passes together, which is what the ordering cases read.
    """

    def __init__(self, bound, binds):
        # type: (list, list) -> None
        self.bound = bound
        self.binds = binds
        self.passes = []
        self.ops = []

    def begin_render_pass(self, **kwargs):
        # type: (**object) -> _Recorder
        record = _Recorder(self.bound, kwargs)
        self.passes.append(record)
        self.ops.append(("begin_render_pass", (kwargs.get("label"),)))
        return record

    def clear_buffer(self, buffer, offset=0, size=None):
        # type: (object, int, object) -> None
        self.ops.append(("clear_buffer", (getattr(buffer, "label", ""), int(offset), size)))

    def begin_compute_pass(self, **kwargs):
        # type: (**object) -> _ComputeRecorder
        record = _ComputeRecorder(kwargs.get("label"), self.ops)
        self.ops.append(("begin_compute_pass", (kwargs.get("label"),)))
        return record


def _encode(stage, records, indexed=True, answers=None, cells=False):
    # type: (object, tuple, bool, object, bool) -> tuple
    """``(pass records, stats, notes)`` for one visibility encode of ``records``.

    ``indexed`` selects the device: with ``primitive-index`` the stage binds the merged
    streams and draws the index ranges grouped by payload, without it every row becomes a
    bare ``draw``. The recorder is hung on the device instance rather than subclassed, because
    the stage asks the device for its encoder and nothing else about it. ``answers``, when
    given, is the per-row ``screen_rect`` table the cull reads.

    ``_cull_context`` builds its own one-line-per-flag rows, so the row list is replaced on
    the draw set afterwards -- which is the only way to ask about offsets, counts and slots,
    the three things the submission accounting is made of.

    ``cells`` defaults to off, and that is a statement about what this file measures. Every
    case here prices the GROUPED INDEXED submission -- one bind group and one ``draw_indexed``
    per payload group, every row handed over exactly once -- and the box cull takes the voxel
    rows away from that form and puts them behind one indirect call whose surviving count only
    the GPU knows. ``tools/gpu_frame_time.py`` is what measures the culled shape, and
    ``tests/test_advrender_visibility.py`` pins the commands it encodes. The recorder can follow
    the culled encode either way, which is what ``cells=True`` is for.
    """
    device = _recording_device(indexed)
    flags = tuple((bool(int(row.flags) & raster_module.ARP_FLAG_VOXEL),
                   bool(int(row.flags) & raster_module.ARP_FLAG_TWO_SIDED))
                  for row in records)
    ctx = visibility_cases._cull_context(flags)
    ctx.draws.records = tuple(records)
    state = dict(getattr(ctx, "state", None) or {})
    state["vis.cells"] = bool(cells)
    ctx.state = state
    if answers is not None:
        ctx.draws.screen_rect = lambda index, _ctx: answers[index]
    stage.ensure(ctx)
    encoder = _RecordingEncoder(device.bound, device.binds)
    device.create_command_encoder = lambda **kwargs: encoder
    stage.encode(device.create_command_encoder(), ctx, ctx.targets)
    return list(encoder.passes), stage.stats(), stage.notes()


def _recording_device(indexed=True):
    # type: (bool) -> object
    """A stand-in device that names the buffers it hands out and keeps every write.

    ``_CpuBuffer`` records a size and a usage and nothing else, and the two buffers the
    grouped draw writes are only identifiable by what they were labelled -- so the label is
    put back on the object here rather than in the shared stand-in, which a dozen other cases
    build their draw sets with.

    Returns the device, with ``device.writes`` the list of ``(label, offset, bytes)`` every
    ``write_buffer`` produced, oldest first.
    """
    device = (visibility_cases._FeatureDevice(("primitive-index",)) if indexed
              else visibility_cases._CullDevice())
    built = device.create_buffer
    writes = []

    def create_buffer(**kwargs):
        buffer = built(**kwargs)
        buffer.label = str(kwargs.get("label") or "")
        return buffer

    def write_buffer(buffer, offset, payload, *args, **kwargs):
        writes.append((getattr(buffer, "label", ""), int(offset), bytes(payload)))
        return device_write(buffer, offset, payload, *args, **kwargs)

    device_write = device.write_buffer
    device.create_buffer = create_buffer
    device.write_buffer = write_buffer
    device.writes = writes
    return device


def _written(device, label):
    # type: (object, str) -> list
    """Every ``(offset, bytes)`` this device was asked to write into ``label``."""
    return [(offset, payload) for name, offset, payload in device.writes if name == label]


class ArpVisibilityLaneNameTest(unittest.TestCase):
    """ARP's passes carry names, so the timing tool never has to fall back to a position."""

    def _unlabelled(self):
        # type: () -> list
        """``(file, line)`` for every pass this side opens without a ``label``."""
        offenders = []
        for name in sorted(os.listdir(ADVRENDER)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(ADVRENDER, name)
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            for match in _OPEN.finditer(text):
                # The call's own argument list, up to the closing parenthesis. Nested calls
                # inside the arguments are not expected here, and a label is a literal.
                tail = text[match.end():match.end() + 1200]
                depth = 1
                span = []
                for char in tail:
                    if char == "(":
                        depth += 1
                    elif char == ")":
                        depth -= 1
                        if not depth:
                            break
                    span.append(char)
                arguments = "".join(span)
                if "label=" not in arguments:
                    offenders.append((name, text[:match.start()].count("\n") + 1))
        return offenders

    def test_no_advrender_pass_is_unlabelled(self):
        # type: () -> None
        offenders = self._unlabelled()
        self.assertEqual(offenders, [],
                         "these passes would print as pass_N in tools/gpu_frame_time.py: %s"
                         % (offenders,))

    def test_the_three_visibility_lanes_name_themselves(self):
        # type: () -> None
        """``arp_vis_visibility``, ``arp_vis_ground``, ``arp_vis_shade``.

        The names are the lane keys of the timing record, so renaming one is a reporting
        change, not a refactor: an old table and a new table would then describe different
        rows with the same words.
        """
        wanted = {
            "ArpVisibilityStage": "arp_vis_visibility",
            "ArpGroundStage": "arp_vis_ground",
            "ArpShadeStage": "arp_vis_shade",
        }
        path = os.path.join(ADVRENDER, "raster.py")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        for cls, label in wanted.items():
            start = text.index("class %s(" % cls)
            body = text[start:text.index("\nclass ", start + 1) if
                       "\nclass " in text[start + 1:] else len(text)]
            self.assertIn('label="%s",' % label, body,
                          "%s opens its pass without the %s lane name" % (cls, label))

    def test_the_visibility_pass_is_opened_for_an_empty_draw_set(self):
        # type: () -> None
        """Zero rows still clear the id buffer, and still report under the lane name.

        ``arp_ground.wgsl`` reads that clear as sky, so a stage that skipped the pass when it
        had nothing to draw would change the picture; the label has to be there either way.
        """
        stage = raster_module.ArpVisibilityStage(visibility_cases._FeatureDevice(
            ("primitive-index",)))
        try:
            passes, stats, notes = _encode(stage, ())
            self.assertEqual(notes, [], notes)
            self.assertEqual(len(passes), 1, passes)
            self.assertEqual(passes[0].kwargs.get("label"), "arp_vis_visibility")
            self.assertEqual(stats["draws"], 0, stats)
        finally:
            stage.dispose()


class ArpVisibilitySubmissionTest(unittest.TestCase):
    """What the pass submits per frame: every row, once, whole, at one bind and one draw."""

    #: voxel, two_sided -- the four combinations the variant table names.
    FLAGS = ((True, True), (False, True), (True, False), (False, False))

    def _rows(self):
        # type: () -> tuple
        """The four variants, at offsets that stay inside the stand-in's 4096 byte streams."""
        return tuple(
            visibility_cases._Record(index_count=count, voxel=voxel, two_sided=two_sided,
                                     index_base=base, vertex_base=base // 3)
            for (voxel, two_sided), count, base in zip(
                self.FLAGS, (36, 108, 72, 36), (0, 36, 144, 216)))

    def test_every_row_is_submitted_exactly_once(self):
        # type: () -> None
        """No dropped row and no merged row: the sum of the slots is the sum of the rows.

        The pass' milliseconds are linear in submitted index slots -- halving the slots of a
        frame halves its time, and a quarter of them is a quarter of it, both measured on the
        reference asset -- so a change that "wins" time by submitting less than it was handed
        is a picture change. This is that invariant, at the row level.
        """
        rows = self._rows()
        stage = raster_module.ArpVisibilityStage(visibility_cases._FeatureDevice(
            ("primitive-index",)))
        try:
            passes, stats, notes = _encode(stage, rows)
            self.assertEqual(notes, [], notes)
            ops = [args for name, args in passes[0].ops if name == "draw_indexed"]
            self.assertEqual(len(ops), len(rows), passes[0].ops)
            self.assertEqual([args[0] for args in ops],
                             [row.index_count for row in rows],
                             "a row submitted a different slot count than it owns")
            self.assertEqual(stats["draws"], len(rows), stats)
            self.assertEqual(stats["index_slots"],
                             sum(row.index_count for row in rows), stats)
            self.assertEqual(stats["primitives"], stats["index_slots"] // 3, stats)
        finally:
            stage.dispose()

    def test_one_bind_group_and_one_draw_per_group(self):
        # type: () -> None
        """The host-side floor: a GROUP costs one scratch lane, one bind and one draw.

        ``binding 5`` is a dynamic offset, so the lane it names has to walk something the pass
        can enumerate cheaply. Per row it walked the record index; grouped it walks the GROUP
        index, and the group lanes are appended after the row lanes in the same buffer, so
        ``(len(rows) + group) * SCRATCH_STRIDE`` -- a multiple of the stride, which is what
        ``min_uniform_buffer_offset_alignment`` requires, and past every lane the shipped
        raster is still reading by record index.

        These four rows are four groups, because four different ``index_base`` values are four
        different index ranges and one call carries one range. That is the reference asset in
        miniature: 292 rows of it are 6 groups. The per-draw bracket said each of the 286 calls
        that disappeared cost about 0.7 microseconds, which is a tenth to a fifth of a
        millisecond of a one-millisecond pass; the lane moved by 0.017 ms instead (0.9359 to
        0.9185 at p10), because that host cost hides behind a queue this deep rather than landing
        in the GPU span. What this case guards is therefore the COMMANDS, not their price: a loop
        that bound per node, or rebound the merged streams per row, would put them back and the
        counters would say so.
        """
        rows = self._rows()
        stage = raster_module.ArpVisibilityStage(_recording_device())
        try:
            passes, stats, notes = _encode(stage, rows)
            self.assertEqual(notes, [], notes)
            ops = passes[0].ops
            zero = [args for name, args in ops if name == "set_bind_group"
                    and args[0] == 0]
            stride = raster_module.SCRATCH_STRIDE
            self.assertEqual([args[2] for args in zero],
                             [((len(rows) + index) * stride,)
                              for index in range(len(rows))],
                             "the group lane does not walk the groups")
            for offsets in [args[2] for args in zero]:
                self.assertEqual(len(offsets), 1, offsets)
                self.assertEqual(offsets[0] % stride, 0, offsets)
            draws = [name for name, _ in ops if name in ("draw", "draw_indexed")]
            self.assertEqual(draws, ["draw_indexed"] * len(rows), ops)
            self.assertEqual(stats["draw_calls"], len(rows), stats)
            self.assertEqual(stats["draws"], len(rows), stats)
            self.assertEqual(stats["instances"], len(rows), stats)
            self.assertEqual(len([1 for name, _ in ops if name == "set_vertex_buffer"]), 1,
                             "the merged streams are rebound inside the draw loop")
            self.assertNotIn("vertex_slots", stats, stats)
        finally:
            stage.dispose()

    #: Six placements of ONE payload: the same range, the same variant, six transforms.
    def _shared(self, count=6, index_count=36, base=0, **kwargs):
        # type: (int, int, int, **object) -> tuple
        return tuple(
            visibility_cases._Record(index_count=index_count, index_base=base,
                                     vertex_base=base // 3, params_row=row, **kwargs)
            for row in range(count))

    def test_placements_that_share_a_payload_are_one_call(self):
        # type: () -> None
        """Six rows, one index range, one pipeline: ``instanceCount`` 6 and one ``draw_indexed``.

        This is what the reference asset is made of -- three payloads carry its 146 nodes --
        and it is the reason the pass stops paying a call per placement. The count argument
        stays the range's own length, because the range is the thing the instances share.
        """
        rows = self._shared()
        stage = raster_module.ArpVisibilityStage(_recording_device())
        try:
            passes, stats, notes = _encode(stage, rows)
            self.assertEqual(notes, [], notes)
            ops = [args for name, args in passes[0].ops if name == "draw_indexed"]
            self.assertEqual(len(ops), 1, passes[0].ops)
            self.assertEqual(ops[0], (rows[0].index_count, len(rows),
                                      rows[0].index_base, rows[0].vertex_base, 0), ops)
            self.assertEqual(stats["draw_calls"], 1, stats)
            self.assertEqual(stats["instances"], len(rows), stats)
            self.assertEqual(stats["draws"], len(rows), stats)
            self.assertEqual(stats["index_slots"],
                             rows[0].index_count * len(rows), stats)
            self.assertEqual(stats["primitives"], stats["index_slots"] // 3, stats)
        finally:
            stage.dispose()

    def test_two_payloads_and_two_variants_are_three_calls(self):
        # type: () -> None
        """Grouping is keyed on the call's arguments, so anything that differs splits it.

        A second range is a second ``index_base`` and a second ``prim_base``; a second variant
        is a second pipeline, and ``set_pipeline`` is bound once per call. Neither is allowed to
        borrow the other's instances, which is what these six rows become three calls for.
        """
        rows = (self._shared(count=3)
                + self._shared(count=2, base=108)
                + self._shared(count=1, voxel=True))
        stage = raster_module.ArpVisibilityStage(_recording_device())
        try:
            passes, stats, notes = _encode(stage, rows)
            self.assertEqual(notes, [], notes)
            ops = [args for name, args in passes[0].ops if name == "draw_indexed"]
            self.assertEqual([args[1] for args in ops], [3, 2, 1], ops)
            self.assertEqual([(args[2], args[3]) for args in ops],
                             [(0, 0), (108, 36), (0, 0)], ops)
            self.assertEqual(stats["draw_calls"], 3, stats)
            self.assertEqual(stats["draws"], len(rows), stats)
            self.assertEqual(stats["instances"], len(rows), stats)
        finally:
            stage.dispose()

    def test_the_placement_list_holds_row_numbers_and_the_lane_points_at_them(self):
        # type: () -> None
        """The ids a texel carries are written from row numbers, so those are what travel.

        Two writes make the grouped frame: the placement list at g0 b6 and this frame's group
        lanes, appended after the row lanes of the scratch array. Each lane's ``x`` is where
        its group starts in the list, and each list entry is a row of ``arp_draws`` -- the row
        whose ``params_row``, ``prim_base`` and ``node`` the shader then reads out of the draw
        table, which is why the entry has to be a row number and not a placement index or an
        instance ordinal. Grouping that renumbered rows would put a leaf card's id on a
        fragment that the shading pass resolves against a box.
        """
        rows = (self._shared(count=3)
                + self._shared(count=2, base=108, voxel=True))
        device = _recording_device()
        stage = raster_module.ArpVisibilityStage(device)
        try:
            passes, _stats, notes = _encode(stage, rows)
            self.assertEqual(notes, [], notes)
            stride = raster_module.SCRATCH_STRIDE
            instances = _written(device, "arp-visibility-instances")
            self.assertEqual(len(instances), 1, instances)
            offset, payload = instances[0]
            self.assertEqual(offset, 0, payload)
            self.assertEqual(struct.unpack("<%dI" % (len(payload) // 4), payload),
                             tuple(range(len(rows))),
                             "the placement list is not the table rows, in submission order")
            lanes = [p for o, p in _written(device, "arp-visibility-scratch") if o > 0]
            self.assertEqual(len(lanes), 1, _written(device, "arp-visibility-scratch"))
            # One SCRATCH_STRIDE byte entry per group, its first four u32s the lane.
            first = struct.unpack("<4I", lanes[0][0:raster_module.SCRATCH_BYTES])
            second = struct.unpack("<4I", lanes[0][stride:stride + raster_module.SCRATCH_BYTES])
            self.assertEqual(first, (0, 3, 0, 0), "the first group's lane: %r" % (first,))
            self.assertEqual(second, (3, 2, 36, 0), "the second group's lane: %r" % (second,))
            # One group 0 bind per call, at the lane the group was appended to.
            zero = [args[2] for name, args in passes[0].ops
                    if name == "set_bind_group" and args[0] == 0]
            self.assertEqual(zero, [((len(rows)) * stride,), ((len(rows) + 1) * stride,)], zero)
        finally:
            stage.dispose()

    def test_a_culled_placement_is_compacted_out_of_its_group(self):
        # type: () -> None
        """The cull runs per row, and the call carries what is left of the group.

        A group is a PAYLOAD, and one payload's placements point all over the scene, so a group
        is never dropped because one of its rows missed: the surviving rows keep their own
        entries, the call's ``instanceCount`` is the number that survived, and the placement
        list this frame writes holds exactly those row numbers in order. That is also the
        ``primitive_index`` rule holding: an instance that is absent cannot shift the ids of
        the instances that are not, because each one is addressed by its own lane entry.
        """
        rows = self._shared(count=4)
        answers = [(0, 0, 4, 4), None, (1, 1, 0, 0), (0, 0, 2, 2)]
        device = _recording_device()
        stage = raster_module.ArpVisibilityStage(device)
        try:
            _passes, stats, notes = _encode(stage, rows, answers=answers)
            self.assertEqual(notes, [], notes)
            ops = [args for name, args in _passes[0].ops if name == "draw_indexed"]
            self.assertEqual(len(ops), 1, _passes[0].ops)
            self.assertEqual(ops[0][1], 3, ops)
            self.assertEqual(stats["draws_culled"], 1, stats)
            self.assertEqual(stats["draws"], 3, stats)
            self.assertEqual(stats["instances"], 3, stats)
            self.assertEqual(stats["index_slots"], rows[0].index_count * 3, stats)
            payload = _written(device, "arp-visibility-instances")[0][1]
            self.assertEqual(struct.unpack("<%dI" % (len(payload) // 4), payload), (0, 1, 3),
                             "the culled row is still in the placement list")
        finally:
            stage.dispose()

    def test_a_frame_that_drew_grouped_still_costs_the_same_vertex_work(self):
        # type: () -> None
        """Grouping buys calls, not invocations, and the ledger says so.

        The pass is bound by what its vertex stage is asked to do, which a grouped call does
        not reduce: 24.2 million index slots of the reference asset are still 24.2 million, in
        six calls instead of 292. So ``index_slots``, ``primitives`` and ``vertex_records``
        have to add up the same over instances as they did over separate calls, or the
        speed-up that the timing run shows would be a coverage loss that the timing run cannot
        see. ``@builtin(primitive_index)`` restarting at 0 for every instance -- measured, in
        ``arp_mesh_indexed.wgsl`` -- is the third part of that same claim.
        """
        rows = self._shared(count=5, index_count=36, voxel=True)
        stage = raster_module.ArpVisibilityStage(_recording_device())
        try:
            _passes, stats, _notes = _encode(stage, rows)
            self.assertEqual(stats["vertex_records"], 5 * (36 // 36) * 8, stats)
            self.assertEqual(stats["index_slots"], 5 * 36, stats)
            self.assertEqual(stats["primitives"], 5 * 12, stats)
            self.assertEqual(stats["draw_calls"], 1, stats)
        finally:
            stage.dispose()
        # A mesh row of the same table is counted at its index slots, because nothing in
        # ``ArpDraw`` says how far its list shares records. A fresh stage, so the counters
        # above cannot add to the ones below.
        stage = raster_module.ArpVisibilityStage(_recording_device())
        try:
            _passes, stats, _notes = _encode(stage, self._shared(count=2, index_count=120,
                                                                 base=72))
            self.assertEqual(stats["vertex_records"], 2 * 120, stats)
            self.assertEqual(stats["primitives"], 2 * 40, stats)
        finally:
            stage.dispose()

    def test_the_cull_of_a_box_row_is_the_cull_of_a_closed_solid(self):
        # type: () -> None
        """Boxes cull their backs whatever the material says; sheets do not.

        Half of a box soup's triangles are the faces a closed box never shows, and the timing
        of the reference asset's LOD0 arm says skipping them is worth eight per cent of the
        pass, so the rule is worth keeping pinned where the cost is.
        """
        for voxel, two_sided, want in ((True, True, "back"), (True, False, "back"),
                                       (False, True, "none"), (False, False, "back")):
            mode = raster_module.ArpVisibilityStage._cull_mode(voxel, two_sided)
            self.assertEqual(str(mode).rsplit(".", 1)[-1], want,
                             "voxel=%s two_sided=%s culled %s" % (voxel, two_sided, mode))

    def test_a_row_the_frame_cannot_reach_is_not_submitted(self):
        # type: () -> None
        """Frustum culling: the one submission cut that cannot change a texel.

        A row whose projected box has no area covers no texel, and the shading pass already
        scissors on that same rect, so drawing it in the visibility pass is time spent on work
        no picture can show. Two answers must NOT cull, and this case is the whole reason the
        rule is a cull and not a filter: ``None`` from ``screen_rect`` is "the frame cannot say"
        (no world box, a box behind the eye, a box across the eye plane, an unreadable camera),
        and a visibility pass that treats "cannot say" as "off screen" is a dropped node.
        """
        rows = self._rows()
        answers = [(0, 0, 4, 4), (2, 2, 0, 3), None, (0, 0, 0, 0)]
        device = visibility_cases._FeatureDevice(("primitive-index",))
        stage = raster_module.ArpVisibilityStage(device)
        try:
            flags = tuple((bool(row.flags & raster_module.ARP_FLAG_VOXEL),
                           bool(row.flags & raster_module.ARP_FLAG_TWO_SIDED))
                          for row in rows)
            ctx = visibility_cases._cull_context(flags)
            ctx.draws.records = rows
            ctx.draws.screen_rect = lambda index, _ctx: answers[index]
            # The box cull is off here because this case is about the FRUSTUM answer: a row whose
            # rect misses the target must not be submitted at all. With the cull on, a voxel row
            # is handed to the indirect cell draw before ``_off_screen`` is asked, so a row the
            # frame cannot reach would still sit inside that one call and this would be pinning
            # the wrong gate.
            state = dict(getattr(ctx, "state", None) or {})
            state["vis.cells"] = False
            ctx.state = state
            stage.ensure(ctx)
            encoder = _RecordingEncoder(device.bound, device.binds)
            device.create_command_encoder = lambda **kwargs: encoder
            stage.encode(device.create_command_encoder(), ctx, ctx.targets)
            ops = encoder.passes[0].ops
            submitted = [args for name, args in ops if name == "draw_indexed"]
            self.assertEqual([args[0] for args in submitted],
                             [rows[0].index_count, rows[2].index_count],
                             "the submitted rows are not the two the frame can reach")
            self.assertEqual(stage.stats()["draws_culled"], 2, stage.stats())
            self.assertEqual(stage.stats()["draws"], 2, stage.stats())
            self.assertEqual(stage.notes(), [], stage.notes())
        finally:
            stage.dispose()

    def test_a_draw_set_that_cannot_answer_still_draws_every_row(self):
        # type: () -> None
        """No ``screen_rect`` on the set means no opinion, which means draw all of them.

        The stand-in draw sets of this suite carry no rect table at all, so the inertness of
        the cull is what keeps every other case here about the draw loop and not about a
        coverage loss nobody asked for.
        """
        rows = self._rows()
        stage = raster_module.ArpVisibilityStage(visibility_cases._FeatureDevice(
            ("primitive-index",)))
        try:
            passes, stats, notes = _encode(stage, rows)
            self.assertEqual(notes, [], notes)
            self.assertEqual(len([1 for name, _ in passes[0].ops
                                  if name == "draw_indexed"]), len(rows), passes[0].ops)
            self.assertNotIn("draws_culled", stats, stats)
        finally:
            stage.dispose()


if __name__ == "__main__":
    unittest.main()
