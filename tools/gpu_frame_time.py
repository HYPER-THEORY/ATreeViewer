r"""Measure real GPU frame time for ATreeViewer with wgpu timestamp queries.

Why this tool exists
--------------------
The owner demands a hard ceiling: drawing the whole shipped tier D tree must cost
strictly under 5 ms of *GPU execution time* per frame. ``ViewerRenderer.render()``
cannot answer that question -- it returns CPU wall milliseconds, and the product says so in
``atreeviewer/render/renderer.py`` (Timing), which no longer carries the sentence this section
used to quote from it: "both are CPU side because wgpu-py has no timestamp query wrapper here".

That claim is false on the installed stack, and this tool is the proof. wgpu-py
0.33.0 on the wgpu-native backend exposes the whole timestamp path:

* ``GPUDevice.create_query_set(type=wgpu.QueryType.timestamp, count=N)``
* ``begin_render_pass(timestamp_writes=...)`` / ``begin_compute_pass(...)``
* ``GPUCommandEncoder.resolve_query_set(query_set, first, count, buffer, offset)``
* ``GPUCommandEncoder._write_timestamp(query_set, index)`` (private, and it works)

The adapter advertises ``timestamp-query``, ``timestamp-query-inside-encoders`` and
``timestamp-query-inside-passes``, and :func:`atreeviewer.render.device.get_device`
honours ``required_features``, so the features can actually be enabled on a device.
Nothing in the product was changed to get them: this tool builds its own device and
its own renderer, and borrows the controller only to name the nodes and build items.

The device ask is :data:`TIMESTAMP_FEATURES` plus, ONLY when the adapter offers it,
:data:`INDEXED_ARM_FEATURES`. That second half is not about timing, it is about WHAT is timed:
since ``8b4bcba`` every product door reaches a device that carries ``primitive-index``, and
``advrender/raster.py`` builds its visibility raster as ``draw_indexed`` exactly when the device
does. A timing device without the feature brackets the other arm -- the one nobody ships. Asking
conditionally rather than requiring it keeps a card without an indexed arm measuring the arm that
card really runs instead of dying at the device door, and the record of every run says which of
the two it was (``machine.indexed_arm_feature``, ``renderer_state.arp_visibility_path``).

What the numbers mean (read this before quoting one)
----------------------------------------------------
``gpu_ms``        The GPU span of the frame's single command buffer, measured by two
                  ``_write_timestamp`` queries bracketing everything the renderer
                  recorded between encoder creation and ``finish()``. It INCLUDES the
                  geometry pass, the MSAA resolve, the post-resolve pass, the voxel
                  compute passes, the target clears and any copy the frame itself
                  recorded. It EXCLUDES CPU encode time (recording commands is host
                  work that happens before the GPU reaches them), ``queue.submit``
                  host cost, the pixel readback (the renderer opens a second encoder for
                  it after the probe is disarmed, so it is not timed at all and only
                  shows up inside ``wait_ms``), presentation, and the ``map_sync`` wait.
``pass_ms``       Per-pass GPU spans from ``timestamp_writes`` on each pass. The pass
                  spans sum to slightly less than ``gpu_ms`` because wgpu runs the
                  inter-pass work (resolves, copies) between them; both are reported
                  so neither is mistaken for the other.
``cpu_render_ms`` ``ViewerRenderer.last_frame_ms`` -- the CPU wall clock the app spent
                  producing the frame. NOT a GPU number. Reported to show the gap.
``wait_ms``       Host wall clock from just after ``submit`` until the timestamp
                  buffer mapped, i.e. how long the GPU really took from the host's
                  point of view. Always >= ``gpu_ms``.
``wall_ms_per_frame``
                  The same scene measured with NO timestamp query: ``--samples`` frames
                  submitted back to back and drained by one readback barrier, divided by
                  the count. It carries host encode work, so it is an upper bound on the
                  GPU span, and it is the cross-check that says the bracketing queries are
                  not themselves manufacturing the time they report.

Statistics are the median over ``--samples`` timed frames after ``--warmup`` untimed
frames, plus min and max, because clock and driver noise on a shared desktop moves
individual frames by tens of microseconds.

Each cell also samples the card (``nvidia-smi`` utilization, memory, SM clock) before and
after its timed frames, because a span measured while another process holds the GPU is a
property of that queue, not of the frame. On a busy card the median overstates the frame
and the min column is the only defensible lower bound; the tool prints a warning when the
card reported work other than this frame's. ``--repeat N`` draws the same set N times in
one frame, which turns a per instance cost that sits under the fixed frame floor into a
measurable slope without changing the resolution or the asset.

The 5 ms ceiling and where it is enforced
-----------------------------------------
The ceiling applies to ``gpu_ms`` -- the GPU execution time of one frame that draws
the named node set at the named resolution -- for each requested arm. It is checked
by this tool's exit code and by nothing else; ``tests/test_gpu_frame_time.py``
deliberately does not assert it, so a slower machine cannot turn the suite red.

Recorded baseline machine (see ``tools/gpu_frame_time_baseline.json``):
NVIDIA GeForce RTX 4070 SUPER, DiscreteGPU, backend Vulkan, adapter
"b" power preference, wgpu-py 0.33.0, Windows 10 (build 22631). That record also
carries the verdict the tool reached here -- the 146 leaf nodes in their mesh representation
inside the ceiling at every resolution, the same set in voxel LOD0 outside it -- and the
card state each number was taken in, because this box shares its GPU with other processes. Its
whole ``arp`` column is VOID and the file says so: not one frame of any cell recorded there carried
the ``atree-arp-frame`` encoder, and each ``arp=on`` PNG hashed equal to its ``arp=off`` partner, so
that grid timed the shipped path twice and never measured ARP. The numbers are kept -- they are the
history of what this instrument measured -- and the two guards above are what make that failure
impossible to repeat unnoticed.

The two voxel levers, and why a swept row has to prove it moved
----------------------------------------------------------------
``--backend hardware,compute`` and ``--granularity voxel,voxel_brick`` cross with ``--arm``,
``--arp`` and ``--sizes``, so one run can separate "which voxel path the renderer took" from
"how coarse that path drew". Both lists are validated against the owner of the names
(:func:`offered_names` reads ``voxel_backends`` and ``voxel_granularities`` off
``render/channels.py``, ruling 10.67) and an unknown token stops the run with
``EXIT_USAGE`` and a one-line message printing the accepted spellings. That is deliberate: the
granularity token is ``voxel_brick``, never ``brick``, and a session that is merely *refused*
records nothing and leaves the earlier value in force -- so a sweep that asked for "brick" four
times would report four copies of the ``voxel`` picture as a lever. It has done exactly that
here once (3.306 against 3.138 and 5.332 against 2.832, read as 2x). ``boxes`` is the pre-10.37
name of the ``hardware`` backend, retired with no alias, so both near misses are named on refusal.

Because a refusal is invisible at the clock, every cell carries its own evidence and
:func:`cell_defects` lists the reasons a cell may not certify anything:

* the setting verbs driven through the real CLI (``voxel_backend``, ``voxel_granularity``,
  ``arp enable``, ``channel``) with each reply's accepted/applied/pending flags
  (:func:`drive_session_switches`). :func:`bind_renderer` runs first, because while the session
  holds no renderer instance ``applied`` is answered against ``ViewerRenderer`` the CLASS and the
  cell can only claim ``pending``. ``arp enable`` is driven instead of calling
  ``renderer.set_arp_enabled`` because ``_finish_renderer_push`` replays the SESSION's flag into
  every pushed frame and would silently overwrite a direct call -- an "arp on" row measured an
  arp-off picture until this was fixed.
* what the frame actually held: nodes named, nodes the arm could not draw, instance rows, and the
  instanced triangle and voxel totals. A cell that drew nothing is a fast frame of nothing, which
  is how a forgotten ``draw_nodes`` produced a flattering 0.2 ms table.
* whether that count is the count of the set the FRAME was handed. :func:`draw_set_defects` compares
  the planned count with the count after the setting verbs and with the shape of the push, and it
  asks the container what each drawn representation actually is, so a ``mesh`` row whose picks never
  landed and a ``voxel0`` row that drew a coarser level than LOD0 are refusals rather than labels.
* whether the milliseconds are the whole frame or one encoder of it. :func:`frame_span_defects` reads
  the label each timed frame's span came from, the frame's whole submission span, and whether the
  bracket moved at all, because ``gpu_ms`` is one encoder's bracket and the ceiling is a frame.
* what the renderer said after the frame: :func:`renderer_voxel_state` reads
  ``ViewerRenderer.stats()`` for the backend and granularity the frame really used, which outranks
  the CLI reply, and :func:`_decline_delta` counts the voxel decline counters over just this cell,
  since one renderer serves the whole run.
* which encoder the timed frames actually held (:func:`arp_frame_encoder_defects`), checked against
  the cell's own ``arp`` value: an ``arp=on`` cell needs at least one frame carrying
  ``atree-arp-frame`` and an ``arp=off`` cell must carry none. ``renderer.py`` hands an ARP frame to
  ``_render_arp``, which never creates ``atree-frame``, so the label is the only proof that an
  ``arp`` row timed the pipeline it names -- ``stats()["arp"]["enabled"]`` answers for the session's
  flag, and a renderer whose ARP modules are missing, or whose last ARP frame failed, degrades to
  the shipped path with that flag still true. The per-frame label sets ride in the cell JSON as
  ``encoder_labels`` and ``frame_encoder_labels``, so the claim stays auditable after the run
  instead of being checked only in the moment. All six ``arp=on`` cells of the recorded baseline
  failed this test: their frames held ``atree-frame`` and nothing else.
* and the same question asked of the pixels (:func:`pair_arp_pictures`,
  :func:`arp_picture_defects`): each frame PNG of the cell is hashed against the same frame index of
  the arp=off twin of that arm at the same size, and an ``arp=on`` cell whose frames all equal their
  partners is void. Equal pictures across a pipeline switch are the signature of a fallback, not a
  result about ARP; the sentence stays distinct from the encoder one, so a reader can tell "ARP did
  not run" from "ARP ran and changed nothing". All 120 on/off frame pairs of the recorded baseline
  are byte-identical, frame for frame, which is the half of it this guard sees.
* one graded picture per cell (:func:`picture_evidence`): foreground coverage against the contract
  background model from ``tests.harness._foreground_mask``, the distinct colour levels, the black
  share, and the PNG path. Coverage of zero, one flat colour, or a failed readback invalidates.
* the darkness guard. A frame cleared to black reads as FULLY covered to a non-background count,
  because every black pixel differs from the gradient sky. That is a measured case here, not a
  theory: an ARP-on frame read back off this offscreen target comes home ~98% black with the sky
  missing, and the background model scored it ``coverage 1.0000``. So a readback at or above
  :data:`MAX_BLACK_FRACTION` black makes the cell report that THIS INSTRUMENT CANNOT PHOTOGRAPH IT
  rather than pass on a bogus coverage of 1.0.

A cell with a defect prints ``invalid`` in the verdict column, cannot satisfy the ceiling in any
column, and makes the run exit ``EXIT_INVALID_CELLS`` even when every one of its clocks looked
fast. Cells that are clean and over the ceiling still exit ``EXIT_OVER_CEILING``.

The acceptance grid: ``--acceptance``
-------------------------------------
``py -3.11 tools/gpu_frame_time.py --acceptance`` is the one command that answers the criteria as
written, in four cells: ``mesh 1280x720``, ``mesh 1920x1080``, ``voxel0 1280x720``, ``voxel0
1920x1080``. ``--acceptance mesh`` or ``--acceptance voxel0`` asks for one arm's two cells. The flag
pins the asset to tier D, the node set to ``leaves`` (146), ``--arp off`` (the state the byte-identity
requirement is written against), ``--backend hardware``, ``--granularity voxel``, ``--channel
base_color``, ``--repeat 1``, ``--ceiling 5.0``, the materials requirement, and ``--no-control``
(the textured voxel cells do not fit in one card beside a second renderer holding the same upload).
An axis the caller typed a different value for is REFUSED with ``EXIT_USAGE`` rather than overridden,
so a printed PASS cannot be detached from the workload that produced it.

Each cell then has to clear :func:`cell_defects` AND :func:`acceptance_strict_defects`, which is the
strict half: where an ordinary sweep treats an unrecorded lane as "not proven, no sentence", an
acceptance cell refuses it. The four extra gates are the holes this harness could previously report a
pass through -- a draw set counted before the setting verbs moved it, a ``mesh`` row whose picks never
landed and which therefore drew voxels, a ``voxel0`` row that drew a coarser level than the stored
finest one, and a ``gpu_ms`` that came from the fallback ``max(encoder spans)`` and so priced one
pass of a frame instead of the frame. The mesh arm is driven by the verbs the product really has --
``pick <node> rep:<i>`` for each of the 146 and one ``node draw <nodes...>`` -- because
``voxel_granularity`` offers ``voxel`` and ``voxel_brick`` and nothing else, so a mesh-only arm exists
only as named representations and a refused pick is invisible at the clock.

Only ``PASS`` answers the criteria. ``FAIL`` is a measured breach, ``INVALID`` means the cell proves
nothing, and ``MISSING`` means the sweep never produced it; the last two leave by
``EXIT_INVALID_CELLS`` even when every clock in the table looked fast.

The instrument never waits forever for a frame
----------------------------------------------
Reading a frame's timestamps ends in ``GPUBuffer.map_sync``, which takes no timeout and has nothing
to interrupt it: it blocks on a thread event only the wgpu poll callback ever sets. A resolve and
copy that no submission will complete therefore does not fail -- it parks the process at zero CPU
with a live context and an idle card, with no device lost callback and no wgpu error to notice.
Reproduced here: a ``--sizes 640x360,1280x720`` sweep froze on the first frame after
``renderer.resize()``, five times, while every single size run of the same cell finished in about
five seconds.

Two changes, one for the cause and one so that no future cause can hang a run:

* :meth:`FrameProbe.close_encoder` resolves only the slots the closing submission is allowed to
  reach (:meth:`FrameProbe._resolvable_prefix`). A frame is not always one submission: after a
  resize the ARP hi-Z pyramid resets itself in an ``arp-hiz-clear`` encoder opened inside the still
  open ``atree-arp-frame``, so the first close used to resolve a range holding that main encoder's
  own end stamp -- a write that only exists in the submission after it.
* :meth:`FrameProbe._mapped_ticks` bounds the map by ``--map-timeout`` (default
  :data:`MAP_WAIT_SECONDS`). A frame that needs it raises :class:`ProbeStall`, its cell comes back
  from :func:`stalled_timing` with ``map-stall`` where the milliseconds would be and the query
  ledger in the JSON, and that device is refused for the rest of the run so one bad frame costs
  one wait.

A stall is a defect, not a second verdict: it rides the ``valid`` column, the printed defect list
and ``EXIT_INVALID_CELLS`` like every other cell whose numbers may not be quoted.

The ``--channel`` lane and the material lane are the same argument one level up: the row prints
the texture account (``tex``), the channel the renderer reported it drew under, and the picture
group (an attribute channel such as the session default ``vertex_normal`` cannot show a material,
a light or a shadow, so a PNG taken there settles geometry questions and nothing else).

Material binding, and why a number is worthless without it
----------------------------------------------------------
The ``.atree`` container stores material NAMES only (``atreeviewer/core/materials.py``,
``MaterialTable.from_resource``). The textures live in sidecar files beside the bake, in
``<asset dir>/Material/``, and nothing in the loader reaches for them. A harness that never
binds them therefore measures a frame the shipped viewer never draws: no base colour map,
no normal map, no alpha clip against a leaf atlas, and a materially different cost. That was
this tool's original blind spot -- ``grep -n material`` in its first version returned
nothing -- and every texture-less number it produced is a floor for a different workload.

Three ways to bind, in this order of precedence:

* ``--materials INDEX=PATH`` -- explicit, repeatable and/or comma separated. This is the
  mapping the owner verified for tier D: row 0 (``TwoSided_Material``, double sided,
  alpha clip 0.3333) takes ``MI_Yoshino_Cherry_01_Foliage.T3D``, row 1
  (``Tileable_Material``) takes ``MI_Yoshino_Cherry_01_Bark.T3D``.
* No flag at all: :func:`default_materials` reads the asset's own ``Material/`` folder and
  matches each ``.T3D`` to a row by SURFACE ROLE (leaf words vs bark words, with a double
  sided declaration as the fallback hint for a row whose name says nothing). It prints every
  pairing it made and every file or row it could not match. It refuses to guess when a role
  is ambiguous or two files claim one role.
* ``--allow-untextured`` -- the old behaviour, on purpose, loudly.

Do NOT bind by filename order. Alphabetically ``MI_Yoshino_Cherry_01_Bark`` sorts before
``MI_Yoshino_Cherry_01_Foliage``, which hangs bark on the leaf row and is visible in the
render as brown twigs flowering in bark texture. There is also no name based auto match to
save it: the ``.T3D``'s own internal name is ``MI_Yoshino_Cherry_01_Foliage`` while the
baked row is called ``TwoSided_Material``, so the index is the only thing that ties them.

Because the whole tier D argument is argued over pictures, a run that binds nothing is
refused by default (exit code 5) rather than allowed to hand back texture-less PNGs that
look like acceptance evidence. ``materials_bound`` and ``acceptance_picture`` ride in the
JSON, every timing carries the texture count the render layer really held, and an
untextured run writes its PNGs with ``_UNTEXTURED`` in the file name.

Binding the table is only half of it. ``atreeviewer/render/channels.DEFAULT_CHANNEL`` is
``vertex_normal``: the shipped viewer's default frame packs normals into RGB, every material
looks like blue-green static, and a swapped foliage/bark pairing is invisible in it. So this
tool also sets a channel, by default ``base_color`` (:data:`PICTURE_CHANNEL`), and a frame
only counts as an acceptance picture when it has materials bound AND is drawn under that
channel. ``--channel`` overrides it when the question is about a different pass. The channel
is READ BACK after the frames (:func:`channel_state`) rather than trusted from the request:
``set_channel`` answers ``applied: False, pending: True`` on a session that has not rendered
yet, which is normal and proves nothing, so ``renderer.channel()`` is the evidence and a
mismatch withdraws the picture claim.

Usage
-----
    py -3.11 tools/gpu_frame_time.py --node-set leaves --sizes 640x360,1280x720,1920x1080
    py -3.11 tools/gpu_frame_time.py --node-set all --samples 15 --json tools/gpu_frame_time_baseline.json
    py -3.11 tools/gpu_frame_time.py --arm mesh --asset path/to/tree.atree --repeat 8
    py -3.11 tools/gpu_frame_time.py --materials 0=/abs/MI_Yoshino_Cherry_01_Foliage.T3D,1=/abs/MI_Yoshino_Cherry_01_Bark.T3D
    py -3.11 tools/gpu_frame_time.py --arm voxel0 --arp off --sizes 640x360,1280x720 \
        --backend hardware,compute --granularity voxel,voxel_brick --samples 15 --no-control
    py -3.11 tools/gpu_frame_time.py --arm mesh --arm voxel0 --arp off --channel base_color \
        --material 0=/abs/MI_Yoshino_Cherry_01_Foliage.T3D --material 1=/abs/MI_Yoshino_Cherry_01_Bark.T3D
    py -3.11 tools/gpu_frame_time.py --acceptance
    py -3.11 tools/gpu_frame_time.py --acceptance voxel0 --samples 25 --json /tmp/voxel0.json
    py -3.11 tools/gpu_frame_time.py --list-node-sets
    py -3.11 tools/gpu_frame_time.py --allow-untextured
    py -3.11 tools/gpu_frame_time.py --inspect tools/gpu_frame_time_last.json

``--material`` is the repeatable short form of ``--materials``; both name ``ROW=T3D_PATH`` and
both go through the same binder, so one flag cannot silently disagree with the other.

Both arms (``mesh`` and ``voxel0``) run unless ``--arm`` names one. No path to the shipped
asset is written into this file: ``tests.harness.assets_dir`` walks up from the checkout
and honours ``ATREEVIEWER_ASSETS``, the same discovery the GPU suites use.

``--asset`` takes a short tier name (A/B/C/D, resolved through
``tests.harness.asset_file`` so no absolute path is baked in) or a real ``.atree``
path. ``--node-set`` takes ``leaves`` (the nodes that store no children -- tier D's
146, which is the set the owner's "all 146 child nodes" names) or ``all``
(``HeadlessController.draw_all()`', every node whose row stores something -- tier D's
296). ``--ceiling`` sets the ms the exit code checks, default 5.0.

Exit codes
----------
``0`` every certified cell is under ``--ceiling``; ``1`` bad usage, including a swept token
the render layer does not offer (checked before any asset, device or frame is touched);
``2`` the tool's own failure; ``3`` at least one CERTIFIED cell is over the ceiling, which is
a measured breach; ``4`` the card had no room for the asset's buffers, so nothing was measured
and no JSON was written; ``5`` no material row got a ``.T3D`` and ``--allow-untextured`` was
not given; ``6`` no cell was certified, so the run has no answer at all.

0 to 5 are this tool's existing contract and keep their meanings; ``EXIT_INVALID_CELLS`` is
appended rather than renumbered, because callers read the numbers. A run can hold a breach and
a defect at once; the breach takes the code, since it is the claim that was actually measured,
and both lists are printed in words. :func:`run_verdict` is the single place that decides.

What a record has to say about itself
-------------------------------------
Every file the sweep writes carries a ``provenance`` block: the short commit sha and dirty flag it was
measured at, how many frames each cell actually resolved, the backend, granularity, node set, drawn
item count and ARP mode it swept, whether the shadow map was painted inside the bracket, and the two
evidence thresholds the cells were judged against. It exists because
``tools/gpu_frame_time_baseline.json`` recorded thirty cells whose milliseconds were quoted for days
with none of those facts written down, while its own ``verdict.arp`` lane withdrew the ARP measurement
and ``verdict.voxel_lod0_only_146_leaves`` still stated an OVER-the-ceiling result over cells that
included it.

Two doors hold that shut. At WRITE time :func:`write_record` refuses a payload with no provenance
block, one that leaves a cell's frame count or shadow lane out, and one whose verdict lanes contradict
each other (:func:`verdict_contradictions`); the previous file stays on disk and the run leaves by
``EXIT_INVALID_CELLS``. At READ time :func:`classify_record` needs no device and no asset: it labels a
provenance-less file ``legacy`` and unattributable, warns when the recorded sha is not this checkout's,
names every cell that is uncertified because it timed too few frames or ran while the card was busy,
and withholds ``quotable`` until all of that is clean. ``--inspect FILE`` runs the read and prints the
answer without writing, so "may this number be believed" costs a second rather than a sweep.

A cell is CERTIFIED on three conditions, restated in every record it appears in: no defect
(:func:`cell_defects`), at least :data:`MIN_CERTIFY_SAMPLES` timed frames, and card utilization under
:data:`MAX_CERTIFY_UTILIZATION_PERCENT` (:func:`cell_evidence_gaps`). The first is about the frame being
the scene at all, the other two about there being enough of it to name a median, and only the first was
ever checked. ``shadow_state`` is the third question -- cached, repainted or unknown -- and it is read
off ``stats()["arp"]["stages"]["shadow"]``, the shadow stage's own paint/reuse counters, beside the
recorded pass labels, because a cell that paid for a depth pass is not the same workload as one that
sampled a map painted before the bracket. The bracket for that question is the TIMED frames only: the
warm-up paint is real work but it belongs to no median, and counting it named every ARP cell
``repainted`` while not one paint fell inside the span being measured.

One 12 GiB card does not hold every arm at once
-----------------------------------------------
Tier D's LOD0 voxel ladder reaches the renderer as 18.7 M vertices and 84 M indices, and
``--control`` (the default) keeps a SECOND renderer on a plain device holding its own copy of that
upload. Measured here, not guessed: the textured four cell voxel sweep dies with ``EXIT_NO_ROOM``
part way through its first cell with the control device alive, and completes all eight cells
without it. So run the mesh arm with its control -- it fits, and its control lane is what proves
the timestamp bracket is not the thing that costs the frame -- and the voxel sweep with
``--no-control``, taking :mod:`tools.gpu_timestamps` as the second instrument instead. Running one
voxel cell per process also puts every arm first in its own process, which matters because the
card's clock state drifts between cells (2730 MHz and 885 MHz were both read around frames of this
one run), and because a switch to a granularity the cell did not ask for is easiest to see when
nothing else moved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
for _entry in (REPO_ROOT, HERE):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import wgpu  # noqa: E402

from tests import harness  # noqa: E402

#: The subject-measure helpers of the acceptance picture tool, shared rather than copied: the
#: fill loop below has to count zoom steps against the SAME extent arithmetic that
#: ``tools/arp_visual_check.py --fill`` targets, or the two instruments would disagree about
#: what "the subject spans 0.8 of the frame" means. Module-level because both tools ship in
#: tools/ and neither imports Qt or the render layer at import time.
from arp_visual_check import crop_box as _avc_crop_box  # noqa: E402
from arp_visual_check import zoom_steps as _avc_zoom_steps  # noqa: E402
from arp_visual_check import MAX_ZOOM_STEPS as _AVC_MAX_ZOOM_STEPS  # noqa: E402
from arp_visual_check import FIT_PASSES as _AVC_FIT_PASSES  # noqa: E402

#: Features this tool asks the device for. The first is what makes pass timestamps
#: legal; the second is what makes the encoder level ``_write_timestamp`` door legal,
#: and it is the one that yields the whole-frame GPU span.
TIMESTAMP_FEATURES = (
    "timestamp-query",
    "timestamp-query-inside-encoders",
)

#: The feature that decides WHICH visibility raster this frame draws. ``advrender/raster.py``
#: builds its ``draw_indexed`` arm only when ``device.features`` carries ``primitive-index``
#: (:meth:`ArpVisibilityStage._wants_primitive_index`), and every product door -- the offscreen
#: shot, the renderer, the CLI controller, the UI, ``tools/visual_acceptance.py`` -- reaches a
#: device that carries it, because ``render/device.py`` puts the wish on the shared default device.
#: A timing device without it brackets a frame the shipped renderer never builds, so the ask
#: belongs here too.
#:
#: Deliberately NOT folded into :data:`TIMESTAMP_FEATURES`: that tuple is read as "the timestamp
#: contract" by :class:`FrameProbe` (which raises when a device lacks it) and by the recorder's
#: ``_FakeDevice`` in ``tests/test_gpu_frame_time.py``, and a card that has no indexed arm must
#: keep producing the measurement of the arm that card really runs rather than dying at the
#: device door, which is the same reason ``PREFERRED_FEATURES`` is a wish and not a demand.
INDEXED_ARM_FEATURES = ("primitive-index",)

#: Query budget for one armed frame. Every command encoder the renderer creates while
#: the probe is armed takes a bracketing pair, and every pass inside one takes a pair of
#: its own. ``resolve_query_set`` needs its destination offset aligned to 256 bytes, so
#: the resolve buffer is the next 256 multiple above the query bytes.
MAX_TIMED_ENCODERS = 4
MAX_TIMED_PASSES = 20
QUERY_COUNT = 2 * (MAX_TIMED_ENCODERS + MAX_TIMED_PASSES)
RESOLVE_BYTES = ((QUERY_COUNT * 8 + 255) // 256) * 256
NS_PER_MS = 1.0e6

#: How long one frame's timestamp readback may wait for its map, in seconds, before the cell is
#: reported as stalled. ``GPUBuffer.map_sync`` cannot be interrupted and has no timeout of its
#: own: it waits on a thread event that only the wgpu poll callback ever sets, so a copy that no
#: submission will complete waits forever -- zero CPU seconds accrued, a live context, an idle
#: card, and no device lost callback to notice. Measured here, not theorised: the first frame
#: after ``renderer.resize()`` in a two size sweep wedged exactly that way, five times, while
#: every single size run of the same cell finished in about five seconds. The bound turns that
#: dead process into one invalid row with a reason, which is what
#: :meth:`FrameProbe._mapped_ticks` and :func:`cell_defects` are for.
MAP_WAIT_SECONDS = 20.0

#: The knob is capped because a run pays it once per cell: an hour of requested patience buys
#: the hang back, one cell at a time.
MAP_WAIT_MAX = 120.0

#: The label the product gives the encoder that holds a frame. A frame is exactly one
#: submission of it (``renderer.py`` builds ``atree-frame``, submits it, and opens the
#: separate ``atree-readback`` only later), so the ceiling is checked on this one.
FRAME_ENCODER = "atree-frame"

#: The label the product gives the encoder of an ARP frame instead of ``atree-frame``.
#: ``renderer.py`` returns ``self._render_arp(view, width, height)`` from the top of the frame,
#: before the shipped encoder is created, and :func:`_render_arp` opens ``atree-arp-frame``. The
#: two labels are therefore mutually exclusive for one frame, which makes the label the only
#: evidence that survives a session believing its own switch: ``stats()["arp"]["enabled"]`` answers
#: True for a frame that fell back to the shipped path because the ARP modules were missing or a
#: previous ARP frame failed. Every ``arp`` column this repo recorded did exactly that -- see the
#: void notice in ``tools/gpu_frame_time_baseline.json`` -- so the label, not the flag, is what an
#: ``arp=on`` row now has to show.
ARP_FRAME_ENCODER = "atree-arp-frame"


def frame_encoder_for(arp: Any) -> str:
    """The label the frame's OWN encoder carries on the pipeline a cell asked for.

    Both labels name a whole frame, so neither is a slice and neither is a wish:
    ``renderer._render`` hands an ARP frame to ``_render_arp`` and RETURNES from the top of
    that branch (``renderer.py:4114``) before the line that would create ``atree-frame``
    (``renderer.py:4120``), and ``_render_arp`` records every pass of its frame in the one
    encoder it opens (``renderer.py:3706``) and the one submission it makes
    (``renderer.py:3775``). The label therefore follows the pipeline, not the appetite of the
    test, and the only thing a checker may assert about it is that it matches the cell's own
    ``arp`` request -- which is what :func:`frame_span_defects` does with this one function
    rather than re-deriving the pair at three call sites.
    """
    return ARP_FRAME_ENCODER if str(arp or "").strip().lower() == "on" else FRAME_ENCODER

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_INTERNAL = 2
EXIT_OVER_CEILING = 3
EXIT_NO_ROOM = 4
#: Nothing was textured, so nothing here could be the picture the owner is owed. Distinct
#: from EXIT_USAGE because the arguments can be perfectly well formed and the asset can
#: simply have no sidecar materials beside it.
EXIT_NO_MATERIALS = 5
#: A cell that cannot certify anything: its draw set was empty, a setting verb was refused, the
#: renderer reported a different lever than the row names, or its picture was black. Distinct from
#: EXIT_INTERNAL because the run DID measure frames and simply may not quote them, and from
#: EXIT_OVER_CEILING because those rows are not over the ceiling either -- they are void. Appended
#: after EXIT_NO_MATERIALS so the codes the record files already carry keep their meaning.
EXIT_INVALID_CELLS = 6

#: The voxel switches this tool crosses with the arm, the ARP mode and the size. The lists are
#: re-read from ``render/channels.py`` at run time by :func:`offered_names`; these two tuples are
#: the fallback that lets the argument parser and this file say what is normally accepted.
BACKEND_TOKENS = ("hardware", "compute")
GRANULARITY_TOKENS = ("voxel", "voxel_brick")

#: Near misses that read as plausible and are refused. ``brick`` is the expensive one: the CLI
#: rejects it, the session keeps the ``voxel`` default, and a sweep that asked for four
#: granularity cells got four copies of the same picture and reported a 2x lever that was clock
#: noise (3.306 against 3.138, 5.332 against 2.832). ``boxes`` is the pre-10.37 name of the
#: hardware backend, retired with no alias left behind.
GRANULARITY_FOOTGUNS = {
    "brick": "the granularity token is voxel_brick, never brick",
    "bricks": "the granularity token is voxel_brick, never brick",
    "macrocell": "the granularity token is voxel_brick",
    "voxels": "the granularity token is voxel, singular",
}
BACKEND_FOOTGUNS = {
    "boxes": "that backend is named hardware since ruling 10.37, with no alias left",
    "cpu": "the two backends are hardware and compute",
    "gpu": "the two backends are hardware and compute",
    "raster": "the two backends are hardware and compute",
}

#: Retired or invented channel names, so a sweep is refused with the name that works instead of
#: running on a ghost. ``shade`` was deleted from the channel table.
CHANNEL_FOOTGUNS = {
    "shade": "the shading channel was removed; ask for base_color for the map or run --arp on",
    "normal": "the channel is vertex_normal, or world_normal for the material's own normal",
    "color": "the channel is vertex_color, which is the stored attribute and not the material",
    "lit": "no channel lights the frame; the lit pipeline is ARP, so run --arp on",
    "diffuse": "the albedo channel is base_color",
    "albedo": "the albedo channel is base_color",
}

#: Fallback channel universe, used only when ``render/channels.py`` cannot be imported. The
#: authoritative list is ``ALL_CHANNELS`` there (ruling 10.67 owns the name lists).
CHANNEL_FALLBACK = ("vertex_normal", "vertex_tangent", "vertex_color", "uv0", "uv1", "uv2",
                    "uv3", "material_id", "base_color", "world_normal", "roughness", "metallic",
                    "specular", "subsurface_color")

#: Share of the frame that has to be geometry for the cell to count as a picture. Tier D's 146
#: leaves cover well over a tenth of both sizes; this floor only catches the frame that holds
#: nothing, which is what a forgotten ``draw_nodes`` produces.
MIN_COVERAGE_FRACTION = 0.001

#: Share of near black pixels above which a readback is not a picture of anything. Measured, not
#: guessed: an ARP-on frame of this tree read back off this offscreen target lands ~98% black with
#: the gradient sky gone entirely, and the background model then calls every one of those pixels
#: foreground -- a black frame is what a naive non-background count scores as FULL coverage. A cell
#: whose picture is that dark has not been photographed, so it certifies nothing, however good its
#: clock looks, and it says so rather than passing.
MAX_BLACK_FRACTION = 0.95

#: Share of the readback that may sit at alpha 0 -- a texel no pass ever wrote.  Darkness cannot see
#: this failure and this lane cannot see darkness, which is why both are graded: an unwritten texel
#: and a painted black one read the same to :data:`MAX_BLACK_FRACTION`.  Measured on this bake, tier
#: D, the 296 node draw book, in the sweep this tool prints: an ARP-on cell whose frame GREW from
#: 640x360 to 1280x720 keeps 15 212 alpha-0 texels in its first settled frame and 15 334 in the next,
#: 1.65% and 1.66% of the picture, none of them inside the extent the renderer had before the resize.
#: Ordinary use does not clear them either: an orbit left 15 225, a zoom 19 085, a pan 20 315, an
#: ``arp`` shadow lever 20 306 and a full ARP re-arm 15 230, while the un-grown 640x360 cell of the
#: same sweep, the same two sizes with the switch down, and every cell that never grew, read 0.  So
#: the ceiling is not a defect allowed to stand but the room left to a rounding, and the failure it
#: names is a frame of the old viewport pasted into a picture of the new one.
MAX_TRANSPARENT_FRACTION = 0.001

#: The fewest distinct RGB levels a frame may hold and still be evidence that something was drawn.
#: ``all_one_colour`` refuses a frame of exactly ONE level, and a frame of two or three is barely
#: better -- that is what a clear plus one degenerate quad looks like. Coverage cannot see it,
#: because the quad alone can be a fifth of the frame, so the colour lane gets its own floor.
MIN_DISTINCT_COLOURS = 16

#: How much wider a frame's whole submission span may be than the encoder span the reported number
#: came from before the cell is told it timed a slice. ``gpu_ms`` is ONE encoder's bracket; work the
#: renderer records in a second, NON-nested encoder costs the frame more than that bracket, and a
#: ceiling verdict must not be taken from a number that excludes part of the frame it certifies.
FRAME_SLACK_MS = 0.5
FRAME_SLACK_RATIO = 1.25

#: The cells the owner's acceptance criteria name, and the state each must be in. Every one of these
#: is a refusal rather than a default: ``--acceptance`` pins them all and leaves by ``EXIT_USAGE`` if
#: the command line contradicts it. A PASS from a cell that drew the 296 node set, or rasterised
#: ``voxel_brick``, took the ``compute`` backend, left the materials unbound, or multiplied the set
#: with ``--repeat`` answers a question nobody asked, and "under 5 ms" is exactly the kind of answer a
#: reader repeats without opening the flags that produced it.
ACCEPTANCE_CEILING_MS = 5.0
ACCEPTANCE_ASSET = "D"
ACCEPTANCE_NODE_SET = "leaves"
ACCEPTANCE_LEAF_NODES = 146
ACCEPTANCE_ARP = "off"
#: The ARP-on bar, which is a separate owner ruling and not a loosening of the one above: the
#: 2.5 ms ceiling applies to ARP-on frames ONLY, while the grid as written pins the state the
#: byte-identity requirement is written against at 5.0 ms. The ceiling therefore travels with
#: the grid's ARP state -- ``--acceptance`` alone is the ARP-off grid, ``--acceptance`` beside
#: an explicit ``--arp on`` is the ARP-on grid at this ceiling -- and a caller who types a
#: ceiling still gets refused, because a PASS detached from the ceiling it was measured under
#: is exactly the answer a reader repeats without opening the flags.
ACCEPTANCE_ARP_ON_CEILING_MS = 2.5
ACCEPTANCE_BACKEND = "hardware"
ACCEPTANCE_GRANULARITY = "voxel"
ACCEPTANCE_SIZES = ("1280x720", "1920x1080")
ACCEPTANCE_ARMS = ("mesh", "voxel0")


class ProbeError(RuntimeError):
    """A single line reason why nothing could be measured."""


class ProbeStall(ProbeError):
    """The timestamp readback of a frame did not map inside the bounded wait.

    Two shapes reach it: the bounded map wait expired, or this frame's readback was never written at
    all and mapping it would wait on a completion that no submission will make. Either way it has to
    be handled differently from every other probe failure -- the CELL is voided and the run carries
    on, instead of the process waiting on a queue that may never drain.
    """


#: Devices whose timestamp readback stalled, keyed by ``id(device)`` and holding the device itself
#: so a key cannot be recycled underneath the registry. One stall means this instrument may not
#: ask that device again in this process: the outstanding submission it waited on is still there,
#: so every later frame would pay the whole bounded wait to collect nothing. The reason rides
#: along so a cell that never rendered can say what its predecessor did.
_MAP_STALLS = {}


def map_stall_reason(device: Any) -> Optional[str]:
    """The stall sentence of a device that already wedged this run, or ``None``."""
    entry = _MAP_STALLS.get(id(device))
    return entry[1] if entry else None


def clear_map_stalls() -> None:
    """Forget every stalled device, for a caller that rebuilt its device on purpose."""
    _MAP_STALLS.clear()


def clamp_map_wait(seconds: Any) -> float:
    """The bounded wait knob, itself bounded: a missing, non-positive or absurd request still bounds.

    Nothing a caller can type may turn this instrument back into a process that sits there
    forever, because that is the exact failure this lane exists to replace.
    """
    try:
        want = float(seconds)
    except (TypeError, ValueError):
        want = float(MAP_WAIT_SECONDS)
    if want <= 0.0:
        want = float(MAP_WAIT_SECONDS)
    return min(want, float(MAP_WAIT_MAX))


class UsageError(RuntimeError):
    """A single line reason why the command line cannot be run at all."""


def parse_token_list(spec: Any, accepted: Sequence[str], what: str,
                     footguns: Optional[Dict[str, str]] = None) -> List[str]:
    """Split a comma list of setting names, refusing anything not spelled exactly right.

    The refusal is the whole point of this function. ``voxel_granularity`` takes the token
    ``voxel_brick``, and a caller who types ``brick`` is refused by the CLI, which records nothing
    and leaves the default in place -- so a sweep that asks for four granularity cells gets four
    copies of ``voxel`` and reads a 2x lever out of clock noise. An unknown token therefore has to
    stop the run here with the accepted spellings in the message, and a known near miss says what
    the right word was. Duplicates collapse so one token cannot double a cell count.
    """
    wanted: List[str] = []
    for chunk in str(spec).split(","):
        token = chunk.strip().lower()
        if not token:
            continue
        if token not in accepted:
            message = "bad %s '%s', expected one of: %s" % (
                what, token, ", ".join(accepted))
            hint = (footguns or {}).get(token)
            if hint:
                message = "%s -- %s" % (message, hint)
            raise UsageError(message)
        if token not in wanted:
            wanted.append(token)
    if not wanted:
        raise UsageError("no %s given, expected one or more of: %s"
                         % (what, ", ".join(accepted)))
    return wanted


def offered_names(fetch: str, fallback: Sequence[str]) -> List[str]:
    """The render layer's own list of a switch's names, with this file's tuple as fallback.

    Ask ``render/channels.py``, because ruling 10.67 says it owns the ``voxel_backends``,
    ``voxel_granularities`` and ``ALL_CHANNELS`` lists, and fall back to ``cli/protocol.py`` or to
    this file's constants only when the render layer cannot be reached. The tool validates against
    this list so a future third granularity is accepted here the moment the renderer offers it,
    instead of the tool's own copy being the thing that says no.
    """
    try:
        from atreeviewer.render import channels as channels_module
    except Exception:
        channels_module = None
    getter = getattr(channels_module, fetch, None)
    if callable(getter):
        try:
            names = [str(value) for value in getter()]
            if names:
                return names
        except Exception:
            pass
    elif isinstance(getter, (list, tuple)):
        names = [str(value) for value in getter]
        if names:
            return names
    protocol_names: List[str] = []
    try:
        from atreeviewer.cli import protocol as protocol_module
        value = getattr(protocol_module, fetch.upper(), None)
        if isinstance(value, (list, tuple)):
            protocol_names = [str(one) for one in value]
    except Exception:
        protocol_names = []
    return protocol_names or [str(value) for value in fallback]


def offered_channels(fallback: Sequence[str] = CHANNEL_FALLBACK) -> List[str]:
    """Every channel name the render layer lists, so a new one is accepted here automatically."""
    return offered_names("ALL_CHANNELS", fallback)


def channel_group(name: Any) -> str:
    """``attribute``, ``material`` or ``unknown`` for a visualization channel name.

    The distinction decides what a PNG may be used for: an attribute channel is one stream of the
    asset and no material, light or shadow can appear in it, while a material channel is the map
    the shading model evaluates. Read from the owner's own two tuples, never from a copy here.
    """
    value = str(name or "")
    if not value:
        return "unknown"
    try:
        from atreeviewer.render import channels as channels_module
    except Exception:
        return "unknown"
    if value in [str(one) for one in (channels_module.VERTEX_CHANNELS or ())]:
        return "attribute"
    if value in [str(one) for one in (channels_module.MATERIAL_CHANNELS or ())]:
        return "material"
    return "unknown"



# -----------------------------------------------------------------------------
# the instrument
# -----------------------------------------------------------------------------


class FrameProbe:
    """Stamp real GPU timestamps onto the encoders and passes of one frame.

    Installed by replacing ``device.create_command_encoder`` with
    :meth:`create_command_encoder` between :meth:`begin` and :meth:`disarm`, which the
    caller holds around exactly one ``renderer.render()``. Every encoder created in that
    window is bracketed and every pass inside one is bracketed, so a frame that ever
    grows a second submission is still measured instead of silently half measured. The
    pixel readback opens its encoder after :meth:`disarm`, so it never leaks in.

    Two submissions in one frame is not a corner case, it is what the shipped renderer does after
    a resize: the ARP hi-Z pyramid resets itself in an ``arp-hiz-clear`` encoder opened INSIDE the
    still open ``atree-arp-frame``. That is what :meth:`close_encoder`'s resolvable prefix and
    :meth:`_mapped_ticks`'s bounded wait both exist for.
    """

    def __init__(self, device: Any, map_timeout: Optional[float] = None) -> None:
        self._device = device
        missing = [f for f in TIMESTAMP_FEATURES if str(f) not in
                   set(str(x) for x in device.features)]
        if missing:
            raise ProbeError(
                "device lacks %s, so GPU timestamps cannot be read" % ", ".join(missing)
            )
        self._query_set = device.create_query_set(
            label="atree-gpu-time", type=wgpu.QueryType.timestamp, count=QUERY_COUNT
        )
        self._resolve = device.create_buffer(
            label="atree-gpu-time-resolve", size=RESOLVE_BYTES,
            usage=wgpu.BufferUsage.QUERY_RESOLVE | wgpu.BufferUsage.COPY_SRC,
        )
        self._readback = device.create_buffer(
            label="atree-gpu-time-read", size=RESOLVE_BYTES,
            usage=wgpu.BufferUsage.MAP_READ | wgpu.BufferUsage.COPY_DST,
        )
        # Bound BEFORE :meth:`install` shadows the attribute: calling
        # ``self._device.create_command_encoder`` after that would re-enter the probe
        # and recurse until the interpreter gives up.
        self._create_encoder = device.create_command_encoder
        self._ticks: Optional[np.ndarray] = None
        self._encoders: List[Tuple[str, int, int]] = []
        self._passes: List[Tuple[str, int, int]] = []
        self._next = 0
        self._armed = False
        self._written = 0
        # Slot -> index into ``_encoders`` of the encoder whose submission stamps that slot. This
        # list is the whole resolve-safety argument: a query may only be resolved from a command
        # buffer submitted AFTER the buffer that writes it, so a slot owned by an encoder that is
        # still open is off limits however much room is left in the range.
        self._owner: List[int] = []
        self._closed = set()
        #: Closes that had nothing legal to resolve, i.e. an interleaved encoder that closed first.
        self._resolve_skips = 0
        self._map_timeout = clamp_map_wait(
            MAP_WAIT_SECONDS if map_timeout is None else map_timeout)

    # -- installation -------------------------------------------------------

    def install(self) -> None:
        """Route this device's encoder creation through the probe."""
        self._device.create_command_encoder = self.create_command_encoder

    def uninstall(self) -> None:
        self._device.create_command_encoder = self._create_encoder

    # -- arming -------------------------------------------------------------

    def begin(self) -> None:
        """Start taking encoders. Call immediately before ``render()``."""
        self._ticks = None
        self._encoders = []
        self._passes = []
        self._next = 0
        self._written = 0
        self._owner = []
        self._closed = set()
        self._resolve_skips = 0
        self._armed = True

    def disarm(self) -> None:
        """Stop taking encoders. Call immediately after ``render()`` returns."""
        self._armed = False

    def create_command_encoder(self, **kwargs: Any) -> Any:
        encoder = self._create_encoder(**kwargs)
        if not self._armed:
            return encoder
        pair = self._alloc("encoder", str(kwargs.get("label") or ""))
        if pair is None:
            return encoder
        encoder._write_timestamp(self._query_set, pair[0])
        return _ProbedEncoder(self, encoder)

    # -- recording ----------------------------------------------------------

    def _alloc(self, kind: str, label: str,
               owner: Optional[int] = None) -> Optional[Tuple[int, int]]:
        """Take the next two query slots for ``kind``, or refuse if the set is full.

        A pass pair is owned by the encoder whose wrapper asked for it (``owner``); an encoder pair
        is owned by the index the encoder is about to be appended as. An unowned pass lands on
        owner ``-1``, which no close can ever resolve, so a bookkeeping hole costs timings rather
        than the run.
        """
        used = len(self._encoders) if kind == "encoder" else len(self._passes)
        limit = MAX_TIMED_ENCODERS if kind == "encoder" else MAX_TIMED_PASSES
        if self._next + 2 > QUERY_COUNT or used >= limit:
            return None
        name = label or ("%s_%d" % (kind, used))
        while any(existing == name for existing, _, _ in
                  (self._encoders if kind == "encoder" else self._passes)):
            name = name + "+"
        holder = len(self._encoders) if kind == "encoder" else (
            int(owner) if owner is not None else -1)
        pair = (self._next, self._next + 1)
        self._owner.extend([holder, holder])
        self._next += 2
        (self._encoders if kind == "encoder" else self._passes).append(
            (name, pair[0], pair[1]))
        return pair

    def _take_pass_pair(self, label: str,
                        owner: Optional[int] = None) -> Optional[Tuple[int, int]]:
        return self._alloc("pass", label, owner)

    def _resolvable_prefix(self, closing: int) -> int:
        """How many slots from 0 the command buffer of encoder ``closing`` may resolve.

        A slot is fair game once the encoder that owns it has finished, because that write lives in
        this submission or in one already handed to the queue. The first slot owned by an encoder
        that is still open stops the walk: resolving it would depend on a write that happens
        later, and the copy whose map the frame waits on travels in the same submission as the
        resolve. Rounded down to a whole pair, so a half bracket is never resolved.
        """
        safe = 0
        while safe < self._next:
            holder = self._owner[safe] if safe < len(self._owner) else -1
            if holder != closing and holder not in self._closed:
                break
            safe += 1
        return safe - (safe % 2)

    def close_encoder(self, encoder: Any, pair: Tuple[int, int],
                      index: Optional[int] = None) -> None:
        """Stamp the end of one encoder and resolve only the queries THIS submission reaches.

        Two rules, both measured on the tier D card rather than assumed:

        * The range may not reach a slot whose write lives in a LATER submission. This is the
          wedge: after ``renderer.resize()`` the ARP pyramid reset opens ``arp-hiz-clear`` inside
          the still open ``atree-arp-frame``, so the FIRST close resolved a range that held the
          main encoder's own end stamp -- 6 slots of 44 allocated, two of them written only by the
          submission that came after. The copy never landed, ``map_sync`` waited forever, and wgpu
          reported NOTHING: no device lost callback, and no error of any type through the library's
          error handler. The note that used to sit here, that an unwritten tail loses the device,
          is what hid that failure: it is true of a never written slot and useless about a slot
          written too late, which is the case a resize produces.
        * A slot nothing ever wrote stays out of the range too. An encoder created and never
          finished keeps its pair open forever and caps every later prefix there, so the frame
          reports the spans it could reach instead of a range that can never be satisfied.

        Skipping a resolve costs nothing the last close does not recover: prefixes only grow, every
        encoder of a frame is closed before ``render()`` returns, and that final submission
        therefore carries the frame's whole range.
        """
        encoder._write_timestamp(self._query_set, pair[1])
        holder = len(self._encoders) - 1 if index is None else int(index)
        safe = self._resolvable_prefix(holder)
        self._closed.add(holder)
        if safe <= 0:
            self._resolve_skips += 1
            return
        if safe > self._written:
            self._written = safe
        encoder.resolve_query_set(self._query_set, 0, self._written, self._resolve, 0)
        encoder.copy_buffer_to_buffer(self._resolve, 0, self._readback, 0,
                                      self._written * 8)

    # -- reading ------------------------------------------------------------

    def _map_state(self) -> str:
        """The readback buffer's own map state, or what a stand-in said when it has none."""
        try:
            return str(self._readback.map_state)
        except Exception:  # noqa: BLE001 - a diagnostic lane must not cost the diagnosis
            return "unreadable"

    def stall_evidence(self) -> Dict[str, Any]:
        """The query ledger of this frame, as data, for the JSON of a cell that stalled.

        Everything that tells the ways a frame fails to map apart: slots handed out but never
        resolvable because an encoder never closed, and slots still owned by an open encoder when
        the last submission went out.
        """
        open_now = [name for index, (name, _, _) in enumerate(self._encoders)
                    if index not in self._closed]
        return {
            "map_wait_seconds": round(self._map_timeout, 3),
            "queries_allocated": int(self._next),
            "queries_resolved": int(self._written),
            "query_count": int(QUERY_COUNT),
            "resolve_calls_skipped": int(self._resolve_skips),
            "encoders": [{"label": name, "pair": [int(begin), int(end)],
                          "closed": index in self._closed}
                         for index, (name, begin, end) in enumerate(self._encoders)],
            "open_encoders_at_stall": open_now,
            "passes_recorded": len(self._passes),
            "readback_map_state": self._map_state(),
        }

    def stall_reason(self) -> str:
        """The one line a stalled cell carries: the wait, the ledger, and what it voids.

        Kept inside the 200 characters :func:`_one_line` allows a message, with the numbers up front,
        because this sentence is what a reader of the defect list sees. The per encoder account --
        every label, its pair, and whether it closed -- rides in
        ``timing["map_stall_evidence"]`` of the cell JSON, from :meth:`stall_evidence`.
        """
        evidence = self.stall_evidence()
        open_now = evidence["open_encoders_at_stall"]
        named = ", ".join(open_now[:3]) + (" (+%d more)" % (len(open_now) - 3) if len(open_now) > 3 else "")
        return ("timestamp readback did not map within %.1f s: %d of %d slots resolvable, "
                "%d close(s) skipped as reaching forward, still open: %s, map state %s; no ms "
                "figure of this cell may be quoted"
                % (evidence["map_wait_seconds"], evidence["queries_resolved"],
                   evidence["queries_allocated"], evidence["resolve_calls_skipped"],
                   named or "none", evidence["readback_map_state"]))

    def _mapped_ticks(self) -> np.ndarray:
        """Read the resolve buffer, but never for longer than ``self._map_timeout`` seconds.

        ``map_sync`` takes no timeout and has nothing to interrupt it, so the bound goes around it
        rather than inside it: the read runs on a daemon thread this harness is willing to abandon.
        A thread left blocked inside wgpu costs the run one thread and nothing else -- the process
        still exits, the card still idles -- where blocking the main thread costs the sweep. A
        device that stalled once is then refused outright, so one bad frame costs one wait.
        """
        stalled = map_stall_reason(self._device)
        if stalled:
            raise ProbeStall("this device already stalled an earlier frame: %s" % stalled)
        if not self._written:
            # Nothing in this frame wrote the readback, so there is no completion for a map to wait
            # on and ``map_sync`` would be asked to wait for it anyway. That is the same dead end,
            # reached one step earlier, and it is reported as one so the cell is void and the sweep
            # continues. The device is NOT poisoned: no submission is outstanding, so the next frame
            # gets its own chance to close its encoders in a resolvable order.
            evidence = self.stall_evidence()
            raise ProbeStall(
                "no timestamp resolve of this frame could be issued: %d of %d slots resolvable, "
                "%d close(s) skipped as reaching forward, still open: %s -- the readback holds "
                "nothing to map, so the renderer opened an encoder it never finished or closed them "
                "in an order the query ledger cannot follow"
                % (evidence["queries_resolved"], evidence["queries_allocated"],
                   evidence["resolve_calls_skipped"],
                   ", ".join(evidence["open_encoders_at_stall"][:3]) or "none"))
        box: Dict[str, Any] = {}

        def read():
            try:
                self._readback.map_sync(wgpu.MapMode.READ)
                try:
                    raw = np.frombuffer(self._readback.read_mapped(), dtype=np.uint8)
                    box["ticks"] = raw.view(np.uint64)[:QUERY_COUNT].copy()
                finally:
                    self._readback.unmap()
            except BaseException as exc:  # noqa: BLE001 - reported, never lost in a thread
                box["error"] = "%s: %s" % (type(exc).__name__, _one_line(exc))

        worker = threading.Thread(target=read, name="atree-gpu-map", daemon=True)
        worker.start()
        worker.join(self._map_timeout)
        if worker.is_alive():
            reason = self.stall_reason()
            _MAP_STALLS[id(self._device)] = (self._device, reason)
            raise ProbeStall(reason)
        if "error" in box:
            raise ProbeError("the timestamp readback failed: %s" % box["error"])
        ticks_read = box.get("ticks")
        if ticks_read is None:
            raise ProbeError("the timestamp readback mapped and returned nothing")
        return ticks_read

    def collect(self) -> Dict[str, Any]:
        """Map the timestamps and return this frame's GPU measurements."""
        if not self._encoders:
            raise ProbeError("the renderer recorded no command encoder while armed")
        if self._ticks is None:
            self._ticks = self._mapped_ticks()
        ticks = self._ticks
        spans: Dict[str, float] = {}
        begins: List[int] = []
        ends: List[int] = []
        for label, begin_index, end_index in self._encoders:
            begin, end = int(ticks[begin_index]), int(ticks[end_index])
            if not begin or not end:
                continue
            begins.append(begin)
            ends.append(end)
            spans[label] = float(end - begin) / NS_PER_MS
        if not spans:
            raise ProbeError("every encoder timestamp came back zero, so this driver "
                            "did not time the frame")
        passes: Dict[str, float] = {}
        for label, begin_index, end_index in self._passes:
            begin, end = int(ticks[begin_index]), int(ticks[end_index])
            if not begin or not end:
                continue
            passes[label] = float(end - begin) / NS_PER_MS
        # The number and the label that produced it travel together from here. ``gpu_ms`` used to be
        # ``spans.get(FRAME_ENCODER, max(spans.values()))`` with no record of WHICH branch ran, so an
        # arp=off frame that never opened ``atree-frame`` handed back the span of whatever single
        # encoder it DID open -- one pass, one clear, one resolve -- and the row still read as a whole
        # frame time under the ceiling. The fallback stays (an encoder rename must not kill a
        # measurement) and :func:`frame_span_defects` is what stops it passing a slice as a frame.
        #
        # What could not stay is the SINGLE key. A frame's own encoder answers to
        # ``atree-frame`` on the shipped path and to ``atree-arp-frame`` on the ARP one, and the two
        # are mutually exclusive for one frame -- see :func:`frame_encoder_for`. Keying only on the
        # first made every ARP frame look nameless while the instrument held its whole bracket:
        # ``gpu_ms_named`` came back False, the aggregate read that as ``fallback``, and
        # :func:`frame_span_defects` convicted cells of carrying no ``atree-arp-frame`` bracket whose
        # every recorded frame DID carry one. The probe sees one frame at a time and cannot know
        # which pipeline its cell asked for, so it accepts either label as the frame's own and the
        # cell's ``arp`` request is what decides whether the right one was used. A frame holding
        # BOTH is the third bullet of that docstring in its plainest form -- one frame split across
        # two frame encoders, so neither one brackets the whole frame -- and it stays nameless on
        # purpose.
        holders = [label for label in (FRAME_ENCODER, ARP_FRAME_ENCODER) if label in spans]
        only = holders[0] if len(holders) == 1 else None
        named = spans[only] if only is not None else None
        gpu_encoder = only if named is not None else max(
            spans, key=lambda key: spans[key])
        return {
            "gpu_ms": named if named is not None else max(spans.values()),
            "gpu_ms_encoder": gpu_encoder,
            "gpu_ms_named": named is not None,
            "encoder_ms": spans,
            "submission_span_ms": (max(ends) - min(begins)) / NS_PER_MS,
            "pass_ms": passes,
            # What the instrument could reach, recorded beside what it measured: a tail sitting
            # behind an encoder that never closed costs those spans, and saying so in the row is
            # what stops a missing pass reading as a cheap one.
            "queries_allocated": int(self._next),
            "queries_resolved": int(self._written),
            "resolve_calls_skipped": int(self._resolve_skips),
            "unresolved_queries": int(max(0, self._next - self._written)),
        }


class _ProbedEncoder:
    """Forwarding wrapper that brackets one encoder and stamps each of its passes."""

    def __init__(self, probe: FrameProbe, real: Any) -> None:
        self._probe = probe
        self._real = real
        self._pair = probe._encoders[-1][1:]
        # Which entry of ``probe._encoders`` this is -- the same key the owner ledger uses, so a
        # pass bracketed here becomes resolvable exactly when THIS encoder has closed.
        self._index = len(probe._encoders) - 1

    def _stamp(self, kwargs: Dict[str, Any], label: str) -> Dict[str, Any]:
        if kwargs.get("timestamp_writes") is not None:
            # The frame already stamps this pass itself, so taking a second pair would
            # leave it unwritten -- and an unwritten query in the resolved range is the
            # validation error :meth:`FrameProbe.close_encoder` exists to avoid.
            return kwargs
        pair = self._probe._take_pass_pair(label, self._index)
        if pair is None:
            return kwargs
        out = dict(kwargs)
        out["timestamp_writes"] = {
            "query_set": self._probe._query_set,
            "beginning_of_pass_write_index": pair[0],
            "end_of_pass_write_index": pair[1],
        }
        return out

    def begin_render_pass(self, *args: Any, **kwargs: Any) -> Any:
        return self._real.begin_render_pass(
            *args, **self._stamp(kwargs, str(kwargs.get("label") or "")))

    def begin_compute_pass(self, *args: Any, **kwargs: Any) -> Any:
        return self._real.begin_compute_pass(
            *args, **self._stamp(kwargs, str(kwargs.get("label") or "")))

    def finish(self, *args: Any, **kwargs: Any) -> Any:
        self._probe.close_encoder(self._real, self._pair, self._index)
        return self._real.finish(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def timestamped_device() -> Tuple[Any, Any, Any]:
    """A device that can answer timestamp questions, plus its adapter and queue."""
    try:
        adapter, device, queue = harness_require_device()
    except ProbeError:
        raise
    except Exception as exc:
        raise ProbeError("could not create a timestamp-capable device: %s: %s"
                         % (type(exc).__name__, exc))
    return adapter, device, queue


def harness_require_device() -> Tuple[Any, Any, Any]:
    """The timing device: the timestamp contract, plus the shipped visibility arm when it exists.

    This is the explicit door, so ``render/device.py`` consults ``adapter.features`` and raises
    ``RenderDeviceError`` for anything asked for that the adapter lacks. That is the right shape
    for the timestamp features -- a device without them cannot be timed at all -- and the wrong
    shape for the indexed-arm feature, whose absence should cost a slower draw and not a run. So
    the arm feature is added only when the adapter advertises it, which is the shipped product's
    own degradation shape (``PREFERRED_FEATURES`` is a wish for exactly this reason), and the
    record says which device was built either way.
    """
    from atreeviewer.render.device import get_device, pick_adapter

    wanted = list(TIMESTAMP_FEATURES)
    try:
        offered = {str(f) for f in pick_adapter().features}
    except Exception:
        offered = set()
    wanted += [f for f in INDEXED_ARM_FEATURES if f in offered]
    return get_device(required_features=tuple(wanted))


#: What the card was doing between two frames is part of what a frame cost, so the tool
#: asks the vendor tool. Absent (AMD, Intel, no driver in the path) simply means no
#: answer, and the measurement stays unqualified rather than being thrown away.
GPU_LOAD_QUERY = ("nvidia-smi", "--query-gpu=utilization.gpu,memory.used,clocks.sm",
                  "--format=csv,noheader,nounits")

#: Utilization at which a quoted median belongs to the queue and not to the frame.
BUSY_UTILIZATION_PERCENT = 20


def gpu_load() -> Dict[str, Any]:
    """``{utilization_percent, memory_used_mib, sm_clock_mhz}``, or ``{}`` if unanswerable."""
    try:
        raw = subprocess.check_output(list(GPU_LOAD_QUERY), timeout=5.0,
                                      stderr=subprocess.DEVNULL)
    except Exception:
        return {}
    line = raw.decode("utf-8", "replace").strip().splitlines()
    if not line:
        return {}
    fields = [chunk.strip() for chunk in line[0].split(",")]
    out: Dict[str, Any] = {}
    for key, value in zip(("utilization_percent", "memory_used_mib", "sm_clock_mhz"), fields):
        try:
            out[key] = int(float(value))
        except ValueError:
            continue
    return out


# -----------------------------------------------------------------------------
# what a record has to say about itself
# -----------------------------------------------------------------------------
#
# This section exists because of one file. ``tools/gpu_frame_time_baseline.json`` stated
# ``verdict.voxel_lod0_only_146_leaves = "OVER the ceiling, in every run, without exception"`` above
# ``verdict.arp = "VOID -- this compares the shipped path with itself"``. Read in that order, the file
# says the shipped voxel arm misses a 5 ms budget; the genuine measurement of the arm is under it.
# Two development agents were spent on the phantom before the second line was opened. The same file
# carries no commit sha, no frame count and no word about whether a shadow map was painted inside the
# bracket it timed, so nothing in it can be lined up against the code it supposedly measured.
#
# So the record now says all of that at record time, the writer refuses to emit a verdict pair that
# contradicts itself, thin or contended evidence is uncertified rather than certified, and a reader
# who opens an old file is told it is unattributable before they can quote it. None of it needs a
# device: every function here is a file read, a ``git`` call, or arithmetic on a dict.

#: Schema tag every record written from here on carries, and the first thing a loader reads. The
#: recorded baseline has no such tag and no provenance block, which is what :data:`LEGACY_SCHEMA`
#: names, and what :func:`classify_record` refuses to treat as a measurement of anything.
#:
#: ``/2`` to ``/3`` is the visibility-arm lanes: ``machine.device_features`` and its
#: ``indexed_arm_feature`` pair, the per-cell ``device_features``, and
#: ``renderer_state.arp_visibility_path`` with its counters and the cell's own delta. They are a
#: schema change and not an extra column because of what a record is FOR: an ``arp``=on cell of a
#: ``/2`` file timed SOME raster and the file cannot say which, so its milliseconds survive as a
#: number and lose their claim to be the frame the product ships. :func:`classify_record` says so at
#: read time rather than leaving an old file to look current, and :func:`record_completeness_gaps`
#: stops a ``/3`` writer from omitting the lane in the first place.
RECORD_SCHEMA = "gpu-frame-time-record/3"

#: The name a record with no provenance block is filed under by :func:`classify_record`.
LEGACY_SCHEMA = "legacy (no provenance block)"

#: The key the provenance block lives under.
PROVENANCE_KEY = "provenance"

#: Fewest timed frames a cell may hold and still be called CERTIFIED.
#:
#: Taken from the recorded grid rather than invented: that file ran every cell 5 times (one first
#: pass plus four best-of passes) and STILL watched one mesh 1920x1080 cell move between a 5.803 ms
#: median and a 2.207 ms median on identical code. Five pass-to-pass medians are the fewest that can
#: show a disagreement of that size as the card being taken rather than hide it as a result; at three
#: the median of a single contended frame IS the reported number. The tool's own ``--samples`` default
#: is 15 frames per cell, so this refuses sweeps typed down to one or two, not runs as documented.
MIN_CERTIFY_SAMPLES = 5

#: Card utilisation at or above which a cell's milliseconds belong to the queue and not to the frame.
#: This is deliberately :data:`BUSY_UTILIZATION_PERCENT` itself, the number that already prints "the
#: medians include another process's work": an instrument that warns at 20 percent and then certifies
#: at 99 would be documenting its own contradiction. The card this repo measures on is shared with
#: other agent worktrees on the box, so contention is the normal state, not an exceptional one.
MAX_CERTIFY_UTILIZATION_PERCENT = BUSY_UTILIZATION_PERCENT

#: The three answers ``shadow_state`` may hold.
#:
#: ``repainted`` -- at least one timed frame painted the shadow map inside the bracket, so the cell
#: timed a strictly more expensive frame than one that did not. ``cached`` -- the bracket holds no
#: shadow paint cost, either because a painted map was reused or because the pipeline that ran has no
#: shadow prepass to begin with (shipped path: ``shadow`` is an ARP stage, and the shipped frame
#: carries none). ``unknown`` -- the renderer could not answer, which is never a polite synonym for
#: one of the other two. Which of the two ``cached`` cases actually ran is in
#: ``shadow_evidence.shadow_in_frame``, and the printed column says so beside the state.
SHADOW_STATES = ("cached", "repainted", "unknown")

#: The pass label the shadow stage opens to paint its map (``arp-shadow-paint``), and the token every
#: pass of that stage carries (``arp-shadow-*``). A bracket that holds a paint pass held a repaint no
#: matter what the counters say, which is why the recorded labels corroborate :data:`SHADOW_STATES`
#: rather than being guessed from them.
SHADOW_PAINT_TOKEN = "shadow-paint"
SHADOW_PASS_TOKEN = "arp-shadow"

#: A verdict lane that begins with one of these words has withdrawn its own evidence. The comparison
#: is on the leading word, because a lane that argues about a void ("VOID -- this compares the shipped
#: path with itself") is still a void lane, while a lane that merely mentions the word in mid sentence
#: after stating a result is not withdrawing anything.
DISQUALIFYING_VERDICT_WORDS = ("void", "voided", "withdrawn", "retracted", "unmeasured",
                               "invalid", "unusable", "disqualified", "unsupported", "uncertified",
                               "unattributable")

#: Phrases that make a verdict lane ASSERT a ceiling result, which is what a void lane may not leave
#: another lane free to do.
CEILING_CLAIM_PHRASES = ("under the ceiling", "over the ceiling", "inside the ceiling",
                         "meets the ceiling", "misses the ceiling", "clears the ceiling",
                         "breaks the ceiling", "over budget", "under budget", "pass", "fail")

#: Which arm a verdict lane name is about, and the spellings that lane has been written under. The
#: recorded baseline calls its voxel arm ``voxel_lod0_only_146_leaves`` while a fresh sweep writes
#: ``voxel0_only_146_leaves``; a reader that matched only today's spelling would find no arm at all in
#: the old lane, and the fault it exists to catch is sitting in that lane's sentence.
ARM_LANE_ALIASES = {"mesh": ("mesh",),
                    "voxel0": ("voxel0", "voxel_lod0", "lod0", "voxel")}

#: The arms a record may hold cells for, and the order its verdict lanes are written in.
ARM_LANE_NAMES = tuple(ARM_LANE_ALIASES)

#: How an arm lane admits that it counted the switched mode, whose cells a void ``arp`` lane withdraws.
#: Deliberately phrases rather than the bare word "arp": an arm lane that says "arp off cells only" is
#: naming the mode it EXCLUDED, which is the safe thing to say.
ARP_MODE_CITATIONS = ("both arp modes", "both arp", "arp=on", "arp on", "both modes",
                      "on modes", "the on cells", "both arp mode")


class ProvenanceError(RuntimeError):
    """A record that cannot say what it was measured at, or that contradicts itself.

    Not a :class:`ProbeError`: nothing failed to measure. The RECORD is the thing at fault -- it names
    no commit, or it states a ceiling verdict in one field while another field withdraws the evidence
    for it. :func:`write_record` raises this instead of writing, and :func:`main` refuses the run.
    """


def git_provenance(cwd: Optional[str] = None) -> Dict[str, Any]:
    """``{commit, dirty, error}`` for the checkout ``cwd`` stands in. No device, no frames.

    ``commit`` is the short sha the measured code was built from and ``dirty`` says whether tracked
    files differed from it at the moment of measurement -- a dirty checkout means the record describes
    code that no commit names, which is exactly the case a later reader cannot reconstruct. Both are
    ``None`` when git cannot answer, and the reason rides along in ``error`` so the record says what
    it could not learn instead of leaving a blank that reads as clean.
    """
    root = cwd or REPO_ROOT
    out: Dict[str, Any] = {"commit": None, "dirty": None, "error": ""}

    def _run(args: Sequence[str]) -> Optional[str]:
        try:
            raw = subprocess.check_output(list(args), cwd=root, stderr=subprocess.DEVNULL,
                                          timeout=30.0)
        except Exception as exc:
            out["error"] = " ".join(str(exc).split())[:160] or type(exc).__name__
            return None
        return raw.decode("utf-8", "replace")

    sha = _run(["git", "rev-parse", "--short", "HEAD"])
    if sha is None:
        return out
    out["commit"] = sha.strip() or None
    status = _run(["git", "status", "--porcelain"])
    if status is not None:
        out["dirty"] = bool([line for line in status.splitlines() if line.strip()])
    return out


def card_utilization_percent_of(before: Optional[Dict[str, Any]],
                                after: Optional[Dict[str, Any]]) -> Optional[int]:
    """The busiest of two :func:`gpu_load` readings, or ``None`` when neither answered."""
    seen: List[int] = []
    for lane in (before, after):
        if not isinstance(lane, dict):
            continue
        try:
            seen.append(int(float(lane.get("utilization_percent"))))
        except (TypeError, ValueError):
            continue
    return max(seen) if seen else None


def card_utilization_percent(timing: Dict[str, Any]) -> Optional[int]:
    """The busiest the card said it was around this cell, or ``None`` when nothing answered.

    The sampler runs before and after the timed frames, never inside the bracket, so this qualifies
    the number rather than explaining it. ``None`` is an honest third state: a machine with no vendor
    tool is not a machine whose card was idle.
    """
    recorded = timing.get("card_utilization_percent")
    if recorded is not None:
        try:
            return int(float(recorded))
        except (TypeError, ValueError):
            pass
    return card_utilization_percent_of(timing.get("gpu_load_before"),
                                       timing.get("gpu_load_after"))


def _shadow_counters(state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``shadow`` lane of one :func:`renderer_voxel_state` reading, defensively."""
    lane = (state or {}).get("shadow")
    return lane if isinstance(lane, dict) else {}


def shadow_evidence(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]],
                    rows: Optional[Sequence[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Did THIS cell's timed frames paint the shadow map, reuse one, or carry none at all?

    Answered from the renderer's own counters, never from the milliseconds:
    ``stats()["arp"]["stages"]["shadow"]`` is the shadow stage's own report and it carries
    ``shadow_paints`` and ``shadow_reused`` (``advrender/shadow.py`` calls the cache hit by SPEC 5.3's
    name), so reading the pair across the cell says which frames paid for a paint. ``before`` and
    ``after`` are the two :func:`renderer_voxel_state` readings that bracket the frames, and the
    counters are cumulative over the renderer's life, so the DELTA is the cell's.

    The recorded labels of the timed frames are read too, and they outrank an unreadable counter:
    ``arp-shadow-paint`` inside the bracket is the paint pass happening in the frame that was timed,
    which is a fact about the frame rather than a fact about the bookkeeping.
    """
    rows = list(rows or [])
    paint_frames = 0
    shadow_frames = 0
    for row in rows:
        labels = list((row.get("pass_ms") or {}).keys()) + list(row.get("encoder_labels") or [])
        if any(SHADOW_PAINT_TOKEN in str(label) for label in labels):
            paint_frames += 1
        if any(SHADOW_PASS_TOKEN in str(label) for label in labels):
            shadow_frames += 1
    first, last = _shadow_counters(before), _shadow_counters(after)
    # ``stats()`` raising is the one way this lane can be silent for a reason that is not an answer.
    readable = bool((before or {}).get("available") and (after or {}).get("available"))
    paints = reuses = None
    if last.get("paints") is not None and first.get("paints") is not None:
        paints = max(0, int(last["paints"]) - int(first["paints"] or 0))
    if last.get("reuses") is not None and first.get("reuses") is not None:
        reuses = max(0, int(last["reuses"]) - int(first["reuses"] or 0))
    arp_frames = sum(1 for row in rows if ARP_FRAME_ENCODER in (row.get("encoder_labels") or []))
    reported = bool(last.get("reported")) and paints is not None
    if paints is not None and paints > 0 or paint_frames:
        in_frame = "painted"
    elif reported and (reuses or 0) > 0:
        in_frame = "reused"
    elif reported and paints == 0 and (reuses or 0) == 0 and not shadow_frames:
        in_frame = "none"
    elif (not last.get("present") and readable and not shadow_frames
            and arp_frames == 0 and rows):
        # No shadow stage has ever reported for this renderer AND not one timed frame went through
        # the ARP pipeline: the shipped path has no shadow prepass, so there is nothing to paint or
        # reuse. That is a read answer, not a missing one.
        in_frame = "none"
    else:
        in_frame = "unreadable"
    state = {"painted": "repainted", "reused": "cached", "none": "cached",
             "unreadable": "unknown"}[in_frame]
    notes = {
        "painted": "at least one timed frame painted the shadow map inside the bracket, so this "
                   "cell timed the expensive version of the frame",
        "reused": "the timed frames reused a shadow map painted outside the bracket, so no paint "
                  "cost is inside this number",
        "none": "no shadow prepass ran in the timed frames (the shipped path has none), so this "
                "number carries neither a paint nor a reuse of a depth map; it is not comparable "
                "with an ARP cell on the shadow lane",
        "unreadable": "the renderer could not answer the shadow stage's paint/reuse counters and no "
                      "shadow pass label was recorded, so the shadow cost inside this number is "
                      "unknown rather than zero",
    }[in_frame]
    return {
        "shadow_in_frame": in_frame,
        "shadow_state": shadow_state_of({"shadow_in_frame": in_frame}),
        "note": notes,
        "counters_readable": readable,
        "frames": len(rows),
        "paint_frames": paint_frames,
        "shadow_pass_frames": shadow_frames,
        "arp_frames": arp_frames,
        "paints_delta": paints,
        "reuses_delta": reuses,
        "stage_present": bool(last.get("present")),
        "stage_reported": bool(last.get("reported")),
        "shadow_enabled": last.get("enabled"),
        "shadow_paints": last.get("paints"),
        "shadow_reuses": last.get("reuses"),
        "arp_active": last.get("arp_active"),
        "counters_read": paints is not None,
    }


def shadow_state_of(evidence: Dict[str, Any]) -> str:
    """``cached`` / ``repainted`` / ``unknown``, the record-facing spelling of the evidence lane.

    A cell whose frames carried no shadow prepass at all is ``cached`` in the one sense this field
    exists for: the bracketed span holds no shadow paint cost. ``shadow_in_frame: "none"`` and the
    note beside it are what stop that being read as "a painted map was reused".
    """
    value = str((evidence or {}).get("shadow_in_frame") or "unreadable")
    return {"painted": "repainted", "reused": "cached", "none": "cached"}.get(value, "unknown")


def cell_evidence_gaps(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """Why this cell's number may not be CERTIFIED, even when the cell itself is a valid one.

    Two gates, both about the strength of the evidence rather than the honesty of the frame: fewer
    than :data:`MIN_CERTIFY_SAMPLES` timed frames, and a card that :data:`BUSY_UTILIZATION_PERCENT`
    or more of something else was using. A cell that records neither lane is not passed by: it is
    passed by only in a mid-run context where the instrument is about to write both, which is what
    :func:`classify_record` re-checks on the way back out of the file. Keeping these OUT of
    :func:`cell_defects` is deliberate -- a defect says the frame was not the scene, which voids the
    exit code, while a gap says the frame was the scene and there was not enough of it, which voids
    the QUOTABILITY of the number and nothing else.
    """
    gaps: List[str] = []
    value = timing.get("samples")
    if value is not None:
        try:
            count = int(value)
        except (TypeError, ValueError):
            count = None
        if count is not None and count < MIN_CERTIFY_SAMPLES:
            gaps.append("only %d timed frame(s), under the %d a median has to hold to be certified "
                        "(one contended frame would be the whole result here)"
                        % (count, MIN_CERTIFY_SAMPLES))
    util = card_utilization_percent(timing)
    if util is not None and util >= MAX_CERTIFY_UTILIZATION_PERCENT:
        gaps.append("the card reported %d%% utilization around this cell, at or over the %d%% "
                    "contention ceiling, so the median includes another process's work"
                    % (util, MAX_CERTIFY_UTILIZATION_PERCENT))
    return gaps


def _verdict_rows(verdicts: Sequence[Any]) -> List[Tuple[Dict[str, Any], Dict[str, Any],
                                                          List[str], List[str]]]:
    """Any caller's cell tuples, as four-long rows.

    Every gate in this file reads ``(record, timing, defects)``, and the sweep in :func:`main` now
    carries the evidence gaps as a fourth lane so one pass over the cells decides table, record and
    exit code together. Accepting both shapes keeps every existing caller -- and the tests that pin the
    three-long form -- working, and re-derives the gates when a caller forgot to bring them, so a
    forgetting cannot become a pass.
    """
    rows = []
    for entry in verdicts:
        rec, timing, defects = entry[0], entry[1], list(entry[2])
        gaps = list(entry[3]) if len(entry) > 3 else cell_evidence_gaps(rec, timing)
        rows.append((rec, timing, defects, gaps))
    return rows


def cell_certification(record: Dict[str, Any], timing: Dict[str, Any],
                       ceiling: float) -> Dict[str, Any]:
    """The whole account one cell gives of itself: validity, evidence, shadow, verdict."""
    defects = list(cell_defects(record, timing))
    gaps = cell_evidence_gaps(record, timing)
    median = timing.get("gpu_ms_median")
    under = (None if median is None else bool(float(median) < float(ceiling)))
    return {
        "certified": not defects and not gaps,
        "defect_free": not defects,
        "defects": [_one_line(text) for text in defects],
        "evidence_gaps": [_one_line(text) for text in gaps],
        "samples": timing.get("samples"),
        "card_utilization_percent": card_utilization_percent(timing),
        "shadow_state": timing.get("shadow_state"),
        "gpu_ms_median": median,
        "under_ceiling": under,
        "ceiling_ms": float(ceiling),
    }


def build_provenance(args: Any, records: Sequence[Dict[str, Any]],
                     ceiling: float, git: Optional[Dict[str, Any]] = None,
                     recorded_utc: Optional[str] = None) -> Dict[str, Any]:
    """The block that lets a later reader say what these milliseconds were measured ON.

    Written at record time from the run's own arguments and the checkout's own state, because no
    amount of prose added afterwards can recover a commit sha nobody kept. ``samples_per_cell_*`` and
    ``items_drawn_*`` are ranges rather than one number so a sweep that varied cannot be read as a
    sweep that did not; ``shadow_state`` is the run's worst case, since one repainted frame makes the
    median of the cell it belongs to a different quantity from the others.
    """
    cells = [timing for record in records for timing in record.get("timings") or []]
    samples = [int(t["samples"]) for t in cells if t.get("samples") is not None]
    items = [int(r["items"]) for r in records if r.get("items") is not None]
    states = [str(t.get("shadow_state")) for t in cells if t.get("shadow_state")]
    counted = dict((name, states.count(name)) for name in SHADOW_STATES)
    # Worst case, not majority: one cell that painted inside its bracket makes the sweep's medians
    # two different quantities, and one cell whose shadow lane could not be read is a cell a reader
    # may not assume was cached. A run that mixed cached with unknown would otherwise print "cached".
    overall = ("repainted" if counted.get("repainted") else
               "unknown" if counted.get("unknown") else
               "cached" if counted.get("cached") else "unknown")
    git = git if git is not None else git_provenance()
    return {
        "schema": RECORD_SCHEMA,
        "recorded_utc": recorded_utc or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tool": "tools/gpu_frame_time.py",
        "commit": git.get("commit"),
        "dirty": git.get("dirty"),
        "git_error": git.get("error") or "",
        "argv": [str(chunk) for chunk in (getattr(args, "argv_seen", None) or [])],
        "ceiling_ms": float(ceiling),
        "arms": sorted({str(r.get("arm")) for r in records}),
        "node_set": sorted({str(r.get("node_set")) for r in records if r.get("node_set")}),
        "items_drawn_min": min(items) if items else None,
        "items_drawn_max": max(items) if items else None,
        "sizes": sorted({"%dx%d" % (t["width"], t["height"]) for t in cells
                         if t.get("width") and t.get("height")}),
        "samples_requested": getattr(args, "samples", None),
        "warmup_requested": getattr(args, "warmup", None),
        "samples_per_cell_min": min(samples) if samples else None,
        "samples_per_cell_max": max(samples) if samples else None,
        "backend_requested": sorted({str(r.get("backend")) for r in records
                                    if r.get("backend")}),
        "granularity_requested": sorted({str(r.get("granularity")) for r in records
                                        if r.get("granularity")}),
        "arp_requested": getattr(args, "arp", None),
        "arp_modes": sorted({str(r.get("arp")) for r in records if r.get("arp")}),
        "shadow_state": overall,
        "shadow_states": counted,
        # The two lanes that say what KIND of frame these medians priced, as run-level answers
        # beside the per-cell ones: the device's feature list, and every visibility arm the sweep
        # reported. A run that mixed arms across cells is visible here as two names, the way a run
        # that mixed cached with repainted is visible in ``shadow_states``.
        "device_features": sorted({str(f) for record in records
                                   for f in (record.get("device_features") or ())}),
        "visibility_paths": sorted({
            str(((timing.get("renderer_state") or {}).get("arp_visibility_path")))
            for record in records if str(record.get("arp", "")).strip().lower() == "on"
            for timing in record.get("timings") or []
            if isinstance(timing.get("renderer_state") or {}, dict)
            and (timing.get("renderer_state") or {}).get("available")
            and "arp_visibility_path" in (timing.get("renderer_state") or {})}),
        "cells": len(cells),
        "thresholds": {"min_samples": MIN_CERTIFY_SAMPLES,
                       "max_utilization_percent": MAX_CERTIFY_UTILIZATION_PERCENT},
    }


def _verdict_is_void(text: Any) -> bool:
    """Does this verdict lane withdraw its own evidence?"""
    if not isinstance(text, str):
        return False
    lead = re.sub(r"^[^A-Za-z]+", "", text.strip()).split(None, 1)
    if not lead:
        return False
    word = re.sub(r"[^a-z]", "", lead[0].lower())
    return word in DISQUALIFYING_VERDICT_WORDS


def _asserts_ceiling(text: Any) -> bool:
    """Does this verdict lane state a pass/fail answer against the ceiling?"""
    if not isinstance(text, str):
        return False
    lowered = text.lower()
    return any(phrase in lowered for phrase in CEILING_CLAIM_PHRASES)


def _lane_arms(lane: str) -> Tuple[str, ...]:
    """Which arms a verdict lane name is about, in :data:`ARM_LANE_ALIASES` order."""
    lowered = str(lane).lower()
    return tuple(name for name in ARM_LANE_ALIASES
                 if any(word in lowered for word in ARM_LANE_ALIASES[name]))


def _cites_switched_mode(text: str) -> bool:
    """Does this arm lane say it counted the ARP mode a void ``arp`` lane has just withdrawn?"""
    lowered = str(text).lower()
    return any(phrase in lowered for phrase in ARP_MODE_CITATIONS)


def _record_cells(payload: Dict[str, Any], arm: str) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Every ``(cell record, timing)`` of one arm that a verdict could rest on."""
    out: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for record in payload.get("arms") or []:
        if not isinstance(record, dict) or str(record.get("arm")) != arm:
            continue
        for timing in record.get("timings") or []:
            if isinstance(timing, dict):
                out.append((record, timing))
    return out


def _ms_values(text: Any) -> List[float]:
    """The millisecond figures a verdict sentence quotes, to the precision it quotes them at."""
    out = []
    for chunk in re.findall(r"\d+\.\d+", str(text or "")):
        try:
            out.append(round(float(chunk), 3))
        except ValueError:
            continue
    return out


def verdict_contradictions(payload: Dict[str, Any]) -> List[str]:
    """Every place this record's own verdict lanes disagree with each other.

    The rule the recorded baseline broke: a lane that disqualifies itself (``verdict.arp`` reading
    VOID) takes its evidence with it, and the top-line verdicts built on that evidence may then not
    assert a ceiling result. Three shapes of the same fault are caught, in this order:

    1. an arm lane asserts pass/fail and EVERY cell of that arm is a cell the void lane withdrew --
       or is defective, or was never certified;
    2. an arm lane asserts pass/fail and quotes a median figure that only the withdrawn cells produce,
       which is how a void ``arp=on`` run leaks into a sentence about the arm;
    3. an arm lane asserts pass/fail while saying out loud that its evidence spans the withdrawn mode
       ("both ARP modes"), which is the only thing that can speak about a hand written or legacy file
       whose cells are not in the record/3 layout.

    Returns sentences, not booleans: the caller has to be able to tell a reader WHICH pair is at fault.
    """
    verdicts = payload.get("verdict")
    if not isinstance(verdicts, dict):
        return []
    void_lanes = sorted(str(lane) for lane, text in verdicts.items() if _verdict_is_void(text))
    if not void_lanes:
        return []
    void_arp = [lane for lane in void_lanes if "arp" in lane.lower()]
    out: List[str] = []
    for lane in sorted(verdicts):
        text = verdicts[lane]
        if lane in void_lanes or not isinstance(text, str) or not _asserts_ceiling(text):
            continue
        for arm in _lane_arms(lane):
            cells = _record_cells(payload, arm)
            if cells:
                switched = set()
                if void_arp:
                    switched = {"on"}
                void_cells = [(r, t) for r, t in cells if str(r.get("arp")) in switched]
                live = [(r, t) for r, t in cells if str(r.get("arp")) not in switched
                        and not cell_defects(r, t)]
                if void_arp and not live:
                    out.append("verdict.%s asserts a ceiling result for arm '%s' while every cell of "
                               "that arm is withdrawn by verdict.%s -- %s"
                               % (lane, arm, " or ".join(void_arp), _one_line(text)[:120]))
                    continue
                if void_arp and live:
                    quoted = _ms_values(text)
                    dead = set()
                    for _r, timing in void_cells:
                        median = timing.get("gpu_ms_median")
                        if median is not None:
                            dead.add(round(float(median), 3))
                    standing = set()
                    for _r, timing in live:
                        median = timing.get("gpu_ms_median")
                        if median is not None:
                            standing.add(round(float(median), 3))
                    only_void = sorted(value for value in quoted if value in dead and value not in standing)
                    if only_void:
                        out.append("verdict.%s quotes %s ms, a median no surviving cell of arm '%s' "
                                   "produces: it comes only from the cells verdict.%s withdraws"
                                   % (lane, ", ".join("%.3f" % value for value in only_void),
                                      arm, " or ".join(void_arp)))
            elif void_arp and _cites_switched_mode(text):
                out.append("verdict.%s asserts a ceiling result and says its evidence spans the mode "
                           "verdict.%s withdraws ('%s'), so this sentence is about cells this record "
                           "has voided: %s"
                           % (lane, " or ".join(void_arp),
                              _one_line(text)[:120], "see the void lane before quoting this arm"))
    return out


def build_verdict(records: Sequence[Dict[str, Any]],
                  verdicts: Sequence[Tuple[Dict[str, Any], Dict[str, Any], List[str]]],
                  ceiling: float) -> Dict[str, Any]:
    """This run's verdict lanes, derived only from the cells that may carry them.

    The writer builds its sentences from the same certified sets :func:`classify_record` will re-check
    on the way back in, which is what makes rule 1 above structurally unreachable for a fresh record:
    an arm lane here can only be PASS or FAIL if a cell that survives the ARP void and the evidence
    gates produced it, and with no such cell the lane reads UNSUPPORTED, which cannot be quoted as a
    result. The ``arp`` lane states what the encoder labels of the timed frames showed.
    """
    out: Dict[str, Any] = {"ceiling_ms": float(ceiling)}
    arp_cells = [(r, t, d) for r, t, d, _g in _verdict_rows(verdicts)
                 if str(r.get("arp")) == "on"]
    if not arp_cells:
        out["arp"] = ("UNMEASURED -- no arp=on cell ran in this sweep, so nothing here says anything "
                      "about ARP; ask for --arp both")
    else:
        carried = [timing for _r, timing, _d in arp_cells
                   if int(timing.get("arp_encoder_frames") or 0) > 0]
        clean = [timing for _r, timing, defects in arp_cells if not defects]
        if not carried:
            out["arp"] = ("VOID -- not one timed frame of the %d arp=on cells carried the '%s' "
                          "encoder, so these cells measured the shipped path twice and are not a "
                          "statement about ARP" % (len(arp_cells), ARP_FRAME_ENCODER))
        elif len(clean) < len(arp_cells):
            out["arp"] = ("VOID -- %d of the %d arp=on cells carry a defect, so the mode pair below "
                          "is incomplete" % (len(arp_cells) - len(clean), len(arp_cells)))
        else:
            out["arp"] = ("MEASURED -- %d arp=on cells are defect free and %d of them carried the "
                          "'%s' encoder inside the timed frames"
                          % (len(clean), len(carried), ARP_FRAME_ENCODER))
    for arm in ARM_LANE_NAMES:
        cells = [(r, t, d) for r, t, d, _g in _verdict_rows(verdicts)
                 if str(r.get("arm")) == arm]
        if not cells:
            continue
        surviving = [(r, t) for r, t, d in cells
                     if str(r.get("arp")) != "on" or not str(out.get("arp", "")).lower().startswith(
                         ("void", "unmeasured"))]
        certified = [(r, t) for r, t in surviving
                     if not cell_defects(r, t) and not cell_evidence_gaps(r, t)]
        name = "%s_only_%s" % (arm, (cells[0][0].get("node_set") or "nodes"))
        slow = sorted(float(t["gpu_ms_median"]) for _r, t in certified
                      if t.get("gpu_ms_median") is not None)
        over = [value for value in slow if not value < float(ceiling)]
        if not certified:
            out[name] = ("UNSUPPORTED -- no cell of arm '%s' in this run is certified (defect free "
                         "and above the %d frame and %d%% utilization evidence gates), so no ceiling "
                         "result may be stated for it here"
                         % (arm, MIN_CERTIFY_SAMPLES, MAX_CERTIFY_UTILIZATION_PERCENT))
        elif over:
            out[name] = ("OVER the ceiling on %d certified cell(s): the slowest is %.3f ms against "
                         "a %.3f ms limit" % (len(certified), max(over), float(ceiling)))
        else:
            out[name] = ("UNDER the ceiling on all %d certified cell(s): the slowest is %.3f ms "
                         "against a %.3f ms limit"
                         % (len(certified), max(slow), float(ceiling)))
    out["basis"] = ("every lane above is derived from the certified cells only; a cell is certified "
                    "when it carries no defect, at least %d timed frames and a card under %d%% "
                    "utilization, and the record's provenance block names the commit it was measured "
                    "at" % (MIN_CERTIFY_SAMPLES, MAX_CERTIFY_UTILIZATION_PERCENT))
    return out


def record_cell_lanes(payload: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """The ``(cell record, timing)`` pairs a record is making claims about."""
    out: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for record in payload.get("arms") or []:
        if not isinstance(record, dict):
            continue
        for timing in record.get("timings") or []:
            if isinstance(timing, dict):
                out.append((record, timing))
    return out


def record_completeness_gaps(payload: Dict[str, Any]) -> List[str]:
    """Lanes a record/3 file has to fill in, because no reader can reconstruct them later.

    A frame count and a shadow lane per cell are the two facts the recorded baseline left out and that
    change what its milliseconds mean: three timed frames is a median of three, and a cell whose shadow
    map was painted inside the bracket measures a different quantity from one that reused it. Both come
    off the instrument for free at record time, so a fresh record that omits one is a bug in the writer,
    and the writer is where the bug should be stopped. The visibility arm of an ``arp``=on cell is the
    third of them, added with this schema: it prices a different raster depending on which one ran, and
    it is the reason a ``/2`` arp=on cell may not be quoted as the shipped frame even when its commit
    is this one.
    """
    gaps: List[str] = []
    for record, timing in record_cell_lanes(payload):
        label = "%s arp=%s %s %dx%d" % (
            record.get("arm"), record.get("arp"), record.get("node_set"),
            timing.get("width") or 0, timing.get("height") or 0)
        if timing.get("samples") is None:
            gaps.append("%s states no frame count" % label)
        if timing.get("shadow_state") not in SHADOW_STATES:
            gaps.append("%s states no shadow lane (one of %s)"
                        % (label, "/".join(SHADOW_STATES)))
        # The same argument one level deeper, and the reason the schema moved to /3. Which raster
        # the frame drew is free at record time and unrecoverable afterwards: a writer that lets it
        # through is the next week's legacy file, and "it drew the indexed arm" and "nobody looked"
        # are the same sentence once the card is cold.
        state = timing.get("renderer_state")
        if (str(record.get("arp", "")).strip().lower() == "on"
                and isinstance(state, dict) and state.get("available")
                and "arp_visibility_path" not in state):
            gaps.append("%s states no ARP visibility arm (indexed/non-indexed/asked-not-built), so "
                        "its milliseconds belong to a raster the file cannot name" % label)
    provenance = payload.get(PROVENANCE_KEY) or {}
    if provenance.get("thresholds", {}) != {"min_samples": MIN_CERTIFY_SAMPLES,
                                            "max_utilization_percent":
                                                MAX_CERTIFY_UTILIZATION_PERCENT}:
        gaps.append("the provenance block does not restate the evidence thresholds this tool certifies "
                    "with, so a future reader cannot tell which floor the cells were judged against")
    return gaps


def assert_record_consistent(payload: Dict[str, Any]) -> None:
    """Refuse a record that contradicts itself, or that cannot say where it came from."""
    if not isinstance(payload.get(PROVENANCE_KEY), dict):
        raise ProvenanceError("record has no %s block, so nothing in it can be lined up against the "
                              "code it measured" % PROVENANCE_KEY)
    provenance = payload[PROVENANCE_KEY]
    if provenance.get("schema") != RECORD_SCHEMA:
        raise ProvenanceError("record names schema %r, this tool writes %r"
                              % (provenance.get("schema"), RECORD_SCHEMA))
    thin = record_completeness_gaps(payload)
    if thin:
        raise ProvenanceError("record cannot certify itself: %s" % "; ".join(thin))
    bad = verdict_contradictions(payload)
    if bad:
        raise ProvenanceError("record contradicts itself: %s" % " | ".join(bad))


def write_record(path: str, payload: Dict[str, Any]) -> str:
    """Validate, then write. A self-contradicting record is refused and the old file is untouched."""
    assert_record_consistent(payload)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
    return path


def record_provenance(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The provenance block of a record, or ``{}`` for one written before provenance existed."""
    block = payload.get(PROVENANCE_KEY)
    return block if isinstance(block, dict) else {}


def classify_record(payload: Dict[str, Any],
                    current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What a reader may believe of this record, stated before any number in it can be quoted.

    Answers four questions and prints the answers as sentences: does the record say what it was
    measured at (``attributed``), is that the code you are standing in (``stale``), how strong was the
    evidence per cell (``cells``), and do its own verdict lanes disagree (``contradictions``). A
    record with no provenance block is ``legacy``: it predates this tool's own account of itself, so
    its numbers cannot be attached to a commit, its frame counts and shadow state were never recorded,
    and every cell in it is uncertified by construction. Nothing here touches a device.
    """
    current = current if current is not None else git_provenance()
    provenance = record_provenance(payload)
    legacy = not provenance
    commit = provenance.get("commit")
    stale = bool(commit and current.get("commit") and commit != current.get("commit"))
    attributed = bool(commit) and not legacy
    warnings: List[str] = []
    cells: List[Dict[str, Any]] = []
    if legacy:
        warnings.append("UNATTRIBUTABLE: this record carries no %s block (no commit sha, no frame "
                        "count per cell, no shadow state, no card contention), so it predates the "
                        "instrument that could say what it measured -- treat every millisecond in it "
                        "as uncertified and unattributable" % PROVENANCE_KEY)
    elif not commit:
        warnings.append("UNATTRIBUTABLE: the provenance block of this record could not name a commit "
                        "(%s), so its numbers cannot be lined up with any checkout"
                        % (provenance.get("git_error") or "git answered nothing"))
    if stale:
        warnings.append("STALE: these numbers were recorded at commit %s%s and this checkout is %s -- "
                        "the code that produced them is not the code in front of you, so the "
                        "measurements predate this build and must be re-recorded before being quoted "
                        "against it" % (commit, ", dirty" if provenance.get("dirty") else "",
                                        current.get("commit")))
    elif attributed and provenance.get("dirty"):
        warnings.append("DIRTY SOURCE: recorded at commit %s with a modified working tree, so the "
                        "sha alone does not describe the code these frames ran" % commit)
    # A record/2 sweep is attributed, on this very commit, and still cannot name the raster its
    # arp=on cells timed. Commit staleness is the wrong lens for that: the file is not out of date,
    # it is out of vocabulary, and only the arp=on cells are affected by it.
    prior_schema = bool(provenance) and provenance.get("schema") != RECORD_SCHEMA
    if prior_schema:
        warnings.append("OLDER SCHEMA: this record names %s and this tool writes %s, so it carries "
                        "no visibility-arm lane -- an arp=on cell of it timed SOME raster and the "
                        "file cannot say which, which makes its milliseconds a measurement of a "
                        "frame this checkout may not build"
                        % (provenance.get("schema"), RECORD_SCHEMA))
    for record in payload.get("arms") or []:
        if not isinstance(record, dict):
            continue
        for timing in record.get("timings") or []:
            if not isinstance(timing, dict):
                continue
            gaps = list(cell_evidence_gaps(record, timing))
            # A cell whose frame was not the scene certifies nothing either, whatever its frame count
            # says, and the reader has to be told which of the two reasons it has.
            defects = [_one_line(text) for text in cell_defects(record, timing)]
            if legacy and timing.get("samples") is None:
                gaps.append("the record never stated how many frames this cell timed")
            if (prior_schema and str(record.get("arp", "")).strip().lower() == "on"
                    and "arp_visibility_path"
                    not in (timing.get("renderer_state") or {})):
                gaps.append("an arp=on cell of a %s record states no visibility arm, so it cannot "
                            "be certified as a measurement of the shipped indexed frame"
                            % (provenance.get("schema") or "unlabelled"))
            cells.append({"cell": "%s arp=%s %s %s+%s %dx%d" % (
                record.get("arm"), record.get("arp"), record.get("node_set"),
                record.get("backend") or "n/a", record.get("granularity") or "n/a",
                timing.get("width") or 0, timing.get("height") or 0),
                "samples": timing.get("samples"),
                "card_utilization_percent": card_utilization_percent(timing),
                "shadow_state": timing.get("shadow_state"),
                "certified": not gaps and not defects,
                "gaps": gaps,
                "defects": defects})
    certified = sum(1 for cell in cells if cell["certified"])
    if legacy and cells:
        for cell in cells:
            warnings.append("UNCERTIFIED: %s -- %s" % (
                cell["cell"], "; ".join(cell["gaps"] + cell["defects"])))
    elif cells and not certified:
        warnings.append("UNCERTIFIED: none of the %d cells in this record clears the %d-frame and "
                        "%d%% utilization evidence gates"
                        % (len(cells), MIN_CERTIFY_SAMPLES, MAX_CERTIFY_UTILIZATION_PERCENT))
    contradictions = verdict_contradictions(payload)
    for sentence in contradictions:
        warnings.append("CONTRADICTION: %s" % sentence)
    return {
        "schema": provenance.get("schema") or LEGACY_SCHEMA,
        "current_schema": RECORD_SCHEMA,
        "prior_schema": prior_schema,
        "provenance": provenance,
        "commit": commit,
        "current_commit": current.get("commit"),
        "dirty": provenance.get("dirty"),
        "attributed": attributed,
        "legacy": legacy,
        "stale": stale,
        "cells": cells,
        "cells_certified": certified,
        "cells_uncertified": len(cells) - certified,
        "contradictions": contradictions,
        "quotable": bool(attributed and not stale and not contradictions and certified),
        "warnings": warnings,
    }


def load_record(path: str, current: Optional[Dict[str, Any]] = None
                ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """``(payload, audit)`` for a record file. Reads it; never writes, never opens a device."""
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ProvenanceError("%s holds a %s, not a record object"
                              % (os.path.basename(path), type(payload).__name__))
    return payload, classify_record(payload, current=current)


def provenance_lines(payload: Dict[str, Any],
                     current: Optional[Dict[str, Any]] = None) -> List[str]:
    """The provenance block as console lines, plus every warning the loader would raise."""
    audit = classify_record(payload, current=current)
    provenance = audit["provenance"]
    lines = ["provenance: %s" % audit["schema"]]
    if provenance:
        lines.append("  recorded at commit %s%s, this checkout is %s" % (
            audit["commit"] or "unknown",
            "" if audit["dirty"] is None else (" (dirty)" if audit["dirty"] else " (clean)"),
            audit["current_commit"] or "unknown"))
        lines.append("  %s frame(s) per cell (certified at >= %d), card ceiling %d%% utilization" % (
            "requested %s, cells held %s-%s" % (provenance.get("samples_requested"),
                                                provenance.get("samples_per_cell_min"),
                                                provenance.get("samples_per_cell_max"))
            if provenance.get("samples_requested") is not None else "unrecorded",
            MIN_CERTIFY_SAMPLES, MAX_CERTIFY_UTILIZATION_PERCENT))
        lines.append("  node set %s, %s item(s) drawn, backend %s, granularity %s, arp %s" % (
            ",".join(provenance.get("node_set") or []) or "?",
            "%s-%s" % (provenance.get("items_drawn_min"), provenance.get("items_drawn_max")),
            ",".join(provenance.get("backend_requested") or []) or "?",
            ",".join(provenance.get("granularity_requested") or []) or "?",
            ",".join(provenance.get("arp_modes") or []) or "?"))
        lines.append("  shadow_state %s (cached %d / repainted %d / unknown %d)" % (
            provenance.get("shadow_state"),
            int((provenance.get("shadow_states") or {}).get("cached") or 0),
            int((provenance.get("shadow_states") or {}).get("repainted") or 0),
            int((provenance.get("shadow_states") or {}).get("unknown") or 0)))
    for line in audit["warnings"]:
        lines.append("  WARNING %s" % line)
    if not audit["warnings"]:
        lines.append("  no provenance warning: the record names this checkout and every quoted "
                     "verdict rests on a certified cell")
    return lines


def inspect_record(path: str, current: Optional[Dict[str, Any]] = None) -> int:
    """Print what one record file may be believed for, and leave it exactly as it was."""
    try:
        payload, audit = load_record(path, current=current)
    except OSError as exc:
        print("gpu_frame_time: could not read %s: %s" % (path, exc), file=sys.stderr)
        return EXIT_USAGE
    except ValueError as exc:
        print("gpu_frame_time: %s is not readable JSON: %s"
              % (path, " ".join(str(exc).split())[:160]), file=sys.stderr)
        return EXIT_USAGE
    except ProvenanceError as exc:
        print("gpu_frame_time: %s" % exc, file=sys.stderr)
        return EXIT_INTERNAL
    print("record: %s" % path.replace("\\", "/"))
    for line in provenance_lines(payload, current=current):
        print(line)
    print("  %d cell(s): %d certified, %d uncertified" % (
        len(audit["cells"]), audit["cells_certified"], audit["cells_uncertified"]))
    print("  verdicts: %s" % ", ".join(
        "%s=%s" % (lane, "VOID" if _verdict_is_void(text) else "asserted")
        for lane, text in sorted((payload.get("verdict") or {}).items())
        if isinstance(text, str)) or "none recorded in this file")
    print("  quotable: %s" % ("yes" if audit["quotable"] else
                              "NO -- see the warnings above"))
    return EXIT_OK if audit["quotable"] else EXIT_INVALID_CELLS


# -----------------------------------------------------------------------------
# the scene under test
# -----------------------------------------------------------------------------


def resolve_asset(spec: str, allow_replica: bool = False) -> Tuple[str, str]:
    """(path, origin) for a short tier name or an explicit ``.atree`` path.

    ``origin`` is ``"shipped"`` or ``"replica"`` and belongs in every record, because the
    ``assets/`` directory is gitignored and the shipped bakes can be absent from a checkout.
    With ``--allow-replica`` an absent tier is rebuilt by the repo's own bake writer
    (``tests/fixtures/synth_assets.bake_evidence_kwargs``), which is the same shape replica
    ``tests/test_fixture_shape.py`` compares against the real file: tier D's replica lands on
    146 leaf nodes and 3 mesh rows, but it is NOT the shipped bake and its payload differs,
    so a number taken from one must never be quoted as the other's.
    """
    tier = spec.upper()
    if tier in ("A", "B", "C", "D"):
        if harness.has_asset(tier):
            return harness.asset_file(tier), "shipped"
        if not allow_replica:
            raise ProbeError(
                "shipped tier %s is not checked out (assets/ is gitignored); pass "
                "--allow-replica to measure the shape replica instead" % tier)
        return build_replica(tier), "replica"
    if os.path.isfile(spec):
        return os.path.abspath(spec), "explicit"
    raise ProbeError("asset '%s' is neither a shipped tier (A/B/C/D) nor a readable file"
                     % spec)


def build_replica(tier: str) -> str:
    """Write (or reuse) the shape replica of ``tier`` under the harness cache."""
    sys.path.insert(0, os.path.join(REPO_ROOT, "tests", "fixtures"))
    import synth_assets

    path = harness.unique_path("gpu_frame_time_replica_%s.atree" % tier, "gpu_frame_time")
    if not os.path.isfile(path):
        synth_assets.write_bake_asset(path, compress=False,
                                      **synth_assets.bake_evidence_kwargs(tier))
    return path


def arp_switch(controller: Any, renderer: Any) -> Optional[Tuple[Any, Any]]:
    """The owner of ``set_arp_enabled`` in this tree, or ``None`` when there is none.

    The task this tool was written for asks for both ARP modes. ``set_arp_enabled`` exists
    on the branch that landed the advanced renderer, not on every checkout, so the tool
    asks the objects instead of assuming either way and says which it found.
    """
    for owner in (renderer, controller):
        setter = getattr(owner, "set_arp_enabled", None)
        if callable(setter):
            return (owner, setter)
    return None


def leaf_nodes(controller: Any) -> List[int]:
    """Nodes that store no children: ``child0`` is the invalid index.

    Same predicate ``core.model.HierarchyIndex.leaf_mask`` and
    ``core.container`` use, so "the 146" here is the 146 the shape suite counts.
    """
    from atreeviewer.core.container import K_INVALID_INDEX

    resource = controller.resource
    child0 = np.asarray(resource.nodes["child0"])
    return [int(i) for i in range(controller.node_count())
            if int(child0[int(i)]) == int(K_INVALID_INDEX)]


def storing_nodes(controller: Any) -> List[int]:
    """Exactly the set ``HeadlessController.draw_all()`` names."""
    return [int(node) for node in range(controller.node_count())
            if controller._row_stores_geometry(int(node))]


def arm_rows(controller: Any, nodes: Sequence[int], arm: str) -> Tuple[Dict[int, int], List[int]]:
    """node -> representation index for ``arm``, plus the nodes the arm cannot name.

    ``mesh`` takes the node's mesh row. ``voxel0`` takes the node's FIRST voxel row:
    ``atreeviewer/cli/protocol.py`` states the container stores voxel levels finest
    first, and ``core/container.py`` refuses a span that is not fine to coarse, so the
    first voxel row of the stored order is LOD0. Neither arm guesses from an end of the
    list, and neither re-sorts by ``lod_error``, which ties are common in.
    """
    chosen: Dict[int, int] = {}
    skipped: List[int] = []
    for node in nodes:
        rows = controller.representations(int(node))
        pick = None
        for row in rows:
            if arm == "mesh":
                if str(row.get("kind")) == "mesh":
                    pick = row
                    break
            else:
                if bool(row.get("is_voxel")):
                    pick = row
                    break
        if pick is None:
            skipped.append(int(node))
            continue
        chosen[int(node)] = int(pick["representation_index"])
    return chosen, skipped


def scene_rows(resource: Any, rep_ids: Sequence[int]) -> Dict[str, int]:
    """Triangle and voxel totals over the distinct rows a frame actually draws."""
    tris = 0
    voxels = 0
    verts = 0
    for rep in sorted(set(int(x) for x in rep_ids)):
        record = resource.representation(int(rep))
        tris += int(record["num_tris"])
        voxels += int(record["num_voxels"])
        verts += int(record["num_verts"])
    return {"distinct_rows": len(set(int(x) for x in rep_ids)),
            "triangles_shared_rows": tris, "voxels_shared_rows": voxels,
            "vertices_shared_rows": verts}


def instanced_totals(controller: Any, chosen: Dict[int, int]) -> Dict[str, int]:
    """Triangles / voxels the GPU is asked to draw, counting every instance."""
    resource = controller.resource
    tris = 0
    voxels = 0
    verts = 0
    for node, rep in chosen.items():
        record = resource.representation(int(rep))
        tris += int(record["num_tris"])
        voxels += int(record["num_voxels"])
        verts += int(record["num_verts"])
    return {"triangles": tris, "voxels": voxels, "vertices": verts}


# -----------------------------------------------------------------------------
# material binding
# -----------------------------------------------------------------------------

#: The subfolder of the asset's own directory that holds the sidecar materials. The
#: ``.atree`` container stores material NAMES only (``core/materials.py``,
#: ``MaterialTable.from_resource``), so a frame drawn without this folder is a frame drawn
#: with no texture at all -- and texture sampling changes what a frame costs.
MATERIAL_SUBDIR = "Material"

#: The surface roles the default heuristic recognises, and the words that claim one.
#: Two roles because tier D has two materials: the leaf surface and the bark surface.
#: "tileable" reads as bark because a tiled surface is the continuous trunk/branch skin;
#: a leaf surface is atlased, not tiled.
ROLE_WORDS = (
    ("foliage", ("foliage", "leaf", "leaves", "frond", "canopy", "needle")),
    ("bark", ("bark", "trunk", "branch", "twig", "wood", "stem", "tileable")),
)

#: What a row's shading says when its name claims no word of its own. A row that declares
#: itself double sided draws a surface with two faces, which is a leaf.
DOUBLE_SIDED_ROLE = "foliage"

#: The channel a frame must be drawn under to be judgeable as a picture.
#: ``atreeviewer/render/channels.DEFAULT_CHANNEL`` is ``vertex_normal`` -- normals packed
#: into RGB, in which every material looks like a blue-green static field and a swapped
#: foliage/bark binding is simply not visible. ``base_color`` is the channel that puts the
#: bound textures on screen, so it is what this harness renders by default.
PICTURE_CHANNEL = "base_color"


def role_of(label: str) -> Optional[str]:
    """The surface role ``label`` claims, or ``None`` when it claims none or claims both.

    Ambiguity is REFUSED rather than guessed: a name that carries a leaf word and a bark
    word has no honest reading, and picking one is how a tree ends up wearing bark as
    leaves. An ambiguous file is reported as unmatched instead of bound.
    """
    lowered = str(label or "").lower()
    claimed = [role for role, words in ROLE_WORDS
               if any(word in lowered for word in words)]
    if len(claimed) == 1:
        return claimed[0]
    return None


def material_files(asset_path: str) -> List[str]:
    """The ``.T3D`` files in the asset's own ``Material/`` folder, sorted for printing.

    Sorted so the OUTPUT is stable and nothing else. Binding by position in this list is
    wrong for tier D: alphabetical order puts ``MI_Yoshino_Cherry_01_Bark`` first, which
    would hang bark on row 0 (the double sided leaf material) and foliage on row 1.
    """
    folder = os.path.join(os.path.dirname(os.path.abspath(asset_path)), MATERIAL_SUBDIR)
    if not os.path.isdir(folder):
        return []
    return sorted(os.path.abspath(os.path.join(folder, name))
                  for name in os.listdir(folder)
                  if name.lower().endswith(".t3d")
                  and os.path.isfile(os.path.join(folder, name)))


def row_roles(controller: Any) -> Dict[int, Dict[str, Any]]:
    """``index -> {name, role, ...}`` for every material row the asset declares."""
    out: Dict[int, Dict[str, Any]] = {}
    for item in controller.material_list().get("items") or []:
        index = int(item["index"])
        name = str(item.get("short_name") or item.get("name") or "")
        role = role_of(name)
        basis = "name"
        if role is None and bool(item.get("double_sided")):
            role = DOUBLE_SIDED_ROLE
            basis = "double_sided declaration"
        out[index] = {"name": name, "role": role, "role_basis": basis,
                      "double_sided": bool(item.get("double_sided"))}
    return out


def default_materials(controller: Any,
                      asset_path: str) -> Tuple[Dict[int, str], List[str]]:
    """Match the asset's ``Material/`` folder to its rows by surface role, and say how.

    Returns ``(index -> .T3D path, notes)``. A file or row whose role cannot be read, and a
    role two files both claim, are LEFT UNBOUND and named in ``notes``; this never guesses a
    row into a texture it did not ask for.
    """
    notes: List[str] = []
    files = material_files(asset_path)
    if not files:
        notes.append("no %s folder beside the asset, so nothing could be bound"
                     % MATERIAL_SUBDIR)
        return {}, notes

    by_role: Dict[str, List[str]] = {}
    for path in files:
        role = role_of(os.path.splitext(os.path.basename(path))[0])
        if role is None:
            notes.append("unmatched file %s: its name claims no leaf or bark role"
                         % os.path.basename(path))
            continue
        by_role.setdefault(role, []).append(path)

    roles = row_roles(controller)
    mapping: Dict[int, str] = {}
    for role, candidates in sorted(by_role.items()):
        if len(candidates) > 1:
            notes.append("unmatched files %s: %d of them claim the %s role, so the tool "
                         "will not pick one"
                         % (", ".join(os.path.basename(c) for c in candidates),
                            len(candidates), role))
            continue
        wanted = sorted(i for i, row in roles.items() if row["role"] == role)
        if not wanted:
            notes.append("unmatched file %s: no material row reads as %s"
                         % (os.path.basename(candidates[0]), role))
            continue
        mapping[wanted[0]] = candidates[0]
        notes.append("row %d (%s) <- %s: both read as %s, row role from its %s"
                     % (wanted[0], roles[wanted[0]]["name"], os.path.basename(candidates[0]),
                        role, roles[wanted[0]]["role_basis"]))
        for extra in wanted[1:]:
            notes.append("row %d (%s) left unbound: only one %s material file exists"
                         % (extra, roles[extra]["name"], role))
    for index, row in sorted(roles.items()):
        if index in mapping:
            continue
        if row["role"] is None:
            notes.append("row %d (%s) left unbound: neither its name nor its shading "
                         "declares a leaf or bark role" % (index, row["name"]))
        elif not by_role.get(row["role"]):
            notes.append("row %d (%s) left unbound: no %s file in %s/"
                         % (index, row["name"], row["role"], MATERIAL_SUBDIR))
    return mapping, notes


def parse_material_specs(specs: Sequence[str]) -> Dict[int, str]:
    """``--materials`` values to ``{index: path}``; repeatable and/or comma separated.

    These pairs are the owner's verified mapping and always win over :func:`default_materials`.
    For tier D that is ``0=<...>MI_Yoshino_Cherry_01_Foliage.T3D`` and
    ``1=<...>MI_Yoshino_Cherry_01_Bark.T3D``. Row 0 is ``TwoSided_Material`` and row 1 is
    ``Tileable_Material``; the names the ``.T3D`` files carry do not match the rows' names,
    so there is no name based auto match to lean on and the INDEX is the only thing that
    decides which row wears which skin. Swapping the two indices puts bark on the leaves.
    """
    out: Dict[int, str] = {}
    for chunk in specs:
        for piece in str(chunk).split(","):
            piece = piece.strip()
            if not piece:
                continue
            if "=" not in piece:
                raise ProbeError("bad --materials '%s', expected INDEX=PATH" % piece)
            head, _sep, tail = piece.partition("=")
            try:
                index = int(head.strip())
            except ValueError:
                raise ProbeError("bad --materials '%s': index '%s' is not an integer"
                                 % (piece, head.strip()))
            if index < 0:
                raise ProbeError("bad --materials '%s': index must not be negative" % piece)
            if not tail.strip():
                raise ProbeError("bad --materials '%s': no path after the '='" % piece)
            path = os.path.abspath(tail.strip())
            if index in out and out[index] != path:
                raise ProbeError("material row %d named twice with different files" % index)
            out[index] = path
    return out


def bind_materials(controller: Any, asset_path: str,
                   explicit: Optional[Dict[int, str]] = None) -> Dict[str, Any]:
    """Apply ``.T3D`` materials to the controller's rows and report exactly what landed.

    This record is what lets a measured frame be quoted as a textured one. ``bound`` names
    each row, the file applied, the name that file carries internally, the shading model it
    selected, and which map paths the table resolved to. A row that could not be matched is
    LISTED rather than skipped in silence, because a texture-less frame costs a different
    amount than a textured one.
    """
    roles = row_roles(controller)
    if explicit is not None:
        mapping = dict(explicit)
        how = "explicit --materials"
        notes: List[str] = []
    else:
        mapping, notes = default_materials(controller, asset_path)
        how = "Material/ role heuristic" if mapping else "no binding found"

    bound: List[Dict[str, Any]] = []
    errors: List[str] = []
    for index in sorted(mapping):
        path = mapping[index]
        if not os.path.isfile(path):
            errors.append("row %d: no such material file %s"
                          % (index, path.replace("\\", "/")))
            continue
        try:
            reply = controller.load_material(int(index), path)
        except Exception as exc:
            errors.append("row %d: %s" % (index, " ".join(str(exc).split())[:200]))
            continue
        maps = dict(reply.get("maps") or {})
        resolved = {slot: str(maps.get(slot) or "") for slot in ("base_color", "normal")}
        after = {int(item["index"]): item
                 for item in controller.material_list().get("items") or []}
        bound.append({
            "index": int(index),
            "row_name": roles.get(int(index), {}).get("name", ""),
            "source": path.replace("\\", "/"),
            "t3d_name": str(reply.get("material") or ""),
            "model": str(reply.get("model") or ""),
            "maps": resolved,
            "maps_resolved": sum(1 for one in resolved.values()
                                 if one and os.path.isfile(one)),
            "ignored": [str(word) for word in reply.get("ignored") or []],
            "double_sided": bool(after.get(int(index), {}).get("double_sided")),
        })
    covered = set(int(row["index"]) for row in bound)
    return {
        "how": how,
        "sidecar_folder": bool(material_files(asset_path)),
        "rows_total": len(roles),
        "materials_bound": len(bound),
        "bound": bound,
        "unbound_rows": [{"index": i, "name": roles[i]["name"], "role": roles[i]["role"]}
                         for i in sorted(roles) if i not in covered],
        "errors": errors,
        "notes": notes,
        # A frame is the acceptance picture only if it wore the asset's materials.
        "acceptance_picture": len(bound) > 0,
    }


def texture_state(renderer: Any) -> Dict[str, Any]:
    """What the render layer actually holds, read off its material library.

    ``materials_bound`` alone only proves the table was TOLD about a ``.T3D``. The GPU side
    is the one that decides the frame's cost, and ``cached_textures`` counts the decoded
    textures the library is really holding. A bound table with zero cached textures is a
    frame drawn with the material's scalars and no pixels, and may not be sold as textured.
    """
    try:
        library = getattr(renderer, "material_library", None)
        stats = library.stats() if library is not None else {}
    except Exception as exc:
        return {"readable": False, "reason": " ".join(str(exc).split())[:160]}
    keep = ("materials", "cached_textures", "texture_bytes", "decodes", "two_sided_declared")
    out = {key: stats.get(key) for key in keep if key in stats}
    out["readable"] = True
    return out


def channel_state(controller: Any, renderer: Any) -> Dict[str, Any]:
    """Which channel the frame is really drawn under, read back from the two modules that decide it.

    ``set_channel`` answers with ``applied: False, pending: True`` on a session that has not
    rendered since the request, which is normal and not a refusal: the renderer consumes the
    option on its next frame. That makes the reply useless as evidence, and the evidence
    matters in one specific way -- ``channels.DEFAULT_CHANNEL`` is ``vertex_normal``, a view
    where material colour is invisible. Textures bound but drawn as packed normals is a
    picture no human can judge, so the tool reads the channel back AFTER the frames and
    refuses to call the result an acceptance picture unless it comes back ``base_color``.
    """
    out: Dict[str, Any] = {}
    for label, owner in (("controller", controller), ("renderer", renderer)):
        try:
            getter = getattr(owner, "channel", None)
            out[label] = None if getter is None else str(getter if not callable(getter)
                                                          else getter())
        except Exception as exc:
            # ``channel`` is a property on some renderers, so reading it can be the failure.
            out[label] = "unreadable: %s" % " ".join(str(exc).split())[:80]
    real = [v for v in (out.get("renderer"), out.get("controller"))
            if v and not str(v).startswith("unreadable")]
    out["drawn_as"] = real[0] if real else None
    return out


def material_lines(report: Dict[str, Any]) -> str:
    """The printed account of which row got which file, which maps resolved, which did not."""
    lines = ["materials: %d of %d rows bound (%s)"
             % (report["materials_bound"], report["rows_total"], report["how"])]
    for row in report["bound"]:
        maps = ", ".join(
            "%s=%s" % (slot, os.path.basename(path) if path else "none")
            for slot, path in sorted(row["maps"].items()))
        lines.append("  row %d (%s) <- %s [t3d name %s, model %s, double_sided %s, "
                     "maps resolved %d: %s]"
                     % (row["index"], row["row_name"], os.path.basename(row["source"]),
                        row["t3d_name"], row["model"], row["double_sided"],
                        row["maps_resolved"], maps))
        if row["ignored"]:
            lines.append("    params the viewer has no math for, dropped: %s"
                         % ", ".join(row["ignored"]))
    for row in report["unbound_rows"]:
        lines.append("  row %d (%s) NOT BOUND -- no .T3D matched it"
                     % (row["index"], row["name"]))
    for note in report["notes"]:
        lines.append("  note: %s" % note)
    for error in report["errors"]:
        lines.append("  FAILED: %s" % error)
    return "\n".join(lines)


def _one_line(text: Any) -> str:
    """One ASCII line, which is what an error message has to be here."""
    return " ".join(str(text).split())[:200]


# -----------------------------------------------------------------------------
# the two voxel levers, and the proof that they moved
# -----------------------------------------------------------------------------


def bind_renderer(controller: Any, renderer: Any) -> None:
    """Bind the tool's renderer as the session's renderer, so a switch can be APPLIED.

    ``_renderer_object()`` answers with ``ViewerRenderer`` the CLASS while the session holds no
    instance, so ``_apply_render_option`` returns ``applied: False, pending: True`` for every switch
    and the cell can only claim the value is queued for a renderer nobody has shown. Binding is what
    the product's own UI path does, and it is what makes ``applied`` mean the instance that will
    draw this frame took the call. ``_push_to_renderer`` replays the session values either way, so
    this changes the evidence rather than the picture.
    """
    if not hasattr(controller, "renderer"):
        raise ProbeError("the controller has no renderer member to bind, so a voxel "
                         "switch cannot be applied to this tree's renderer")
    controller.renderer = renderer


def _reply_lane(controller: Any, line: str, verb: str) -> Dict[str, Any]:
    """One CLI line, in the lane shape :func:`drive_session_switches` writes.

    Kept separate from that function rather than folded into it because the setting lanes are judged
    on ``applied``/``pending`` as well as ``accepted`` -- a voxel lever that never reached a renderer
    is not the lever the row claims -- and a ``pick`` has no renderer to reach. Sharing one list would
    have the draw verbs inherit a rule they cannot satisfy.
    """
    try:
        rows = controller.run_line(line)
    except Exception as exc:
        rows = [(False, verb, {}, 0.0, "%s: %s" % (type(exc).__name__, exc))]
    row = rows[0] if rows else (False, verb, {}, 0.0, "no command was answered")
    ok, _name, reply, _secs, error = row
    reply = reply if isinstance(reply, dict) else {}
    return {"requested": line.split(" ", 1)[1] if " " in line else "",
            "line": line,
            "accepted": bool(ok),
            "applied": bool(reply.get("applied", True)),
            "pending": bool(reply.get("pending")),
            "error": _one_line(error or "")}


def drive_draw_set(controller: Any, chosen: Dict[int, int],
                   direct: bool = False) -> Dict[str, Any]:
    """Put the arm's rows on the frame, and record HOW.

    The default route is the grammar a person types: ``pick <node> rep:<i>`` for every node in the
    set, then one ``node draw <node> ...``. That matters more for the mesh arm than for the voxel one.
    ``voxel_granularity`` offers ``voxel`` and ``voxel_brick`` and nothing else
    (``render/channels.py``), so there is no verb that makes a frame "mesh-only": the mesh arm EXISTS
    only as 146 named representations, and a pick the CLI refused leaves the node on whatever row the
    session last held. A sweep that then timed the frame would report a mesh number for a voxel frame.

    ``direct`` is the escape hatch for a session with no CLI: the same two member calls the tool used
    before, recorded as ``how: "member"`` so a record can always be read as the weaker claim.
    """
    nodes = sorted(int(n) for n in chosen)
    how = "member" if (direct or not hasattr(controller, "run_line")) else "cli"
    lanes: Dict[str, Any] = {}
    if not nodes:
        return {"how": how, "lines": 0, "lanes": lanes, "planned": 0}
    if how == "cli":
        for node in nodes:
            lanes["pick %d" % node] = _reply_lane(
                controller, "pick %d rep:%d" % (node, int(chosen[node])), "pick")
        lanes["node draw"] = _reply_lane(
            controller, "node draw " + " ".join(str(n) for n in nodes), "draw")
    else:
        for node in nodes:
            controller.choose(int(node), {"representation_index": int(chosen[node])})
        controller.draw_nodes(nodes)
        lanes["choose+draw_nodes"] = {"requested": "%d nodes" % len(nodes),
                                      "line": "member calls, no CLI grammar",
                                      "accepted": True, "applied": True, "pending": False,
                                      "error": ""}
    return {"how": how, "lines": len(lanes), "lanes": lanes, "planned": len(nodes)}


def sweep_axes(arm: str, backends: Sequence[str],
               granularities: Sequence[str]) -> List[Tuple[Optional[str], Optional[str]]]:
    """The (backend, granularity) cells one arm actually sweeps.

    A mesh frame draws no voxels, so the two voxel switches are not levers it can move and the mesh
    arm gets ONE cell with neither named: printing four identical mesh rows under four different
    switch labels is exactly the shape that turns clock noise into a claimed 2x lever. The voxel arm
    gets the full cross product, and each of those cells has to bring back the token it asked for.
    """
    if str(arm) == "mesh":
        return [(None, None)]
    return [(backend, granularity) for backend in backends for granularity in granularities]


def drive_session_switches(controller: Any, backend: Optional[str] = None,
                           granularity: Optional[str] = None,
                           arp_mode: Optional[bool] = None,
                           channel: Optional[str] = None) -> Dict[str, Any]:
    """Run the setting verbs through the CLI and record each answer verbatim.

    Every verb goes through ``run_line``, i.e. the same grammar a person types, so a refusal by the
    CLI is caught here rather than being invisible in a number. The reply fields kept are the ones
    that decide whether the setting is real: ``accepted`` (the verb did not raise), ``applied`` /
    ``pending`` (whether a live renderer instance took it) and ``error`` (the sentence it refused
    with). What the renderer ended up holding is a separate question answered by
    :func:`renderer_voxel_state`, because a CLI reply only ever reports the session.

    ``arp_mode`` of ``None`` means this cell asks for no ARP move. Otherwise the verb
    ``arp enable`` is driven rather than the renderer member, because ``_finish_renderer_push``
    replays the SESSION's flag into every later frame: a tool that armed the renderer directly had
    its choice overwritten by the next push, which is how an "arp on" row came to measure an
    arp-off picture.

    ``channel`` is driven the same way when given. It names which stream the frame PNGs are a
    picture of, and a cell that asked for ``base_color`` and was answered ``vertex_normal`` is
    describing a different picture than its own row claims.
    """
    out: Dict[str, Any] = {}
    lines: List[Tuple[str, str]] = []
    if backend:
        lines.append(("voxel_backend", backend))
    if granularity:
        lines.append(("voxel_granularity", granularity))
    if arp_mode is not None:
        lines.append(("arp_enable", "true" if arp_mode else "false"))
    if channel:
        lines.append(("channel", channel))
    for verb, value in lines:
        line = "arp enable %s" % value if verb == "arp_enable" else "%s %s" % (verb, value)
        try:
            rows = controller.run_line(line)
        except Exception as exc:
            rows = [(False, verb, {}, 0.0, "%s: %s" % (type(exc).__name__, exc))]
        row = rows[0] if rows else (False, verb, {}, 0.0, "no command was answered")
        ok, _name, reply, _secs, error = row
        reply = reply if isinstance(reply, dict) else {}
        out[verb] = {
            "requested": value,
            "line": line,
            "accepted": bool(ok),
            "applied": bool(reply.get("applied")),
            "pending": bool(reply.get("pending")),
            "reply_value": str(reply.get(verb, reply.get("enabled", ""))),
            "renderer": str(reply.get("renderer") or ""),
            "error": _one_line(error or ""),
        }
    return out


#: The stage counters that name WHICH visibility raster drew. ``primitive_index`` and
#: ``indexed_pipelines`` are the stage's capability gauges: :meth:`ArpVisibilityStage
#: ._wants_primitive_index` sets the first once the device answers yes, ``_ensure_indexed`` sets
#: the second once the ``draw_indexed`` pipelines compile, and ``_disable_indexed`` POPS BOTH when
#: a driver refuses the directive or a descriptor. ``index_slots`` and ``vertex_records`` are only
#: ever written beside ``render_pass.draw_indexed`` and ``vertex_slots`` only beside
#: ``render_pass.draw``, so one of those two names is proof of the arm the frame actually took.
ARP_VISIBILITY_ARM_KEYS = ("primitive_index", "indexed_pipelines", "vertex_slots",
                           "index_slots", "vertex_records")

#: The counters of one visibility stage that ADD UP over the frames a stage draws, and therefore
#: mean something as a difference between two readings. The two gauges above are deliberately
#: excluded from that arithmetic: ``indexed_pipelines`` is ``len(self._indexed_pipelines)``, the
#: same three objects on every reading, so a delta of it reports a change that cannot happen.
ARP_VISIBILITY_TOTALS = ("index_slots", "vertex_slots", "vertex_records", "primitives",
                         "draws", "frames", "draws_skipped", "pipeline_binds",
                         "draw_set_switches")


def _visibility_reports(renderer: Any) -> List[Dict[str, Any]]:
    """Every stage object behind the ``visibility`` slot, as its own ``stats()`` report.

    ``stats()["arp"]["stages"]["visibility"]`` CANNOT answer which raster encoded: the slot is a
    :class:`advrender.stages.StagePair` whose report nests past ``ARP_WIRE_DEPTH``, so on both arms
    that lane collapses to ``{"reported": true, "encodes": N}``. This walks the door
    ``renderer.py`` already walks for its own shadow block -- ``_arp.stage(slot).members`` -- and
    asks each member. All the reports come back rather than the first non-empty one, because the
    slot pairs ``ArpVisibilityStage`` with ``ArpGroundStage``, and the ground stage reports
    ``frames`` and ``draws`` and no arm key at any time.
    """
    try:
        pair = renderer._arp.stage("visibility")
    except Exception:
        return []
    members = getattr(pair, "members", None)
    if members is None:
        # A slot wired to a bare stage object, which is what a stub or a single-member pair is.
        members = (("", pair),) if callable(getattr(pair, "stats", None)) else ()
    out: List[Dict[str, Any]] = []
    for _label, stage in members:
        try:
            report = getattr(stage, "stats", lambda: {})() or {}
        except Exception:
            continue
        if isinstance(report, dict):
            out.append(report)
    return out


def arp_visibility_path(renderer: Any) -> Dict[str, Any]:
    """Which visibility raster the live ARP frames built, read off the stage object itself.

    Four answers. ``indexed``: the stage holds compiled ``draw_indexed`` pipelines and has asked
    for no plain ``draw`` vertex slots. ``non-indexed``: ``vertex_slots`` counted, which is
    :meth:`ArpVisibilityStage._disable_indexed` downgrading a device that DOES advertise the
    feature, or a device that never advertised it at all -- :func:`visibility_arm_defects` tells
    those two apart by the record's own ``device_features`` lane. ``asked-not-built``: the stage
    reported counters and none of them is an arm name, which is a stage that registered before it
    encoded anything. ``None``: the renderer would not answer.

    The answer is the RENDERER's, cumulative over its life, because that is what the stage knows;
    the per-cell question is answered from :func:`_visibility_delta` beside it.
    """
    reports = _visibility_reports(renderer)
    report = next((one for one in reports
                   if any(key in one for key in ARP_VISIBILITY_ARM_KEYS)), {})
    if not report:
        report = next((one for one in reports if one), {})
    counters = {key: report.get(key) for key in
                ("primitive_index", "indexed_pipelines", "index_slots", "vertex_slots",
                 "vertex_records", "primitives", "draws", "frames") if key in report}
    if not counters:
        return {"path": None, "counters": {}}
    if counters.get("vertex_slots"):
        return {"path": "non-indexed", "counters": counters}
    if counters.get("indexed_pipelines"):
        return {"path": "indexed", "counters": counters}
    return {"path": "asked-not-built", "counters": counters}


def _visibility_delta(before: Optional[Dict[str, Any]],
                      after: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """This cell's own visibility draw counters, out of the two readings that bracket its frames.

    The stage totals count from the renderer's birth and one renderer serves every cell of a run,
    exactly like the voxel decline counters :func:`_decline_delta` exists for. Judged on the
    absolute lane instead, a cell that drew nothing but the indexed arm would inherit an earlier
    cell's ``vertex_slots`` and be accused of a raster it never encoded -- the same confusion, one
    level deeper, that the comment above :func:`cell_defects`' encoder rule records for ``arp``.
    An empty answer means a reading carried no lane at all, which the caller falls back on; it is
    never read as "this cell drew nothing".
    """
    first = (before or {}).get("arp_visibility_counters")
    last = (after or {}).get("arp_visibility_counters")
    if not isinstance(first, dict) or not isinstance(last, dict):
        return {}
    out: Dict[str, int] = {}
    for key in ARP_VISIBILITY_TOTALS:
        if key not in first and key not in last:
            continue
        try:
            out[key] = max(0, int(last.get(key) or 0) - int(first.get(key) or 0))
        except (TypeError, ValueError):
            out[key] = 0
    return out


def renderer_voxel_state(renderer: Any) -> Dict[str, Any]:
    """What the renderer itself says it draws with, read off its own report.

    A CLI reply says what the session asked for. This says what the frame will use: it is
    ``ViewerRenderer.stats()`` with the two getters as a second opinion, plus the voxel decline
    counters, because a compute frame that refused most of its ranges is a cheap frame that did not
    draw what it was asked to. ``available: false`` is the honest answer for a renderer that cannot
    report, and an unreported setting makes its cell invalid.
    """
    stats: Dict[str, Any] = {}
    try:
        stats = dict(renderer.stats() or {})
    except Exception as exc:
        return {"available": False, "error": "stats() raised %s" % type(exc).__name__}
    backend = stats.get("voxel_backend")
    granularity = stats.get("voxel_granularity")
    for key, getter in (("voxel_backend", "voxel_backend"),
                        ("voxel_granularity", "voxel_granularity")):
        if backend is not None and granularity is not None:
            break
        probe = getattr(renderer, getter, None)
        if callable(probe):
            try:
                value = str(probe())
                if key == "voxel_backend":
                    backend = backend if backend is not None else value
                else:
                    granularity = granularity if granularity is not None else value
            except Exception:
                continue
    compute = stats.get("voxel_compute") or {}
    arp = stats.get("arp") or {}
    visibility = arp_visibility_path(renderer)
    return {
        "available": True,
        # The frame's own answer about which raster encoded, not the device's capability:
        # ``ArpVisibilityStage._disable_indexed`` downgrades a device that HAS the feature to the
        # shipped draw when the directive or a pipeline descriptor is refused, and that is a fact
        # about this cell's milliseconds.
        "arp_visibility_path": visibility.get("path"),
        "arp_visibility_counters": visibility.get("counters"),
        "shadow": renderer_shadow_lane(arp),
        "voxel_backend": None if backend is None else str(backend),
        "voxel_granularity": None if granularity is None else str(granularity),
        "channel": (str(stats["channel"]) if stats.get("channel") is not None else None),
        "arp_enabled": (bool(arp.get("enabled")) if isinstance(arp, dict) and
                        "enabled" in arp else None),
        "arp_active": (bool(arp.get("active")) if isinstance(arp, dict) and
                       "active" in arp else None),
        "arp_reason": str(arp.get("reason") or "") if isinstance(arp, dict) else "",
        "voxel_fallbacks": int(stats.get("voxel_fallbacks") or 0),
        "voxel_refused_ranges": int(stats.get("voxel_refused_ranges") or 0),
        "voxel_witness_ranges": int(stats.get("voxel_witness_ranges") or 0),
        "raster_ranges": int(compute.get("ranges") or 0) if isinstance(compute, dict) else 0,
        "notes": [_one_line(note) for note in (stats.get("notes") or [])][:6],
        "msaa_samples": int(stats.get("msaa_samples") or 0),
        "msaa_fallback": str(stats.get("msaa_fallback") or ""),
    }


def renderer_shadow_lane(arp: Any) -> Dict[str, Any]:
    """The shadow stage's own counters, out of ``stats()["arp"]["stages"]["shadow"]``.

    ``advrender/pipeline.py`` names the slot ``shadow`` and :mod:`advrender.shadow` reports it under
    SPEC 5.3's keys: ``shadow_paints`` counts the frames that painted the map, ``shadow_reused`` the
    cache hits, ``enabled`` whether the stage was asked to draw at all. The counters are cumulative
    over the renderer's life, so a cell is judged on the DELTA between its two readings, exactly like
    :func:`_decline_delta`.

    Three answers, and they are not the same claim: the stage key is ABSENT while no ARP stage has
    registered, PRESENT-BUT-UNREPORTED once it registers but before it encodes, and REPORTED with the
    counters after that. ``reported: false`` is therefore not "the map was not painted"; it is "this
    lane measured nothing".
    """
    blank = {"present": False, "reported": False, "enabled": None, "paints": None,
             "reuses": None, "encodes": None, "arp_active": None, "stage_reason": ""}
    if not isinstance(arp, dict):
        return dict(blank)
    stages = arp.get("stages")
    stage = stages.get("shadow") if isinstance(stages, dict) else None
    blank["arp_active"] = (bool(arp["active"]) if "active" in arp else None)
    if not isinstance(stage, dict):
        blank["stage_reason"] = ("no arp stage lane" if isinstance(stages, dict)
                                 and stages.get("reported") is False else "")
        return blank

    def _count(key):
        try:
            return int(stage.get(key))
        except (TypeError, ValueError):
            return None

    return {
        "present": True,
        "reported": bool(stage.get("reported")),
        "enabled": (bool(stage["enabled"]) if "enabled" in stage else None),
        "paints": _count("shadow_paints"),
        "reuses": _count("shadow_reused"),
        "encodes": _count("encodes"),
        "arp_active": blank["arp_active"],
        "stage_reason": _one_line(stage.get("reason") or ""),
    }


def _decline_delta(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, int]:
    """The renderer's voxel decline counters as a difference over this cell's frames.

    ``stats()["voxel_fallbacks"]`` and its two halves count from the renderer's birth, and one
    renderer serves every cell of a run, so an absolute reading would blame a later cell for an
    earlier one's refused ranges. A cell is judged on what moved while it was being timed.
    """
    out: Dict[str, int] = {}
    for key in ("voxel_fallbacks", "voxel_refused_ranges", "voxel_witness_ranges"):
        try:
            out[key] = max(0, int(after.get(key) or 0) - int(before.get(key) or 0))
        except (TypeError, ValueError):
            out[key] = 0
    return out


def picture_evidence(controller: Any, renderer: Any, width: int, height: int,
                     pixels: Optional[np.ndarray] = None) -> Dict[str, Any]:
    """Pixels of one timed frame, graded against the background model.

    The coverage lane is ``tests.harness._foreground_mask``: pixels that are not the contract
    sky-and-ground ramp for this exact camera. That is deliberately not a "not black" test --
    a frame that cleared to black reads as fully covered by a naive non-background count, which is
    the mistake ``tools/repro_catalogue.py`` was written to make visible -- and it is not a
    histogram either, because a texture-less tree over a gradient has plenty of colours whether or
    not the draw set held anything. An empty draw set gives a coverage of about zero here.
    ``pixels`` lets the caller grade the frame it is holding, which is what the timing loop does so
    that the graded picture and the written PNG are the same bytes.

    ``black_fraction`` is the other half of the guard, and it exists because of a measured case: an
    ARP-on frame read back off this offscreen target comes home near black with a faint tree in it,
    which the background model scores as coverage 1.0000 -- every pixel differs from the gradient,
    including the sky that is not there. A near black readback is therefore reported as a defect,
    because a picture that cannot be seen cannot confirm that the frame drew anything.

    ``transparent_fraction`` is the third guard and it asks the question the other two cannot: did the
    frame leave texels whose alpha nobody wrote.  A viewport growth is where that shows, because
    :meth:`ViewerRenderer.resize` reallocates the internal colour target and a bypass still holding
    the previous extent paints only part of the new one.  Measured on this bake: the grown 1280x720
    cell carries 15 334 alpha-0 texels where the shipped path carries none, and the two cells of
    that sweep print the SAME coverage (0.0266) with 0.0% against 1.7% black while the darkness
    ceiling sits at 95% -- neither of the two existing columns can see this defect, and this lane is
    the only one of the three that does.  A readback with no alpha channel reports the pair as
    ``null`` and the table prints ``?``, which is an unmeasured guard rather than a clean one.
    """
    try:
        if pixels is None:
            pixels = renderer.read_pixels()
        view, proj, _eye = controller.camera_matrices(width, height)
        mask = harness._foreground_mask(pixels, view, proj)
        # What share of the frame the SUBJECT spans, on the same box arithmetic the fill loop
        # and the acceptance picture tool measure with. Coverage alone cannot say it: a small
        # tree on a big gradient and a thin branch across the frame can share one coverage
        # number while pricing completely different fragment loads, and "the timed frame covers
        # 2.7% of the target" was exactly the lane this tool used to leave unstated.
        frame_box = _avc_crop_box(mask, max_area_fraction=1.0)
        subject_extent = round(float(max(frame_box["width"] / float(pixels.shape[1]),
                                         frame_box["height"] / float(pixels.shape[0]))), 4)
        rgb = np.asarray(pixels)[:, :, :3].astype(np.int32)
        packed = (rgb[:, :, 0] * 1024 + rgb[:, :, 1]) * 1024 + rgb[:, :, 2]
        black_fraction = float((rgb.max(axis=2) < 8).mean())
        src = np.asarray(pixels)
        transparent_fraction = None
        transparent_pixels = None
        if src.ndim == 3 and src.shape[2] > 3:
            holes = src[:, :, 3] == 0
            transparent_pixels = int(np.count_nonzero(holes))
            # Six places, not the five the two older columns keep: the ceiling here is 0.001, and a
            # share rounded to 0.0001 lands on the wrong side of it -- 307 unpainted texels of a
            # 640x480 frame is 0.0999%, which this lane must call a rounding, and a five place round
            # called it 0.001 and refused the cell. The capture harness's transparent_texels rounds
            # the same mean to six places, so one frame now reaches both gates with one number.
            transparent_fraction = round(float(holes.mean()), 6)
        return {
            "width": int(pixels.shape[1]),
            "height": int(pixels.shape[0]),
            "coverage": round(float(np.mean(mask)), 5),
            "subject_extent": subject_extent,
            "covered_pixels": int(np.count_nonzero(mask)),
            "distinct_rgb_levels": int(len(np.unique(packed))),
            "mean_rgb": [round(float(rgb[:, :, c].mean()), 1) for c in range(3)],
            "black_fraction": round(black_fraction, 5),
            "transparent_fraction": transparent_fraction,
            "transparent_pixels": transparent_pixels,
            "all_one_colour": bool(len(np.unique(packed)) <= 1),
            "camera": [[round(float(v), 6) for v in np.asarray(view).reshape(-1)],
                       [round(float(v), 6) for v in np.asarray(proj).reshape(-1)]],
        }
    except Exception as exc:
        return {"error": "picture lane failed %s: %s" % (type(exc).__name__, _one_line(exc))}


# -----------------------------------------------------------------------------
# is this cell allowed to claim anything
# -----------------------------------------------------------------------------


def material_lanes(report: Dict[str, Any]) -> Dict[str, Any]:
    """The material report as per-row acceptance lanes, which is what the guard reads.

    :func:`bind_materials` answers for the whole run; a cell needs to know whether the row it drew
    wore a texture at all. A row the caller named that failed to apply is a defect on every cell of
    the run, so it is carried here as ``accepted: false`` with the refusal sentence. A row nobody
    named is not a lane: the fully untextured case is :data:`EXIT_NO_MATERIALS` and the
    ``_UNTEXTURED`` file name's business, not a reason to void a measurement the caller asked for
    on purpose with ``--allow-untextured``.
    """
    lanes: Dict[str, Any] = {}
    for row in report.get("bound") or []:
        lanes[str(int(row["index"]))] = {
            "accepted": True, "source": row.get("source", ""),
            "t3d_name": row.get("t3d_name", ""), "maps_resolved": row.get("maps_resolved", 0),
        }
    for error in report.get("errors") or []:
        head, _sep, rest = str(error).partition(":")
        index = head.strip().replace("row", "").strip() or "?"
        lanes.setdefault(index, {"accepted": False, "error": _one_line(rest)})
    return lanes


def frame_encoder_labels(timing: Dict[str, Any]) -> Optional[List[List[str]]]:
    """One sorted list of encoder labels per timed frame, or ``None`` if the cell recorded none.

    Reads the ``encoder_labels`` lane :func:`time_frames` writes, and falls back to the keys of each
    frame's ``encoder_ms`` so a record written before that lane existed is still auditable. ``None``
    means this timing carries no per-frame evidence at all, and the guard says nothing about it --
    the same rule :func:`cell_defects` applies to a channel it could not read back, so a lane the
    instrument never took cannot be either a pass or a defect.
    """
    rows = timing.get("frames")
    if not isinstance(rows, list) or not rows:
        return None
    out: List[List[str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        labels = row.get("encoder_labels")
        if labels is None:
            labels = sorted((row.get("encoder_ms") or {}).keys())
        out.append(sorted(str(name) for name in labels))
    return out or None


def _label_summary(labels: Sequence[Sequence[str]]) -> str:
    """The distinct per-frame encoder label sets, each with the number of frames that held it."""
    counts: Dict[str, int] = {}
    for frame in labels:
        key = ", ".join("'%s'" % name for name in frame) or "(no encoder was bracketed)"
        counts[key] = counts.get(key, 0) + 1
    return "; ".join("%s x%d" % (key, counts[key]) for key in sorted(counts))


def _sha256_file(path: str) -> str:
    """sha256 of a file's bytes, chunked so a 1080p PNG costs nothing."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def arp_frame_encoder_defects(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """Did the frames this cell timed belong to the pipeline the row says they belong to?

    ``--arp`` is a request; the encoder label of the frame is the fact. An ARP frame is built inside
    ``renderer._render_arp`` under ``atree-arp-frame`` and never creates ``atree-frame``, so a
    frame holding only ``atree-frame`` was drawn by the shipped path no matter what
    ``stats()["arp"]["enabled"]`` answers -- that flag reports the session's wish, and the renderer
    degrades to the shipped path on its own when ``_ensure_arp`` finds the ARP modules missing or a
    previous ARP frame failed.

    This guard exists because a plausible number is cheap to produce. :func:`FrameProbe.collect`
    takes the frame's span from WHICHEVER of the two frame brackets the frame opened, and falls back
    to ``max(spans.values())`` when it opened neither, so a cell on the wrong pipeline still hands
    back a milliseconds column that reads like a frame time -- the ``arp`` column of
    ``tools/gpu_frame_time_baseline.json`` certified six cells whose frames never opened an ARP
    bracket at all. The fallback stays (an encoder rename must not kill a measurement), and this
    check is the broader of the two label rules: :func:`frame_span_defects` can only judge the
    bracket that WON each span, while this reads every timed frame's whole label set.

    An ``arp`` of ``none`` -- the cell that drove no ARP verb -- gets no sentence either way, and
    neither does a timing that recorded no frames: both are unrecorded, not proven.
    """
    asked = str(record.get("arp", "")).strip().lower()
    if asked not in ("on", "off"):
        return []
    labels = frame_encoder_labels(timing)
    if labels is None:
        return []
    holders = [index for index, frame in enumerate(labels) if ARP_FRAME_ENCODER in frame]
    seen = _label_summary(labels)
    if asked == "on" and not holders:
        return ["not one of the %d timed frames held an '%s' encoder span, they held %s, while the "
                "cell asked for arp on: every frame fell back to the shipped path, so this row "
                "timed the shipped pipeline a second time and no ARP frame was measured here"
                % (len(labels), ARP_FRAME_ENCODER, seen)]
    if asked == "off" and holders:
        return ["%d of the %d timed frames held an '%s' encoder span, they held %s, while the cell "
                "asked for arp off: ARP drew part of what this row reports as the shipped path"
                % (len(holders), len(labels), ARP_FRAME_ENCODER, seen)]
    return []


def visibility_arm_defects(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """An arp=on cell that did not draw the raster its own device can build certifies nothing.

    ``renderer_state["arp_enabled"]`` says the SESSION switched ARP on and the frame's encoder
    label says an ARP frame ran; neither of them says WHICH visibility raster, and the two there
    are now four and a half times apart at the vertex stage (``49ddd56``: 84,116,124 ``vertex_slots``
    against 18,692,472 ``vertex_records``, same triangles, same 292 draws). A device that carries
    ``primitive-index`` whose stage still counted ``vertex_slots`` is
    :meth:`ArpVisibilityStage._disable_indexed` -- a refused directive or descriptor, downgraded in
    silence -- and a median out of that frame prices a picture the product does not ship.

    The record's own ``device_features`` lane is what makes this an asymmetry rather than a demand,
    which is the shape :func:`harness_require_device` asks in: a card that never advertised the
    feature was handed the timestamp contract ALONE and timed the only raster that card is able to
    build, and its number is as good as the machine allows. So a cell whose record does not name the
    feature is not judged at all -- an old file, or a hand built cell, is "not proven", which is the
    same reading :func:`arp_frame_encoder_defects` gives a cell that recorded no frame labels.
    """
    if str(record.get("arp", "")).strip().lower() != "on":
        return []
    features = {str(f) for f in (record.get("device_features") or ())}
    asked = [f for f in INDEXED_ARM_FEATURES if f in features]
    if not asked:
        return []
    state = timing.get("renderer_state") or record.get("renderer_state") or {}
    counters = timing.get("arp_visibility_delta") or state.get("arp_visibility_counters") or {}

    def _total(key: str) -> int:
        try:
            return int(counters.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    detail = ", ".join("%s=%s" % kv for kv in sorted(counters.items())) or "no counters"
    wrong = ("the timed frames drew the NON indexed ARP visibility raster (%s) on a device that "
             "carries %s, so this cell timed a pipeline the product does not build"
             % (detail, " and ".join(asked)))
    if _total("vertex_slots"):
        return [wrong]
    if _total("index_slots") or _total("vertex_records"):
        return []
    # Nothing moved in this cell's own draw counters, so the stage's capability lane is all there
    # is to go on. It is enough to clear a cell and not quite enough to convict one it cannot read.
    path = state.get("arp_visibility_path")
    if path == "non-indexed":
        return [wrong]
    if path == "indexed":
        return []
    if "arp_visibility_path" not in state:
        return ["nothing in this record says which ARP visibility raster its frames encoded, so its "
                "milliseconds cannot be attributed to the frame the product ships"]
    return ["the device carries %s and the timed frames never reported which ARP visibility raster "
            "encoded (path %s; %s), so this cell cannot be quoted as the shipped frame"
            % (" and ".join(asked), path or "unreadable", detail)]


def frame_pngs(timing: Dict[str, Any]) -> List[str]:
    """The frame PNGs this timing photographed, in frame order, with forward slashes.

    Three shapes, newest first: ``frames[i]["png"]`` while the cell is still in the process,
    ``pngs`` once :func:`main` has flattened the list and dropped the per-frame key (which is what
    a record file on disk holds), and the single graded ``picture["png"]`` for a cell that only kept
    the frame it graded. A cell that wrote nothing returns an empty list, which the pairing rule
    below reads as "not comparable" rather than as "identical".
    """
    rows = timing.get("frames")
    if isinstance(rows, list):
        paths = [str(row["png"]).replace("\\", "/") for row in rows
                 if isinstance(row, dict) and row.get("png")]
        if paths:
            return paths
    listed = timing.get("pngs")
    if isinstance(listed, (list, tuple)):
        paths = [str(path).replace("\\", "/") for path in listed if path]
        if paths:
            return sorted(paths)
    graded = str((timing.get("picture") or {}).get("png") or "").replace("\\", "/")
    return [graded] if graded else []


def _picture_identity(on: Dict[str, Any], off: Dict[str, Any]) -> Dict[str, Any]:
    """Hash every frame PNG of one arp=on / arp=off pair and report what the bytes said.

    Frames are compared in order, so the claim is about the same frame of the two cells and not
    about two sets that happen to contain the same pictures. ``compared`` says whether the pair
    could be hashed at all; a pair that could not is neither a pass nor a defect, because the
    instrument has no evidence about it.
    """
    on_pngs, off_pngs = frame_pngs(on), frame_pngs(off)
    lane: Dict[str, Any] = {"compared": False, "identical": False,
                            "on_frames": len(on_pngs), "off_frames": len(off_pngs)}
    if not on_pngs or not off_pngs:
        lane["reason"] = ("the arp=on cell left %d frame PNG(s) and its arp=off twin %d, so this "
                          "pair was never photographed twice" % (len(on_pngs), len(off_pngs)))
        return lane
    if len(on_pngs) != len(off_pngs):
        lane["reason"] = ("the pair photographed a different number of frames (%d on, %d off), so "
                          "there is no frame-by-frame comparison to make"
                          % (len(on_pngs), len(off_pngs)))
        return lane
    pairs: List[Dict[str, Any]] = []
    try:
        for index, (path_on, path_off) in enumerate(zip(on_pngs, off_pngs)):
            pair: Dict[str, Any] = {"frame": index, "on_png": path_on, "off_png": path_off,
                                    "on_bytes": int(os.path.getsize(path_on)),
                                    "off_bytes": int(os.path.getsize(path_off))}
            pair["on_sha256"] = _sha256_file(path_on)
            pair["off_sha256"] = _sha256_file(path_off)
            pair["equal"] = bool(pair["on_sha256"] == pair["off_sha256"])
            pairs.append(pair)
    except OSError as exc:
        lane["reason"] = "could not hash the frame PNGs of this pair: %s" % _one_line(exc)
        return lane
    lane["pairs"] = pairs
    lane["compared"] = True
    lane["identical_frames"] = sum(1 for pair in pairs if pair["equal"])
    lane["identical"] = bool(lane["identical_frames"] == len(pairs))
    return lane


def pair_arp_pictures(records: Sequence[Dict[str, Any]]) -> None:
    """Attach each arp=on cell's picture identity against its arp=off twin, in place.

    The pair is the same arm, node set and voxel switches at the same width and height, so the only
    thing the two rows claim to differ in is the pipeline mode. Bytes matching across that pair are
    not a finding about the two pipelines -- they are what a fallback leaves behind, which is the
    state the recorded baseline got to: all 120 on/off frame pairs in the grid hashed equal.

    The lane goes onto BOTH cells so the off cell's JSON shows it was the comparison's partner, and
    :func:`arp_picture_defects` voids only the on cell: an arp=off frame equal to the shipped path
    is precisely what it claims to be, and voiding it too would discard the only valid half of the
    pair. This is a byte comparison of the frame files, not a judgement of what the tree looks like.
    """
    groups: Dict[Any, Dict[str, Dict[str, Any]]] = {}
    for record in records:
        for timing in record.get("timings") or []:
            key = (str(record.get("arm")), str(record.get("node_set")),
                   str(record.get("backend")), str(record.get("granularity")),
                   int(timing.get("width") or 0), int(timing.get("height") or 0))
            groups.setdefault(key, {})[str(record.get("arp", "none"))] = timing
    for cells in groups.values():
        on, off = cells.get("on"), cells.get("off")
        if on is None or off is None:
            continue
        lane = _picture_identity(on, off)
        on["arp_picture_identity"] = dict(lane, role="on")
        off["arp_picture_identity"] = dict(lane, role="off")


def arp_picture_defects(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """The pixel half of the same argument: an arp=on frame identical to its arp=off partner.

    Kept apart from :func:`arp_frame_encoder_defects` on purpose, because the two sentences answer
    two different questions and a reader has to be able to tell them apart. No ARP encoder in the
    frames means ARP did not run; an ARP encoder plus an unchanged picture means ARP ran and this
    still cannot be quoted as a result about ARP. The first case is a broken cell, the second a
    null pair, and both are void rather than a pass.
    """
    lane = timing.get("arp_picture_identity") or {}
    if str(record.get("arp", "")).strip().lower() != "on":
        return []
    if not lane.get("compared"):
        return []
    if not lane.get("identical"):
        return []
    size = "%dx%d" % (int(timing.get("width") or 0), int(timing.get("height") or 0))
    pairs = lane.get("pairs") or []
    first = pairs[0] if pairs else {}
    detail = ("frame %s: %s vs %s, %s bytes, both sha256 %s"
              % (first.get("frame"), str(first.get("on_png") or "?").rsplit("/", 1)[-1],
                 str(first.get("off_png") or "?").rsplit("/", 1)[-1],
                 first.get("on_bytes"), str(first.get("on_sha256") or "")[:16]))
    count = len(pairs)
    labels = frame_encoder_labels(timing) or []
    if any(ARP_FRAME_ENCODER in frame for frame in labels):
        return ["every one of the %d arp=on frame PNGs of this cell is byte-identical to its "
                "arp=off twin of the same arm at %s (%s), and these frames did hold an '%s' "
                "encoder, so ARP ran and changed nothing in this picture: the pair measures no "
                "difference between the pipelines and it certifies neither"
                % (count, size, detail, ARP_FRAME_ENCODER)]
    return ["every one of the %d arp=on frame PNGs of this cell is byte-identical to its arp=off "
            "twin of the same arm at %s (%s), which is the signature of a frame that never left "
            "the shipped path and not a finding about the two pipelines; read it beside the "
            "encoder sentence above, which names what ran" % (count, size, detail)]


def _pushed_shape(items: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """How many rows, nodes and distinct representations a push hands the renderer.

    Read defensively: a hand built item without a ``node`` key costs this helper a ``-1``, not a
    crash inside a GPU run that is three cells from its answer.
    """
    nodes = set()
    rows = set()
    for item in items:
        try:
            nodes.add(int(item["node"]))
        except (KeyError, TypeError, ValueError):
            nodes.add(-1)
        try:
            rows.add(int(item["representation_index"]))
        except (KeyError, TypeError, ValueError):
            rows.add(-1)
    return {"items": len(items), "nodes": len(nodes), "rows": len(rows)}


def drawn_rep_audit(controller: Any, items: Sequence[Dict[str, Any]],
                    arm: str) -> Dict[str, Any]:
    """What the rows a cell is about to draw actually ARE, read off the draw set itself.

    ``record["arm"]`` is this tool's own label and a label is not evidence. Two mistakes it cannot
    rule out on its own are the two that produced a false pass here:

    * a ``mesh`` cell whose chosen rows are voxel rows. There is no ``voxel_granularity mesh`` --
      ``render/channels.py`` offers ``voxel`` and ``voxel_brick`` only -- so the mesh arm has to be
      made by naming every node's mesh representation, and a pick that did not land leaves whatever
      the session already held, which for a tree that has been looked at is a voxel row.
    * a ``voxel0`` cell that drew a coarser level than the one the ceiling is owed on. The container
      stores voxel levels finest first (``cli/protocol.py``) and ``core/container.py`` refuses a span
      that is not fine to coarse, so "the stored first row is also the row holding the most voxels"
      is a check this function can actually run per node rather than assert.

    Every number here comes from ``resource.representation`` and from the stored representation
    order, neither of which is a string this file wrote.
    """
    resource = controller.resource
    cache: Dict[int, list] = {}
    out: Dict[str, Any] = {"items": 0, "nodes": 0, "rows": 0, "mesh_items": 0,
                           "voxel_items": 0, "other_items": 0, "zero_store_items": 0,
                           "instanced_triangles": 0, "instanced_voxels": 0,
                           "instanced_vertices": 0, "lod0_first_items": 0,
                           "lod0_finest_items": 0, "lod0_checked_items": 0,
                           "bad_nodes": [], "complete": True}

    def rows_of(node: int) -> list:
        if node not in cache:
            try:
                cache[node] = list(controller.representations(node))
            except Exception:
                cache[node] = []
        return cache[node]

    node_ids = set()
    row_ids = set()
    for item in items:
        try:
            node = int(item["node"])
            rep = int(item["representation_index"])
        except (KeyError, TypeError, ValueError):
            out["complete"] = False
            continue
        node_ids.add(node)
        row_ids.add(rep)
        try:
            record = resource.representation(rep)
            tris = int(record["num_tris"])
            voxels = int(record["num_voxels"])
            verts = int(record["num_verts"])
        except Exception:
            out["complete"] = False
            continue
        out["instanced_triangles"] += tris
        out["instanced_voxels"] += voxels
        out["instanced_vertices"] += verts
        if tris <= 0 and voxels <= 0 and verts <= 0:
            out["zero_store_items"] += 1
            if node not in out["bad_nodes"] and len(out["bad_nodes"]) < 12:
                out["bad_nodes"].append(node)
        match = [r for r in rows_of(node)
                 if int(r.get("representation_index", -1)) == rep]
        is_voxel = bool(match[0].get("is_voxel")) if match else None
        kind = str(match[0].get("kind")) if match else ""
        if is_voxel is None:
            out["other_items"] += 1
            if node not in out["bad_nodes"] and len(out["bad_nodes"]) < 12:
                out["bad_nodes"].append(node)
        elif is_voxel:
            out["voxel_items"] += 1
        elif kind == "mesh":
            out["mesh_items"] += 1
        else:
            out["other_items"] += 1
        order = [int(r.get("representation_index", -1)) for r in rows_of(node)
                 if bool(r.get("is_voxel"))]
        if rep in order:                              # a node is named once, not once per reason
            out["lod0_checked_items"] += 1
            if rep == order[0]:
                out["lod0_first_items"] += 1
            largest = max(order, key=lambda rid: int(
                resource.representation(rid)["num_voxels"]))
            if rep == largest:
                out["lod0_finest_items"] += 1
        elif is_voxel:
            if node not in out["bad_nodes"] and len(out["bad_nodes"]) < 12:
                out["bad_nodes"].append(node)
    out["items"] = len(items)
    out["nodes"] = len(node_ids)
    out["rows"] = len(row_ids)
    return out


def draw_set_defects(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """Does this cell's DRAW SET hold the scene its row names, at the moment it is drawn?

    Three separate failures live here, all of which have already produced a clean-looking number:

    * the count was taken from the wrong moment. ``record["items"]`` used to be read straight after
      ``draw_nodes``, BEFORE the setting verbs ran and long before the push, so a verb that cleared
      the draw set left the guard reading a count of a set the frame never held. The push now
      reports its own shape (:func:`_pushed_shape`) and the two have to agree.
    * the label does not match the rows. :func:`drawn_rep_audit` asks the container what each drawn
      representation IS, so a "mesh" cell drawing voxel rows and a "voxel0" cell drawing a coarse
      level are both refusals rather than a naming accident.
    * the set is a subset. ``items``, the distinct nodes, the nodes the arm could name and the nodes
      the caller asked for must all be the same number; four numbers that disagree is a partial
      scene, and tier D's ceiling is stated over 146.

    An absent lane is unrecorded, not proven, and returns no sentence -- same rule the ARP encoder
    guard follows. A ``--acceptance`` cell refuses an unrecorded lane outright
    (:func:`acceptance_strict_defects`).
    """
    defects: List[str] = []
    named = int(record.get("nodes_named") or 0)
    can_draw = int(record.get("nodes_arm_can_draw") or 0)
    counted = int(record.get("items") or 0)
    if counted <= 0:
        defects.append("the draw set held no node, so the frame is not the scene")
    stale = record.get("items_after_settings")
    if stale is not None and int(stale) != counted:
        defects.append("the draw set was %d rows when it was counted and %d when the switches had "
                       "run: the cell timed a different set than the one it reports"
                       % (counted, int(stale)))
    pushed = timing.get("pushed_items")
    if pushed is not None and counted and int(pushed) != counted:
        defects.append("the frame was handed %d rows for the %d the cell counts, so part of the "
                       "draw set never reached the renderer" % (int(pushed), counted))
    pushed_nodes = timing.get("pushed_nodes")
    if pushed_nodes is not None and counted and int(pushed_nodes) != counted:
        defects.append("the %d rows pushed are only %d distinct nodes, so instances collide on "
                       "nodes the row counts separately" % (counted, int(pushed_nodes)))
    if can_draw and counted and counted != can_draw:
        defects.append("the arm named %d nodes and the draw set holds %d, so the frame draws a "
                       "subset of the set the row claims" % (can_draw, counted))
    if named and can_draw and named != can_draw and not record.get("arm_cannot_name_all"):
        defects.append("%d nodes were asked for and the arm can only name %d, so this cell is not "
                       "the whole named set" % (named, can_draw))
    verbs = record.get("draw_verbs") or {}
    if verbs:
        refused = [name for name, lane in sorted((verbs.get("lanes") or {}).items())
                   if not lane.get("accepted")]
        if refused:
            defects.append("%d of %d draw verbs through the CLI grammar were refused (%s), so the "
                           "draw set is not the one the cell planned"
                           % (len(refused), int(verbs.get("lines") or 0),
                              ", ".join(refused[:3])))
    audit = record.get("draw_audit")
    if isinstance(audit, dict) and audit.get("items") is not None:
        if int(audit["items"]) <= 0:
            defects.append("the audited draw set is empty")
        elif int(audit["items"]) != counted:
            defects.append("the audit saw %d rows where the cell counts %d"
                           % (int(audit["items"]), counted))
        if not audit.get("complete", True):
            defects.append("the audit could not read every drawn representation, so the arm's "
                           "claim about its own rows is unproven")
        if int(audit.get("zero_store_items") or 0):
            defects.append("%d drawn rows store no vertices, no voxels and no triangles, so those "
                           "instances cost nothing and the frame is thinner than the count says "
                           "(first nodes: %s)"
                           % (int(audit["zero_store_items"]),
                              ", ".join(str(n) for n in (audit.get("bad_nodes") or [])[:6])))
        mesh = str(record.get("arm")) == "mesh"
        vox = int(audit.get("voxel_items") or 0)
        msh = int(audit.get("mesh_items") or 0)
        other = int(audit.get("other_items") or 0)
        if other:
            defects.append("%d drawn rows are neither mesh nor voxel, so this cell's arm label does "
                           "not describe its draw set (first nodes: %s)"
                           % (other, ", ".join(str(n) for n in (audit.get("bad_nodes") or [])[:6])))
        if mesh:
            if vox:
                defects.append("the cell is labelled mesh but %d of its rows are voxel rows: no "
                               "mesh representation was picked, so this is a voxel frame under a "
                               "mesh name (there is no 'voxel_granularity mesh' to ask for)" % vox)
            if int(audit.get("instanced_triangles") or 0) <= 0:
                defects.append("the mesh arm drew no triangles at all")
        elif int(msh):
            defects.append("the cell is labelled voxel0 but %d of its rows are mesh rows, so the "
                           "frame is not a voxel LOD0 frame" % msh)
        if not mesh:
            if int(audit.get("instanced_voxels") or 0) <= 0:
                defects.append("the voxel0 arm drew no voxels at all")
            checked = int(audit.get("lod0_checked_items") or 0)
            first = int(audit.get("lod0_first_items") or 0)
            finest = int(audit.get("lod0_finest_items") or 0)
            if checked and first != checked:
                defects.append("%d of %d voxel rows are not the stored FIRST row of their node, so "
                               "the cell did not draw LOD0" % (checked - first, checked))
            if checked and finest != checked:
                defects.append("%d of %d voxel rows are not the row holding the most voxels, so the "
                               "level drawn is coarser than the finest the asset stores"
                               % (checked - finest, checked))
    return defects


def frame_span_defects(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """Is the number this cell quotes the GPU span of the WHOLE frame, from a device timestamp?

    ``gpu_ms`` is one command encoder's bracket. That is the right quantity for a frame -- it excludes
    host encode, ``queue.submit``, the pixel readback and the map wait -- but only when the bracket
    that produced it is the frame's own encoder and every timed frame used the same one. Three ways
    the column can otherwise come back looking like a frame time:

    * ``FrameProbe.collect`` falls back to ``max(spans.values())`` when NEITHER frame encoder is
      present, which is a slice of the frame presented as the frame;
    * only some of the frames carried it, so the median mixes two different pipelines;
    * the renderer recorded real work in a second, non-nested encoder, which the submission span
      sees and the encoder bracket does not.

    And one way the column can be a device timestamp that measured nothing: a driver whose ticks come
    back identical for every frame reports 0.000 ms, which is comfortably under any ceiling.
    """
    defects: List[str] = []
    mode = timing.get("gpu_ms_encoder_mode")
    if mode in (None, "unrecorded"):
        return defects
    labels = list(timing.get("gpu_ms_encoders") or [])
    asked = str(record.get("arp", "")).strip().lower()
    want = frame_encoder_for(asked)
    if mode == "fallback":
        defects.append("not one timed frame of this cell carried the '%s' encoder bracket, so the "
                       "milliseconds are the span of '%s' alone -- a slice of the frame, not the "
                       "frame the ceiling is stated over"
                       % (want, ", ".join(labels) or "an unnamed encoder"))
    elif mode == "mixed":
        defects.append("only some of the timed frames carried the '%s' bracket (encoders seen: %s), "
                       "so the median mixes two pipelines and describes neither"
                       % (want, ", ".join(labels) or "none"))
    elif labels and any(label != want for label in labels):
        defects.append("the frame span came from encoder '%s' while the cell asked for arp %s, which "
                       "is the '%s' encoder" % (", ".join(labels), asked or "off", want))
    whole = timing.get("submission_span_ms_median")
    median = timing.get("gpu_ms_median")
    if whole is not None and median is not None:
        slack = float(median) * FRAME_SLACK_RATIO + FRAME_SLACK_MS
        if float(whole) > slack:
            defects.append("the frame's whole submission is %.3f ms against a reported frame span "
                           "of %.3f ms, so this cell timed %s of the frame and the ceiling is being "
                           "read off the part that was left out"
                           % (float(whole), float(median), want))
    high = timing.get("gpu_ms_max")
    if median is not None and high is not None and float(median) <= 0.0 and float(high) <= 0.0:
        defects.append("every timestamp bracket of this cell came back as 0.000 ms, which is a "
                       "driver that did not time the frame rather than a frame that cost nothing")
    return defects


def acceptance_required_cells(arms: Sequence[str],
                              sizes: Sequence[Tuple[int, int]]) -> List[str]:
    """The cell names the acceptance answer has to fill: one per arm per size."""
    return ["%s %dx%d" % (arm, int(w), int(h)) for arm in arms for (w, h) in sizes]


def acceptance_grid_target(arp_value: Optional[str], arp_typed: bool) -> Tuple[str, float, Optional[str]]:
    """The acceptance grid's ARP state and ceiling, decided BEFORE any pin is compared.

    The criteria as written measure the shipped frame -- ARP off, the state the byte-identity
    requirement is written against -- and the owner's 2.5 ms ruling is about ARP-on frames ONLY.
    So an explicit ``--arp on`` beside ``--acceptance`` aims the SAME pinned discipline at the
    ARP-on bar instead of refusing the one combination a reader of this tool actually needs: an
    acceptance mode that cannot measure the feature under acceptance cannot answer the ruling at
    all. The ceiling travels with the state; every other pin is unchanged. Returns
    ``(arp_state, ceiling, None)`` for a legal pairing, or ``(ACCEPTANCE_ARP, ACCEPTANCE_CEILING_MS,
    refusal)`` where ``refusal`` is the reason string to print before leaving by EXIT_USAGE --
    'auto'/'both' would draw every cell twice, which is not one state's answer.
    """
    if not arp_typed:
        return ACCEPTANCE_ARP, ACCEPTANCE_CEILING_MS, None
    if arp_value in ("on", "off"):
        return arp_value, (ACCEPTANCE_CEILING_MS if arp_value == ACCEPTANCE_ARP
                           else ACCEPTANCE_ARP_ON_CEILING_MS), None
    return (ACCEPTANCE_ARP, ACCEPTANCE_CEILING_MS,
            "--acceptance cannot run with --arp %r: the grid pins ONE ARP state per run "
            "('on' or 'off'; 'auto'/'both' would draw every cell twice). Drop the flag for "
            "the default ARP-off grid." % arp_value)


def acceptance_key(record: Dict[str, Any], timing: Dict[str, Any]) -> str:
    return "%s %dx%d" % (record.get("arm"), int(timing["width"]), int(timing["height"]))


def acceptance_strict_defects(record: Dict[str, Any], timing: Dict[str, Any],
                              arp_state: str = ACCEPTANCE_ARP) -> List[str]:
    """The extra bar an ACCEPTANCE cell has to clear, including refusing an unrecorded lane.

    :func:`cell_defects` is deliberately silent about a lane this build never recorded, because a
    hand built record in a unit test is not a measurement and must not be called one. That leniency is
    exactly what a caller quoting ``--ceiling 20`` or a ``voxel_brick`` row could exploit, so the
    acceptance verdict demands the lanes exist and say the right thing:

    * the cell is the scene: tier D's shipped bake, the ``leaves`` node set, 146 of them, one pass of
      the set (``--repeat`` multiplies instances and would answer a cheaper question);
    * the arm's levers are the shipped ones: ``hardware`` backend and ``voxel`` granularity for the
      voxel arm -- an owner ruling retired ``voxel_brick`` and the compute path as answers to the
      budget -- and no voxel lever at all for the mesh arm;
    * the ARP mode is the grid's own state: ``off`` for the criteria as written (the state the
      byte-identity requirement is written against) or ``on`` for the ARP-on bar -- a grid that
      could not name the feature under acceptance would not be able to measure the thing the 2.5 ms
      ruling is about at all;
    * the number is a device timestamp from the frame encoder, and the picture is an acceptance
      picture: materials bound and drawn under the colour channel.
    """
    defects: List[str] = []
    arm = str(record.get("arm"))
    if str(record.get("node_set")) != ACCEPTANCE_NODE_SET:
        defects.append("acceptance needs the '%s' node set, this cell drew '%s'"
                       % (ACCEPTANCE_NODE_SET, record.get("node_set")))
    if int(record.get("nodes_named") or 0) != ACCEPTANCE_LEAF_NODES:
        defects.append("acceptance needs %d named nodes, this cell named %d"
                       % (ACCEPTANCE_LEAF_NODES, int(record.get("nodes_named") or 0)))
    if int(record.get("items") or 0) != ACCEPTANCE_LEAF_NODES:
        defects.append("acceptance needs the whole %d node set on the frame, this cell drew %d"
                       % (ACCEPTANCE_LEAF_NODES, int(record.get("items") or 0)))
    if str(record.get("arp")) != str(arp_state):
        defects.append("acceptance is owed with ARP %s, this cell ran arp=%s"
                       % (arp_state, record.get("arp")))
    if int(timing.get("repeat") or 1) != 1:
        defects.append("acceptance is one pass of the draw set, this frame drew it %d times"
                       % int(timing.get("repeat") or 1))
    if not int(record.get("materials_bound") or 0):
        defects.append("no material row was bound, so this frame is not the shipped picture")
    if not timing.get("acceptance_picture"):
        defects.append("the cell does not report an acceptance picture")
    audit = record.get("draw_audit")
    if not isinstance(audit, dict):
        defects.append("the draw set was never audited, so nothing proves the rows are the arm's")
    if timing.get("gpu_ms_encoder_mode") != "frame-encoder":
        defects.append("the frame span is not recorded as coming from the '%s' device bracket "
                       "(mode '%s')" % (frame_encoder_for(record.get("arp")),
                                        timing.get("gpu_ms_encoder_mode")))
    if not timing.get("frame_encoder_labels"):
        defects.append("no per-frame encoder labels were recorded for this cell")
    if arm == "voxel0":
        if str(record.get("backend")) != ACCEPTANCE_BACKEND:
            defects.append("acceptance is owed on the '%s' voxel backend, this cell ran '%s'"
                           % (ACCEPTANCE_BACKEND, record.get("backend")))
        if str(record.get("granularity")) != ACCEPTANCE_GRANULARITY:
            defects.append("acceptance is owed on the shipped '%s' granularity, this cell ran '%s' "
                           "(a brick row is a developer correctness view, not the final picture)"
                           % (ACCEPTANCE_GRANULARITY, record.get("granularity")))
    elif arm == "mesh":
        if str(record.get("backend")) not in ("n/a", "", "None"):
            defects.append("a mesh cell must not claim a voxel backend; it reports '%s'"
                           % record.get("backend"))
    else:
        defects.append("'%s' is not an acceptance arm" % arm)
    if timing.get("gpu_ms_median") is None:
        defects.append("this cell has no GPU span to quote")
    return defects


def acceptance_cell_state(record: Optional[Dict[str, Any]],
                          timing: Optional[Dict[str, Any]],
                          ceiling: float,
                          arp_state: str = ACCEPTANCE_ARP) -> Tuple[str, List[str]]:
    """PASS / FAIL / INVALID for one acceptance cell, or MISSING when the sweep never filled it.

    A PASS is the only state that may be repeated as "under the ceiling": it means the cell cleared
    every :func:`cell_defects` rule, every :func:`acceptance_strict_defects` rule, and a device
    frame span strictly under ``ceiling``. FAIL is a measured breach. INVALID and MISSING are not
    answers.
    """
    if record is None or timing is None:
        return "MISSING", ["the sweep never produced this cell"]
    defects = list(cell_defects(record, timing))
    defects.extend(acceptance_strict_defects(record, timing, arp_state))
    # A PASS is the one state this harness lets a reader repeat as "under 5 ms", so it is held to the
    # evidence gates as well: three frames on a card someone else is using does not answer the criteria,
    # however clean the single frame that got timed was.
    defects.extend(cell_evidence_gaps(record, timing))
    if defects:
        return "INVALID", defects
    median = float(timing["gpu_ms_median"])
    return ("PASS", []) if median < float(ceiling) else (
        "FAIL", ["frame span %.3f ms is not under %.3f ms" % (median, float(ceiling))])


def acceptance_report(
        records: Sequence[Dict[str, Any]],
        verdicts: Sequence[Tuple[Dict[str, Any], Dict[str, Any], List[str]]],
        arms: Sequence[str], sizes: Sequence[Tuple[int, int]],
        ceiling: float, arp_state: str = ACCEPTANCE_ARP) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """The four-cell answer, its gap lines, and the JSON lane.

    One row per required cell, each naming what it drew and which instrument produced its number, so
    the reading cannot be detached from the workload that earned it. Returns
    ``(table_lines, gap_lines, payload)``.
    """
    by_key: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for rec, timing, defects, _gaps in _verdict_rows(verdicts):
        key = acceptance_key(rec, timing)
        (by_key.setdefault(key, [])).append((rec, timing))
    lines: List[str] = []
    gaps: List[str] = []
    cells: Dict[str, Any] = {}
    for key in acceptance_required_cells(arms, sizes):
        hits = by_key.get(key) or []
        if not hits:
            state, why = "MISSING", ["the sweep never produced this cell"]
            rec = timing = None
        elif len(hits) > 1:
            rec, timing = hits[0]
            state = "INVALID"
            why = ["%d cells answer one acceptance key, so the sweep is not one cell per arm per "
                   "size" % len(hits)]
        else:
            rec, timing = hits[0]
            state, why = acceptance_cell_state(rec, timing, ceiling, arp_state)
        row = {"state": state, "defects": why}
        if rec is not None and timing is not None:
            audit = rec.get("draw_audit") or {}
            row.update({
                "items": int(rec.get("items") or 0),
                "rows": int(rec.get("rows") or 0),
                "triangles": int(audit.get("instanced_triangles") or rec.get("triangles") or 0),
                "voxels": int(audit.get("instanced_voxels") or rec.get("voxels") or 0),
                "gpu_ms_median": timing.get("gpu_ms_median"),
                "gpu_ms_min": timing.get("gpu_ms_min"),
                "gpu_ms_max": timing.get("gpu_ms_max"),
                "gpu_ms_encoder_mode": timing.get("gpu_ms_encoder_mode"),
                "backend": rec.get("backend"), "granularity": rec.get("granularity"),
                "arp": rec.get("arp"), "node_set": rec.get("node_set"),
                "repeat": int(timing.get("repeat") or 1),
                # The three questions a PASS row used to leave unasked, printed beside the PASS that
                # a reader is about to quote: how many frames, was the card free, did the bracket
                # contain a shadow paint. A cell that cannot answer them is not a PASS.
                "samples": timing.get("samples"),
                "card_utilization_percent": card_utilization_percent(timing),
                "shadow_state": timing.get("shadow_state"),
                "evidence_gaps": [_one_line(text) for text in cell_evidence_gaps(rec, timing)],
                "certified": not cell_evidence_gaps(rec, timing),
            })
            lines.append("  %-18s %s  drawn %-4s rows %-4s tris %-9d voxels %-8d "
                         "source %-14s %s  frames %s shadow %s" % (
                             key, state, row["items"], row["rows"], row["triangles"],
                             row["voxels"], row.get("gpu_ms_encoder_mode") or "?",
                             _ms_cell(timing, "gpu_ms_median"),
                             row["samples"] if row["samples"] is not None else "?",
                             row["shadow_state"] or "?"))
        else:
            lines.append("  %-18s %s" % (key, state))
        for reason in why:
            lines.append("      - %s" % reason)
            gaps.append("%s: %s" % (key, reason))
        cells[key] = row
    passed = [key for key, row in sorted(cells.items()) if row.get("state") == "PASS"]
    payload = {"required": len(cells), "cells": cells, "passed": passed,
               "pass_count": len(passed), "ceiling_ms": float(ceiling),
               "evidence_floor": {"min_samples": MIN_CERTIFY_SAMPLES,
                                  "max_utilization_percent": MAX_CERTIFY_UTILIZATION_PERCENT},
               "complete": len(passed) == len(cells) and bool(cells),
               "arms": list(arms), "sizes": ["%dx%d" % (w, h) for (w, h) in sizes]}
    return lines, gaps, payload


def acceptance_exit(payload: Dict[str, Any]) -> Optional[int]:
    """The exit code of the acceptance answer itself, or ``None`` when every cell passed.

    ``EXIT_OVER_CEILING`` only when a cell was certified and slow -- a measured breach of the claim --
    and ``EXIT_INVALID_CELLS`` for everything else, including a sweep that lost a cell. An incomplete
    grid must never leave by the same door as a passing one.
    """
    if payload.get("complete"):
        return None
    states = {row.get("state") for row in (payload.get("cells") or {}).values()}
    if "FAIL" in states:
        return EXIT_OVER_CEILING
    return EXIT_INVALID_CELLS


def acceptance_budget_lines(
        records: Sequence[Dict[str, Any]],
        sizes: Sequence[Tuple[int, int]],
        ceiling: float = ACCEPTANCE_CEILING_MS) -> List[str]:
    """The arithmetic of the ceiling, worked from what the cells drew and containing no new timing.

    ``--acceptance`` prints this so a reader can see what the ceiling buys before the milliseconds
    matter: the throughput each arm has to reach to fit. The workload numbers come from the cell's
    own audit of the draw set, so the arithmetic describes the frame that will be timed rather than
    a quoted asset summary. No millisecond figure measured on this machine appears in these lines.
    """
    lines: List[str] = ["", "acceptance budget arithmetic (workload only, no timing taken here):"]
    seen = set()
    for rec in records:
        arm = str(rec.get("arm"))
        audit = rec.get("draw_audit") or {}
        work = int(audit.get("instanced_triangles") or 0) if arm == "mesh" else \
            int(audit.get("instanced_voxels") or 0)
        if work <= 0:
            continue
        key = (arm, work)
        if key in seen:
            continue
        seen.add(key)
        unit = "triangle" if arm == "mesh" else "voxel"
        plural = "triangles" if arm == "mesh" else "voxels"
        rate = float(ceiling) * 1000.0 * 1000.0 / float(work)
        lines.append("  %-7s %d instances from %d shared rows, %s %s" % (
            arm, int(audit.get("items") or rec.get("items") or 0),
            int(audit.get("rows") or rec.get("rows") or 0), format(work, ","), unit + "s"))
        lines.append("          %.3f ms / %s = %.3f ns per %s, i.e. %.0f M%s/s sustained "
                     "to fit the ceiling" % (
                         ceiling, format(work, ","), rate, unit,
                         work / (ceiling * 1000.0), plural))
    for width, height in sizes:
        pixels = int(width) * int(height)
        lines.append("  %dx%d: %s texels, so the ceiling is %.3f ns per texel of frame" % (
            width, height, format(pixels, ","),
            float(ceiling) * 1000.0 * 1000.0 / float(max(1, pixels))))
    lines.append("  the recorded grid put the clears, resolves, copies and query readback under "
                 "0.01 ms of the frame")
    lines.append("  (tools/gpu_frame_time_baseline.json, verdict.biggest_single_attributable_cost), "
                 "so essentially the")
    lines.append("  whole 5 ms is owed by the geometry pass alone: pass_0 was 99.9% of the span in "
                 "every cell.")
    return lines


def cell_defects(record: Dict[str, Any], timing: Dict[str, Any]) -> List[str]:
    """Every reason this cell may not be read as a pass, in the order a reader checks them.

    An empty list means the cell is a measurement of the scene it names: the draw set held the
    whole node set the arm could name, the arm named the whole set that was asked for, every
    setting verb was accepted and landed on the renderer unchanged, the frame it drew contains
    geometry that this instrument can photograph, every material row that was asked for applied, and
    the encoder inside the timed frames is the one the row's ``arp`` value says it should be.
    Anything else makes the millisecond figure a statement about some other picture, and a cheap
    wrong picture is exactly how this project produced two false passes under the 5 ms ceiling.
    """
    defects: List[str] = []
    # First, because every other sentence here is about numbers the cell may not quote: the frame's
    # timestamp readback never came back, so the milliseconds below are not measurements at all.
    stall = timing.get("map_stall")
    if stall:
        defects.append("the cell stalled instead of measuring: %s" % _one_line(stall))
    drawn = int(record.get("items") or 0)
    if drawn <= 0:
        defects.append("the draw set held no node, so the frame is not the scene")
    unnamed = int(record.get("nodes_skipped_by_arm") or 0)
    if unnamed:
        defects.append("the arm could not name %d of %d nodes, so the set is partial"
                       % (unnamed, int(record.get("nodes_named") or 0)))
    settings = record.get("settings") or {}
    for verb, lane in sorted(settings.items()):
        if not lane.get("accepted"):
            defects.append("%s was refused: %s" % (verb, lane.get("error") or "no reply"))
        elif not (lane.get("applied") or lane.get("pending")):
            defects.append("%s was accepted but never reached a renderer" % verb)
    if stall:
        # Everything below interrogates the frame this cell did not finish: its picture, its
        # encoder labels, its channel, its textures. A void record has no answers for those, only
        # the placeholders :func:`stalled_timing` leaves behind, so printing them would report the
        # shape of the void as if it were a finding about the render.
        return defects
    reported = timing.get("renderer_state") or record.get("renderer_state") or {}
    declines = timing.get("renderer_declines") or {}
    if not reported.get("available"):
        defects.append("the renderer cannot report its voxel settings, so nothing was verified")
    else:
        for key, lane_key in (("voxel_backend", "voxel_backend"),
                              ("voxel_granularity", "voxel_granularity")):
            want = (settings.get(lane_key) or {}).get("requested")
            got = reported.get(key)
            if want is not None and got != want:
                defects.append("renderer reports %s '%s', the cell asked for '%s'"
                               % (key.replace("voxel_", ""), got, want))
        declined = int(declines.get("voxel_fallbacks") or 0)
        if str(record.get("arm")) != "mesh" and declined > 0:
            defects.append("the voxel path declined %d ranges during the timed frames, so "
                           "the frame is not complete" % declined)
        arp_lane = settings.get("arp_enable")
        if (arp_lane is not None and arp_lane.get("accepted")
                and reported.get("arp_enabled") is not None):
            want = str(arp_lane.get("requested")).lower() in ("true", "on", "1", "yes")
            if bool(reported.get("arp_enabled")) != want:
                defects.append("renderer reports arp enabled %s, the cell asked for %s, so the "
                               "session flag and the frame disagree"
                               % (reported.get("arp_enabled"), arp_lane.get("requested")))
    # The lane above only ever reports the SESSION's flag, which is why six arp=on cells could be
    # certified while every one of their frames ran the shipped path. The encoder label inside the
    # frames is the fact about which pipeline ran, and the picture identity against the arp=off twin
    # is the same question asked of the bytes instead of the labels.
    defects.extend(draw_set_defects(record, timing))
    defects.extend(frame_span_defects(record, timing))
    defects.extend(arp_frame_encoder_defects(record, timing))
    # ...and one level deeper, WHICH visibility raster that ARP frame drew. Same cure, same reason:
    # a cell can hold a real ARP frame and still time the other arm of it.
    defects.extend(visibility_arm_defects(record, timing))
    defects.extend(arp_picture_defects(record, timing))
    picture = timing.get("picture") or {}
    if picture.get("error"):
        defects.append("the frame's pixels could not be graded: %s" % picture["error"])
    elif float(picture.get("black_fraction") or 0.0) >= MAX_BLACK_FRACTION:
        defects.append("the readback is %.1f%% black, so this instrument cannot photograph the "
                       "frame it timed and the cell is reported unmeasurable rather than passed "
                       "on the coverage a black clear fakes"
                       % (100.0 * float(picture.get("black_fraction"))))
    elif float(picture.get("coverage") or 0.0) <= MIN_COVERAGE_FRACTION:
        defects.append("the frame holds no geometry over the background (%.5f coverage)"
                       % float(picture.get("coverage") or 0.0))
    elif picture.get("all_one_colour"):
        defects.append("the frame is one flat colour")
    elif (picture.get("distinct_rgb_levels") is not None
          and int(picture["distinct_rgb_levels"]) < MIN_DISTINCT_COLOURS):
        defects.append("the frame holds only %d distinct colours, fewer than the %d a picture with "
                       "anything recognisable in it shows, so the timing below is a measurement of a "
                       "clear and a shape rather than of the tree"
                       % (int(picture["distinct_rgb_levels"]), MIN_DISTINCT_COLOURS))
    elif float(picture.get("transparent_fraction") or 0.0) >= MAX_TRANSPARENT_FRACTION:
        defects.append("the readback leaves %d texels (%.2f%% of the frame) at alpha 0, so no pass "
                       "of this frame ever painted there: the picture is the previous extent pasted "
                       "into a target of the current one, and the millisecond column below is a "
                       "measurement of that frame rather than of the scene this cell names"
                       % (int(picture.get("transparent_pixels") or 0),
                          100.0 * float(picture.get("transparent_fraction"))))
    asked = (settings.get("channel") or {}).get("requested")
    if asked:
        drawn_as = (timing.get("channel_drawn") or {}).get("drawn_as")
        if drawn_as and drawn_as != asked:
            defects.append("the frame was drawn under channel '%s', the cell asked for '%s'"
                           % (drawn_as, asked))
    materials = record.get("materials") or {}
    for row, lane in sorted(materials.items()):
        if not lane.get("accepted"):
            defects.append("material row %s was refused: %s"
                           % (row, lane.get("error") or "no reply"))
    # The quieter half of the same failure: slots sat behind an encoder that never closed, so part
    # of this frame is unmeasured even though the map answered in time.
    unresolved = int(timing.get("unresolved_queries") or 0)
    if unresolved:
        defects.append("%d of the %d timestamp queries of this cell sat behind an encoder that "
                       "never closed, so the ranges they bracket are unmeasured here rather than "
                       "absent from the frame"
                       % (unresolved, int(timing.get("queries_allocated") or 0)))
    return defects


def cell_certified(record: Dict[str, Any], timing: Dict[str, Any], ceiling: float) -> bool:
    """True only for a cell that is clean, well evidenced, and under the ceiling.

    This is the one door the verdict has. Two things have to hold, and they fail for different reasons:

    * :func:`cell_defects` -- the frame was the scene the row names, so the milliseconds are about the
      workload in the row;
    * :func:`cell_evidence_gaps` -- there were enough of them, and the card was quiet enough while they
      ran, for the median to be a property of the frame rather than of the sample or of whatever else
      was on the GPU.

    A cell may pass the first door and fail the second, which is what the recorded baseline did: its
    ``samples: 15`` grid ran under 0 to 100 percent contention and still quoted single medians. The
    run's exit code stays with the first door (a thin sample is not a broken instrument), but nothing
    CERTIFIED, and no number a reader repeats, comes from the second.
    """
    if cell_defects(record, timing):
        return False
    if cell_evidence_gaps(record, timing):
        return False
    median = timing.get("gpu_ms_median")
    return bool(median is not None and float(median) < ceiling)


# -----------------------------------------------------------------------------
# timing
# -----------------------------------------------------------------------------


def wall_ms_per_frame(renderer: Any, samples: int, warmup: int) -> float:
    """ms per frame with NO timestamp query at all -- the instrument's second opinion.

    This is the fallback the brief asked for if timestamps were unreachable: K back to
    back submits drained by one completion barrier (the renderer's own readback, whose
    ``map_sync`` cannot return before the queue finished), divided by K. It is an UPPER
    bound on GPU time for one frame because it also carries the host encode work, and it
    is only a lower bound when the queue stays saturated. If ``gpu_ms`` and this disagree
    by a lot, one of the two is not measuring what it claims.
    """
    for _ in range(warmup):
        renderer.render()
    renderer.read_pixels()
    started = time.perf_counter()
    for _ in range(samples):
        renderer.render()
    renderer.read_pixels()
    return (time.perf_counter() - started) * 1000.0 / max(1, int(samples))


def plain_control_renderer(width: int, height: int) -> Optional[Any]:
    """A renderer on a device that never asked for timestamp features, or ``None``.

    This is the control that separates "this frame is expensive" from "instrumenting the
    frame made it expensive". ``atreeviewer.render.device.get_device`` caches per feature
    set, so asking for nothing returns a different device on the same adapter, and its
    wall clock comes from the same ``wall_ms_per_frame`` loop the timestamped device's
    cross-check uses. The only difference between the two numbers is the feature request.
    """
    from atreeviewer.render.device import get_device
    from atreeviewer.render.offscreen import make_renderer

    try:
        _adapter, device, _queue = get_device()
        if "timestamp-query" in [str(f) for f in device.features]:
            return None
        return make_renderer(width, height, device=device)
    except Exception:
        return None


def stalled_timing(width: int, height: int, repeat: int, reason: str,
                   evidence: Optional[Dict[str, Any]] = None,
                   state: Optional[Dict[str, Any]] = None,
                   rows: Optional[List[Dict[str, Any]]] = None,
                   materials: Optional[Dict[str, Any]] = None,
                   channel: Optional[str] = None) -> Dict[str, Any]:
    """The timing record of a cell whose timestamp readback stalled.

    The same keys :func:`time_frames` returns, with every millisecond lane ``None`` instead of a
    number -- that is the point. A wedged frame has no GPU time, and a table column or a JSON lane
    holding a plausible float from one is what this instrument has already been wrong about twice.
    ``map_stall`` is what :func:`cell_defects` reads, so the row loses its ``ok`` in the valid
    column, the reason is printed under the table, and the run leaves by ``EXIT_INVALID_CELLS``.

    Nothing after the frames runs either: the picture grading, the wall clock loop and the control
    renderer all wait on the same queue that just failed to answer.
    """
    done = list(rows or [])
    evidence = evidence or {}
    shadow = shadow_evidence(state, state, done)
    allocated = int(evidence.get("queries_allocated") or 0)
    resolved = int(evidence.get("queries_resolved") or 0)
    return {
        "width": int(width),
        "height": int(height),
        "repeat": int(repeat),
        "samples": len(done),
        "renderer_state": state or {},
        "renderer_declines": {},
        "picture": {"error": "not graded: the timestamp readback of this cell stalled"},
        "map_stall": _one_line(reason),
        "map_wait_seconds": evidence.get("map_wait_seconds"),
        "map_stall_evidence": evidence,
        "gpu_ms_median": None,
        "gpu_ms_min": None,
        "gpu_ms_max": None,
        "gpu_ms_p95": None,
        "wait_ms_median": None,
        "wait_ms_min": None,
        "submit_host_ms_median": None,
        "cpu_render_ms_median": None,
        "wall_ms_per_frame": None,
        "wall_ms_plain_device": None,
        "gpu_load_before": None,
        "gpu_load_after": None,
        "shadow_state": shadow["shadow_state"],
        "shadow_evidence": shadow,
        "card_utilization_percent": None,
        "pass_ms_median": {},
        "gpu_ms_encoder_mode": "unrecorded",
        "gpu_ms_encoders": [],
        "submission_span_ms_median": None,
        "pushed_items": None,
        "pushed_nodes": None,
        "pushed_rows": None,
        "frame_encoder_labels": [list(row.get("encoder_labels") or []) for row in done],
        "arp_encoder_frames": sum(1 for row in done
                                  if ARP_FRAME_ENCODER in (row.get("encoder_labels") or [])),
        "queries_allocated": allocated,
        "queries_resolved": resolved,
        "resolve_calls_skipped": int(evidence.get("resolve_calls_skipped") or 0),
        "unresolved_queries": max(0, allocated - resolved),
        "materials_bound": (int(materials["materials_bound"]) if materials else 0),
        "material_rows": (int(materials["rows_total"]) if materials else 0),
        "acceptance_picture": False,
        "channel_requested": channel,
        "channel_drawn": None,
        "channel_ok": True,
        "gpu_textures": None,
        "gpu_texture_bytes": None,
        "texture_state": {},
        "frames": done,
        "pngs": [str(row["png"]) for row in done if row.get("png")],
    }


def measure_framing(controller: Any, renderer: Any, width: int, height: int,
                    pixels: Optional[np.ndarray] = None) -> Dict[str, Any]:
    """Render one frame and report the subject's span and coverage at the pose it was drawn at.

    The SAME arithmetic ``tools/arp_visual_check.py`` grades a framing with: the mask is the
    background model's, the box is that mask's crop box at cap 1.0, and the extent is the box's
    larger side over its own frame side. Reused rather than copied so the two instruments cannot
    disagree about what "the subject spans X of the frame" means -- a fill loop that counted zoom
    steps against a different extent definition than the tool the targets were calibrated with
    would converge on a different pose while claiming the same number.
    """
    if pixels is None:
        # The controller owns the scene state: the draw set, the ARP flag and the camera reach
        # the renderer ONLY through its push, and a frame rendered without one is whatever the
        # renderer last held -- measured here as an EMPTY frame at the default ramp, which the
        # background model then reads as 90% foreground (coverage 0.90173, box the whole frame)
        # and a fill loop that walked the camera the wrong way off it. time_frames pushes the
        # same items before its timed frames (line ~4187) for exactly this reason; the loop's
        # probe frames need the same courtesy. The push is outside the timed bracket by
        # construction: every frame this function draws belongs to the framing lane.
        items = list(controller.render_items())
        controller._push_to_renderer(renderer, items, width, height)
        renderer.render()
        pixels = renderer.read_pixels()
    view, proj, _eye = controller.camera_matrices(width, height)
    mask = harness._foreground_mask(np.asarray(pixels), view, proj)
    box = _avc_crop_box(mask, max_area_fraction=1.0)
    return {"extent": round(float(max(box["width"] / float(width),
                                      box["height"] / float(height))), 4),
            "coverage": round(float(mask.mean()), 5),
            "box": list(box["box"])}


def fill_framing(controller: Any, renderer: Any, width: int, height: int,
                 target: float) -> Dict[str, Any]:
    """Walk the camera in with ``camera zoom`` until the subject spans about ``target``.

    The fill loop the acceptance picture tool drives, through this tool's own CLI verbs: it
    measures the subject's own projected box out of the pixels it just rendered, turns the
    shortfall into a step count with the shared :func:`zoom_steps`, drives ``camera zoom`` that
    many times, and re-measures. It is a measurement and not an arithmetic fit because the
    quantity that matters -- how much of the frame the subject occupies -- is not what
    ``camera fit`` frames: that verb fits the ASSET's bounds, and a canopy 1.7 units tall inside
    a 4 unit diagonal box lands at three per cent of a photograph. One zoom step is a 1/0.9
    factor, so the loop closes on the target within its 2% band and then reports the pose it
    actually captured at, because a report of the framing BEFORE the last correction would
    describe a picture no state was ever drawn in.

    Every frame this function renders is OUTSIDE the timed bracket: the caller runs it before
    :func:`time_frames`, so the timed samples see a warm pipeline at the pose the loop chose and
    the milliseconds are not moved by the loop's own frames.
    """
    try:
        controller.run_line("camera fit")
    except Exception as exc:
        raise ProbeError("the fill loop could not reset the camera to the fit pose: %s"
                         % _one_line(exc))
    history: List[Dict[str, Any]] = []
    steps_taken = 0
    for _pass in range(max(1, int(_AVC_FIT_PASSES))):
        record = measure_framing(controller, renderer, width, height)
        steps = _avc_zoom_steps(record["extent"], target)
        record["steps"] = int(max(-_AVC_MAX_ZOOM_STEPS, min(_AVC_MAX_ZOOM_STEPS, steps)))
        history.append(record)
        if record["steps"] == 0:
            break
        token = "1" if record["steps"] > 0 else "-1"
        for _step in range(abs(record["steps"])):
            try:
                controller.run_line("camera zoom %s" % token)
            except Exception as exc:
                raise ProbeError("camera zoom refused mid fill: %s" % _one_line(exc))
            steps_taken += 1
    else:
        if history and history[-1]["steps"]:
            closing = measure_framing(controller, renderer, width, height)
            closing["steps"] = 0
            history.append(closing)
    last = history[-1]
    return {"mode": "fill", "target": round(float(target), 4),
            "extent": last["extent"], "coverage": last["coverage"],
            "zoom_steps": int(steps_taken), "passes": len(history),
            "status": "camera walked in until the subject spanned about %.2f of the frame"
                      % float(target),
            "history": history}


def time_frames(controller: Any, renderer: Any, width: int, height: int,
                samples: int, warmup: int, png_dir: Optional[str],
                stem: str, repeat: int = 1, control: Any = None,
                materials: Optional[Dict[str, Any]] = None,
                channel: Optional[str] = None,
                map_timeout: Optional[float] = None) -> Dict[str, Any]:
    """Render ``samples`` timed frames and return their GPU time statistics.

    ``map_timeout`` bounds one frame's timestamp readback. A frame that needs it is not slow, it is
    stuck, and the cell comes back through :func:`stalled_timing` instead: invalid, reason attached,
    no milliseconds, and the sweep continues with the next size.

    ``materials`` is the record :func:`bind_materials` produced, carried into every timing so
    a quoted millisecond figure can always be traced to the material state that produced it.
    The renderer's own texture count is read AFTER the frames, because the library decodes a
    texture the first time a pass binds it; read before, it would say zero for a frame that
    did sample images.

    ``repeat`` pushes the same draw set ``repeat`` times in one frame. This is the
    instrument's lever for an asset whose per instance cost sits under the fixed
    submission floor: the geometry upload is deduplicated by the renderer's geometry
    cache, so only the drawn instances multiply and the slope of ``gpu_ms`` against
    ``repeat`` is the cost of one instance. The baseline grid runs with ``repeat`` 1.

    The renderer's own voxel report is read BEFORE the frames and after them, so
    :func:`_decline_delta` can attribute a refused range to the cell that refused it, and the last
    timed frame is graded by :func:`picture_evidence` from the same bytes the PNG holds. Those two
    lanes plus the material and channel accounts are what :func:`cell_defects` judges, so a millisecond
    figure always travels with the evidence that the frame it timed was the frame the row names.
    """
    items = list(controller.render_items())
    pushed_counts = _pushed_shape(items)
    if repeat > 1:
        items = items * int(repeat)
    controller._push_to_renderer(renderer, items, width, height)
    state_before = renderer_voxel_state(renderer)
    #: The shadow window starts at the FIRST TIMED frame, not before the warm-up. Counting the
    #: warm-up paint made every ARP cell claim `repainted(0/N frames)` -- the word came from a
    #: paint delta that included a frame nobody timed, the fraction from the labels of the frames
    #: that were -- and the provenance line then said `repainted` about a bracket that held no
    #: paint at all. Decline attribution still reads `state_before`, because a range refused
    #: during warm-up belongs to this cell.
    state_timed = state_before
    load_before = gpu_load()
    probe = FrameProbe(renderer._device, map_timeout=map_timeout)
    probe.install()
    rows: List[Dict[str, Any]] = []
    last_pixels: Optional[np.ndarray] = None
    last_png: Optional[str] = None
    stall: Optional[str] = None
    stall_evidence: Optional[Dict[str, Any]] = None
    try:
        for index in range(samples + warmup):
            if index == int(warmup):
                state_timed = renderer_voxel_state(renderer)
            probe.begin()
            started = time.perf_counter()
            renderer.render()
            # Disarmed before anything else can open an encoder, so the pixel download
            # below is a separate submission and stays out of ``gpu_ms``.
            probe.disarm()
            submitted = time.perf_counter()
            try:
                frame = probe.collect()
            finally:
                waited = time.perf_counter()
            if index < warmup:
                continue
            row = {
                "gpu_ms": round(frame["gpu_ms"], 6),
                # Which encoder's bracket this number is. ``gpu_ms`` is one encoder's span, so a
                # column that cannot say which encoder is a column that cannot be read as a frame.
                "gpu_ms_encoder": str(frame.get("gpu_ms_encoder") or ""),
                "gpu_ms_named": bool(frame.get("gpu_ms_named")),
                # The instrument's own account of the frame, beside the milliseconds it produced:
                # slots allocated, slots any submission was allowed to resolve, and closes skipped
                # for reaching forward into an encoder that was still open.
                "allocated_slots": int(frame.get("queries_allocated") or 0),
                "resolved_slots": int(frame.get("queries_resolved") or 0),
                "resolve_skips": int(frame.get("resolve_calls_skipped") or 0),
                "unresolved_slots": int(frame.get("unresolved_queries") or 0),
                "encoder_ms": {k: round(v, 6) for k, v in frame["encoder_ms"].items()},
                # The names, kept apart from the milliseconds, so that "this frame was an ARP frame"
                # is a claim the JSON still makes after anyone has edited the numbers.
                "encoder_labels": sorted(frame["encoder_ms"]),
                "submission_span_ms": round(frame["submission_span_ms"], 6),
                "pass_ms": {k: round(v, 6) for k, v in frame["pass_ms"].items()},
                "cpu_render_ms": round(float(_cpu_ms(renderer)), 3),
                "submit_host_ms": round((submitted - started) * 1000.0, 3),
                "wait_ms": round((waited - submitted) * 1000.0, 3),
            }
            if png_dir is not None:
                pixels = renderer.read_pixels()
                path = os.path.join(png_dir, "%s_f%02d_%dx%d.png" % (stem, index - warmup,
                                                                     width, height))
                harness_save(pixels, path)
                row["png"] = path.replace("\\", "/")
                last_pixels = pixels
                last_png = row["png"]
            rows.append(row)
    except ProbeStall as exc:
        # The readback of THIS frame never came back. Void the cell and let the sweep continue;
        # :func:`map_stall_reason` refuses every later cell of this device at once, so one bad
        # frame costs the run one bounded wait rather than one wait per cell.
        stall = _one_line(exc)
        stall_evidence = probe.stall_evidence()
    finally:
        probe.uninstall()
    if stall:
        return stalled_timing(width, height, repeat, stall, stall_evidence,
                              state=state_before, rows=rows, materials=materials,
                              channel=channel)
    # Read the renderer back before the cross-check loops touch it: the decline counters are
    # cumulative, and the wall-clock pass below runs dozens more frames that belong to no cell.
    state_after = renderer_voxel_state(renderer)
    # Read off the renderer's own paint/reuse counters and the pass labels the timed frames carried.
    # A median over frames that painted the shadow map is a different quantity from one over frames
    # that sampled a map painted outside the bracket: about 2.8 ms apart on this asset, which is more
    # than half the ceiling, and the recorded file said nothing either way about which it timed.
    shadow = shadow_evidence(state_timed, state_after, rows)
    picture = picture_evidence(controller, renderer, width, height, pixels=last_pixels)
    if last_png:
        picture["png"] = last_png
    wall_ms = wall_ms_per_frame(renderer, samples, warmup)
    wall_plain = None
    if control is not None:
        control.resize(width, height)
        controller._push_to_renderer(control, list(items), width, height)
        wall_plain = round(wall_ms_per_frame(control, samples, warmup), 4)
    load_after = gpu_load()
    textures = texture_state(renderer) if materials is not None else {}
    drawn = channel_state(controller, renderer) if channel else {}
    drawn_as = drawn.get("drawn_as")
    # A requested channel is a request; the read-back is the fact. Only a module that answers
    # with a name can contradict it, so an unreadable channel disqualifies nothing.
    channel_ok = (not channel) or (drawn.get("drawn_as") in (None, channel))
    if not rows:
        raise ProbeError("no timed frames were produced")
    values = [float(r["gpu_ms"]) for r in rows]
    # Was the reported span the frame's own encoder in EVERY timed frame, or only some of them, or
    # never? "mixed" is its own answer: a sweep in which four frames were shipped-path and eleven
    # were not does not have one frame time to report.
    named_frames = sum(1 for r in rows if r.get("gpu_ms_named"))
    span_labels = sorted({str(r.get("gpu_ms_encoder") or "") for r in rows if
                          r.get("gpu_ms_encoder")})
    if named_frames == len(rows):
        label_mode = "frame-encoder"
    elif named_frames == 0:
        label_mode = "fallback"
    else:
        label_mode = "mixed"
    per_pass: Dict[str, List[float]] = {}
    for row in rows:
        for name, ms in row["pass_ms"].items():
            per_pass.setdefault(name, []).append(ms)
    return {
        "width": width,
        "height": height,
        "repeat": int(repeat),
        "samples": len(rows),
        "renderer_state": state_after,
        "renderer_declines": _decline_delta(state_before, state_after),
        # Which raster THIS cell drew, as a difference, because the stage counters above it are
        # cumulative over the renderer's life and one renderer times every cell of the sweep.
        "arp_visibility_delta": _visibility_delta(state_before, state_after),
        "picture": picture,
        "gpu_load_before": load_before,
        "gpu_load_after": load_after,
        "gpu_ms_encoder_mode": label_mode,
        "gpu_ms_encoders": span_labels,
        "shadow_state": shadow["shadow_state"],
        "shadow_evidence": shadow,
        # The whole submission, not the one encoder: a frame that records work OUTSIDE the bracketed
        # encoder costs more here than in ``gpu_ms``, which is how a slice looks like a frame.
        "submission_span_ms_median": round(statistics.median(
            [float(r.get("submission_span_ms") or 0.0) for r in rows]), 4),
        # What the renderer was actually handed, counted at the push rather than at the plan, so a
        # setting verb that emptied the draw set between the two cannot hide behind the plan's count.
        "pushed_items": pushed_counts["items"],
        "pushed_nodes": pushed_counts["nodes"],
        "pushed_rows": pushed_counts["rows"],
        "gpu_ms_median": round(statistics.median(values), 4),
        "gpu_ms_min": round(min(values), 4),
        "gpu_ms_max": round(max(values), 4),
        "gpu_ms_p95": round(float(np.percentile(np.asarray(values), 95)), 4),
        # The completion wait kept as its OWN statistic. ``wait_ms`` is host wall from just after
        # submit until the timestamp buffer mapped, so it is a different quantity from the GPU span
        # bracket and must never be folded into it; a verdict quoted on one has to say which.
        "wait_ms_median": round(statistics.median(
            [float(r["wait_ms"]) for r in rows]), 4),
        "wait_ms_min": round(min(float(r["wait_ms"]) for r in rows), 4),
        "submit_host_ms_median": round(statistics.median(
            [float(r["submit_host_ms"]) for r in rows]), 4),
        "cpu_render_ms_median": round(statistics.median(
            [float(r["cpu_render_ms"]) for r in rows]), 3),
        "wall_ms_per_frame": round(wall_ms, 4),
        "wall_ms_plain_device": wall_plain,
        "materials_bound": (int(materials["materials_bound"]) if materials else 0),
        "material_rows": (int(materials["rows_total"]) if materials else 0),
        "acceptance_picture": bool(materials and materials.get("acceptance_picture")
                                   and channel_ok),
        "channel_requested": channel,
        "channel_drawn": drawn or None,
        "channel_ok": bool(channel_ok),
        "gpu_textures": textures.get("cached_textures"),
        "gpu_texture_bytes": textures.get("texture_bytes"),
        "texture_state": textures,
        "pass_ms_median": {name: round(statistics.median(vals), 4)
                           for name, vals in sorted(per_pass.items())},
        # Which pipeline the timed frames really were, recorded rather than only judged: the counts
        # ride in the cell JSON so a future reader can re-run
        # :func:`arp_frame_encoder_defects` against the file instead of trusting this run.
        "frame_encoder_labels": [list(row["encoder_labels"]) for row in rows],
        "arp_encoder_frames": sum(1 for row in rows
                                  if ARP_FRAME_ENCODER in row["encoder_labels"]),
        "frames": rows,
        "card_utilization_percent": card_utilization_percent_of(load_before, load_after),
        # The worst frame's ledger, so the cell says what the instrument could reach without
        # anyone having to open the frame rows. Rows never disagree here in a normal frame; when
        # they do, the biggest gap is the one that matters.
        "queries_allocated": max(int(r.get("allocated_slots") or 0) for r in rows),
        "queries_resolved": max(int(r.get("resolved_slots") or 0) for r in rows),
        "resolve_calls_skipped": max(int(r.get("resolve_skips") or 0) for r in rows),
        "unresolved_queries": max(int(r.get("unresolved_slots") or 0) for r in rows),
    }


def _cpu_ms(renderer: Any) -> float:
    """``last_frame_ms`` whichever shape this renderer exposes (method or property)."""
    value = getattr(renderer, "last_frame_ms", 0.0)
    return float(value() if callable(value) else value)


def harness_save(pixels: np.ndarray, path: str) -> str:
    from atreeviewer.render.offscreen import save_png

    return save_png(pixels, path)


# -----------------------------------------------------------------------------
# reporting
# -----------------------------------------------------------------------------

TABLE_HEADERS = ("arm", "arp", "backend", "gran", "node set", "drawn", "unnamed", "rows",
                 "tris", "voxels", "size", "tex", "gpu ms", "p95", "min", "max", "wall ms",
                 "cpu ms", "cov", "black", "alpha", "set", "frame used", "shadow", "evid",
                 "valid", "under 5ms")


def _shadow_cell(timing: Dict[str, Any]) -> str:
    """The shadow lane in one column: the state, and which of its two meanings ran."""
    evidence = timing.get("shadow_evidence") or {}
    state = str(timing.get("shadow_state") or "")
    if state not in SHADOW_STATES:
        return "unrecorded"
    inside = str(evidence.get("shadow_in_frame") or "?")
    if state == "repainted":
        return "repainted(%d/%d frames)" % (int(evidence.get("paint_frames") or 0),
                                           int(evidence.get("frames") or 0))
    if inside == "none":
        return "cached(no prepass)"
    if inside == "reused":
        return "cached(reused map)"
    return state


def _evidence_cell(timing: Dict[str, Any]) -> str:
    """Whether this cell's number may be quoted at all, in one column.

    Never the word ``yes``, because the ``under 5ms`` column already owns it and a reader who skims
    would take a second yes for the verdict.
    """
    samples = timing.get("samples")
    util = card_utilization_percent(timing)
    parts = []
    if samples is None:
        parts.append("frames?")
    elif int(samples) < MIN_CERTIFY_SAMPLES:
        parts.append("thin")
    if util is None:
        parts.append("card?")
    elif util >= MAX_CERTIFY_UTILIZATION_PERCENT:
        parts.append("busy")
    return "certified" if not parts else "+".join(parts)


def _size_cell(timing: Dict[str, Any]) -> str:
    """Resolution, plus ``xN`` when the frame drew the set more than once."""
    cell = "%dx%d" % (timing["width"], timing["height"])
    repeat = int(timing.get("repeat") or 1)
    return cell if repeat <= 1 else "%s x%d" % (cell, repeat)


def _tex_cell(timing: Dict[str, Any]) -> str:
    """Material account for the row: bound rows / declared rows, plus GPU texture count.

    ``2/2+4`` means both material rows wore a ``.T3D`` and the render layer was holding four
    decoded textures when the frame was timed. ``0/2`` means the frame was texture-less and
    its milliseconds describe a different frame than the shipped one draws.
    """
    bound = timing.get("materials_bound")
    rows = timing.get("material_rows")
    if bound is None or rows is None:
        return "unrecorded"
    cell = "%d/%d" % (int(bound), int(rows))
    textures = timing.get("gpu_textures")
    if textures is not None:
        cell += "+%d" % int(textures)
    return cell


def _cell_head(rec: Dict[str, Any]) -> str:
    """What a line is about: arm, ARP mode and the two voxel switches the cell named."""
    return "%s arp=%s %s+%s" % (
        rec["arm"], rec.get("arp", "none"), rec.get("backend", "n/a"),
        rec.get("granularity", "n/a"))


def _setting_cell(record: Dict[str, Any]) -> str:
    """One column saying whether every setting verb in this cell answered yes."""
    settings = record.get("settings") or {}
    if not settings:
        return "n/a"
    refused = sorted(name for name, lane in settings.items() if not lane.get("accepted"))
    if refused:
        return "REFUSED:" + ",".join(refused)
    idle = sorted(name for name, lane in settings.items()
                  if not (lane.get("applied") or lane.get("pending")))
    if idle:
        return "NOT REACHED:" + ",".join(idle)
    return "accepted"


def _used_cell(timing: Dict[str, Any]) -> str:
    """What the renderer reported the frame drew with, which is the proof the lever moved.

    This is deliberately the RENDERER's answer and not the row's request: the sweep that read a 2x
    lever out of ``brick`` printed the token it asked for, and the token it asked for was never
    taken. A cell whose frame used something else is visible here before the reader gets to the
    defect list below the table.
    """
    state = timing.get("renderer_state") or {}
    if not state.get("available"):
        return "unreported"
    return "%s+%s" % (state.get("voxel_backend"), state.get("voxel_granularity"))


def _used_label(rec: Dict[str, Any], timing: Dict[str, Any]) -> str:
    """The renderer's tokens, flagged when the frame drew no voxels for them to apply to.

    A mesh cell never sweeps the two voxel levers, yet its renderer still sits in some voxel state,
    and printing "hardware+voxel" bare beside a row that asked for nothing reads like a swept cell
    whose request came back confirmed. The flag is what keeps the mesh row from being mistaken for
    one arm of the lever table.
    """
    used = _used_cell(timing)
    if not int(rec.get("voxels") or 0):
        return "%s (no voxels)" % used
    return used


def _ms_cell(timing: Dict[str, Any], key: str, spec: str = "%.3f") -> str:
    """One millisecond column, or the reason there is no number to print.

    A stalled cell prints ``map-stall`` where its medians would go. Printing 0.000 there would
    hand a reader the cheapest looking number in the table for the one frame that was never
    measured, which is exactly the mistake this column exists to make impossible.
    """
    value = timing.get(key)
    if value is None:
        return "map-stall" if timing.get("map_stall") else "unrecorded"
    return spec % float(value)


def _coverage_cell(timing: Dict[str, Any]) -> str:
    picture = timing.get("picture") or {}
    if picture.get("coverage") is None:
        return "?"
    return "%.4f" % float(picture["coverage"])


def _black_cell(timing: Dict[str, Any]) -> str:
    """The dark half of the picture guard, printed per cell so a pass cannot hide behind it."""
    picture = timing.get("picture") or {}
    if picture.get("black_fraction") is None:
        return "?"
    return "%.1f%%" % (100.0 * float(picture["black_fraction"]))


def _alpha_cell(timing: Dict[str, Any]) -> str:
    """The unwritten-texel half of the picture guard, printed per cell beside the dark half.

    ``?`` here means the readback carried no alpha channel, so :data:`MAX_TRANSPARENT_FRACTION`
    could not run on this cell; it is not a clean reading and the legend under the table says so.
    """
    picture = timing.get("picture") or {}
    if picture.get("transparent_fraction") is None:
        return "?"
    return "%.2f%%" % (100.0 * float(picture["transparent_fraction"]))


def format_table(records: Sequence[Dict[str, Any]], ceiling: float) -> str:
    lines = ["what each column is: drawn = nodes the frame held, unnamed = nodes the arm could "
             "not name, rows = distinct representation records in the draw table,",
             "tris/voxels = triangles and voxels the GPU was asked to draw counting every "
             "instance, so a mesh row's voxels read 0 and a voxel row's triangles read 0,",
             "backend/gran = the two voxel switches this cell asked the CLI for; frame used = "
             "what renderer.stats() reported the frame drew with,",
             "tex = material rows wearing a .T3D / rows the asset declares, plus the number of "
             "decoded textures the",
             "render layer held while the frame was timed (a bare 0/N cell means the frame was "
             "texture-less),",
             "cov = share of the frame that is not the background model, so 0.0000 means the "
             "picture is empty whatever the clock says,",
             "black = share of the readback that is near black; at or above %d%% the cell reports "
             "that this instrument cannot photograph" % int(100 * MAX_BLACK_FRACTION),
             "the frame rather than passing on the coverage a black clear fakes, so it reads "
             "'invalid' and never a pass,",
             "alpha = share of the readback sitting at alpha 0, i.e. texels no pass wrote; at or above "
             "%.1f%% the cell is a defect, because a frame that left part of itself unpainted is a "
             "picture of the previous viewport rather than of this size, and '?' means the readback "
             "carried no alpha channel so this one guard could not run" % (100 * MAX_TRANSPARENT_FRACTION),
             "set = every setting verb accepted and reached a renderer; valid = no defect is "
             "listed under this table,",
             "gpu ms = GPU span of the frame command buffer (host encode, submit, readback and "
             "present are excluded); min = the best frame of the sample, and wall ms is the "
             "COMPLETION WAIT instrument (K submits drained by one barrier, / K), which carries "
             "host encode and is an upper bound, not the same quantity, cpu ms = "
             "ViewerRenderer.last_frame_ms, a host wall clock number, not a GPU number.",
             "ceiling = %.3f ms." % ceiling,
             "a size ending in xN drew the same set N times in that frame (--repeat), so "
             "'drawn' still counts nodes and the GPU counted N times that many instances.",
             "an invalid cell cannot pass: 'NO+invalid' is over the ceiling and unfit, "
             "'invalid' is under it but unfit, and neither counts toward the run's verdict.",
             "shadow = whether the timed frames painted the shadow map (repainted(n/N frames)), reused "
             "one painted outside the bracket (cached(reused map)), or ran a path with no shadow "
             "prepass at all (cached(no prepass)); a repainted frame is a different and more expensive "
             "frame than one that sampled a resident map, and it is not the same workload as a shipped "
             "frame either,",
             "evid = can this cell's milliseconds be quoted at all: 'certified' means at least %d "
             "timed frames and a card under %d%% utilization, 'thin' and 'busy' fail one or both of "
             "those, and a question mark means the cell never recorded the lane so the claim is unknown "
             "rather than clean" % (MIN_CERTIFY_SAMPLES, MAX_CERTIFY_UTILIZATION_PERCENT)]
    widths = [len(h) for h in TABLE_HEADERS]
    body = []
    for rec in records:
        for timing in rec["timings"]:
            defects = cell_defects(rec, timing)
            median = timing.get("gpu_ms_median")
            under = bool(median is not None and float(median) < ceiling)
            if defects:
                ok = "NO+invalid" if not under else "invalid"
            else:
                ok = "yes" if under else "NO"
            cells = (rec["arm"], rec.get("arp", "none"), rec.get("backend", "n/a"),
                     rec.get("granularity", "n/a"), rec["node_set"], str(rec["items"]),
                     str(rec.get("nodes_skipped_by_arm", 0)), str(rec["rows"]),
                     str(rec["triangles"]), str(rec["voxels"]), _size_cell(timing),
                     _tex_cell(timing),
                     _ms_cell(timing, "gpu_ms_median"), _ms_cell(timing, "gpu_ms_p95"),
                     _ms_cell(timing, "gpu_ms_min"), _ms_cell(timing, "gpu_ms_max"),
                     _ms_cell(timing, "wall_ms_per_frame", "%.1f"),
                     _ms_cell(timing, "cpu_render_ms_median", "%.1f"), _coverage_cell(timing),
                     _black_cell(timing), _alpha_cell(timing),
                     _setting_cell(rec), _used_label(rec, timing),
                     _shadow_cell(timing), _evidence_cell(timing),
                     "ok" if not defects else "NO(%d)" % len(defects), ok)
            body.append(cells)
            widths = [max(w, len(str(c))) for w, c in zip(widths, cells)]
    fmt = "  ".join("%%-%ds" % w for w in widths)
    lines.append(fmt % TABLE_HEADERS)
    lines.append(fmt % tuple("-" * w for w in widths))
    for cells in body:
        lines.append(fmt % cells)
    return "\n".join(lines)


def defect_lines(records: Sequence[Dict[str, Any]]) -> str:
    """Every reason a cell may not certify anything, spelled out per cell.

    A cell that drew nothing, that a setting verb refused, or whose renderer answers a different
    granularity than the cell asked for has to be named in words, not left as a blank a reader skims
    past. A run with no defects says so out loud, because silence and "nothing to report" look
    identical in a log and only one of them is true.
    """
    total = sum(len(r["timings"]) for r in records)
    lines = ["", "cell validity (a cell with a defect below cannot satisfy the ceiling):"]
    clean = 0
    for rec in records:
        for timing in rec["timings"]:
            defects = cell_defects(rec, timing)
            head = "  %s %s %s" % (_cell_head(rec), rec["node_set"], _size_cell(timing))
            if not defects:
                clean += 1
                continue
            for defect in defects:
                lines.append("%s: %s" % (head, defect))
    if clean == total and total:
        lines.append("  no defect: all %d cells drew their set, every setting verb was accepted "
                     "and reported back unchanged by the renderer, every frame carried the encoder "
                     "its arp value names, and every frame held a photographable picture" % total)
    elif clean:
        lines.append("  %d of %d cells are quotable, the rest carry a defect above"
                     % (clean, total))
    return "\n".join(lines)


def certification_lines(records: Sequence[Dict[str, Any]], ceiling: float,
                       contradictions: Optional[Sequence[str]] = None) -> str:
    """What each cell is allowed to be quoted for, printed beside the numbers it came from.

    The millisecond column answers "how long was this frame". This answers the question a reader of a
    saved record always asks next and the recorded baseline never let anyone ask: how many frames, was
    the card free, did the shadow map get painted inside the bracket, and does the file's own verdict
    contradict a verdict beside it.
    """
    lines = ["", "cell certification (CERTIFIED = no defect, >= %d timed frames, card under %d%% "
                  "utilization; a certified number may be quoted, any other may not):"
             % (MIN_CERTIFY_SAMPLES, MAX_CERTIFY_UTILIZATION_PERCENT)]
    total = certified = 0
    for rec in records:
        for timing in rec.get("timings") or []:
            total += 1
            head = "  %s %s %s" % (_cell_head(rec), rec.get("node_set", "?"), _size_cell(timing))
            gaps = cell_evidence_gaps(rec, timing)
            defects = cell_defects(rec, timing)
            if defects:
                lines.append("%s: not certified, %d defect(s) above" % (head, len(defects)))
                continue
            if gaps:
                lines.append("%s: NOT CERTIFIED (%d frame(s), card %s%%, shadow %s) -- %s" % (
                    head, int(timing.get("samples") or 0),
                    card_utilization_percent(timing), _shadow_cell(timing), "; ".join(gaps)))
                continue
            certified += 1
            lines.append("%s: certified (%d frame(s), card %s%%, shadow %s)" % (
                head, int(timing.get("samples") or 0), card_utilization_percent(timing),
                _shadow_cell(timing)))
    lines.append("  %d of %d cell(s) certify under the %.3f ms ceiling" % (
        total and certified, total, float(ceiling)))
    for sentence in contradictions or []:
        lines.append("  VERDICT CONTRADICTION: %s" % sentence)
    return "\n".join(lines)


def channel_lines(records: Sequence[Dict[str, Any]]) -> str:
    """Say what the photographed frames actually are, because a default frame is a debug view.

    A reader who is told "one graded picture per cell" and then sees a cyan-green tree concludes the
    asset is broken. This lane turns that into a stated fact instead: the picture is the channel the
    renderer reported, an attribute channel shows no material, a light or a shadow however well the
    rows were bound, and the lit look is ARP rather than a channel.
    """
    seen: Dict[str, int] = {}
    for rec in records:
        for timing in rec["timings"]:
            drawn = timing.get("channel_drawn") or {}
            name = str(drawn.get("drawn_as") or "unreported")
            key = "%s|%s" % (name, channel_group(name) if name != "unreported" else "unknown")
            seen[key] = seen.get(key, 0) + 1
    if not seen:
        return ""
    lines = ["", "viewport channel the frame PNGs were drawn with (read back from the renderer):"]
    for key, count in sorted(seen.items()):
        name, group = key.split("|", 1)
        if name == "unreported":
            lines.append("  unreported for %d cell(s): neither the controller nor the renderer "
                         "would answer a channel, so the pictures cannot be classified" % count)
        elif group == "attribute":
            lines.append("  %s (attribute channel, %d cell(s)): a diagnostic view of one stream. "
                         "No material, light or shadow can appear in it, so these PNGs settle "
                         "geometry questions only -- the lit look needs ARP on." % (name, count))
        elif group == "material":
            lines.append("  %s (material channel, %d cell(s)): the map the material evaluates, "
                         "shown flat, so a texture reads but no light does." % (name, count))
        else:
            lines.append("  %s (%d cell(s))" % (name, count))
    return "\n".join(lines)


def _camera_of(picture: Dict[str, Any]) -> Optional[Tuple[Any, Any]]:
    """The ``(view, proj)`` pair the frame was drawn with, or ``None`` for the identity pose.

    The two matrices are stored flat and rounded so the JSON record stays readable; the background
    model wants an array it can index, so they are handed back as arrays here. A picture with no
    camera lane is graded against the identity pose, which is what a renderer that was never handed
    a camera draws -- and every timed cell of this run has a camera lane.
    """
    camera = picture.get("camera") or []
    if len(camera) < 2:
        return None
    return (np.asarray(camera[0], dtype=np.float64).reshape(4, 4),
            np.asarray(camera[1], dtype=np.float64).reshape(4, 4))


def picture_pair_lines(records: Sequence[Dict[str, Any]],
                       reference: str = "hardware+voxel") -> str:
    """One cell's picture against the unswitched default's, on the same arm, size and camera.

    A timing win that silently deletes leaves is the risk this run exists to answer, so the
    instrument measures what it can: the coverage of each picture, the silhouette disagreement and
    the mean absolute byte difference in the frame's centre, all computed against the background
    model rather than against "not black". The reference is the arm nobody switched --
    ``hardware+voxel``, which is what the product ships -- because the question a sweep asks is what
    a lever TOOK AWAY, not which of two levers is prettier. These numbers do not decide whether a
    frame is shippable, only opening the two PNGs does; they say how far apart the pictures are, and
    they are printed so a reader can check the claim against the same two files.
    """
    by_key: Dict[Any, Dict[str, Dict[str, Any]]] = {}
    for rec in records:
        if str(rec.get("arm")) == "mesh":
            continue
        for timing in rec["timings"]:
            if not (timing.get("picture") or {}).get("png"):
                continue
            key = (rec["arm"], rec.get("arp", "none"), rec["node_set"],
                   int(timing["width"]), int(timing["height"]))
            label = "%s+%s" % (rec.get("backend"), rec.get("granularity"))
            by_key.setdefault(key, {})[label] = timing
    lines: List[str] = []
    for key, cells in sorted(by_key.items()):
        names = sorted(cells)
        if len(names) < 2:
            continue
        base = reference if reference in cells else names[0]
        for name in names:
            if name == base:
                continue
            left_pic = cells[base]["picture"]
            right_pic = cells[name]["picture"]
            try:
                measured = harness.compare_frames(
                    left_pic["png"], right_pic["png"],
                    left_camera=_camera_of(left_pic), right_camera=_camera_of(right_pic))
            except Exception as exc:
                lines.append("  %s %s vs %s %dx%d: comparison failed %s: %s" % (
                    key[0], base, name, key[3], key[4],
                    type(exc).__name__, _one_line(exc)))
                continue
            lines.append("  %s arp=%s %s vs %s %dx%d: coverage %s=%.5f vs %s=%.5f (delta %.5f), "
                         "silhouette mismatch %.5f of pixels, centre mean abs diff %.2f, max %d"
                         % (key[0], key[1], base, name, key[3], key[4], base,
                            measured["coverage_left"], name, measured["coverage_right"],
                            measured["coverage_delta"], measured["silhouette_mismatch"],
                            measured["centre_mean_abs_diff"], measured["max_abs_diff"]))
    if not lines:
        return ""
    return "\n".join(["", "every cell against %s, the unswitched default (measured from the two "
                          "frame PNGs; an aid to the look, never a substitute for it):"
                          % reference] + lines)


def pass_breakdown(records: Sequence[Dict[str, Any]]) -> str:
    lines = ["", "per pass GPU milliseconds (median), in the order the encoder recorded them:"]
    for rec in records:
        for timing in rec["timings"]:
            parts = ", ".join("%s=%.3f" % (name, ms)
                              for name, ms in (timing.get("pass_ms_median") or {}).items())
            lines.append("  %s %s %s frame=%s  [%s]" % (
                _cell_head(rec), rec["node_set"], _size_cell(timing),
                _ms_cell(timing, "gpu_ms_median"),
                parts or "no pass timestamps recorded"))
    return "\n".join(lines)


def card_state_lines(records: Sequence[Dict[str, Any]]) -> str:
    """What the card said it was doing around each cell, and whether that disqualifies it."""
    lines = ["", "card state sampled around the timed frames (not inside the bracket):"]
    busiest = -1
    for rec in records:
        for timing in rec["timings"]:
            before = timing.get("gpu_load_before") or {}
            after = timing.get("gpu_load_after") or {}
            util = max(int(before.get("utilization_percent") or 0),
                       int(after.get("utilization_percent") or 0))
            busiest = max(busiest, util)
            lines.append("  %s %s %s: util %d%% mem %s MiB clock %s MHz (after: %d%%)" % (
                _cell_head(rec), rec["node_set"], _size_cell(timing), util,
                before.get("memory_used_mib", "?"), before.get("sm_clock_mhz", "?"),
                int(after.get("utilization_percent") or 0)))
    if busiest < 0:
        return "\n".join(lines + ["  no vendor tool answered, so the numbers are unqualified"])
    if busiest >= MAX_CERTIFY_UTILIZATION_PERCENT:
        lines.append("WARNING: the card reported %d%% utilization around these cells, so "
                     "another process held the GPU; the medians include its work and only "
                     "the min column is a lower bound for this frame alone. At or over %d%% a cell "
                     "is not certified and its milliseconds may not be quoted."
                     % (busiest, MAX_CERTIFY_UTILIZATION_PERCENT))
    else:
        lines.append("the card reported itself idle apart from this frame's work "
                     "(peak %d%%), so the medians are quotable." % busiest)
    return "\n".join(lines)


def control_lines(records: Sequence[Dict[str, Any]]) -> str:
    """Timestamped wall ms against the plain device's wall ms, per cell."""
    rows = []
    for rec in records:
        for timing in rec["timings"]:
            plain = timing.get("wall_ms_plain_device")
            if plain is None:
                continue
            mine = float(timing["wall_ms_per_frame"])
            rows.append("  %s %s %s: this device %.2f ms/frame, plain device with no "
                        "timestamp features %.2f ms/frame" % (
                            _cell_head(rec), rec["node_set"], _size_cell(timing), mine, plain))
    if not rows:
        return ""
    return "\n".join(["", "control: the same scene on a device that never asked for the "
                          "timestamp features (ms per frame, host wall):"] + rows)


def run_verdict(verdicts: Sequence[Any],
                ceiling: float) -> Tuple[int, List[str], List[str]]:
    """The run's exit code, read off the cells' own defect lists and evidence gates.

    A tuple is ``(record, timing, defects)``, or ``(record, timing, defects, evidence_gaps)`` once the
    caller has the gates; the three long form keeps working because that is what every existing reader
    of this door hands it, and a cell without the fourth lane is a cell whose evidence nobody checked.
    The check is re-run here in that case rather than skipped, so a caller cannot reach ``EXIT_OK`` by
    forgetting to ask.

    Four states, in the order a reader acts on them: a cell over the ceiling is a measured failure,
    so ``EXIT_OVER_CEILING`` -- and a thinly evidenced cell still reports its breach, because the one
    thing a short sample cannot do is HIDE a slow frame; a cell that carries a defect is not an answer
    at all, so ``EXIT_INVALID_CELLS``; and a run may not leave ``EXIT_OK`` unless EVERY cell of it is
    certified, which is the gate that stops two frames and a busy card being filed as a pass. A defective cell's milliseconds are never
    reported as a breach, because an empty frame or a refused token would then decide the verdict -- the
    exact failure this file's guard exists to stop -- and never as a pass either. Keeping the decision in
    one function is what stops the table, the record and the exit code from each inventing their own
    answer.

    Returns ``(exit code, over-ceiling lines, invalid-cell lines)``; the caller prints the lists so the
    reasons reach stderr in words rather than as a bare number. Cells that are defect free but thinly
    evidenced are not in the invalid list -- they are the third state, and :func:`thin_evidence_lines`
    spells them out. They do hold the run at ``EXIT_INVALID_CELLS``, because a door that opens for
    "nothing was certified" and "everything was" cannot also open for neither.
    """
    rows = _verdict_rows(verdicts)
    certified = [(rec, timing) for rec, timing, defects, gaps in rows if not defects and not gaps]
    breach = ["%s %s=%.3f ms%s" % (_cell_head(rec), _size_cell(timing),
                                   float(timing["gpu_ms_median"]),
                                   "" if not gaps else " (NOT CERTIFIED: thin evidence)")
              for rec, timing, defects, gaps in rows
              if not defects and gaps and not float(timing["gpu_ms_median"]) < ceiling]
    breach += ["%s %s=%.3f ms" % (_cell_head(rec), _size_cell(timing),
                                  float(timing["gpu_ms_median"]))
               for rec, timing in certified
               if not float(timing["gpu_ms_median"]) < ceiling]
    invalid = ["%s %s: %s" % (_cell_head(rec), _size_cell(timing), "; ".join(defects))
               for rec, timing, defects, _gaps in rows if defects]
    thin = ["%s %s: %s" % (_cell_head(rec), _size_cell(timing), "; ".join(gaps))
            for rec, timing, defects, gaps in rows if gaps and not defects]
    if breach:
        return EXIT_OVER_CEILING, sorted(breach), invalid
    if invalid or thin or not certified:
        return EXIT_INVALID_CELLS, breach, invalid
    return EXIT_OK, breach, invalid


def thin_evidence_lines(verdicts: Sequence[Any]) -> List[str]:
    """The defect-free cells whose evidence will not carry a quoted number.

    Split out of :func:`run_verdict` so that door keeps the three-part shape every reader of it already
    unpacks, while the record, the console and the exit path all still see the same gate.
    """
    out: List[str] = []
    for rec, timing, defects, gaps in _verdict_rows(verdicts):
        if gaps and not defects:
            out.append("%s %s: %s" % (_cell_head(rec), _size_cell(timing), "; ".join(gaps)))
    return out


def _explicit_flags(source: Sequence[str]) -> set:
    """Which long options the caller actually typed, as dest names.

    argparse cannot tell "the caller chose the default" from "the caller typed nothing", and
    ``--acceptance`` has to: a pinned axis the caller never mentioned is filled in silently, while one
    they mentioned and got contradicted must be refused out loud. Reading the token list is enough --
    ``--ceiling=20`` and ``--ceiling 20`` both start with the flag.
    """
    out = set()
    for chunk in source:
        if not str(chunk).startswith("--"):
            continue
        name = str(chunk).split("=", 1)[0]
        dest = name[2:].replace("-", "_")
        out.add(name)
        out.add(dest)
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--asset", default="D", help="tier letter or .atree path")
    parser.add_argument("--arm", action="append", choices=("mesh", "voxel0"),
                        help="repeatable; default both")
    parser.add_argument("--acceptance", nargs="?", const="both", default=None,
                        choices=("both", "mesh", "voxel0"),
                        help="run THE OWNER'S ACCEPTANCE GRID and nothing else: one cell per arm per "
                             "size, tier D's 146 leaf placements, ARP off, materials bound, drawn "
                             "under base_color, one pass of the set, ceiling 5.000 ms, and the voxel "
                             "arm on the shipped 'hardware' backend at 'voxel' granularity. 'mesh' or "
                             "'voxel0' asks for one arm's two cells instead of four. An explicit "
                             "--arp on beside it aims the SAME pinned grid at the owner's ARP-on "
                             "ruling instead (ceiling 2.500 ms, ARP-on frames only), which is the "
                             "combination that answers the 2.5 ms bar; --arp auto/both is refused "
                             "because the grid pins ONE state per run. Every axis it "
                             "pins is refused on the command line rather than overridden, so the "
                             "printed PASS cannot be detached from the workload that earned it. It "
                             "also implies --no-control: the textured voxel cells do not fit in one "
                             "12 GiB card beside a second renderer holding the same upload.")
    parser.add_argument("--direct-draw", dest="direct_draw", action="store_true",
                        help="name the arm's representations with the controller's own member calls "
                             "instead of the CLI verbs 'pick <node> rep:<i>' and 'node draw ...'. "
                             "The record says which route ran, and a member-driven cell makes the "
                             "weaker claim: it cannot show that the grammar accepted the picks.")
    parser.add_argument("--node-set", dest="node_set", default="leaves",
                        choices=("leaves", "all"))
    parser.add_argument("--fill", type=float, default=0.0, metavar="TARGET",
                        help="walk the camera in with 'camera zoom' until the subject spans about "
                             "TARGET of the frame -- 0.8 is the filling framing the second "
                             "measurement set of this wave is quoted at, and 0 (the default) keeps "
                             "the shipped 'camera fit' pose, which on tier D spans about a third "
                             "of the frame and COVERS about 3%% of it: a millisecond figure from "
                             "that pose prices a frame that is mostly sky, and the tools that "
                             "judge picture content quote a filling one. The loop renders, "
                             "measures the subject's own projected box, converts the shortfall "
                             "into 'camera zoom' steps and re-measures the pose it actually "
                             "captured at; the record and the printed rows carry the achieved "
                             "extent and coverage beside the milliseconds, so a quoted span says "
                             "what picture it timed. Refused under --acceptance: the grid is a "
                             "pinned pose too.")
    parser.add_argument("--arp", default="auto", choices=("auto", "off", "on", "both"),
                        help="ARP modes to run; 'auto' runs both when this tree has "
                             "set_arp_enabled and says so when it does not")
    parser.add_argument("--allow-replica", action="store_true",
                        help="measure the shape replica when the shipped bake is absent")
    parser.add_argument("--sizes", default="640x360,1280x720,1920x1080")
    parser.add_argument("--backend", default=",".join(BACKEND_TOKENS),
                        help="comma list of voxel backends to cross with the arm and the sizes; "
                             "the accepted spellings are hardware and compute. Applied to the "
                             "voxel arm only: a mesh frame draws no voxels, so a mesh row that "
                             "pretended to sweep this lever would measure one picture twice")
    parser.add_argument("--granularity", default=",".join(GRANULARITY_TOKENS),
                        help="comma list of voxel granularities to cross with the other axes; "
                             "the accepted spellings are voxel and voxel_brick, never brick. "
                             "The CLI refuses a bad token and records nothing, so an unvalidated "
                             "sweep reports the default once per cell as if it were a lever")
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--repeat", type=int, default=1,
                        help="draw the set N times per frame; turns a per instance cost "
                             "under the submission floor into a measurable slope")
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--no-control", dest="control", action="store_false",
                        help="skip the plain device that never asked for timestamp "
                             "features; its wall ms is what proves the bracket is not "
                             "the thing that costs the time")
    parser.add_argument("--ceiling", type=float, default=5.0)
    parser.add_argument("--map-timeout", dest="map_timeout", type=float,
                        default=MAP_WAIT_SECONDS, metavar="SECONDS",
                        help="how long one frame's GPU timestamp readback may wait before the cell "
                             "is reported as stalled (default %.0f s, capped at %.0f s). A frame that "
                             "needs it is stuck, not slow: the cell prints its defect with the query "
                             "ledger, the run continues, and the exit code is %d rather than a process "
                             "sitting there with an idle card"
                             % (MAP_WAIT_SECONDS, MAP_WAIT_MAX, EXIT_INVALID_CELLS))
    parser.add_argument("--material", "--materials", dest="materials", action="append",
                        default=[], metavar="INDEX=PATH",
                        help="bind one .atree material row to one sidecar .T3D; repeatable "
                             "and/or comma separated, e.g. --materials 0=a/T3D,1=b.T3D "
                             "(--material is the same list). The index is the only thing that "
                             "fixes which row wears which skin: a .T3D's own name does not match "
                             "the row's baked name. Without this the tool matches the asset's "
                             "Material/ folder by leaf/bark role and prints what it did")
    parser.add_argument("--allow-untextured", dest="allow_untextured", action="store_true",
                        help="measure anyway when no material row got a .T3D. The frames are "
                             "then texture-less, which is a different frame than the shipped "
                             "one and NOT a tier D acceptance picture; the run says so in "
                             "every place it can")
    parser.add_argument("--channel", default=PICTURE_CHANNEL,
                        help="which render channel the frame is drawn and saved under. "
                             "Default '%s': the product's own DEFAULT_CHANNEL is "
                             "'vertex_normal', a debug normals view in which no material "
                             "colour exists to judge, so a picture taken there cannot be "
                             "the acceptance picture either way the rows are bound"
                             % PICTURE_CHANNEL)
    parser.add_argument("--png-dir", default=None,
                        help="write every timed frame here (default: cache dir)")
    parser.add_argument("--json", dest="json_path", default=None)
    parser.add_argument("--inspect", dest="inspect_path", default=None, metavar="RECORD.json",
                        help="read one record file and print what it may be believed for, then stop: "
                             "the commit it was measured at against this checkout, the frame count and "
                             "card contention of every cell, whether the shadow map was painted inside "
                             "the bracket, and any pair of verdict lanes that contradict each other. "
                             "Writes nothing and never asks for a device, so a stale or legacy record "
                             "can be settled in a second")
    parser.add_argument("--list-node-sets", action="store_true",
                        help="report the node sets and exit")
    args = parser.parse_args(argv)
    # The record has to carry the command line that produced it: "--samples 2" against a certify floor
    # of 5 is the difference between a cell that measured and a cell that merely ran, and nobody can
    # recover that from the medians afterwards. Kept here because argv is only in scope at this end.
    args.argv_seen = [str(chunk) for chunk in (sys.argv[1:] if argv is None else list(argv))]

    if args.inspect_path:
        # Before anything else, and by itself: the question "may this file be believed" has to be
        # answerable on a machine whose card is busy, on a checkout whose asset is absent, and by a
        # reader who is not about to re-measure anything.
        return inspect_record(args.inspect_path)

    named_flags = _explicit_flags(args.argv_seen)
    if args.acceptance:
        # The grid's ARP state, decided BEFORE the pins: see acceptance_grid_target -- an
        # explicit ``--arp on`` aims the pinned discipline at the owner's ARP-on ceiling
        # instead of being refused, and the ceiling travels with the state.
        grid_arp, grid_ceiling, arp_refusal = acceptance_grid_target(
            args.arp, "--arp" in named_flags)
        if arp_refusal:
            print("gpu_frame_time: %s" % arp_refusal, file=sys.stderr)
            return EXIT_USAGE
        # Pin, and refuse a contradiction instead of quietly winning it. An acceptance PASS that came
        # from --granularity voxel_brick is not the answer the criteria asked for, and
        # a caller who is told "pinned" rather than "refused" has no signal that they asked twice.
        arm_want = list(ACCEPTANCE_ARMS) if args.acceptance == "both" else [args.acceptance]
        pins = (
            ("--arm", list(args.arm or []), arm_want if args.arm else None),
            ("--node-set", args.node_set, ACCEPTANCE_NODE_SET),
            ("--backend", args.backend, ACCEPTANCE_BACKEND),
            ("--granularity", args.granularity, ACCEPTANCE_GRANULARITY),
            ("--sizes", args.sizes, ",".join(ACCEPTANCE_SIZES)),
            ("--ceiling", args.ceiling, grid_ceiling),
            ("--repeat", args.repeat, 1),
            ("--asset", args.asset, ACCEPTANCE_ASSET),
            ("--channel", args.channel, PICTURE_CHANNEL),
        )
        for flag, got, want in pins:
            if want is None or got == want:
                continue
            if flag in named_flags:
                print("gpu_frame_time: --acceptance cannot run with %s %r: the acceptance cell is "
                      "%s. Drop the flag or drop --acceptance." % (flag, got, want),
                      file=sys.stderr)
                return EXIT_USAGE
        for flag, note in (("--allow-untextured",
                            "an untextured frame is not the shipped picture the budget is owed on"),
                           ("--allow-replica",
                            "the shape replica is not the shipped bake"),
                           ("--direct-draw",
                            "the acceptance cells are driven through the CLI grammar"),
                           ("--fill",
                            "the acceptance grid's pose is pinned too; the criteria are measured "
                            "at the shipped camera-fit framing, and a filling pose is what "
                            "--fill WITHOUT --acceptance is for")):
            if flag in named_flags:
                print("gpu_frame_time: --acceptance cannot run with %s: %s." % (flag, note),
                      file=sys.stderr)
                return EXIT_USAGE
        if not args.arm:
            args.arm = arm_want
        if not named_flags.intersection({"--sizes"}):
            args.sizes = ",".join(ACCEPTANCE_SIZES)
        args.node_set = ACCEPTANCE_NODE_SET
        args.arp = grid_arp
        args.backend = ACCEPTANCE_BACKEND
        args.granularity = ACCEPTANCE_GRANULARITY
        args.ceiling = grid_ceiling
        args.repeat = 1
        args.asset = ACCEPTANCE_ASSET
        args.channel = PICTURE_CHANNEL
        args.allow_replica = False
        args.allow_untextured = False
        args.direct_draw = False
        args.control = False
    sizes: List[Tuple[int, int]] = []
    for chunk in args.sizes.split(","):
        chunk = chunk.strip().lower()
        if not chunk:
            continue
        try:
            w, h = chunk.split("x")
            sizes.append((int(w), int(h)))
        except ValueError:
            print("bad size '%s', expected WxH" % chunk, file=sys.stderr)
            return EXIT_USAGE
    if not sizes:
        print("no sizes given", file=sys.stderr)
        return EXIT_USAGE
    if args.fill < 0.0 or args.fill > 1.0:
        print("--fill must be 0 (keep the camera-fit pose) or a target in (0, 1] for the share "
              "of the frame the subject should span, not %r" % args.fill, file=sys.stderr)
        return EXIT_USAGE
    arms = args.arm or ["mesh", "voxel0"]
    # The three swept name lists are validated here, against the render layer that owns them and
    # before any asset, device or frame is touched: a typo in a token must cost the caller nothing
    # but a usage exit, never a run whose cells are secretly all the default.
    try:
        backend_offered = offered_names("voxel_backends", BACKEND_TOKENS)
        granularity_offered = offered_names("voxel_granularities", GRANULARITY_TOKENS)
        backends = parse_token_list(args.backend, backend_offered,
                                    "voxel backend", BACKEND_FOOTGUNS)
        granularities = parse_token_list(args.granularity, granularity_offered,
                                         "voxel granularity", GRANULARITY_FOOTGUNS)
        wanted_channel = parse_token_list(args.channel, offered_channels(),
                                          "visualization channel", CHANNEL_FOOTGUNS)[0]
    except UsageError as exc:
        print("gpu_frame_time: %s" % exc, file=sys.stderr)
        return EXIT_USAGE

    try:
        path, origin = resolve_asset(args.asset, args.allow_replica)
        from atreeviewer.cli import controller as controller_module
        from atreeviewer.render.offscreen import make_renderer

        controller = controller_module.HeadlessController()
        controller.load(path)
        # Binding and its refusal happen BEFORE a device is asked for: a run that cannot
        # produce a textured frame should say so in a second rather than after paying for a
        # Vulkan device, and the guard is then testable without a GPU at all.
        try:
            explicit = parse_material_specs(args.materials)
        except ProbeError as exc:
            print("gpu_frame_time: %s" % exc, file=sys.stderr)
            return EXIT_USAGE
        materials = bind_materials(controller, path, explicit if explicit else None)
        print(material_lines(materials))
        if not materials["materials_bound"]:
            if not args.allow_untextured:
                print("gpu_frame_time: no material row got a .T3D, so every frame this run "
                      "could draw would be texture-less. A texture-less frame is not the "
                      "picture the tier D ceiling is argued over and its milliseconds are "
                      "not the shipped frame's. Put the asset's Material/ folder beside it, "
                      "name the rows with --materials INDEX=PATH, or pass --allow-untextured "
                      "if you want the old texture-less measurement on purpose.",
                      file=sys.stderr)
                return EXIT_NO_MATERIALS
            print("WARNING: --allow-untextured, so these frames carry NO material textures "
                  "and none of the PNGs below is a tier D acceptance picture")
        adapter, device, queue = timestamped_device()
        available = [str(name) for name in (controller.available_channels() or [])]
        if wanted_channel not in available:
            raise ProbeError("channel '%s' is not one this asset offers (%s), so the frame "
                             "would be drawn under a name the renderer ignores"
                             % (wanted_channel, ", ".join(available) or "none at all"))
        channel_reply = dict(controller.set_channel(wanted_channel) or {})
        # A frame is only the acceptance picture if it wears the asset's materials AND was
        # drawn under a channel that shows them. Textures bound but rendered as packed
        # normals is a picture no human can judge.
        picture = bool(materials["acceptance_picture"]
                       and wanted_channel == PICTURE_CHANNEL)
        materials["acceptance_picture"] = picture
        leaves = leaf_nodes(controller)
        storing = storing_nodes(controller)
        named = leaves if args.node_set == "leaves" else storing
        renderer = make_renderer(sizes[0][0], sizes[0][1], device=device)
        # The session has to hold this renderer as its own, or every switch below answers
        # ``pending`` forever: ``applied`` is decided against ``_renderer_object()``, which names
        # the ViewerRenderer CLASS while the session has no instance, so the cell could never show
        # that the object drawing this frame actually took the lever.
        bind_renderer(controller, renderer)
        control = plain_control_renderer(sizes[0][0], sizes[0][1]) if args.control else None
        switch = arp_switch(controller, renderer)
        if args.arp == "both" and switch is None:
            raise ProbeError("--arp both asked for, but neither the controller nor the "
                             "renderer of this tree has set_arp_enabled")
        if switch is None:
            arp_modes: List[Optional[bool]] = [None]
            arp_note = ("no ARP in this tree: neither HeadlessController nor ViewerRenderer "
                        "exposes set_arp_enabled, so there is one pipeline mode to report")
        elif args.arp == "auto":
            arp_modes = [False, True]
            arp_note = "set_arp_enabled found, both modes measured"
        else:
            arp_modes = [False] if args.arp == "off" else (
                [True] if args.arp == "on" else [False, True])
            arp_note = "ARP forced to %s by --arp" % args.arp
        info = {
            "asset": path.replace("\\", "/"),
            "asset_origin": origin,
            "adapter": str(adapter.summary),
            "device_features": sorted(str(f) for f in device.features),
            "device_features_timestamp": sorted(
                str(f) for f in device.features if "timest" in str(f)),
            # Which visibility raster this device is able to build, named in the file beside the
            # milliseconds it produced. Without this lane a reader of a record cannot tell the
            # indexed frame from the non indexed one at all: the filtered list above hides
            # ``primitive-index`` by construction.
            "indexed_arm_feature": sorted(
                f for f in INDEXED_ARM_FEATURES
                if f in {str(x) for x in device.features}),
            "nodes_in_asset": controller.node_count(),
            "leaf_nodes": len(leaves),
            "draw_all_nodes": len(storing),
            "arp_modes": ["none" if m is None else ("on" if m else "off")
                          for m in arp_modes],
            "arp_note": arp_note,
            # The two voxel levers, both as the caller spelled them and as the render layer
            # offered them, so a record can be read against a different build and say whether the
            # sweep ran on names this build really has.
            "voxel_backends": backends,
            "voxel_granularities": granularities,
            "offered_voxel_backends": list(backend_offered),
            "offered_voxel_granularities": list(granularity_offered),
            "voxel_switch_cells": len(backends) * len(granularities),
            "cells_per_arp_mode": sum(len(sweep_axes(one, backends, granularities))
                                      for one in arms),
            "msaa_samples": int(renderer.stats().get("msaa_samples") or 0),
            "control_device": control is not None,
            # The material account travels with the record: a millisecond figure from a
            # texture-less frame must be identifiable as one without reading the notes.
            "materials_bound": int(materials["materials_bound"]),
            "material_rows": int(materials["rows_total"]),
            "material_how": materials["how"],
            "material_binding": materials,
            "acceptance_picture": bool(materials["acceptance_picture"]),
            "channel": wanted_channel,
            "channel_group": channel_group(wanted_channel),
            "channel_default": "vertex_normal",
            "channel_applied": bool(channel_reply.get("applied")),
            "channel_pending": bool(channel_reply.get("pending")),
            "untextured_override": bool(
                args.allow_untextured and not materials["acceptance_picture"]),
        }
        if args.list_node_sets:
            print(json.dumps(info, indent=2, sort_keys=True))
            return EXIT_OK

        png_dir = args.png_dir or harness.cache_dir("gpu_frame_time")
        os.makedirs(png_dir, exist_ok=True)

        material_lanes_by_row = material_lanes(materials)
        records: List[Dict[str, Any]] = []
        for arp_mode in arp_modes:
            arp_name = "none" if arp_mode is None else ("on" if arp_mode else "off")
            for arm in arms:
                # A mesh frame draws no voxels, so the two voxel switches are not levers it can
                # move: crossing them anyway would print identical rows as if they were four
                # measurements. The mesh arm gets one cell per size and says the switches are n/a.
                axes = sweep_axes(arm, backends, granularities)
                for backend, granularity in axes:
                    chosen, skipped = arm_rows(controller, named, arm)
                    # ``choose`` only names the row a node should use; the DRAW SET is a separate
                    # call, and a sweep that forgets it times an empty frame at a flattering 0.2 ms
                    # -- which is precisely how a bogus mesh/voxel table was believed here once.
                    draw_verbs = drive_draw_set(controller, chosen, args.direct_draw)
                    settings = drive_session_switches(
                        controller, backend, granularity, arp_mode, wanted_channel)
                    # Re-read AFTER the setting verbs. The verbs go through the CLI and the CLI owns
                    # the draw set as its own state (ruling 10.42), so a count taken before them can
                    # describe a set that no longer exists; this is the number the cell certifies.
                    items = controller.render_items()
                    counts = instanced_totals(
                        controller,
                        {int(i["node"]): int(i["representation_index"]) for i in items})
                    shared = scene_rows(controller.resource,
                                        [int(i["representation_index"]) for i in items])
                    audit = drawn_rep_audit(controller, items, arm)
                    record = {
                        "arm": arm,
                        "arp": arp_name,
                        "backend": backend or "n/a",
                        "granularity": granularity or "n/a",
                        "settings": settings,
                        "materials": material_lanes_by_row,
                        "node_set": args.node_set,
                        # The device is part of the scene description: it is what decides which
                        # raster the frames below COULD draw, and :func:`visibility_arm_defects`
                        # has to be able to answer that from the file and not from a live card.
                        "device_features": sorted(str(f) for f in device.features),
                        "materials_bound": int(materials["materials_bound"]),
                        "material_rows": int(materials["rows_total"]),
                        "acceptance_picture": bool(materials["acceptance_picture"]),
                        "nodes_named": len(named),
                        "nodes_arm_can_draw": len(chosen),
                        "nodes_skipped_by_arm": len(skipped),
                        "skipped_nodes": skipped[:12],
                        "items": len(items),
                        "items_after_settings": len(items),
                        "draw_verbs": draw_verbs,
                        "draw_audit": audit,
                        "rows": shared["distinct_rows"],
                        "triangles": counts["triangles"],
                        "voxels": counts["voxels"],
                        "triangles_shared_rows": shared["triangles_shared_rows"],
                        "voxels_shared_rows": shared["voxels_shared_rows"],
                        "timings": [],
                    }
                    for width, height in sizes:
                        renderer.resize(width, height)
                        # The camera knob, applied per size: the extent the subject spans moves
                        # with the aspect, so each size is walked in from the fit pose afresh.
                        # The loop's frames sit OUTSIDE the timed bracket.
                        framing: Optional[Dict[str, Any]] = None
                        if args.fill > 0:
                            framing = fill_framing(controller, renderer, width, height,
                                                   args.fill)
                        # The switch tokens go into the PNG name: four voxel arms share one arm
                        # name here, and a photographed frame whose settings are unknown is no
                        # evidence of anything.
                        sw = "plain" if backend is None else "%s-%s" % (backend, granularity)
                        stem = "%s_%s_%s_%s_%dx%d" % (
                            os.path.splitext(os.path.basename(path))[0], arm, arp_name,
                            sw, width, height)
                        if not materials["materials_bound"]:
                            # Named into the file so a PNG cannot be quoted as the acceptance
                            # picture by someone who never opened the JSON beside it.
                            stem += "_UNTEXTURED"
                        timing = time_frames(controller, renderer, width, height,
                                             args.samples, args.warmup, png_dir, stem,
                                             repeat=max(1, int(args.repeat)), control=control,
                                             materials=materials, channel=wanted_channel,
                                             map_timeout=args.map_timeout)
                        # What the timed frames actually covered, stated per cell rather than
                        # left to be inferred from a coverage column: at the default pose the
                        # subject spans about a third of the frame and covers about 3% of it,
                        # and a millisecond figure quoted from that pose prices a frame that is
                        # mostly sky. A --fill run records the loop's own closing measure.
                        timing["framing"] = framing or {
                            "mode": "camera fit", "target": None,
                            "extent": (timing.get("picture") or {}).get("subject_extent"),
                            "coverage": (timing.get("picture") or {}).get("coverage"),
                            "zoom_steps": 0, "passes": 0,
                            "status": "framing left on the shipped camera fit (the acceptance "
                                      "baseline pose); the timed frames cover what this extent "
                                      "says"}
                        if timing.get("map_stall"):
                            # Loud where a silent process was before: the size that stalled, and
                            # the ledger that says why, as soon as the cell is over.
                            print("gpu_frame_time: %s %s STALLED: %s" % (
                                _cell_head(record), _size_cell(timing),
                                timing["map_stall"]), file=sys.stderr)
                        timing["pngs"] = sorted(f["png"] for f in timing["frames"]
                                                if "png" in f)
                        for row in timing["frames"]:
                            row.pop("png", None)
                        record["timings"].append(timing)
                    records.append(record)
    except ProbeError as exc:
        print("gpu_frame_time: %s" % exc, file=sys.stderr)
        return EXIT_INTERNAL
    except Exception as exc:
        if "not enough memory" in str(exc).lower():
            print("gpu_frame_time: the GPU has no room left for this asset's buffers, so "
                  "nothing was measured. Other processes hold the card; rerun when its "
                  "memory frees (nvidia-smi).", file=sys.stderr)
            return EXIT_NO_ROOM
        print("gpu_frame_time: internal failure %s: %s" % (type(exc).__name__, exc),
              file=sys.stderr)
        return EXIT_INTERNAL

    utils = [int((t.get("gpu_load_before") or {}).get("utilization_percent") or 0)
             for r in records for t in r["timings"]]
    utils += [int((t.get("gpu_load_after") or {}).get("utilization_percent") or 0)
              for r in records for t in r["timings"]]
    # Reconcile the claim with the read-back. set_channel's own reply only says the request
    # is queued, so the channel the renderer reports after the frames is the one that counts.
    drawn_all = [t.get("channel_drawn") or {} for r in records for t in r["timings"]]
    info["channel_drawn"] = drawn_all[0] if drawn_all else {}
    info["channel_effective"] = next((d.get("drawn_as") for d in drawn_all
                                      if d.get("drawn_as")), None)
    if any(not t.get("channel_ok", True) for r in records for t in r["timings"]):
        info["acceptance_picture"] = False
        materials["acceptance_picture"] = False
        for r in records:
            r["acceptance_picture"] = False
            for t in r["timings"]:
                t["acceptance_picture"] = False
    # One verdict per cell, computed once and shared by the printed table, the record and the exit
    # code, so a run cannot say "yes" in a column and 0 at the door. A defective cell is never
    # counted as a ceiling breach: its milliseconds describe some other picture.
    # Both of the ARP guards are questions about a PAIR of cells, so they can only be settled once
    # every cell of the sweep exists: the encoder labels are already per cell, the picture identity
    # needs the arp=off twin this arp=on row is being compared with.
    pair_arp_pictures(records)
    verdicts = [(r, t, cell_defects(r, t), cell_evidence_gaps(r, t))
                for r in records for t in r["timings"]]
    for record in records:
        for timing in record["timings"]:
            # Every cell carries its own account in the file, so a reader with only the JSON can tell a
            # certified median from a thin or contended one without re-running anything.
            timing["certification"] = cell_certification(record, timing, args.ceiling)
    certified = [(r, t) for r, t, defects, gaps in verdicts if not defects and not gaps]
    defect_free = [(r, t) for r, t, defects, _g in verdicts if not defects]
    thin = [entry for entry in verdicts if entry[3] and not entry[2]]
    broken = [(r, t, defects) for r, t, defects, _g in verdicts if defects]
    over = [(r, t) for r, t in certified
            if not float(t["gpu_ms_median"]) < args.ceiling]
    acceptance_payload = None
    acceptance_lines: List[str] = []
    acceptance_gaps: List[str] = []
    if args.acceptance:
        acceptance_lines, acceptance_gaps, acceptance_payload = acceptance_report(
            records, verdicts, arms, sizes, args.ceiling,
            args.arp if args.arp in ("on", "off") else ACCEPTANCE_ARP)
    provenance = build_provenance(args, records, args.ceiling)
    payload = {"machine": info, "ceiling_ms": args.ceiling,
               "materials_bound": int(info["materials_bound"]),
               "acceptance_picture": bool(info["acceptance_picture"]),
               "provenance": provenance,
               "verdict": build_verdict(records, verdicts, args.ceiling),
               "cells_measured": len(verdicts),
               "cells_certified": len(certified),
               "cells_defect_free": len(defect_free),
               "cells_thin_evidence": len(thin),
               "cells_invalid": len(broken),
               "cells_over_ceiling": len(over),
               "card_peak_utilization_percent": max(utils) if utils else None,
               "acceptance": acceptance_payload,
               "arms": records}
    print("machine: %s" % info["adapter"])
    print("features: %s (visibility raster: %s)" % (
        ", ".join(info["device_features_timestamp"]),
        ", ".join(info["indexed_arm_feature"])
        or "NON INDEXED: device lacks primitive-index"))
    print("asset %s [%s]: %d nodes, %d leaves, %d named by draw_all" % (
        os.path.basename(path), info["asset_origin"], info["nodes_in_asset"],
        info["leaf_nodes"], info["draw_all_nodes"]))
    print("arp: %s" % info["arp_note"])
    first_timing = records[0]["timings"][0] if records else {}
    texture_state_seen = first_timing.get("texture_state") or {}
    print("materials: %d of %d rows bound (%s); render layer held %s decoded textures "
          "(%s bytes) while the first cell was timed" % (
              info["materials_bound"], info["material_rows"], info["material_how"],
              texture_state_seen.get("cached_textures", "?"),
              texture_state_seen.get("texture_bytes", "?")))
    if not info["acceptance_picture"]:
        reason = ("the frames below carry no material textures"
                  if not info["materials_bound"] else
                  "the renderer drew them under '%s', not '%s', so material colour is "
                  "not on screen" % (info.get("channel_effective"), PICTURE_CHANNEL))
        print("NOT AN ACCEPTANCE PICTURE: %s" % reason)
    print("channel: requested %s, drawn as %s%s" % (
        info["channel"], info.get("channel_effective") or "unreadable",
        "" if info["channel"] == PICTURE_CHANNEL else
        " -- NOT %s, so material colour is not on screen in these frames" % PICTURE_CHANNEL))
    if args.repeat > 1:
        print("note: every frame drew its set %d times (--repeat), so gpu ms there is "
              "%d frames worth of instances" % (args.repeat, args.repeat))
    if info["asset_origin"] != "shipped":
        print("WARNING: measured on the shape replica, not the shipped bake; these numbers "
              "are not the shipped asset's baseline")
    for record in records:
        if record["nodes_skipped_by_arm"]:
            print("arm %s cannot name %d of the %d nodes in set '%s' (first ones: %s)" % (
                record["arm"], record["nodes_skipped_by_arm"], record["nodes_named"],
                record["node_set"], record["skipped_nodes"]))
        # Both halves of the lever story on one line: the tokens this cell asked the CLI for, and
        # the tokens the renderer says it drew with. An earlier sweep printed only the first and
        # read a 2x win out of a token the CLI had refused.
        cell_sizes = record["timings"]
        used = sorted({_used_label(record, t) for t in cell_sizes}) if cell_sizes else []
        print("%s set %s: %d items drawn from %d distinct rows, %d triangles, %d voxels; "
              "settings %s, renderer used %s" % (
                  _cell_head(record), record["node_set"], record["items"], record["rows"],
                  record["triangles"], record["voxels"], _setting_cell(record),
                  " / ".join(used) or "unreported"))
        for timing in cell_sizes:
            framing = timing.get("framing") or {}
            print("%s %dx%d timed pose: %s -- subject spans %s of the frame, coverage %s%s" % (
                _cell_head(record), timing.get("width"), timing.get("height"),
                framing.get("mode") or "unrecorded", framing.get("extent"),
                framing.get("coverage"),
                "" if framing.get("target") is None
                else " (target %.2f)" % float(framing["target"])))
    print("")
    print(format_table(records, args.ceiling))
    if args.acceptance:
        required = len(acceptance_required_cells(arms, sizes))
        grid_arp = args.arp if args.arp in ("on", "off") else ACCEPTANCE_ARP
        grid_ruling = ("the state the byte-identity requirement is written against"
                       if grid_arp == ACCEPTANCE_ARP else
                       "the owner's ARP-on ceiling ruling (2.5 ms, ARP-on frames only)")
        print("")
        print("ACCEPTANCE GRID -- %d cells, ceiling %.3f ms on gpu_ms (the device timestamp bracket "
              "of the '%s' encoder), tier D's %d leaf placements, arp %s (%s), backend %s, "
              "granularity %s, channel %s, materials bound, one pass of the set" % (
                  required, args.ceiling, frame_encoder_for(grid_arp),
                  ACCEPTANCE_LEAF_NODES, grid_arp, grid_ruling,
                  ACCEPTANCE_BACKEND, ACCEPTANCE_GRANULARITY, PICTURE_CHANNEL))
        print("  a PASS is the only state that answers the criteria. FAIL is a measured breach; "
              "INVALID means the cell proves nothing and MISSING means the sweep never ran it.")
        for line in acceptance_lines:
            print(line)
        for line in acceptance_budget_lines(records, sizes, args.ceiling):
            print(line)
    print(defect_lines(records))
    print(certification_lines(records, args.ceiling, verdict_contradictions(payload)))
    print(pass_breakdown(records))
    print(card_state_lines(records))
    print("provenance: commit %s%s, %s frame(s) per cell (certify floor %d), card ceiling %d%%, "
          "shadow_state %s" % (
              provenance["commit"] or "UNKNOWN",
              "" if provenance["dirty"] is None else (" dirty" if provenance["dirty"] else " clean"),
              provenance["samples_per_cell_min"], MIN_CERTIFY_SAMPLES,
              MAX_CERTIFY_UTILIZATION_PERCENT, provenance["shadow_state"]))
    if provenance["commit"] is None:
        print("WARNING: this record cannot name the commit it was measured at (%s), so a later reader "
              "has no way to tell whether the numbers predate the code"
              % (provenance["git_error"] or "git answered nothing"), file=sys.stderr)
    channel_text = channel_lines(records)
    if channel_text:
        print(channel_text)
    pair_text = picture_pair_lines(records)
    if pair_text:
        print(pair_text)
    control_text = control_lines(records)
    if control_text:
        print(control_text)
    pngs = [p for r in records for t in r["timings"] for p in t["pngs"]]
    if pngs:
        print("")
        print("%d frame PNGs%s:" % (
            len(pngs),
            "" if info["acceptance_picture"] else " (UNTEXTURED -- none of these is the "
            "tier D acceptance picture)"))
        for p in pngs:
            print("  %s" % p)

    json_path = args.json_path or os.path.join(HERE, "gpu_frame_time_last.json")
    try:
        # The record is validated on its way out, not on the reader's watch: a file whose verdict lanes
        # contradict each other, or that cannot say what it was measured at, is refused here rather than
        # believed later. Nothing is written, so the previous file survives a refusal intact.
        write_record(json_path, payload)
    except ProvenanceError as exc:
        print("gpu_frame_time: REFUSED to write %s: %s" % (json_path.replace("\\", "/"), exc),
              file=sys.stderr)
        return EXIT_INVALID_CELLS
    print("\nmachine readable record: %s" % json_path.replace("\\", "/"))

    code, breach_lines, invalid_lines = run_verdict(verdicts, args.ceiling)
    thin_lines = thin_evidence_lines(verdicts)
    if breach_lines:
        # A thin cell keeps its breach on the line, marked NOT CERTIFIED, so a slow frame is
        # never hidden by the gate; the count says how many of the breaches a reader may quote.
        quotable = sum(1 for line in breach_lines if "NOT CERTIFIED" not in line)
        print("CEILING EXCEEDED (%.3f ms) by %d cell(s), %d of them certified: %s" % (
            args.ceiling, len(breach_lines), quotable, "; ".join(breach_lines)),
            file=sys.stderr)
    if invalid_lines:
        print("%d of %d cells carry a defect and certify nothing: %s" % (
            len(invalid_lines), len(verdicts), "; ".join(invalid_lines)), file=sys.stderr)
    if thin_lines:
        print("%d of %d cells are defect free but NOT CERTIFIED, so their milliseconds may not be "
              "quoted: %s" % (len(thin_lines), len(verdicts), "; ".join(thin_lines)),
              file=sys.stderr)
    if code == EXIT_INVALID_CELLS and not invalid_lines and not thin_lines:
        print("gpu_frame_time: no cell was measured, so nothing can be claimed", file=sys.stderr)
    if code == EXIT_OK:
        print("all %d certified cells are under the %.3f ms ceiling" % (
            len(certified), args.ceiling))
    if args.acceptance:
        acc_code = acceptance_exit(acceptance_payload or {})
        passed = int((acceptance_payload or {}).get("pass_count") or 0)
        if acc_code is None:
            print("ACCEPTANCE: all %d cells PASS under %.3f ms" % (
                passed, args.ceiling))
        else:
            print("ACCEPTANCE: %d of %d cells PASS -- %s" % (
                passed, len((acceptance_payload or {}).get("cells") or {}),
                "at least one certified cell is over the ceiling"
                if acc_code == EXIT_OVER_CEILING else
                "at least one cell is invalid or missing and certifies nothing"), file=sys.stderr)
            for gap in acceptance_gaps:
                print("  gap: %s" % gap, file=sys.stderr)
            if code == EXIT_OK:
                # The swept grid can be entirely clean and still not answer the criteria: the answer
                # is the FOUR cells, and a missing one is not a pass by default.
                code = acc_code
        if code == EXIT_INVALID_CELLS and acc_code == EXIT_INVALID_CELLS:
            print("gpu_frame_time: the acceptance grid is incomplete, so no arm may be quoted as "
                  "under the ceiling from this run", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
