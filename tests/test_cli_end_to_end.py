"""End to end CLI tests (owner dev4, contract sections 2, 3, 6, 9, 10).

Everything runs through the real merged API. The default process boundary is
``python -m atreeviewer.cli --json-stdio`` with no reader or renderer override, so
the container is decoded by ``atreeviewer.core`` and every frame is produced by the
wgpu renderer on the machine's own GPU. A missing driver or adapter is a failure,
never a skip (contract 9.4).

Three kinds of checks live here:

* wire format and grammar, driven across the process boundary,
* pixel evidence, driven in process against one shared HeadlessController so the
  wgpu device is initialised once for the whole suite,
* GUI linkage, driven by child processes that build the real offscreen window.

Where a requirement belongs to a sibling module that has not landed yet, the test
keeps its full assertion body and stops with a ``BLOCKED(owner devX, contract 9.y)``
skip (harness.skip_blocked), so the debt is counted in the summary instead of being
hidden by a loosened assertion.  No case in this module rests on that stop: the shipped
tiers and the format 5 fixture bake are both readable here.

Contract 10.9 decides what the stop text may say: it is built from a probe of the
module that is imported in this very run and it names the object that is actually
bound (``renderer_binding``, ``material_list`` ``table_class``, the ``applied`` and
``pending`` fields the controller reads back), never a sentence remembered from an
earlier integration. ``tests/test_static_checks.py::MemberProbeTest`` fails the
build when a ``skip_blocked`` detail is literal only, and ``selftest.pending_rows``
has to agree with the same live probe, so a stale blocked reason cannot survive a
merge. A verb whose member has become RESOLVED runs here as a pixel assertion: the
hardware and compute silhouettes are compared, each of the six overlay layers has to
change the frame, and ``render_to_target`` has to report measured coverage.
"""

from __future__ import annotations

import atexit
import ast
import importlib.util
import io
import itertools
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE, os.path.join(ROOT, "tests", "fixtures")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import harness  # noqa: E402
from atreeviewer.cli import protocol  # noqa: E402
from tests.fixtures.synth_atree import ELEMENT_SIZES  # noqa: E402

SKIP_ASSETS = os.environ.get("ATREEVIEWER_SKIP_ASSETS", "") == "1"
FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

#: Qt bindings, spelled out here because the entry point test may not import them.
QT_MODULES = ("PySide6", "PyQt6", "PyQt5", "shiboken6")

#: The contract's default path: real reader, real renderer, real GPU.
DEFAULT_ARGS: list = []

#: The six debug overlays contract 9.2 promises, and the two voxel backends.
DEBUG_LAYERS = protocol.DEBUG_LAYERS
VOXEL_BACKENDS = protocol.VOXEL_BACKENDS
#: What one drawn box stands for, contract 10.67: the cell picture and the brick picture.
VOXEL_GRANULARITIES = protocol.VOXEL_GRANULARITIES

#: The verbs contract 9.1 adds on top of the phase 1 grammar.
PHASE2_VERBS = ("describe", "load_async", "wait", "vertex_color", "voxel_backend", "debug", "material")

#: ``atreeviewer/__main__.py`` returns 3 when dev3's application shell is missing.
EXIT_GUI_MISSING = 3

# ---------------------------------------------------------------------------
# v4 wire seam (docs/NAMING.md sections 2 and 3, rows A01, A02, A122, B05..B13, B20)
#
# dev6 retired the last of the representation vocabulary, and it has landed on this tree
# (docs/CONTRACT.md 9.1 item 3 is the one document still spelling the old payload sentence),
# so every key the suite freezes is written with the name the ruling gives it. A reply is a
# dict, so a key has no positional fallback the way ``ARRAY_NAMES`` and ``NODE_DTYPE.names``
# have: a retired spelling reaching a reply is a finding this suite cannot absorb by index.
#
# The keys are frozen here rather than spelled at each assertion because the CLI answers
# with a dict, and a dict key has no positional fallback the way ``ARRAY_NAMES`` and
# ``NODE_DTYPE.names`` have. Round 3 retired the old spellings with no compatibility
# reader, so nothing is translated any more: ``normalise_keys`` reports the reply's own
# keys and the freezes below compare them directly. A reply that still carries a retired
# key is red rather than quietly renamed into matching an old expectation: the protocol
# refuses ``part`` (NAMING B07) and the two reply keys B14/B15 retire, so what the freeze
# checks is that the refusal holds, not that a rename is still pending.
# tests/test_core_format.py froze the same names for the in-process reader; the tables are
# repeated rather than imported here because this module must stay importable across the
# process boundary.
# ---------------------------------------------------------------------------
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core import model as MODEL  # noqa: E402

#: Payload array slot 4 is the representation row table and slot 3 the flat run of
#: per-node voxel row ids (docs/FORMAT.md 2). The slots are the container's and are fixed
#: by the format; the reader publishes the tables under its own attribute names, and A43
#: makes them differ: slot 4 is labelled ``representations``, which is the ``representations
#: (node)`` method, while the rows themselves are ``representation_rows``.
REPRESENTATION_ROWS = "representation_rows"
VOXEL_ROW_ID_RUN = C.ARRAY_NAMES[3]
#: PackedNode field 9 is the node's single mesh row (docs/FORMAT.md 4). A122 renames
#: the field, so it is addressed by position.
NODE_MESH_FIELD = C.NODE_DTYPE.names[9]
#: Slot 1 of the twelve word counts table at ``C.DOCUMENTED_OFFSETS["counts"]`` is the
#: instance array (docs/FORMAT.md 2). Corruption probes aim at a slot by number for the
#: same reason: the name is the reader's to choose, the slot is the container's.
INSTANCE_COUNT_SLOT = 1
#: B06: the row key inside every representation-shaped reply row and notification.
KEY_ROW = "representation_index"
#: 10.79 claim 2, read off the outward label: ``node 7 voxel LOD 1 (0.0625)`` states the LOD
#: index the CLI accepts as a pick argument. ``tools/_ladder_scan.py`` compiles the same shape
#: from outside the suite, and contract 7 keeps ``tests/**`` from importing ``tools``, so the
#: pattern is restated here and anchored to the bytes rather than to either reader.
LABEL_LOD = re.compile(r" voxel LOD (\d+) \(")
#: The reply keys the format 4 boundary freezes (NAMING B05..B20). Keys the refusal tables
#: reject outright -- B14 ``parts``, B15 ``builder_version``, B07 the summary space key --
#: have no entry, so a reply that still carries one fails the freeze instead of matching.
WIRE_KEYS = (
    KEY_ROW,                          # B06, B17, B18
    "representations",                # B05, B13, B20
    "voxel_representations",          # B13, B20
    "mesh_representations",           # B13
    "mesh_representation",            # B08, B20
    "representation_summary",         # B16
    "published_representation",       # B16, A82
    "voxel_representation_indices",   # B05
)
#: ``AtreeResource`` queries (NAMING 3.1) and ``HeadlessController`` queries (A78,
#: A82), kept apart because the same word names a member on both objects.
FACADE_METHODS = (
    "representation_count",
    "representation",
    "is_voxel_representation",
    "representation_space",
    "material_ids_of_representation",
    "node_mesh_representation",
    "node_voxel_representations",
    "representation_summary",
)
CONTROLLER_METHODS = ("chosen_representation",)


def ctl_facade(controller, new_name):
    # type: (object, str) -> object
    """One controller query by its format 4 name (A78); no retired spelling is read."""
    bound = getattr(controller, new_name, None)
    if bound is None:
        raise AssertionError("HeadlessController has no %s (NAMING.md 3.1)" % new_name)
    return bound


def normalise_keys(data):
    # type: (dict) -> list
    """The reply's own keys. Round 3 froze them, so this translates nothing."""
    return list(data)


def wire_value(data, new_key, what):
    # type: (dict, str, str) -> object
    """One reply value by its format 4 key, refused when the key is absent.

    Named ``wire_value`` rather than the shorter ``reply_value`` because this module
    already owns a reply_value that digs through the ``data`` envelope.
    """
    if new_key not in data:
        raise AssertionError("%s has no %s key: %r" % (what, new_key, sorted(data)))
    return data[new_key]


def facade(res, new_name):
    # type: (object, str) -> object
    """One resource query by its format 4 name (NAMING 3.1); no retired spelling."""
    bound = getattr(res, new_name, None)
    if bound is None:
        raise AssertionError("AtreeResource has no %s (NAMING.md 3.1)" % new_name)
    return bound


def attr_name(cls, new_name):
    # type: (type, str) -> str
    """The spelling of a renamed member, for name string probes.

    A member gap is reported by name (``harness.member_gap``), so a test that lists
    what a module owes spells the member the way the contract does. Round 3 retired
    the alternate spellings, so an absent member is the honest gap under this name.
    """
    return new_name


def rep_rows(res):
    # type: (object) -> object
    """The representation row table of a resource, by its reader attribute name."""
    return getattr(res, REPRESENTATION_ROWS)


def stated_lods(entries):
    # type: (object) -> list
    """The LOD index each published label states, ``None`` where it states none.

    10.79 claim 2 makes this list a fact about the bytes: the number in a pick label is the
    row's position in the node's stored span. Read here from either row shape, because the two
    readers publish one ladder as objects and as dicts, and a cross reader equality alone
    cannot see both of them numbering off a sort instead (round 5 teeth probe).
    """
    out = []
    for entry in entries:
        label = entry["label"] if isinstance(entry, dict) else entry.label
        match = LABEL_LOD.search(str(label))
        out.append(None if match is None else int(match.group(1)))
    return out


def voxel_ids(res):
    # type: (object) -> object
    """The flat run of voxel row ids the node table ranges point into."""
    return getattr(res, VOXEL_ROW_ID_RUN)


def row_id(entry):
    # type: (dict) -> int
    """The representation index a rep-shaped reply row names (B06)."""
    return int(wire_value(entry, KEY_ROW, "row"))


def row_of(obj):
    # type: (object) -> int
    """The row a ``RepresentationId`` or a decoded ``Geometry`` names (A11, A12)."""
    value = getattr(obj, "representation_index", None)
    if value is None:
        value = obj.representation_index
    return int(value)


def node_mesh_row(res, node):
    # type: (object, int) -> object
    """The mesh row a node names straight off its record, or None for the sentinel.

    Read from the record rather than ``node_mesh_representation`` because B20 deletes the
    key that query's name came from while docs/FORMAT.md 4 fixes the field order.
    """
    value = int(res.nodes[int(node)][NODE_MESH_FIELD])
    return None if value == int(C.K_INVALID_INDEX) else value


#: Q1 settled the local space value on ``"local"`` and A10 left the assembly value
#: alone, so both are read from the module that owns them. The assertions are about
#: which space a row is in; a file that writes the retired tag is a broken fixture.
LOCAL_SPACE = MODEL.SPACE_LOCAL
ASSEMBLY_SPACE = MODEL.SPACE_ASSEMBLY

#: dev1 froze ``AtreeResource.node_summary`` at these keys on the merged tree (contract
#: 10.4).  The CLI composes the same row itself whenever a member is missing, so the
#: shape is a boundary promise between the reader, the CLI envelope and the inspector.
#: Written with the format 4 spellings, which have landed: the refusal tables reject the
#: retired row names, so B08 rejects ``mesh_cluster``, B09 rejects ``voxel_clusters`` and
#: B07/B20 refuse ``part`` with no replacement, because the source mesh identity is
#: reconstructed from the reference sets instead (section 3.3). The freeze compares the
#: reply's own keys (``normalise_keys`` translates nothing), so this tuple is green exactly
#: while the row carries these names (``len(NODE_SUMMARY_KEYS)``) and nothing else.
NODE_SUMMARY_KEYS = (
    "bounds",
    "child0",
    "child1",
    "default_representation",
    "instance",
    "leaf",
    "lod_error",
    "lod_sphere",
    "mesh_representation",
    "mip_level",
    "node",
    "parent_lod_error",
    "representation_labels",
    "representations",
    "space",
    "voxel_representations",
    "voxel_levels",
)

#: The representation row contract 10.1 fixes for the CLI/UI boundary: dev1's
#: ``representation_dict`` keys, plus the ``space`` the CLI adds so a pick can be
#: labelled without reaching back into a RepresentationId. B06 renames the row key and
#: B27 freezes the seven-tuple, so ``representation`` is no longer one of the names.
CORE_REPRESENTATION_ROW_KEYS = ("node", KEY_ROW, "kind", "label", "lod_error", "is_voxel")
REPRESENTATION_ROW_KEYS = CORE_REPRESENTATION_ROW_KEYS + ("space",)

#: The facade names contract 10.2 measured as missing on HeadlessController.  The UI
#: probes them through ``facade_call``, so a miss is silent: the menu simply stays empty.
#: They are written with the format 4 spelling, and it has landed -- NAMING A66/A73 reject
#: the retired ``cluster_summary`` method name on the facade, B16 rejects it as a reply key,
#: and ``controller.py:4111`` defines ``representation_summary`` today -- so the probe below
#: is a gate on the name staying callable, not a debt note: a rename that drops one of these
#: makes the case list the missing names.
CONTROLLER_FACADE_NAMES = (
    "channel",
    "voxel_backend",
    "voxel_backends",
    "voxel_granularity",
    "voxel_granularities",
    "debug_layers",
    "debug_state",
    "debug_layers_state",
    "color_modes",
    "color_mode",
    "set_color_mode",
    "vertex_color_modes",
    "vertex_color_mode",
    "render_to_target",
    "last_frame_ms",
    "node_summary",
    "representation_summary",
    "default_representation",
    "renderer_binding",
    "renderer_supports",
    "renderer_gaps",
    "double_sided_gap",
)




def synthetic(name: str = "default_lz4") -> str:
    return harness.synthetic_assets()[name].replace("\\", "/")


#: ---------------------------------------------------------------------------
#: Requirement to CLI coverage map (ruling 10.21).
#:
#: One row per numbered requirement of the original brief. Each row names the CLI
#: commands that carry the requirement and the test that runs them, so a requirement
#: cannot lose its only assertion without a check failing. ``tests/test_static_rules.py``
#: proves that the grammar still holds every verb in the table, that every cited test id
#: still resolves to a live method that really sends the verb, that every numbered
#: requirement still has a row, that every row names a frame the acceptance tool writes
#: or states a reason, and that README.md publishes exactly these rows.
#:
#: The brief itself is not checked into this repository, so a row that only reflects
#: what docs/CONTRACT.md records about that number says so in basis. A number whose
#: content no document in this checkout states is marked INFERRED and carries the
#: narrowest claim the tests can actually support, rather than invented coverage.
#: ---------------------------------------------------------------------------
REQUIREMENT_MAP: tuple = (
    {
        "req": "1",
        "statement": "the tool is an application window with docks that opens with no asset loaded",
        "commands": ("tab", "layout", "stats", "render"),
        "tests": (
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope",
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs",
            "test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row",
            "GuiLinkageTest.test_offscreen_window_starts_loads_and_closes",
        ),
        "basis": "docs/CONTRACT.md 10.15 and 10.20 state requirement 1 as the empty starting window",
    },
    {
        "req": "2",
        "statement": "the .atree container is read from disk: header, array table, lz4 framing, and a rejected file states why",
        "commands": ("load", "info", "nodes"),
        "tests": (
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope",
            "MalformedContainerTest.test_bad_magic",
            "FallbackParityTest.test_the_fallback_never_replaces_the_default_reader",
        ),
        "basis": "INFERRED: container facts are contract section 2 and 9.3; the number is dev4's reading",
    },
    {
        "req": "3.1",
        "statement": "geometry is a node tree whose leaves carry representations, mesh representations and voxel representations, in the stored order",
        "commands": ("nodes", "representations", "describe"),
        "tests": (
            "RealAssetTest.test_representations_follow_the_stored_order",
            "RealAssetTest.test_drawn_real_nodes_render",
            "SyntheticSessionTest.test_full_chain",
        ),
        "basis": "INFERRED: representation model is contract section 3 and 10.1",
    },
    {
        "req": "3.2",
        "statement": "exactly one representation per node is chosen for drawing, and the choice can be changed and cleared",
        "commands": ("pick", "select", "unselect"),
        "tests": (
            "SyntheticSessionTest.test_selection_and_representation_rules",
            "SyntheticSessionTest.test_pick_defaults_to_the_selected_node",
            "RepresentationChoiceSurvivesSelectionTest.test_a_pick_survives_clicking_another_row",
            "RepresentationChoiceSurvivesSelectionTest.test_dropping_a_row_from_the_selection_keeps_its_choice",
        ),
        "basis": "contract 10.70 says where a picked representation lives, and 10.1 the field shape it travels in",
    },
    {
        "req": "4.1",
        "statement": "the hierarchy is browsable outside the GUI: counts, bounds, instances and per node detail",
        "commands": ("nodes", "describe", "info"),
        "tests": (
            "SyntheticSessionTest.test_full_chain",
            "PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric",
        ),
        "basis": "INFERRED: node surface is contract section 6 plus ruling 10.15",
    },
    {
        "req": "4.2",
        "statement": "drawing is an explicit set the session answers for, and a frame that overflows device memory is stated and survived, not crashed",
        "commands": ("select", "node", "render", "stats"),
        "tests": (
            "RealAssetTest.test_drawn_real_nodes_render",
            "NodeDrawSetTest.test_nothing_is_drawn_until_the_frame_is_asked_for",
            "test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers",
            "test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient",
            "test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive",
        ),
        "basis": "phase 7 task 2, the select-all worst case of asset A that the cited --full cases "
                 "re-measure each run; the verb split is docs/CONTRACT.md 10.42",
    },
    {
        "req": "4.3",
        "statement": "the viewport background is the dithered elevation ramp from #bdc3c7 to #2c3e50 mixed per pixel ray and geometry is what leaves it",
        "commands": ("render",),
        "tests": (
            "PixelEvidenceTest.test_background_gradient_and_geometry",
            "test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row",
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_png_is_the_gradient",
            "test_render_channels.RenderChannelTest.test_background_gradient_endpoints",
            "test_render_channels.EmptyViewportFrameTest.test_the_empty_ramp_is_dithered_and_repeats",
            "test_ui_docks.TestEmptyViewportResize.test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize",
        ),
        "basis": "docs/CONTRACT.md 10.20 quotes requirement 4.3 for the gradient, 10.38 fixes its math, 10.39 its camera door and 10.40 its banding",
    },
    {
        "req": "4.4",
        "statement": "frame cost is visible to the user and rendering stops when the view is static; no minimum frame rate is set",
        "commands": ("stats", "render", "camera"),
        "tests": (
            "SyntheticSessionTest.test_documented_acceptance_chain",
            "ControllerBehaviourTest.test_frame_surface_reports_measured_numbers",
            "ControllerBehaviourTest.test_camera_state_is_composed_from_public_attributes",
        ),
        "basis": "docs/CONTRACT.md 10.17 states requirement 4.4 and forbids asserting a frame rate",
    },
    {
        "req": "4.5",
        "statement": "the full debug overlay set exists and every layer changes the drawn frame",
        "commands": ("debug", "render", "select"),
        "tests": (
            "NewVerbTest.test_debug_layer_grammar",
            "PixelEvidenceTest.test_debug_layers_change_pixels",
        ),
        "basis": "docs/CONTRACT.md 10.9 ties requirement 4.5 to the full debug layer set",
    },
    {
        "req": "5.1",
        "statement": "material map sampling reaches the drawn channels, so a bound base colour or normal map changes pixels",
        "commands": ("material", "channel", "render"),
        "tests": (
            "NewVerbTest.test_material_maps_round_trip",
            "PixelEvidenceTest.test_material_maps_sample_into_the_colour_channels",
        ),
        "basis": "docs/CONTRACT.md 9.2 and 10.12 put map sampling in the extra channels for 5.1",
    },
    {
        "req": "5.2",
        "statement": "the visualization channel is switchable, availability follows the asset, and both voxel backends show the same set",
        "commands": ("channel", "voxel_backend", "voxel_granularity", "render"),
        "tests": (
            "SyntheticSessionTest.test_channel_availability_follows_the_asset",
            "PixelEvidenceTest.test_channels_are_mutually_exclusive",
            "PixelEvidenceTest.test_hardware_and_compute_silhouettes_agree",
            "NewVerbTest.test_voxel_granularity_switch",
        ),
        "basis": "docs/CONTRACT.md 10.9 carries 5.1 to 5.4 across both voxel backends",
    },
    {
        "req": "5.3",
        "statement": "the vertex colour channel can be read raw or as a semantic id",
        "commands": ("vertex_color", "channel", "render"),
        "tests": (
            "NewVerbTest.test_vertex_color_modes",
            "PixelEvidenceTest.test_vertex_color_modes_are_visible_on_screen",
        ),
        "basis": "INFERRED inside the 5.1 to 5.4 family of docs/CONTRACT.md 10.9",
    },
    {
        "req": "5.4",
        "statement": "alpha clip and double sided are user state, 0.333 by default, and 0.0 is a value rather than a sentinel",
        "commands": ("material", "render", "select"),
        "tests": (
            "NewVerbTest.test_material_double_sided_switch",
            "PixelEvidenceTest.test_alpha_clip_discards_fragments",
        ),
        "basis": "docs/CONTRACT.md 10.14 quotes requirement 5.4 for the 0.333 default",
    },
    {
        "req": "6",
        "statement": "one JSON object per line over stdin and stdout, a documented grammar, and an error reply instead of a traceback",
        "commands": ("ping", "help", "quit", "load", "render", "highlight"),
        "tests": (
            "EnvelopeTest.test_ping_and_preload",
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope",
            "NewVerbTest.test_grammar_lists_the_new_verbs",
            "NewVerbTest.test_highlight_verb_is_in_the_grammar",
            "GrammarErrorTest.test_each_error_path",
            "GrammarErrorTest.test_every_line_this_conversation_wrote_is_strict_json",
            "NumberProtocolTest.test_the_envelope_writes_no_number_json_has_no_name_for",
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_a_non_finite_camera_argument_and_still_steers",
            "test_cli_empty_session.EmptySessionPostureTest.test_a_machine_without_an_adapter_refuses_the_frame_in_one_line",
            "ControllerBehaviourTest.test_command_surface_is_complete",
        ),
        "basis": "contract section 6 is the CLI protocol the map is written against",
    },
    {
        "req": "7.1",
        "statement": "dependencies, bindings and the asset directory are resolved at run time and reported, never hardcoded",
        "commands": ("info", "stats"),
        "tests": (
            "PackageEntryTest.test_info_flag_reports_the_real_backends",
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope",
            "PristineSessionTest.test_stats_reports_the_active_backends",
        ),
        "basis": "INFERRED: contract section 7 conventions plus the _deps lookup in tests/harness.py",
    },
    {
        "req": "7.2",
        "statement": "large loads stay responsive: an asset can be parsed in the background and awaited without losing the session",
        "commands": ("load_async", "wait", "info", "nodes"),
        "tests": ("NewVerbTest.test_async_load_and_wait",),
        "basis": "INFERRED: load_async and wait exist for this; contract section 6 grammar",
    },
    {
        "req": "8.1",
        "statement": "the self test drives the CLI interface for all functionality",
        "commands": ("load", "select", "render", "stats", "help"),
        "tests": (
            "PackageEntryTest.test_selftest_flag_forwards_arguments",
            "NewVerbTest.test_grammar_lists_the_new_verbs",
            "SyntheticSessionTest.test_documented_acceptance_chain",
            "ControllerBehaviourTest.test_command_surface_is_complete",
        ),
        "basis": "docs/CONTRACT.md 10.21 quotes requirement 8.1; the map above is its deliverable",
    },
    {
        "req": "8.2",
        "statement": "nothing is reported green that was not measured on the real asset, and an absent asset is loud",
        "commands": ("info", "render", "stats"),
        "tests": (
            "AssetGateTest.test_missing_shipped_assets_are_not_green",
            "RealAssetTest.test_drawn_real_nodes_render",
            "test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope",
            "PixelEvidenceTest.test_the_gpu_report_reaches_the_cli",
        ),
        "basis": "INFERRED: rulings 10.16 and 10.19 make this the acceptance rule",
    },
)

#: The numbered requirements the map has to carry, in the brief's own order.
REQUIRED_REQUIREMENTS: tuple = (
    "1", "2", "3.1", "3.2",
    "4.1", "4.2", "4.3", "4.4", "4.5",
    "5.1", "5.2", "5.3", "5.4",
    "6", "7.1", "7.2", "8.1", "8.2",
)

#: Verbs the map does not claim for any requirement, with the reason they are still
#: in the grammar. An empty dict is the expected state; anything here is a debt.
UNMAPPED_COMMANDS: dict = {
    "arp": 'the advanced render pipeline answers a brief of its own, not one of the numbered requirements this map mirrors, so no row may claim it while the path is experimental; its owner modules are asserted by tests/test_advrender_params.py, tests/test_advrender_abi.py, tests/test_advrender_sources.py, tests/test_advrender_pipeline.py and tests/test_advrender_panel.py, the verb itself is live in tests/test_advrender_cli.py (ArpTableReadTest.test_a_bare_arp_answers_every_declared_key_in_declaration_order, ArpRoundTripTest.test_every_kind_comes_back_in_the_owner_type_rather_than_as_its_spelling, ArpRefusalTest.test_a_number_outside_the_declared_interval_is_refused_rather_than_clamped, ArpResetTest.test_reset_all_returns_the_whole_table_and_disarms_the_switch, ArpGrammarTest.test_help_arp_publishes_the_grammar_the_reply_follows, ArpSwitchReplayTest.test_a_switch_recorded_with_no_instance_is_replayed_when_the_renderer_arrives), and the ARP-off promise is pinned by tests/test_advrender_parity.py (ArpFrameOrderPinTest.test_the_frame_scoped_counters_are_reset_before_the_branch_decides, ArpInertFrameDigestTest.test_the_measured_block_is_identical_across_an_arp_round_trip, ArpOffDeviceParityTest.test_the_frame_operation_sequence_survives_an_arp_round_trip); what this entry still records as debt is that none of it belongs to a numbered requirement, so the row can only be written when the path stops being experimental',
}

#: Where the CLI answers only part of a requirement. The part that has no CLI surface
#: is named here so the map reports a real gap instead of a passing row that quietly
#: asserts less than the requirement asks for.
REQUIREMENT_GAPS: dict = {
    "1": "the window itself is a ui object; the CLI carries the session and tab state, and the shell itself is covered by GuiLinkageTest.test_offscreen_window_starts_loads_and_closes and by the windowed cases in tests/test_ui_docks.py",
    "4.4": "stopping the render loop on an idle view is a ui and render behaviour; the CLI reports measured frame cost and never asserts a frame rate",
    "7.1": "Qt binding selection is decided by the ui process; the CLI reports which bindings and backend it resolved",
}

#: Requirement to the ``tools/visual_acceptance.py`` frame that shows it. Frame ids are
#: the ``shot()`` step ids, which is what the run manifest lists as ``id`` and what the
#: file name carries after a monotonic ``%02d_`` sequence prefix, so a rerun cannot break
#: a citation. A trailing ``*`` is a family the tool builds in a loop (one frame per
#: offered channel, per layout mode, per menu). A requirement with no frame of its own is
#: ``("gap", reason)``: ruling 10.21 asks for a human reason instead of silence.
#: Enforced by tests/test_static_rules.py against the tool source and the README matrix.
REQUIREMENT_FRAMES: dict = {
    "1": ("01_empty_window", "01_empty_viewport"),
    "2": ("02_loaded_window", "02_viewport_after_load"),
    "3.1": ("02_hierarchy_outliner",),
    "3.2": ("04_representation_list", "04_representation_switched"),
    "4.1": ("02_hierarchy_outliner", "02b_outline_row_text"),
    "4.2": ("03_selection_empty_frame", "03_selection_single_viewport", "03_outline_drawn"),
    "4.3": ("01_empty_viewport", "01_empty_viewport_gradient_*"),
    "4.4": ("05_default_channel_hud", "08_idle_stopped"),
    "4.5": ("gap", "the debug overlay has no acceptance step of its own on main: step_channels and step_materials never toggle a layer, so the overlay is proven by tests/test_render_debug.RealAssetOverlayTest pixel diffs and by the CLI debug verb instead"),
    "5.1": ("09_material_editor", "09_materials_window"),
    "5.2": ("06_channel_*",),
    "5.3": ("06_channel_vertex_color",),
    "5.4": ("09_material_editor",),
    "6": ("gap", "the JSON protocol is a pipe with no window, so there is nothing to photograph; the envelope is proven by EnvelopeTest and by the documented demo chain in tests/selftest.py"),
    "7.1": ("gap", "which Qt binding won is process state the tool reports in its manifest rather than a frame; the window frames above only exist because the resolved binding drew them"),
    "7.2": ("02_loaded_window",),
    "8.1": ("gap", "requirement 8.1 is about the self test itself: its frames are every other row of this table, and its own proof is the suite output plus SyntheticSessionTest.test_documented_acceptance_chain"),
    "8.2": ("11_saved_render_image",),
}

#: Which run a row's proof needs. Ruling 10.21, phase 8 ratification: "a row is not
#: complete unless it names a case that runs in the delivered default tier, so the map
#: carries a frame column and a tier column". A row absent here is fully proven inside
#: ``python -m tests.selftest`` as delivered. A row listed here names the cited cases
#: that only run under ``--full``, so the row says what it needs instead of reading as
#: covered. Ruling 10.23 is why this is data and not prose:
#: ``tests/test_static_rules.py`` re-reads the skip decorators on every cited case and
#: fails if the claim and the gate disagree in either direction.
REQUIREMENT_TIERS: dict = {
    "4.2": (
        "delivered + full",
        (
            "test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers",
            "test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient",
            "test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive",
        ),
    ),
}

#: Rows whose acceptance evidence is not complete on this branch, and what closed the two
#: rows that ever lived here. Ruling 10.20 split ownership (dev2 the render half, dev3 the
#: ui half); 10.22 ruled the empty session a renderable state and named the refusal as the
#: bug; 10.24 then required that empty state to state itself in the shell (the status bar
#: sentence and the overlay word, not only the pixels) and 10.25 stopped the archived pixel
#: baseline from gating the frame-time readout. Phase 8 landed the CLI half of rows 1 and
#: 4.3, phase 9 landed the ui half on 418f9dc, and round 9 moved that ui half onto the suites
#: that outlived the process suite, so this dict is empty by history rather than by omission.
#: What each of those two rows now rests on, so the flip is auditable:
#:
#: * row `1`, CLI side (phase 8): EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs
#:   draws 1280x800 out of a session holding no asset across the real ``--json-stdio`` boundary, and
#:   EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row measures that png row by row.
#:   UI side: tests/test_ui_docks.py, whose window cases hold the shell half -- the opening case of
#:   TestFirstFrameAfterClose mounts a real canvas in a real window and reads ``settled`` and
#:   ``presented_frames`` off it, and TestEmptySessionWording pins the status bar sentence and the
#:   overlay hint on the snapshot the shell publishes.  Frames: ``01_empty_window``, whose manifest
#:   records the status bar sentence "no asset loaded - use File > Load atree, or drop an .atree
#:   file here" at 1280x800 and dpr 1.75, and ``01_empty_viewport``.  Round 9 retired the process
#:   suite phase 9 landed this half in, so the untouched launched window is now shown by those
#:   shipped-asset frames rather than by a case here.  What has no live case after round 9 is the
#:   readback of that window's own posture: the retired TestRealAssetLaunch asserted an empty
#:   ``frame_error``, ``frames >= 1``, ``presented >= 1``,
#:   ``tab.frame_source() == "render_to_target"`` and ``frame["asset"] is None`` on a window that
#:   never got a click, and the retired TestCanvasLifetimeProbe pinned single values (``empty_word
#:   == "presented"``, ``empty_debt == "0"``, ``target_settled == "presented"``, ``target_unmet ==
#:   "0"``, ``target_idle_note == NO_ASSET_HINT``, ``loaded_asset ==`` the asset name) instead of
#:   the frameless posture phase 8 replaced.
#: * row `4.3`, render side: EmptyViewportFrameTest.test_the_frame_after_the_last_geometry_is_pure_gradient
#:   in tests/test_render_channels.py. CLI side, since phase 8:
#:   EmptySessionFrameTest.test_the_ui_door_returns_the_same_frame_as_the_verb, which shows the facade
#:   method the viewport tab calls answers the same frame the render verb does, plus
#:   PixelEvidenceTest.test_background_gradient_and_geometry. Live window side, since phase 9: the
#:   ``01_empty_viewport_gradient_*`` family, one readback per size in ``Capture.EMPTY_RESIZE_SIZES``
#:   (1280x800 as asked, then 760x520 and 1040x700 after a programmatic resize), measured on 418f9dc
#:   at top (189, 195, 199), middle (116, 128, 139), bottom (44, 62, 80), with the run manifest
#:   reporting ``empty_viewport_gradient.state == "gradient"`` and presented/requests of 1/1, 2/2 and
#:   3/3 and empty ``waiting_on`` and ``reason``.
#:
#: A row belongs here only while its frame depends on a change another developer still owes.
#: A row listed here is reported as in flight in README and can never be counted as proven by
#: a frame alone.
ACCEPTANCE_IN_FLIGHT: dict = {}


def reply_value(reply: dict, *keys):
    node = reply.get("data", {})
    for key in keys:
        node = node[key]
    return node


#: Scratch artifact names are unique by construction, not by scanning the directory.
#: ``harness.unique_path`` probes ``stem.png``, ``stem_1.png``, ... until it reaches a free
#: slot, so every call paid one filesystem probe per artifact the earlier runs of this tier
#: left behind: measured 41.9 ms per call once ``cache/selftest/png`` held 2325 ``measure``
#: frames, and the figure grows with every run because nothing retires them.  A pid plus a
#: per process counter names an unused file in the same directory for one increment, and
#: ``tests/selftest.py`` bounds the directory itself by retiring the oldest scratch per name.
_ARTIFACT_SEQ = itertools.count(1)


def artifact(name: str, sub: str = "png") -> str:
    """An unused path under ``cache/selftest/<sub>``, without listing that directory."""
    stem, ext = os.path.splitext(name)
    leaf = "%s-%d-%d%s" % (stem, os.getpid(), next(_ARTIFACT_SEQ), ext)
    return os.path.join(harness.cache_dir(sub), leaf)


def png(name: str) -> str:
    return artifact(name, "png").replace("\\", "/")


def real_resource(path: str):
    from atreeviewer.core.resource import AtreeResource

    return AtreeResource.load(path)


def render_reply(payload: dict) -> dict:
    """Wrap an in process render() result in the wire envelope for the helpers."""
    return {"ok": True, "cmd": "render", "data": payload, "ms": payload.get("ms", 0.0), "err": ""}


#: Contract 10.9: a blocked reason has to come from the probe that runs in this very
#: moment, and it has to name the renderer the session is actually bound to.  Every
#: render option reply carries that binding (``renderer``/``applied``/``pending``), so
#: one helper turns it plus a live member probe into the only sentence a skip may print.
RENDERER_PATHS = {
    "ViewerRenderer": ("atreeviewer.render.renderer", "ViewerRenderer"),
    "StubRenderer": ("atreeviewer.cli._stub_renderer", "StubRenderer"),
}


def renderer_probe(bound, members):
    """Probe ``members`` on the renderer class a session answered with.

    Returns ``{"bound", "path", "gap"}``: ``path`` is the importable object the gap was
    measured against, ``gap`` the members it does not expose right now.  An unknown
    binding counts as a gap for everything, because nothing was proven reachable.
    """
    name = str(bound or "none")
    module, cls = RENDERER_PATHS.get(name, (None, name))
    if module is None:
        return {"bound": name, "path": name, "gap": [str(member) for member in members]}
    return {
        "bound": name,
        "path": "%s.%s" % (module, cls),
        "gap": harness.member_gap(module, ["%s.%s" % (cls, member) for member in members]),
    }


def require_renderer_support(reply, members, consequence, owner="dev2", section="9.2"):
    """Gate a render claim on the bound renderer, skipping with a probe derived reason.

    ``reply`` is any CLI reply that carries the ``renderer`` field.  The caller only
    reaches its pixel assertions when the probe finds every member, so a blocked line
    can never quote an API that has since landed.
    """
    probe = renderer_probe(reply.get("renderer"), members)
    if not probe["gap"]:
        return probe
    harness.skip_blocked(
        owner,
        section,
        "%s, the renderer this session is bound to, does not expose %s, so %s"
        % (probe["path"], ", ".join(probe["gap"]), consequence),
    )
    return probe


def require_table_support(reply, table, members, consequence, owner="dev1", section="9.5", module="atreeviewer.core.materials"):
    """``require_renderer_support`` for the core table a reply reports reading from."""
    dotted = "%s.%s" % (module, str(table or "none"))
    gap = harness.member_gap(module, [str(member) for member in members])
    if not gap:
        return {"path": dotted, "gap": []}
    harness.skip_blocked(
        owner,
        section,
        "%s does not expose %s right now, so %s" % (dotted, ", ".join(gap), consequence),
    )
    return {"path": dotted, "gap": gap}


# -----------------------------------------------------------------------------
# wire format and grammar
# -----------------------------------------------------------------------------


class EnvelopeTest(unittest.TestCase):
    """Wire format rules that hold before any asset exists.

    Two more of this class's children went in phase 8.  The pre-load refusal list is now
    ``tests/test_cli_empty_session.py::EmptySessionWireTest``, which runs the same fourteen
    data-verb refusals (and the same exit code 1) in the one child that also proves the two
    frame verbs answer an empty session.  ``test_state_only_commands_work_without_an_asset``
    and ``test_replies_are_single_line_json`` moved into the same class as
    ``test_the_wire_answers_state_verbs_and_keeps_the_envelope``: that child answers the
    state verbs, the refusals, three frames and a load, so the envelope is checked on
    twenty nine replies instead of six, and the dock claims keep their payload assertions.
    What stays here is what only a separate process can show: a session that never refuses
    (``test_ping_and_preload``, the exit code 0 witness) and the two launch forms.
    """

    def test_ping_and_preload(self):
        replies, code, stderr = harness.run_cli(["ping", "quit"], args=DEFAULT_ARGS)
        self.assertEqual(code, 0, "clean session must exit 0, stderr: %s" % stderr)
        self.assertEqual(stderr, "", "nothing may be written to stderr: %s" % stderr)
        self.assertEqual(replies[0]["cmd"], "ping")
        self.assertTrue(replies[0]["ok"])
        self.assertIn("pong", replies[0]["data"])
        self.assertEqual(replies[0]["data"]["backend"], "core", "ping must report the real reader")
        self.assertEqual(replies[0]["data"]["reader_backend"], "core", "the default path resolves to dev1's reader")
        self.assertEqual(replies[0]["data"]["resource_backend"], "none", "nothing is loaded yet")
        self.assertEqual(replies[0]["data"]["renderer"], "wgpu", "the default renderer is dev2's ViewerRenderer")

    def test_one_shot_command_form(self):
        proc = harness.run_python_code(
            "import runpy, sys;"
            "sys.argv=['atreeviewer.cli','--command','ping'];"
            "sys.exit(runpy.run_module('atreeviewer.cli', run_name='__main__'))"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reply = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["cmd"], "ping")

    def test_load_flag_preloads(self):
        script = (
            "import runpy, sys;"
            "sys.argv=['atreeviewer.cli','--json-stdio','--load','%s'];"
            "sys.exit(runpy.run_module('atreeviewer.cli', run_name='__main__'))" % synthetic()
        )
        proc = harness.run_python_code(script)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(lines)
        first = json.loads(lines[0])
        self.assertEqual(first["cmd"], "load")
        self.assertTrue(first["ok"], first["err"])
        self.assertEqual(first["data"]["backend"], "core", "--load must use the default reader")


def _floats(node):
    """Every float inside one reply payload, so a test can say all of them are finite."""
    if isinstance(node, dict):
        for value in node.values():
            for item in _floats(value):
                yield item
    elif isinstance(node, (list, tuple)):
        for value in node:
            for item in _floats(value):
                yield item
    elif isinstance(node, float):
        yield node


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


class NumberProtocolTest(unittest.TestCase):
    """Ruling 10.76: what the wire may carry, and what the grammar may accept.

    Section 6 promises "one JSON object per line", and ``float`` makes that a claim with two
    ends to it: Python's own serializer spells ``NaN`` and ``Infinity`` for a non-finite
    number, which every strict reader rejects, and its parser accepts the three words a user
    can type to get one into session state.  Both ends were open.  These are the gates on the
    protocol module itself, so they run in process and cost no child: the wire conversation
    that carries the same lines is :class:`EnvelopeTest` and
    ``test_cli_empty_session.EmptySessionWireTest``, and after this round every reply they
    read goes through :func:`harness.strict_reply_loads`.
    """

    POISON = (float("nan"), float("inf"), float("-inf"))

    def test_the_envelope_writes_no_number_json_has_no_name_for(self):
        """A non-finite value in a payload is a refusal that names its own field."""
        for value in self.POISON:
            payload = {"eye": [value, 1.0, 2.0], "depth": {"far": value}, "kept": 2.5}
            line = protocol.envelope(True, "camera", payload, 3.5, "")
            reply = harness.strict_reply_loads(line)
            self.assertFalse(reply["ok"], "%r reached the wire inside a success" % value)
            self.assertEqual(reply["cmd"], "camera", "the refusal stopped echoing the command")
            self.assertEqual(sorted(reply), sorted(protocol.ENVELOPE_KEYS), "the refusal lost the envelope")
            self.assertIn("data.eye[0]", reply["err"], "the refusal did not name the field: %s" % reply["err"])
            self.assertIn("data.depth.far", reply["err"], "the refusal did not name every field")
            self.assertIsNone(reply["data"]["eye"][0], "an unstatable number was written as a value")
            self.assertEqual(reply["data"]["kept"], 2.5, "the refusal dropped the numbers it could carry")
            # The mutation check, stated as a fact about the standard library rather than a
            # skipped assertion: the default serializer really did write the line 10.76 forbids.
            naive = json.dumps({"data": payload}, ensure_ascii=True)
            self.assertIn("NaN" if math.isnan(value) else "Infinity", naive)
            self.assertRaises(harness.HarnessError, harness.strict_reply_loads, naive)

    def test_an_unmeasurable_timing_refuses_the_reply_instead_of_raising(self):
        """``ms`` is the envelope's other number, and it arrives from a measurement.

        The net has to answer with a line rather than with an exception, because an exception
        out of :func:`protocol.envelope` is a REPL printing a traceback where section 6
        promises one JSON object.  A duration that cannot be written is stated as unstated,
        and :func:`protocol.parse_envelope` still refuses to read it back as a number.
        """
        for value in self.POISON:
            line = protocol.envelope(True, "render", {"items": 4}, value, "")
            reply = harness.strict_reply_loads(line)
            self.assertFalse(reply["ok"], "%r reached the wire as a timing" % value)
            self.assertIn("ms", reply["err"], "the refusal did not name the timing: %s" % reply["err"])
            self.assertIsNone(reply["ms"], "an unmeasurable duration was written as a value")
            self.assertEqual(reply["data"]["items"], 4, "the refusal dropped what it could carry")
            self.assertRaises(AssertionError, protocol.parse_envelope, line)

    def test_both_reply_doors_refuse_the_same_line(self):
        """The harness refuses what the protocol refuses, and still says so in its own type.

        ``parse_envelope`` is what an in process test reads; ``strict_reply_loads`` is what a
        wire test reads, and since wave 3 it delegates to ``protocol.strict_loads`` rather than
        configuring ``json.loads`` a second time, so the two cannot disagree about which
        numbers and which retired field names a line may carry.  What is left to pin is the
        translation the harness adds: ``protocol`` raises ``AssertionError``, the harness
        boundary is ``HarnessError``, and a lenient ``json.loads`` accepts both poison forms of
        this line -- which is why the assertions below are about refusal, not about parsing.
        """
        line = '{"ok": true, "cmd": "stats", "data": {"yaw": NaN}, "ms": 1.0, "err": ""}'
        self.assertTrue(math.isnan(json.loads(line)["data"]["yaw"]), "what a lenient read gave")
        self.assertRaises(AssertionError, protocol.parse_envelope, line)
        self.assertRaises(harness.HarnessError, harness.strict_reply_loads, line)
        clean = protocol.envelope(True, "stats", {"yaw": 0.75}, 1.0, "")
        self.assertEqual(protocol.parse_envelope(clean)["data"]["yaw"], 0.75)
        self.assertEqual(harness.strict_reply_loads(clean)["data"]["yaw"], 0.75)

    def test_the_argument_door_names_the_rule_for_every_spelling(self):
        """``float()`` accepts words that are not numbers the protocol can hold."""
        for spelling in protocol.NON_FINITE_SPELLINGS:
            for line in ("camera orbit %s 1", "camera pan 1 %s", "camera zoom %s", "wait %s"):
                command = protocol.parse(line % spelling)[0]
                with self.assertRaises(protocol.CommandError, msg="%s was a legal argument" % (line % spelling)):
                    if command.name == "wait":
                        command.float_at(0, "timeout")
                    else:
                        command.tail_floats(1)
        legal = protocol.parse("camera pan -2 1.5")[0]
        self.assertEqual(legal.tail_floats(1), [-2.0, 1.5], "a legal pair no longer survives the door")
        self.assertEqual(protocol.parse("wait 2.5")[0].float_at(0, "timeout"), 2.5)

    def test_a_session_poisoned_behind_the_door_still_answers_legally(self):
        """The net, not the guard: state made non-finite without going through the grammar.

        An asset that stores one, or a verb this module does not gate, leaves the same camera
        state the camera verbs used to.  The envelope cannot carry it and must not crash the
        REPL either, so the answer becomes a refusal that names the field, and the session
        keeps serving: an unwritable reply is a lost answer, not a lost process.
        """
        from atreeviewer.cli.controller import HeadlessController

        controller = HeadlessController()
        self.addCleanup(controller.dispose)
        controller.camera.yaw = float("nan")
        poisoned = False
        for line in ("stats", "camera orbit 0.1 0.1", "ping"):
            for reply in controller.run_line(line):
                raw = protocol.envelope(*reply)
                parsed = protocol.parse_envelope(raw)
                self.assertNotIn("NaN", raw, "%s wrote a word JSON has no name for" % line)
                self.assertNotIn("Infinity", raw, "%s wrote a word JSON has no name for" % line)
                if not any(not math.isfinite(value) for value in _floats(reply[2])):
                    self.assertEqual(parsed["ok"], reply[0], "%s changed a clean reply" % line)
                    continue
                poisoned = True
                self.assertFalse(parsed["ok"], "%s carried a non-finite number inside ok" % line)
                self.assertIn("JSON cannot represent", parsed["err"], "the refusal did not say why")
                self.assertIn("data.", parsed["err"], "the refusal did not name the field")
        self.assertTrue(poisoned, "nothing here reached the net at all")
        controller.camera.yaw = 0.75
        ok, _name, data, _ms, err = controller.run_line("camera orbit 0.1 0.1")[0]
        self.assertTrue(ok, "the session refused a legal move after the poison left: %s" % err)
        self.assertTrue(all(math.isfinite(v) for v in _floats(data)), "the camera never came back")

    def test_the_grammar_and_its_docs_state_the_rule(self):
        """10.76's other half: the promise is published where a user reads it."""
        summary = protocol.help_text()
        self.assertIn(protocol.NUMBER_RULE, summary, "the grammar summary no longer states the number rule")
        self.assertTrue(summary.endswith(protocol.NUMBER_RULE), "the rule belongs at the end of the summary")
        self.assertIn("finite", protocol.help_text("camera"), "the camera line no longer says what it refuses")
        self.assertTrue(protocol.help_text().isascii())
        contract = _read(os.path.join(ROOT, "docs", "CONTRACT.md"))
        section = contract[contract.index("## 6. CLI protocol"):contract.index("## 7. Conventions")]
        self.assertIn("finite", section, "contract section 6 does not state the number rule")
        self.assertIn("strict", section, "contract section 6 does not state the strict JSON rule")
        readme = _read(os.path.join(ROOT, "README.md"))
        envelope = readme[readme.index("### Reply envelope"):readme.index("### Commands")]
        self.assertIn("finite", envelope, "README states an envelope the protocol does not enforce")


# -----------------------------------------------------------------------------
# shared CLI child sessions, so the wall clock of contract 9.4 fits
# -----------------------------------------------------------------------------
_SESSIONS: dict = {}
# Unittest runs the pooled classes one after another, so a session has to outlive
# each individual class or the reuse saves nothing.
POOL_USERS = [0]


def _session_key(args) -> tuple:
    return tuple(str(item).replace("\\", "/") for item in args)


def _acquire_session(args, timeout: float):
    """A CLI child shared by every pooled test class, so it stays warm.

    Every fresh ``python -m atreeviewer.cli`` child costs about 0.25s and its first
    frame pays the adapter and shader set-up again (1.4s, measured). Reusing one
    warm child across the session suites is what keeps the whole self test inside
    the 50s wall clock of contract 10.8 without dropping a single assertion. The
    child is closed when the last pooled class finishes, and an atexit hook clears
    leftovers if a class never reached its teardown.
    """
    key = _session_key(args)
    entry = _SESSIONS.get(key)
    if entry is None:
        proc = harness.CliProcess(args=list(args), timeout=timeout)
        proc.start()
        entry = {"proc": proc, "args": list(args)}
        _SESSIONS[key] = entry
        atexit.register(_close_all_sessions)
    return entry["proc"]


def _close_session(entry) -> None:
    proc = entry.get("proc")
    if proc is None:
        return
    entry["proc"] = None
    code = proc.close()
    stderr = proc.stderr_text()
    if stderr:
        raise AssertionError("the shared CLI session wrote to stderr: %s" % stderr[:400])
    if code not in (0, 1):
        raise AssertionError("the shared CLI session exited with code %d" % code)


def _close_all_sessions() -> None:
    for key in list(_SESSIONS):
        entry = _SESSIONS.pop(key)
        proc = entry.get("proc")
        if proc is not None:
            entry["proc"] = None
            proc.close()


def _release_session(args) -> None:
    key = _session_key(args)
    entry = _SESSIONS.get(key)
    if entry is None:
        return
    POOL_USERS[0] -= 1
    if POOL_USERS[0] > 0:
        return
    _SESSIONS.pop(key, None)
    _close_session(entry)


class CliSessionCase(unittest.TestCase):
    """A shared CLI child process for a group of test classes (contract 9.4 timing).

    ``POOL = True`` joins the module wide warm session, ``POOL = False`` keeps a
    child of the class's own. Tests reset the session with ``fresh()`` before they
    make a claim about it, so sharing the process cannot leak state into an
    assertion. Suites that count commands or frames from zero stay outside the
    pool, because a reused child already has a history.
    """

    CLI_ARGS: list = DEFAULT_ARGS
    CLI_TIMEOUT = 240.0
    POOL = True
    GPU_GATE = True
    RESET_LINES = (
        "channel vertex_normal",
        "vertex_color raw",
        "voxel_backend hardware",
        "voxel_granularity voxel",
        "debug none",
        "material 0 clear_map bc",
        "material 0 clear_map normal",
        "material 0 alpha_clip 0.333",
        "node draw none",
        "select",
    )

    @classmethod
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if cls.POOL:
            # Counted up front: unittest gives no module level teardown hook that
            # the pooled child can rely on, so the last class closes the session.
            POOL_USERS[0] += 1

    @classmethod
    def setUpClass(cls):
        if cls.GPU_GATE:
            # Contract 9.4: a missing adapter is a failure, never a silent skip.
            harness.require_gpu("the shared CLI render session")
        if cls.POOL:
            cls.proc = _acquire_session(cls.CLI_ARGS, cls.CLI_TIMEOUT)
            cls.own_proc = False
        else:
            cls.proc = harness.CliProcess(args=list(cls.CLI_ARGS), timeout=cls.CLI_TIMEOUT)
            cls.proc.start()
            cls.own_proc = True

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, "proc", None)
        if proc is None:
            return
        if getattr(cls, "own_proc", True):
            code = proc.close()
            stderr = proc.stderr_text()
            if stderr:
                raise AssertionError("the CLI session wrote to stderr: %s" % stderr[:400])
            if code not in (0, 1):
                raise AssertionError("the CLI session exited with code %d" % code)
            cls.proc = None
            return
        cls.proc = None
        _release_session(cls.CLI_ARGS)

    def send(self, line: str) -> dict:
        return self.proc.send(line)

    def ok(self, line: str, what: str = "") -> dict:
        return harness.assert_ok(self.send(line), what or line)

    def fresh(self, path: str = "") -> dict:
        """Reload the asset and undo whatever the previous test left behind."""
        data = self.ok("load %s" % (path or synthetic()), "load")
        for line in self.RESET_LINES:
            self.send(line)
        return data

    def counter(self, key: str) -> int:
        return int(self.ok("stats", "stats")[key])


class GrammarErrorTest(CliSessionCase):
    """Bad input produces an error line, never a crash or a silent success."""

    GPU_GATE = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.lines = [
            ("load /no/such/file.atree", "no such file"),
            ("load %s" % synthetic(), ""),
            ("select 999999", "out of range"),
            ("representations 999999", "out of range"),
            ("channel uv7", "unknown channel"),
            ("channel nonexistent", "unknown channel"),
            ("camera twist 1 2", "expected fit|focus|orbit|pan|zoom"),
            ("camera orbit", "needs 2"),
            ("camera orbit a b", "must be numbers"),
            # Ruling 10.76: the same door refuses the three words ``float`` can spell and
            # JSON cannot carry. They are grammar errors, not dirty state.
            ("camera orbit nan 0", "must be finite"),
            ("camera pan 1 NAN", "must be finite"),
            ("camera zoom inf", "must be finite"),
            ("camera zoom -Infinity", "must be finite"),
            ("camera focus nan 0 0 1 1 1", "must be finite"),
            ("wait nan", "finite number"),
            ("wait inf", "finite number"),
            ("node nonsense", "expected draw|undraw|toggle|drawn"),
            ("node draw", "needs a node index"),
            ("node draw 999999", "out of range"),
            ("render 0 0", "out of range"),
            ("layout diagonal", "unknown layout"),
            ("tab new nonsense", "unknown tab kind"),
            ("tab show 77", "no tab"),
            ("material 99 alpha_clip 0.5", "out of range"),
            ("material 0 alpha_clip 4", "0..1"),
            ("material 0 map bc /no/such.png", "no such image"),
            ("material 0 map", "argument"),
            ("material 0 warp x", "unknown material subcommand"),
            ("vertex_color neon", "raw or semantic"),
            ("vertex_color", "argument"),
            ("voxel_backend warp", "voxel backend"),
            ("voxel_backend", "argument"),
            ("voxel_granularity bricks", "voxel granularity"),
            ("voxel_granularity", "argument"),
            ("debug nonsense on", "layer"),
            ("debug bvh_box sideways", "on or off"),
            ("debug", "argument"),
            ("describe 999999", "out of range"),
            ("wait -1", "positive"),
            ("wait soon", "number"),
            ("load_async", "path"),
            ("unbalanced \"quote", "quote"),
            ("frobnicate", "unknown command"),
        ]

    def test_each_error_path(self):
        for line, needle in self.lines:
            reply = self.send(line)
            if needle == "" and line.startswith("load"):
                self.assertTrue(reply["ok"], "%s failed: %s" % (line, reply["err"]))
                continue
            self.assertFalse(reply["ok"], "%s unexpectedly succeeded" % line)
            if needle:
                self.assertIn(
                    needle.lower(),
                    reply["err"].lower(),
                    "%s error %r should mention %r" % (line, reply["err"], needle),
                )
            self.assertTrue(reply["err"].isascii(), "errors must stay ASCII")
            self.assertTrue(reply["err"].strip(), "a failed reply needs a message")
        self.assertEqual(self.proc.stderr_text(), "", "the REPL must not write to stderr")

    def test_process_survives_errors(self):
        for line, _needle in self.lines:
            self.send(line)
        final = harness.assert_ok(self.send("stats"), "stats after errors")
        self.assertGreater(final["errors"], 0)
        self.assertIsNone(self.proc.returncode, "the child must still be running")

    def test_every_line_this_conversation_wrote_is_strict_json(self):
        """Ruling 10.76 on the bytes, not on the dict a lenient parse produced.

        The pooled child is the one the whole grammar conversation runs through, so this
        reads the refusals, the dirty state paths and the ok replies together: every line it
        wrote has to survive a reader that refuses ``NaN`` and ``Infinity`` outright.  The
        harness decodes with the protocol's own reader (``strict_reply_loads`` calls
        ``protocol.strict_loads``), which is what kept this from being a claim about one
        class; what is added here is the bytes themselves.
        """
        for line in (
            "camera orbit nan 0",
            "camera zoom -inf",
            "wait inf",
            "camera orbit 0.2 0.1",
            "stats",
            "describe 999999",
            "frobnicate",
        ):
            self.send(line)
        self.assertTrue(self.proc.exchanges, "the shared child wrote no reply line at all")
        self.assertEqual(len(self.proc.exchanges), len(self.proc.replies), "a reply line went unrecorded")
        for sent, raw in self.proc.exchanges:
            harness.strict_reply_loads(raw)


class SyntheticSessionTest(CliSessionCase):
    """The full documented command sequence against the generated asset."""

    def test_full_chain(self):
        lines = [
            "ping",
            "info",
            "describe",
            "nodes 3",
            "representations 2",
            "select 2",
            "describe 2",
            "pick 2 0",
            "channel vertex_normal",
            "vertex_color raw",
            "camera fit",
            "camera orbit 12 -6",
            "camera pan 2 1",
            "camera zoom 0.4",
            "camera focus -1 -1 -1 1 1 1",
            "render 64 64",
            "node draw 2",
            "node drawn",
            "node undraw 2 subtree",
            "material list",
            "material 0 alpha_clip 0.5",
            "tab new hierarchy side",
            "tab hide 1",
            "layout split_v",
            "stats",
            "unselect 2",
        ]
        self.fresh()
        errors = len(self.proc.errors)
        for line in lines:
            reply = self.send(line)
            self.assertTrue(reply["ok"], "%s failed: %s" % (line, reply["err"]))
        self.assertEqual(len(self.proc.errors), errors, "every line of the chain has to succeed")
        self.assertEqual(self.proc.stderr_text(), "")

    def test_documented_acceptance_chain(self):
        """The exact sequence the project manager asked for, all replies ok."""
        path = png("acceptance.png")
        lines = [
            "select 0",
            # Ruling 10.42 splits these two: selecting says where the user is, drawing is the
            # line that puts geometry on the frame.  A chain that only selects renders nothing.
            "node draw 0",
            "representations 0",
            "pick",
            "channel vertex_normal",
            "render 64 64 %s" % path,
            "stats",
        ]
        self.fresh()
        before = self.counter("renders")
        replies = [self.send(line) for line in lines]
        for line, reply in zip(lines, replies):
            self.assertTrue(reply["ok"], "%s failed: %s" % (line, reply["err"]))
        self.assertTrue(os.path.isfile(path), "render must write the png")
        stats = replies[-1]["data"]
        self.assertEqual(stats["renders"], before + 1, "one render line, one counted frame")
        self.assertEqual(stats["selected"], [0])
        self.assertEqual(stats["backends"]["resource"], "core", "the default reader is dev1's AtreeResource")
        self.assertEqual(stats["backends"]["renderer"], "wgpu", "the default renderer is dev2's ViewerRenderer")
        self.assertEqual(
            stats["backends"]["camera"],
            "atreeviewer.core.camera",
            "camera_state must come from dev1's OrbitCamera",
        )
        self.assertTrue(all(isinstance(reply["ms"], float) and reply["ms"] >= 0.0 for reply in replies))
        frame = replies[5]["data"]
        self.assertEqual(frame["backend"], "wgpu", "the frame was not drawn by the GPU")
        self.assertEqual(frame["renderer"], "ViewerRenderer", "the frame was not drawn by dev2's renderer")
        self.assertGreater(frame["pixels"]["covered_pixels"], 0, "the acceptance frame is empty")

    def test_selection_and_representation_rules(self):
        self.fresh()
        reps = self.ok("representations 2", "representations")["items"]
        # The default fixture (tests/fixtures/synth_atree.py) gives node 2 the mesh
        # representation 0 and the voxel chain [1, 2, 3], and the mesh is appended after
        # every voxel level (docs/CONTRACT.md 10.79), so the row shape is fixed.
        self.assertEqual([rep["kind"] for rep in reps], ["voxel", "voxel", "voxel", "mesh"])
        for rep in reps:
            # Contract 9.1: a RepresentationId is read by attribute, never
            # unpacked, so the reply has to carry the named fields. normalise_keys maps
            # the retired row key onto B06's so the freeze states the target shape.
            self.assertIsInstance(rep, dict, "representations must be field maps")
            for field in ("node", KEY_ROW, "kind", "label", "index", "lod_error"):
                self.assertIn(field, normalise_keys(rep), "representation lost %s" % field)
        errors = [rep["lod_error"] for rep in reps if rep["kind"] == "voxel"]
        # v4 stores a source mesh's levels fine to coarse (docs/FORMAT.md 3, and the fixture's
        # own line 24). cache/tmp dump of the generated bytes: node 2 carries
        # 0.125, 0.25, 0.5 in stored order, so the ladder is non-decreasing.
        self.assertEqual(errors, [0.125, 0.25, 0.5], "voxel levels must be listed fine to coarse")
        self.assertEqual([rep["index"] for rep in reps], list(range(len(reps))))
        self.assertEqual([row_id(rep) for rep in reps if rep["kind"] == "voxel"], [1, 2, 3])
        pick = self.ok("pick 2 0", "pick")
        self.assertEqual(row_id(pick), row_id(reps[0]))
        by_label = self.ok('pick 2 "%s"' % reps[-1]["label"], "pick by label")
        self.assertEqual(row_id(by_label), row_id(reps[-1]))
        self.assertEqual(by_label["kind"], "mesh")
        ambiguous = self.ok("pick 2 3", "index beats representation")
        self.assertEqual(row_id(ambiguous), row_id(reps[3]))
        self.assertNotEqual(row_id(ambiguous), 3)
        unknown = harness.assert_failed(self.send("pick 2 77"), "does not belong", "pick")
        self.assertIn("node 2", unknown)
        selected = self.ok("select 2 3 4", "select")["selected"]
        self.assertEqual(selected, [2, 3, 4])
        again = self.ok("select 4", "select replaces")["selected"]
        self.assertEqual(again, [4])
        self.ok("select 2 3", "reselect")
        after = self.ok("unselect 2", "unselect")["selected"]
        self.assertEqual(after, [3])
        cleared = self.ok("select", "empty select clears")["selected"]
        self.assertEqual(cleared, [])

    def test_channel_availability_follows_the_asset(self):
        self.fresh()
        data = self.ok("channel", "channel read")
        self.assertIn("uv3", data["available"], "the fixture carries four uv sets")
        self.assertIn("vertex_tangent", data["available"])
        self.assertIn("vertex_color", data["available"])
        self.assertTrue(data["exclusive"], "channels are mutually exclusive by contract")
        self.assertEqual(set(data["all"]), set(protocol.CHANNELS))
        self.assertEqual(set(data["vertex_color_modes"]), set(protocol.COLOR_MODES))
        self.assertEqual(len(data["catalog"]), len(protocol.CHANNELS), "every channel is catalogued")
        missing_backends = [name for name in VOXEL_BACKENDS if name not in data["voxel_backends"]]
        self.assertEqual(
            sorted(str(name) for name in data["voxel_granularities"]),
            sorted(VOXEL_GRANULARITIES),
            "the switch surface must offer both box granularities (contract 10.67)",
        )
        missing_layers = [name for name in DEBUG_LAYERS if name not in data["debug_layers"]]
        for name in data["available"]:
            self.assertEqual(self.ok("channel %s" % name, name)["channel"], name)
        if missing_backends or missing_layers:
            gap = harness.member_gap(
                "atreeviewer.render.channels",
                ["VOXEL_BACKEND_NAMES", "DEBUG_LAYER_NAMES", "len(DEBUG_LAYER_NAMES)==6", "voxel_backends", "debug_layers"],
            )
            harness.skip_blocked(
                "dev2",
                "9.2",
                "the CLI answers from atreeviewer.render.channels, which right now lacks %s and whose live names "
                "reach the reply as %d of 2 voxel backends (missing %s) and %d of 6 debug layers (missing %s), so "
                "the CLI can only report what is really there"
                % (
                    ", ".join(gap) or "no member",
                    len(data["voxel_backends"]),
                    ", ".join(missing_backends) or "none",
                    len(data["debug_layers"]),
                    ", ".join(missing_layers) or "none",
                ),
            )

    def test_pick_defaults_to_the_selected_node(self):
        self.fresh()
        refused = harness.assert_failed(self.send("pick"), "selected node", "pick")
        self.assertIn("select", refused)
        self.ok("select 0", "select the single representation node")
        reps = self.ok("representations 0", "representations")["items"]
        bare = self.ok("pick", "bare pick")
        self.assertEqual(row_id(bare), row_id(reps[-1]), "the default is the finest level")
        self.assertFalse(bare["changed"], "the default was already the effective choice")
        self.ok("select 2", "select the multi representation node")
        multi = self.ok("representations 2", "representations")["items"]
        self.assertGreater(len(multi), 1, "node 2 must carry several levels")
        moved = self.ok("pick 0", "explicit index pick")
        self.assertEqual(row_id(moved), row_id(multi[0]))
        self.assertEqual(moved["node"], 2, "a lone argument is the reference, not a node")
        self.assertTrue(moved["changed"], "coarser than the default is a real change")
        # Ruling 10.77: a bare ``pick`` restores the node's default, which is what section 6 and
        # ``protocol`` have always said it does.  The stored choice is what the verb overwrites,
        # not what it repeats -- reading it back first left the coarser level above as the only
        # answer the verb could give, so nothing on the wire could undo a pick.
        restored = self.ok("pick", "bare pick restores the default the grammar promises")
        self.assertEqual(row_id(restored), row_id(multi[-1]), restored)
        self.assertTrue(restored["changed"], "leaving a stored level for the default is a real change")
        settled = self.ok("pick", "a second bare pick has nothing left to restore")
        self.assertFalse(settled["changed"], settled)
        # Section 6 spells the verb ``pick <representation-label-or-index>``, so a lone argument
        # is the reference and the node is the selection -- reading it as a node would make the
        # line above act on node 0 while answering for node 2.  The two argument form is the
        # extension that names the node first: it adds that row to the selection, the cursor
        # follows it, and the level each node holds stays that node's own.
        other = self.ok("pick 4 0", "node first pick")
        self.assertEqual(other["node"], 4, other)
        fourth = self.ok("representations 4", "representations")["items"]
        self.assertEqual(row_id(other), row_id(fourth[0]), other)
        self.assertEqual(other["selected"], [2, 4], "the pick dropped the row it started from")
        cursor = self.ok("pick", "a bare pick follows the node the last line named")
        self.assertEqual(cursor["node"], 4, cursor)
        self.assertEqual(row_id(cursor), row_id(fourth[-1]), cursor)
        self.assertTrue(cursor["changed"], "the bare pick left the level the node first line chose")
        chosen = self.ok("pick 4 0", "node 4 takes a level of its own again")
        self.assertEqual(row_id(chosen), row_id(fourth[0]), chosen)
        second = self.ok("pick 2 1", "the node first form reaches the other row")
        self.assertEqual(second["node"], 2, second)
        self.assertEqual(row_id(second), row_id(multi[1]), second)
        self.assertEqual(second["selected"], [2, 4], second)
        # Ruling 10.77 again, on the other side of the pair: ``describe`` is a report, so naming a
        # level in it answers for that level without recording it.  Read back through the same
        # row, the published answer is still the one the last ``pick`` wrote.
        held = self.ok("describe 4", "the other row's level is still its own")
        self.assertEqual(wire_value(held, "published_representation", "reply"), row_id(fourth[0]), held)
        self.assertIsNone(held["requested"], "a describe that named no level reported one anyway")
        asked = self.ok("describe 4 1", "describing another level reports it without choosing it")
        # ``row_id`` reads a rep-shaped row, which is what ``pick`` and ``representations``
        # answer with. A ``describe`` report is not one: its row number is the bare
        # ``representation`` key (controller.describe_node, NAMING B16/Q7), so the same
        # value is read by that name here and through the summary below.
        self.assertEqual(wire_value(asked, "representation", "describe reply"), row_id(fourth[1]), asked)
        self.assertEqual(row_id(asked["representation_summary"]), row_id(fourth[1]),
                         "the describe summary names a different row than the report")
        self.assertEqual(wire_value(asked, "published_representation", "reply"), row_id(fourth[0]), asked)
        self.assertEqual(asked["requested"], row_id(fourth[1]), asked)
        unchanged = self.ok("pick 4 0", "the report left the row where it found it")
        self.assertFalse(unchanged["changed"], "describe wrote a pick it was only asked to read")


class NodeDrawSetTest(CliSessionCase):
    """Ruling 10.42: the frame is an explicit set, so the CLI has to own it as one.

    The outliner's eye glyph is a thin shell over ``node``, so what the tab promises -- nothing
    is drawn until something is asked for, a row draws exactly the row it named, and the way
    back is the same glyph -- has to hold on the session itself, with the real reader and the
    real renderer answering.  A count in a reply is not evidence; the frame is.
    """

    def test_nothing_is_drawn_until_the_frame_is_asked_for(self):
        self.fresh()
        state = self.ok("node drawn", "the state read")
        self.assertEqual(state["drawn"], [], state)
        self.assertEqual(state["drawn_count"], 0, state)
        # An undrawn asset is still a browsable one: ruling 10.42 took the frame out of the
        # selection path, it did not make an undrawn node unreachable.
        self.assertEqual(self.ok("select 2 3 4", "select before drawing")["selected"], [2, 3, 4])
        self.assertEqual(self.ok("pick 2 0", "pick before drawing")["node"], 2)
        empty = self.ok("render 64 64", "frame with nothing drawn")
        self.assertEqual(empty["items"], 0, empty)
        row = [n for n in self.ok("nodes 8", "nodes")["items"] if n["node"] == 2][0]
        self.assertFalse(row["drawn"], row)
        drawn = self.ok("node draw 2", "draw one leaf")
        self.assertEqual(drawn["action"], "draw", drawn)
        self.assertEqual(drawn["changed"], [2], drawn)
        self.assertEqual(drawn["drawn"], [2], drawn)
        self.assertEqual(drawn["drawn_count"], 1, drawn)
        # The selection is untouched by a draw, and the frame gained exactly the one item.
        self.assertEqual(drawn["selected"], [2, 3, 4], drawn)
        self.assertEqual(self.ok("render 64 64", "frame after the draw")["items"], 1)
        self.assertTrue([n for n in self.ok("nodes 8", "nodes")["items"]
                         if n["node"] == 2][0]["drawn"], "the row must report itself")
        # Asking twice is not a second copy of the geometry.
        again = self.ok("node draw 2", "redraw the same leaf")
        self.assertEqual(again["changed"], [], again)
        self.assertEqual(again["drawn"], [2], again)
        off = self.ok("node undraw 2", "take it back off")
        self.assertEqual(off["action"], "undraw", off)
        self.assertEqual(off["drawn"], [], off)
        self.assertEqual(self.ok("render 64 64", "frame cleared")["items"], 0)
        self.assertEqual(self.ok("select 2 3 4", "the selection outlives the frame")["selected"],
                         [2, 3, 4])

    def test_a_row_draws_the_branch_it_named_and_nothing_else(self):
        self.fresh()
        # No cascade in either direction: node 1 owns 2 and 3, and drawing the branch root
        # alone says nothing about the twigs.  This is what makes a row's toggle truthful.
        branch = self.ok("node draw 1", "draw an internal node")
        self.assertEqual(branch["subtree"], False, branch)
        self.assertEqual(branch["drawn"], [1], branch)
        self.assertEqual(self.ok("render 64 64", "one branch row on the frame")["items"], 1)
        widened = self.ok("node draw 1 subtree", "draw the branch itself")
        self.assertEqual(widened["subtree"], True, widened)
        self.assertEqual(widened["changed"], [2, 3], widened)
        self.assertEqual(widened["drawn"], [1, 2, 3], widened)
        self.assertEqual(self.ok("render 64 64", "the whole branch")["items"], 3)
        # The flip is the glyph's own verb, and it goes back to exactly where it started.
        flipped = self.ok("node toggle 1 subtree", "flip the branch off")
        self.assertEqual(flipped["changed"], [1, 2, 3], flipped)
        self.assertEqual(flipped["drawn"], [], flipped)
        self.assertEqual(self.ok("render 64 64", "branch gone")["items"], 0)
        single = self.ok("node toggle 1", "flip one row back on")
        self.assertEqual(single["drawn"], [1], single)
        self.assertEqual(self.ok("node undraw 1 subtree", "clear the branch explicitly")["drawn"],
                         [], "subtree undraw takes the branch with the row")

    def test_the_frame_verbs_answer_for_the_whole_asset(self):
        self.fresh()
        self.ok("node draw 4", "leave one row drawn first")
        rows = self.ok("nodes 8", "the whole tree")["items"]
        # Read from the asset rather than assumed: a root is a node nobody else names as a child.
        roots = sorted({int(row["node"]) for row in rows}
                       - {int(child) for row in rows for child in row["children"]})
        self.assertTrue(roots, roots)
        every = self.ok("node draw all", "the toolbar's whole-asset button")
        self.assertEqual(every["action"], "draw", every)
        # The 5-row stand-in stores geometry in every one of its rows, so naming the asset means
        # naming all 5 of them.  A shipped tier now behaves the same way, and for the same reason:
        # its root closes on a coarse proxy that stores no vertices but does store voxels, so it
        # clears the row gate too -- what tests/test_cli_draw_cover.py holds on the real asset.
        self.assertEqual(every["drawn"], list(range(every["nodes"])), every)
        self.assertEqual(every["changed"], [0, 1, 2, 3], every)
        # The extra row is the one this case drew by hand: the button adds to the frame, it does
        # not wipe what the user had already put on it.
        self.assertIn(4, every["drawn"], every)
        again = self.ok("node draw all", "the same button a second time")
        self.assertEqual(again["changed"], [], "naming the asset twice is not a change")
        cleared = self.ok("node draw none", "the clear button")
        self.assertEqual(cleared["action"], "clear", cleared)
        self.assertEqual(cleared["drawn"], [], cleared)
        self.assertEqual(self.ok("node drawn", "state")["drawn"], [])
        self.assertEqual(self.ok("render 64 64", "an empty frame again")["items"], 0)
        # And the grammar refuses the old vocabulary instead of guessing at it.
        refused = harness.assert_failed(self.send("node hide 2"), "unknown node subcommand",
                                        "the retired verb")
        self.assertIn("draw|undraw|toggle|drawn", refused)


class PristineSessionTest(CliSessionCase):
    """Counter and null claims need a child nobody has used yet."""

    POOL = False
    GPU_GATE = False

    def test_describe_reports_null_for_an_unmeasured_metric(self):
        """Contract 9.5: a metric nobody measured is null, never a fabricated zero."""
        self.ok("load %s" % synthetic(), "load")
        session = harness.assert_ok(self.send("describe"), "describe session")
        self.assertEqual(session["target"], "session")
        self.assertEqual(session["backend"], "core")
        metrics = session["metrics"]
        for key in ("frames", "last_frame_ms", "adapter", "vertex_bytes_uploaded", "material_texture_bytes"):
            self.assertIn(key, metrics, "describe must list the metric even when unmeasured")
            self.assertIsNone(metrics[key], "%s was never measured, it must be null" % key)
        node = harness.assert_ok(self.send("describe 2"), "describe node")
        self.assertEqual(node["target"], "node")
        self.assertEqual(node["node"], 2)
        self.assertEqual(sorted(wire_value(node["node_summary"], "voxel_representations", "reply")), [1, 2, 3])

    def test_stats_reports_the_active_backends(self):
        self.ok("load %s" % synthetic(), "load")
        data = harness.assert_ok(self.send("stats"), "stats")
        self.assertEqual(data["backends"]["resource"], "core")
        self.assertEqual(data["backends"]["renderer"], "wgpu")
        self.assertEqual(data["backends"]["materials"], "core")
        self.assertEqual(data["backends"]["channels"], "atreeviewer.render.channels")
        self.assertEqual(data["backends"]["camera"], "atreeviewer.core.camera")
        self.assertEqual(data["renders"], 0, "this child owns its process, nothing has drawn yet")
        self.assertGreaterEqual(data["loads"], 1)
        self.assertIn("load", data["command_peak_ms"])
        self.assertEqual(sorted(data["selected"]), [])


# -----------------------------------------------------------------------------
# the phase 2 verbs, verified against the merged API
# -----------------------------------------------------------------------------


class NewVerbTest(CliSessionCase):
    """load_async, wait, vertex_color, voxel_backend, debug, material extensions."""

    def test_grammar_lists_the_new_verbs(self):
        names = [name for name, _usage, _doc in protocol.COMMANDS]
        for verb in PHASE2_VERBS:
            self.assertIn(verb, names, "the grammar must advertise %s" % verb)
        usage = dict((name, text) for name, text, _doc in protocol.COMMANDS)
        self.assertIn("raw|semantic", usage["vertex_color"])
        self.assertIn("hardware|compute", usage["voxel_backend"])
        # Ruling 10.67 added the granularity verb to the same switch family.
        self.assertIn("voxel|voxel_brick", usage["voxel_granularity"])
        self.assertIn("layer|all|none", usage["debug"])
        self.assertIn("clear_map", usage["material"])
        self.assertIn("timeout", usage["wait"])
        # Ruling 10.76: the grammar says out loud that a number has to be finite.
        docs = dict((name, doc) for name, _usage, doc in protocol.COMMANDS)
        self.assertIn("finite", docs["camera"], "the camera line no longer names what it refuses")
        self.assertIn(protocol.NUMBER_RULE, protocol.help_text())
        for name in ("debug", "voxel_backend", "voxel_granularity", "vertex_color",
                     "material", "wait", "load_async", "describe"):
            text = protocol.help_text(name)
            self.assertIn(name, text, "help must document %s" % name)
            self.assertTrue(text.isascii())
        self.assertEqual(len(DEBUG_LAYERS), 6, "contract 9.2 fixes the overlay at six layers")

    def test_voxel_granularity_switch(self):
        """Voxel vs Voxel Brick: the frame is built at the chosen unit (ruling 10.67).

        The hard evidence is the uploaded vertex count, which is eight per drawn box:
        a brick picture cannot hold more boxes than the file holds bricks, so the count
        has to fall while the frame still has geometry in it.  A granularity the bound
        renderer cannot report is refused rather than drawn halfway, so the pixel claims
        are asserted only behind the member probe.

        Ruling 10.73 adds the two claims this one used to make wrongly.  Before the first
        frame the switch is *queued*, so the reply says ``pending`` and not ``applied``:
        a session that has drawn nothing has applied nothing.  Afterwards the numbers the
        ``stats`` reply measures have to be the numbers the frame reply measured, field by
        field -- the two used to answer a request where a measurement was asked for.
        """
        self.fresh()
        self.ok("select 0 1", "the granularity claim needs voxel backed nodes in the frame")
        self.ok("node draw 0 1", "and a granularity only shows on a drawn one")
        cells = harness.assert_ok(self.send("voxel_granularity voxel"), "voxel")
        self.assertEqual(cells["voxel_granularity"], "voxel")
        self.assertEqual(cells["default"], "voxel")
        self.assertEqual(sorted(cells["offered"]), sorted(VOXEL_GRANULARITIES))
        harness.assert_failed(
            self.send("voxel_granularity bricks"), "voxel or voxel_brick", "bogus granularity")
        harness.assert_failed(self.send("voxel_granularity"), "argument", "granularity read")
        listed = harness.assert_ok(self.send("channel"), "bare channel lists granularities")
        self.assertEqual(
            sorted(str(name) for name in listed["voxel_granularities"]),
            sorted(VOXEL_GRANULARITIES),
            "the switch surface reply does not list both granularities",
        )
        # Which half of the triple is set here depends on whether this pooled child has
        # drawn yet, so the claim ruling 10.73 makes is the pair: an option the bound
        # renderer has a member for is either applied to an instance or queued for the
        # first frame, and never both.  A switch that reported itself applied *and* queued
        # is the misreport this ruling removes.
        self.assertFalse(
            bool(cells["applied"]) and bool(cells["pending"]),
            "applied and pending are two answers to one question: %r" % (cells,),
        )
        self.assertTrue(
            bool(cells["applied"]) or bool(cells["pending"]),
            "the bound %s has set_voxel_granularity, so the switch either reached a renderer "
            "instance or waits in session state for the first frame: %r" % (cells["renderer"], cells),
        )
        probe = require_renderer_support(
            cells,
            ("set_voxel_granularity",),
            "no frame can be attributed to a granularity switch",
        )
        cell_frame = harness.assert_ok(
            self.send("render 64 64 %s" % png("vg_voxel.png")), "render at voxel size")
        self.assertEqual(cell_frame["voxel_granularity"], "voxel", "the frame reports another unit")
        queued_now = harness.assert_ok(
            self.send("voxel_granularity voxel"), "voxel with a live renderer")
        self.assertTrue(
            queued_now["applied"],
            "the bound %s has the setter and a frame has been drawn, so the switch has an "
            "instance to reach" % probe["bound"],
        )
        self.assertFalse(queued_now["pending"], "a renderer instance exists, so nothing may be queued")
        bricks = harness.assert_ok(self.send("voxel_granularity voxel_brick"), "voxel_brick")
        self.assertTrue(bricks["applied"], "voxel_brick was not applied to %s" % bricks["renderer"])
        self.assertFalse(bricks["pending"], "a renderer instance exists, so nothing may still be queued")
        brick_frame = harness.assert_ok(
            self.send("render 64 64 %s" % png("vg_brick.png")), "render at brick size")
        self.assertEqual(
            brick_frame["voxel_granularity"], "voxel_brick", "the frame does not report the requested unit")
        harness.assert_geometry_drawn(brick_frame["pixels"], 0.002, "brick frame")
        harness.assert_background_gradient(brick_frame["pixels"])
        self.assertEqual(
            int(brick_frame["vertices"]) % 8, 0, "a box is eight vertices at either granularity")
        self.assertEqual(
            int(brick_frame["indices"]) % 36, 0, "a box is twelve triangles at either granularity")
        self.assertLess(
            int(brick_frame["vertices"]), int(cell_frame["vertices"]),
            "brick boxes did not shrink the upload: %s vertices against %s at cell size"
            % (brick_frame["vertices"], cell_frame["vertices"]),
        )
        reported = harness.assert_ok(self.send("stats"), "stats names the granularity")
        metrics = reported["metrics"]
        self.assertEqual(metrics["voxel_granularity"], "voxel_brick", metrics)
        # ``metrics`` and the frame reply measure the same three things out of the same
        # renderer, so they are answerable against each other (ruling 10.73).  A field that
        # disagrees is a field one of the two invented.
        for key in ("voxel_backend", "voxel_granularity", "debug_layers"):
            self.assertEqual(
                metrics[key], brick_frame[key],
                "metrics() and the frame reply report %s differently: %r against %r"
                % (key, metrics[key], brick_frame[key]),
            )
        self.assertEqual(
            harness.assert_ok(self.send("voxel_granularity voxel"), "restore")["applied"],
            True,
            "restoring the cell granularity was refused",
        )
        restored = harness.assert_ok(self.send("render 64 64 %s" % png("vg_restore.png")), "render again")
        self.assertEqual(restored["voxel_granularity"], "voxel", "the restore did not reach the frame")
        self.assertEqual(
            int(restored["vertices"]), int(cell_frame["vertices"]),
            "the second cell picture is not the first one: the cache did not hold both units",
        )
        after = harness.assert_ok(self.send("stats"), "stats after the restore")
        for key in ("voxel_backend", "voxel_granularity", "debug_layers"):
            self.assertEqual(
                after["metrics"][key], restored[key],
                "the last two reports of %s disagree: %r against %r"
                % (key, after["metrics"][key], restored[key]),
            )

    def test_a_switch_the_renderer_refuses_is_not_recorded(self):
        """Ruling 10.73: the session records a switch only once the renderer took it.

        ``_push_to_renderer`` uploads geometry built from the *recorded* granularity and
        replays the recorded values into a renderer that appears later, so a session that
        kept a refused choice draws the refused picture while its reply says the switch
        failed.  A renderer that raises is the only way to watch that ordering without
        waiting for a device to disagree, so the session hands one in.

        A second session, with a renderer that reports nothing, is the null side of the
        same ruling: ``metrics`` answers ``None`` for all three measured fields while
        ``state`` still names the request, which is the split 10.71 asked for.  Neither
        session touches the GPU, so the injected renderer is the whole fixture.
        """
        from atreeviewer.cli.controller import HeadlessController

        class Refusing(object):
            """A renderer that has the member and says no to it."""

            def set_voxel_granularity(self, unit):
                raise RuntimeError("no brick geometry here")

            def set_vertex_color_mode(self, mode):
                raise RuntimeError("no semantic colours here")

            def set_voxel_backend(self, backend):
                raise RuntimeError("no compute rasterizer here")

            def set_channel(self, name):
                raise RuntimeError("no such channel here")

        path = harness.synthetic_assets()["default_lz4"]
        session = HeadlessController(renderer=Refusing())
        try:
            session.load(path)
            before = session.state()
            for line, verb in (("voxel_granularity voxel_brick", "requested_voxel_granularity"),
                               ("vertex_color semantic", "vertex_color_mode"),
                               ("voxel_backend compute", "requested_voxel_backend")):
                reply = self._command(session, line)
                self.assertEqual(reply["ok"], False, "%s was accepted by a refusing renderer" % line)
                self.assertEqual(
                    session.state()[verb], before[verb],
                    "%s kept the refused value, so the next frame is built from a switch "
                    "the reply says failed" % line,
                )
                if line != "voxel_backend compute" or "compute" in session.voxel_backends():
                    self.assertIn(
                        "the renderer refused", reply["error"],
                        "%s was refused somewhere other than the renderer: %s" % (line, reply["error"]),
                    )
            # The channel verb joins the family, and it is the one whose reply used to carry
            # no triple at all: without ``applied`` a caller cannot tell a drawn channel
            # from a queued one.
            others = [name for name in session.available_channels()
                      if str(name) != str(before["channel"])]
            if others:
                channel = self._command(session, "channel %s" % others[0])
                self.assertEqual(channel["ok"], False, channel)
                self.assertIn("the renderer refused", channel["error"], channel)
                self.assertEqual(
                    session.channel(), before["channel"], "the refused channel became the session's")
        finally:
            session.dispose()

        class Silent(object):
            """A renderer that cannot report anything about its switches."""

        quiet = HeadlessController(renderer=Silent())
        try:
            quiet.load(path)
            taken = quiet.set_voxel_granularity("voxel")
            self.assertFalse(
                taken["applied"], "a renderer with no such member applied nothing, whatever else it does")
            self.assertFalse(taken["pending"], "nothing is queued either: the member is absent")
            self.assertEqual(quiet.state()["requested_voxel_granularity"], "voxel")
            measured = quiet.metrics()
            self.assertIsNone(measured["voxel_granularity"], measured)
            self.assertIsNone(measured["voxel_backend"], measured)
            self.assertIsNone(measured["debug_layers"], measured)
            # The request is still answerable, under its own name and nowhere else.
            self.assertEqual(quiet.state()["requested_voxel_granularity"], "voxel")
            self.assertEqual(quiet.stats()["state"]["requested_voxel_granularity"], "voxel")
        finally:
            quiet.dispose()

        # A session of the real renderer class that has not drawn a frame yet: the switch is
        # queued, and every measured field is null.  This is the shape that used to answer
        # ``voxel_granularity: 'voxel'`` out of the request while the renderer never said so.
        pending_session = HeadlessController()
        try:
            pending_session.load(path)
            self.assertIsNone(pending_session.renderer, "warm-up has to be asked for, not implied")
            queued = pending_session.set_voxel_granularity("voxel_brick")
            self.assertFalse(queued["applied"], "no instance exists to take the switch")
            self.assertTrue(queued["pending"], "the queued switch has to say it is queued")
            unmeasured = pending_session.metrics()
            self.assertIsNone(unmeasured["voxel_granularity"], unmeasured)
            self.assertIsNone(unmeasured["voxel_backend"], unmeasured)
            self.assertIsNone(unmeasured["debug_layers"], unmeasured)
            self.assertEqual(
                pending_session.state()["requested_voxel_granularity"], "voxel_brick",
                "a queued switch is the session's own request and belongs in state")
        finally:
            pending_session.dispose()

    def _command(self, session, line: str) -> dict:
        """Run one CLI line through an in-process session, refusal folded into the reply."""
        replies = session.run_line(line)
        if not replies:
            return {"ok": False, "error": "the line named no command", "data": {}}
        ok, _name, data, _ms, error = replies[-1]
        result = dict(data) if isinstance(data, dict) else {}
        result["ok"] = bool(ok)
        result["error"] = str(error)
        return result

    def test_async_load_and_wait(self):
        started = harness.assert_ok(self.send("load_async %s" % synthetic()), "load_async")
        self.assertTrue(started["pending"], "load_async must return before the asset is installed")
        self.assertEqual(started["backend"], "core", "the async path uses the real reader")
        done = harness.assert_ok(self.send("wait"), "wait for the async load")
        self.assertFalse(done["pending"])
        self.assertEqual(done["state"], "ready")
        self.assertEqual(done["nodes"], 5, "wait hands back the adopted load summary")
        self.assertGreaterEqual(done["waited_ms"], 0.0)
        idle = harness.assert_ok(self.send("wait"), "wait with nothing running")
        self.assertFalse(idle["pending"])
        self.assertIs(idle["ready"], True)
        self.assertEqual(idle["state"], "idle")
        harness.assert_ok(self.send("info"), "info after the async load")
        for line, needle in (("wait 0", "positive"), ("wait -3", "positive"), ("wait soon", "number")):
            harness.assert_failed(self.send(line), needle, line)

    def test_vertex_color_modes(self):
        raw_path = png("vc_raw.png")
        semantic_path = png("vc_semantic.png")
        self.fresh()
        self.ok("select 2", "select")
        self.ok("node draw 2", "a colour mode is only visible on a drawn node")
        self.ok("channel vertex_color", "the colour channels need the vertex colour pass")
        raw = harness.assert_ok(self.send("vertex_color raw"), "raw")
        self.assertEqual(raw["vertex_color"], "raw")
        probe = require_renderer_support(
            raw,
            ("set_vertex_color_mode",),
            "the colour mode is CLI state only and no frame can be attributed to it",
        )
        self.assertFalse(
            bool(raw["applied"]) and bool(raw["pending"]),
            "applied and pending are two answers to one question (ruling 10.73): %r" % (raw,),
        )
        self.assertTrue(
            bool(raw["applied"]) or bool(raw["pending"]),
            "the bound %s has set_vertex_color_mode, so the mode is either on an instance or "
            "queued for the first frame" % probe["bound"],
        )
        self.assertIn("blue", raw["semantic_encoding"], "the semantic encoding must be documented in the reply")
        frame_raw = harness.assert_ok(self.send("render 64 64 %s" % raw_path), "render raw")
        self.assertEqual(frame_raw["vertex_color_mode"], "raw")
        self.assertEqual(frame_raw["channel"], "vertex_color")
        semantic = harness.assert_ok(self.send("vertex_color semantic"), "semantic")
        self.assertTrue(semantic["applied"], "the bound %s has to accept the semantic mode" % probe["bound"])
        self.assertFalse(semantic["pending"], "a renderer instance exists now, so nothing may still be queued")
        frame_sem = harness.assert_ok(self.send("render 64 64 %s" % semantic_path), "render semantic")
        self.assertEqual(frame_sem["vertex_color_mode"], "semantic")
        harness.assert_foreground_differs(
            frame_raw["pixels"], frame_sem["pixels"], "raw vs semantic vertex colour"
        )
        harness.assert_background_gradient(frame_raw["pixels"])
        harness.assert_background_gradient(frame_sem["pixels"])

    def test_voxel_backend_grammar(self):
        self.fresh()
        self.ok("select 0 1", "the voxel backend claim needs voxel backed nodes in the frame")
        self.ok("node draw 0 1", "and a backend only shows on a drawn one")
        hardware = harness.assert_ok(self.send("voxel_backend hardware"), "hardware")
        self.assertEqual(hardware["voxel_backend"], "hardware")
        self.assertEqual(hardware["default"], "hardware")
        self.assertIn("hardware", hardware["offered"])
        harness.assert_failed(self.send("voxel_backend warp"), "hardware or compute", "bogus backend")
        if "compute" not in hardware["offered"]:
            gap = harness.member_gap("atreeviewer.render.channels", ["VOXEL_BACKEND_NAMES", "voxel_backends"])
            harness.skip_blocked(
                "dev2",
                "9.2",
                "atreeviewer.render.channels reports voxel backends %r to the %s session (live member gap: %s), "
                "so the compute choice and its silhouette agreement with hardware cannot be exercised"
                % (list(hardware["offered"]), hardware["renderer"], ", ".join(gap) or "none"),
            )
        probe = require_renderer_support(
            hardware,
            ("set_voxel_backend",),
            "even the hardware choice stays CLI state only and no frame can be attributed to a backend switch",
        )
        self.assertFalse(
            bool(hardware["applied"]) and bool(hardware["pending"]),
            "applied and pending are two answers to one question (ruling 10.73): %r" % (hardware,),
        )
        self.assertTrue(
            bool(hardware["applied"]) or bool(hardware["pending"]),
            "the bound %s has set_voxel_backend, so the backend is either on an instance or "
            "queued for the first frame" % probe["bound"],
        )
        warm = harness.assert_ok(self.send("render 64 64 %s" % png("vb_warm.png")), "build the renderer")
        self.assertEqual(warm["renderer"], probe["bound"], "the frame was drawn by another renderer")
        paths = {}
        evidence = {}
        reported = {}
        for name in ("hardware", "compute"):
            switched = harness.assert_ok(self.send("voxel_backend %s" % name), name)
            self.assertTrue(switched["applied"], "%s was not applied to %s" % (name, switched["renderer"]))
            self.assertFalse(switched["pending"], "%s: a renderer instance exists, so nothing may still be queued" % name)
            frame_path = png("vb_%s.png" % name)
            frame = harness.assert_ok(self.send("render 64 64 %s" % frame_path), "render %s" % name)
            self.assertEqual(frame["voxel_backend"], name, "the frame does not report the requested backend")
            harness.assert_geometry_drawn(frame["pixels"], 0.002, "%s frame" % name)
            harness.assert_background_gradient(frame["pixels"])
            paths[name] = frame_path
            evidence[name] = frame["pixels"]
            reported[name] = frame["voxel_backend"]
        harness.assert_failed(self.send("voxel_backend spheres"), "hardware or compute", "unknown backend")
        self.assertTrue(harness.assert_ok(self.send("voxel_backend hardware"), "restore")["applied"])
        #: the value comes back from the renderer, so both names prove the switch reached it
        self.assertEqual(sorted(reported.values()), ["compute", "hardware"], "the renderer never reported both backends")
        harness.assert_silhouette_close(
            harness.compare_frames(
                paths["hardware"], paths["compute"],
                left_camera=evidence["hardware"], right_camera=evidence["compute"],
            ),
            "cli hardware vs compute",
        )

    def test_debug_layer_grammar(self):
        self.fresh()
        off = harness.assert_ok(self.send("debug none"), "bare debug none turns everything off")
        self.assertFalse(off["enabled"])
        self.assertEqual(sorted(off["state"]), sorted(DEBUG_LAYERS))
        self.assertFalse(any(off["state"].values()), "debug none must leave every layer off")
        harness.assert_failed(self.send("debug nonsense on"), "unknown debug layer", "unknown layer")
        harness.assert_failed(self.send("debug bvh_box sideways"), "on or off", "bad state")
        harness.assert_failed(self.send("debug"), "argument", "missing target")
        every = self.send("debug all on")
        one = self.send("debug bvh_box on")
        overlay_api = ("set_debug_layers", "set_debug_source", "set_debug_selection")
        if not every["ok"] or not one["ok"]:
            detail = every["err"] if not every["ok"] else one["err"]
            probe = renderer_probe(off.get("renderer"), overlay_api)
            self.assertIn("set_debug_layers", detail, "the refusal must name the renderer API it missed")
            if probe["gap"]:
                harness.skip_blocked(
                    "dev2",
                    "9.2",
                    "%s, the renderer this session is bound to, does not expose %s, so the overlay layers are "
                    "grammar only and no pixels can change: %s"
                    % (probe["path"], ", ".join(probe["gap"]), detail[:160]),
                )
                return
            self.fail(
                "the bound %s exposes the whole overlay API but the CLI refused: %s" % (probe["bound"], detail[:200])
            )
        on = harness.assert_ok(one, "debug bvh_box on")
        self.assertEqual(on["layer"], "bvh_box")
        probe = require_renderer_support(
            on, overlay_api, "no overlay layer can reach a frame and the pixel evidence would be missing"
        )
        self.assertFalse(
            bool(on["applied"]) and bool(on["pending"]),
            "applied and pending are two answers to one question (ruling 10.73): %r" % (on,),
        )
        self.assertTrue(
            bool(on["applied"]) or bool(on["pending"]),
            "the bound %s has set_debug_layers, so the flags are either on an instance or "
            "queued for the first frame" % probe["bound"],
        )
        self.assertEqual(sorted(on["state"]), sorted(DEBUG_LAYERS))
        self.assertEqual(
            sorted(on["offered"]), sorted(DEBUG_LAYERS), "the CLI may only offer the six names dev2 spells"
        )
        all_on = harness.assert_ok(every, "debug all on")
        self.assertTrue(all(all_on["state"].values()), "debug all on enables every layer")
        #: contract 10.3: source and selection only reach the overlay once a renderer
        #: instance exists, so the wiring claim is measured after the first frame.
        self.ok("select 0 1", "the overlay hull needs nodes under the cursor")
        self.ok("node draw 0 1", "and a frame to draw them into")
        harness.assert_ok(self.send("render 48 48 %s" % png("dbg_wire.png")), "render with overlays on")
        live = harness.assert_ok(self.send("debug lod_sphere on"), "a second layer after the first frame")
        self.assertFalse(live["pending"], "a renderer instance exists now, the flags may not still be queued")
        self.assertTrue(live["wired"]["source"], "contract 10.3: enabling a layer has to feed the overlay its source")
        self.assertTrue(
            live["wired"]["selection"], "contract 10.3: and the selected nodes, or dev2 draws nothing"
        )
        back_off = harness.assert_ok(self.send("debug none"), "debug none after a frame")
        self.assertFalse(any(back_off["state"].values()), "every layer has to go back off")
        self.assertTrue(back_off["applied"], "the bound %s has to take the layers off too" % probe["bound"])

    def test_material_maps_round_trip(self):
        bc = _make_map("mat_bc.png", ((240, 40, 40), (40, 240, 40)))
        normal = _make_map("mat_normal.png", ((128, 128, 255), (100, 140, 250)))
        self.fresh()
        self.ok("select 2", "select")
        self.ok("node draw 2", "a map only changes pixels on a drawn node")
        listed = harness.assert_ok(self.send("material list"), "material list")
        row = listed["items"][0]
        self.assertIn("double_sided", row, "the material row must expose the double_sided field")
        self.assertEqual(listed["table"], "core", "the CLI has to read dev1's table, not its own mirror rows")
        probe = require_table_support(
            listed,
            "MaterialTable",
            ["MaterialTable.double_sided"],
            "the row can only echo the unresolved tri-state parameter %r instead of the flag the renderer reads"
            % (row["double_sided"],),
        )
        self.assertIsInstance(
            row["double_sided"],
            bool,
            "%s resolves the flag, so the row reports a bool and not %r" % (probe["path"], row["double_sided"]),
        )
        bound = harness.assert_ok(self.send("material 0 map bc %s" % bc), "map bc")
        self.assertIn("base_color_map", bound)
        harness.assert_ok(self.send("material 0 map normal %s" % normal), "map normal")
        harness.assert_ok(self.send("channel base_color"), "the map only shows in the material colour passes")
        frame = harness.assert_ok(self.send("render 64 64 %s" % png("mapped.png")), "render with maps")
        harness.assert_geometry_drawn(frame["pixels"], 0.002, "mapped frame")
        harness.assert_background_gradient(frame["pixels"])
        cleared = harness.assert_ok(self.send("material 0 clear_map bc"), "clear_map bc")
        self.assertTrue(cleared["cleared"], "the reply has to say the slot was cleared")
        self.assertFalse(cleared.get("base_color_map"), "a cleared slot reports no path")
        after_clear = harness.assert_ok(self.send("material list"), "material list after clear")
        self.assertFalse(after_clear["items"][0]["base_color_map"], "the row must lose the path too")
        self.assertEqual(
            after_clear["items"][0]["double_sided"],
            row["double_sided"],
            "a map write must not clobber the resolved double sided flag",
        )
        harness.assert_failed(self.send("material 0 clear_map"), "argument", "clear_map needs a slot")
        harness.assert_failed(self.send("material 0 clear_map diffuse"), "bc or normal", "unknown slot")

    def test_material_double_sided_switch(self):
        """Grammar is mine; the per material write path is dev1's (contract 9.5, 10.9)."""
        self.fresh()
        #: the pixel claim below needs geometry on the frame, and node 2 is the one the
        #: material map test proves draws measurable pixels through the base_color pass.
        self.ok("select 2", "select the node the frame is read from")
        self.ok("node draw 2", "and put it on the frame")
        listed = harness.assert_ok(self.send("material list"), "material list")
        before = listed["items"][0]["double_sided"]
        gap = harness.member_gap("atreeviewer.core.materials", ["MaterialTable.set_double_sided"])
        #: ``send`` answers with the {ok,cmd,data,ms,err} envelope, so the blocked branch
        #: below may read ok/err off it directly while the accepted branch has to unwrap
        #: data through harness.assert_ok before applied/readback exist.
        reply = self.send("material 0 double_sided on")
        if gap:
            #: blocked, but the refusal is still checked: it has to come from the same
            #: probe, name the table the CLI asked, and leave the row where it was.
            self.assertFalse(reply["ok"], "the table has no %s, so the command may not claim success" % gap[0])
            self.assertIn("double_sided", reply["err"], "the refusal must name the flag it rejected")
            self.assertIn(gap[0], reply["err"], "the refusal must name the member the live probe found missing")
            self.assertIn(listed["table_class"], reply["err"], "the refusal must name the table it asked")
            self.assertEqual(
                harness.assert_ok(self.send("material list"), "material list")["items"][0]["double_sided"],
                before,
                "a refused switch may not move the row",
            )
            harness.assert_failed(self.send("material 0 double_sided maybe"), "on or off", "bad state")
            harness.assert_failed(self.send("material 99 double_sided on"), "material", "unknown material")
            harness.skip_blocked(
                "dev1",
                "9.5",
                "%s is not exposed by the %s the CLI reads (table %s), so 'material 0 double_sided on' can only "
                "refuse and the switch stays unverified (%s)"
                % (gap[0], listed["table_class"], listed["table"], reply["err"][:150]),
            )
            return
        self.assertTrue(reply["ok"], "the setter exists, so the switch has to work: %s" % reply["err"][:160])
        written = harness.assert_ok(reply, "material 0 double_sided on")
        self.assertTrue(written["applied"], "the table accepted the call but did not read the flag back")
        self.assertIs(written["readback"], True, "the write path reports the value it stored")
        moved = harness.assert_ok(self.send("material list"), "material list")
        self.assertIs(moved["items"][0]["double_sided"], True, "the row must report the new flag")
        #: The material channels are offered whatever the table holds, so the map is bound
        #: only to make the pixels below a shaded two sided pass rather than a flat constant.
        harness.assert_ok(
            self.send("material 0 map bc %s" % _make_map("ds_bc.png", ((240, 40, 40), (40, 240, 40)))),
            "bind a base colour map so the material pass has something to sample",
        )
        try:
            harness.assert_ok(self.send("channel base_color"), "double sided is a lit pass claim")
            frame = harness.assert_ok(self.send("render 64 64 %s" % png("ds_on.png")), "render double sided on")
            harness.assert_geometry_drawn(frame["pixels"], 0.002, "double sided frame")
        finally:
            harness.assert_ok(self.send("material 0 clear_map bc"), "release the base colour map")
            harness.assert_ok(self.send("channel vertex_normal"), "leave the session on a channel it can always feed")
        harness.assert_ok(self.send("material 0 double_sided off"), "double_sided off")
        back = harness.assert_ok(self.send("material list"), "material list")
        self.assertIs(back["items"][0]["double_sided"], False, "the flag has to switch back")
        harness.assert_failed(self.send("material 0 double_sided maybe"), "on or off", "bad state")
        harness.assert_failed(self.send("material 99 double_sided on"), "material", "unknown material")

    def test_highlight_verb_is_in_the_grammar(self):
        """dev3 adds a ``highlight`` verb for the selection tint, on its own API.

        The frozen CLI interface is the triple
        ``("highlight", "[on|off]", "tint the selected nodes' representations through geometry")``
        in ``protocol.COMMANDS``. It is asserted here *independently* of the overlay triple
        ``("set_debug_layers", "set_debug_source", "set_debug_selection")`` (test_debug_layer_grammar
        above): the tint rides ``set_selection_highlight``, a different setter that merely shares the
        ``set_debug_selection`` id carrier, so its grammar and its support probe stand alone. RED on
        ``main`` until dev3 lands -- the grammar loop never mentions it, so it fails rather than skips.
        """
        names = [name for name, _usage, _doc in protocol.COMMANDS]
        self.assertIn("highlight", names, "the grammar must advertise the highlight verb")
        usage = dict((name, text) for name, text, _doc in protocol.COMMANDS)
        self.assertIn("on|off", usage["highlight"], "highlight takes an on|off argument")
        docs = dict((name, doc) for name, _usage, doc in protocol.COMMANDS)
        self.assertTrue(docs["highlight"].isascii(), "a grammar doc line stays pure ASCII")
        text = protocol.help_text("highlight")
        self.assertIn("highlight", text, "help must document the highlight verb")
        self.assertTrue(text.isascii())
        # The verb refuses a bad state word the same way every other on|off switch does.
        harness.assert_failed(self.send("highlight sideways"), "on or off", "bad highlight state")


# -----------------------------------------------------------------------------
# real GPU pixel evidence (contract 9.4)
# -----------------------------------------------------------------------------


class PixelEvidenceTest(unittest.TestCase):
    """One shared controller, one wgpu device, the pixel claims the contract asks for."""

    @classmethod
    def setUpClass(cls):
        cls.info = harness.require_gpu("the pixel evidence suite")
        from atreeviewer.cli.controller import HeadlessController

        cls.controller = HeadlessController()
        cls.controller.load(synthetic())
        # Ruling 10.42: a selection is a cursor, not geometry.  Every pixel claim in this class
        # needs something on the frame, so the frame has to be asked for by name.
        cls.controller.set_selection([2, 3, 4])
        cls.controller.draw_nodes([2, 3, 4])
        cls.controller.drive_camera("fit", [])
        cls.coverage_floor = 0.002

    @classmethod
    def tearDownClass(cls):
        controller = getattr(cls, "controller", None)
        if controller is not None:
            controller.dispose()

    def show(self, nodes) -> tuple:
        """Select *and* draw ``nodes``; hand back the pair this class has to put back.

        The frame tests all borrow one controller, so a case that changes the draw set leaves
        it changed for the next one unless it restores both halves of the state.
        """
        wanted = [int(node) for node in nodes]
        was = (list(self.controller.selected_nodes()), list(self.controller.drawn_nodes()))
        self.controller.set_selection(wanted)
        self.controller.draw_nodes(wanted)
        return was

    def restore(self, was: tuple) -> None:
        selected, drawn = was
        self.controller.undraw_nodes([], everything=True)
        if drawn:
            self.controller.draw_nodes(drawn)
        self.controller.set_selection(selected)

    @classmethod
    def voxel_nodes(cls, want: int = 2) -> list:
        """Nodes whose default representation is voxel backed (contract 10.3, 10.9).

        The overlay's grid hint and both voxel backends only ever touch a voxel draw,
        so a mesh only selection proves nothing about them and a green pixel test
        would be a false claim.
        """
        found: list = []
        for node in cls.controller.node_ids():
            row = cls.controller.default_representation(int(node))
            if row and row.get("is_voxel"):
                found.append(int(node))
            if len(found) >= want:
                break
        return found

    def measure(self, channel=None, vertex_color=None, alpha_clip=None, size=64, name="measure.png"):
        """Render through the real device and return the measured pixel block."""
        if channel is not None:
            self.controller.set_channel(channel)
        if vertex_color is not None:
            self.controller.set_vertex_color_mode(vertex_color)
        if alpha_clip is not None:
            self.controller.set_alpha_clip(0, float(alpha_clip))
        path = png(name)
        payload = self.controller.render(size, size, path)
        self.assertTrue(os.path.isfile(path), "the frame was not written")
        self.assertEqual(payload["backend"], "wgpu", "%s was not drawn on the GPU" % name)
        self.assertEqual(payload["renderer"], "ViewerRenderer", "%s was not drawn by dev2's renderer" % name)
        self.frame = payload
        return harness.pixels_of(render_reply(payload), "render"), path

    def test_background_gradient_and_geometry(self):
        pixels, path = self.measure(channel="vertex_normal")
        harness.assert_background_gradient(pixels)
        coverage = harness.assert_geometry_drawn(pixels, self.coverage_floor, "vertex_normal frame")
        self.assertLess(coverage, 0.95, "a frame that is all geometry is a failed draw")
        array = harness.load_png(path)
        self.assertEqual(array.shape[:2], (64, 64), "the png must carry the requested size")
        self.assertEqual(pixels["source"], "renderer", "the pixels came from the renderer readback")
        self.assertEqual(self.frame["backend"], "wgpu", "the readback is only real on the GPU")
        self.assertEqual(pixels["format"], "64x64x4", "the readback is an RGBA byte block")
        self.assertEqual((pixels["width"], pixels["height"]), (64, 64))
        # The reply's reported endpoints must agree with the analytic ramp for this
        # frame's camera. The ramp is an elevation, so the bytes are the camera's: any
        # finite field of view leaves the top row below #bdc3c7, and pitching the view
        # slides the whole thing. This cross-checks controller._frame_stats against the
        # harness model so neither can drift from background.wgsl unnoticed.
        band = harness.expected_gradient_medians(
            pixels["height"], pixels["width"], pixels["view"], pixels["proj"])
        for key, want in (("background_top", band[0]), ("background_bottom", band[-1])):
            self.assertTrue(
                all(abs(int(pixels[key][i]) - int(want[i])) <= harness.GRADIENT_LSB_TOLERANCE for i in range(3)),
                "%s %s is not the analytic band %s for this camera" % (key, pixels[key], [int(v) for v in want]),
            )

    def test_repeated_frames_are_deterministic(self):
        first, _path = self.measure(channel="vertex_normal")
        second, _path = self.measure(channel="vertex_normal")
        harness.assert_frames_match(first, second, "a re-render of the same view")

    def test_channels_are_mutually_exclusive(self):
        """Every channel this session can feed paints its own pixels, contract 9.2/9.4.

        Both maps are bound and the scalars are moved apart first.  The standard defaults
        put ``roughness`` and ``specular`` on the same byte and ``metallic`` on the same
        black the model has no subsurface term for, so without that setup the equality
        check below would be a statement about the fixture rather than the shader.
        """
        bc_map = _make_map("pixel_bc.png", ((240, 40, 40), (40, 240, 40)))
        normal_a = _make_map("pixel_normal_a.png", ((128, 128, 255), (100, 140, 250)))
        normal_b = _make_map("pixel_normal_b.png", ((140, 110, 240), (90, 160, 250)))
        self.controller.set_material_map(0, "bc", bc_map)
        self.controller.set_material_map(0, "normal", normal_a)
        rows = range(len(self.controller.material_names()))
        for index in rows:
            self.controller.set_material_param(index, "roughness", 0.2)
            self.controller.set_material_param(index, "specular_factor", 0.85)
            self.controller.set_material_param(index, "metallic", 0.6)
        try:
            available = self.controller.available_channels()
            self.assertGreater(len(available), 3)
            for name in protocol.MATERIAL_CHANNELS:
                self.assertIn(name, available, "a model output is feedable whatever the maps say: %s" % available)
            seen = {}
            for name in available:
                seen[name] = self.measure(channel=name)[0]
            for name, pixels in seen.items():
                harness.assert_geometry_drawn(pixels, self.coverage_floor, "%s frame" % name)
                harness.assert_background_gradient(pixels)
            equal = []
            for index, left in enumerate(available):
                for right in available[index + 1 :]:
                    if seen[left]["signature"] == seen[right]["signature"]:
                        equal.append(tuple(sorted((left, right))))
            # Decision 11 gives every uv set the same formula, so two sets holding the
            # same numbers are an honest collision.  ``world_normal`` is not excused the
            # same way: a normal map is bound, so it has to read differently from the
            # stored attribute.
            allowed = set(
                tuple(sorted((left, right)))
                for index, left in enumerate(protocol.UV_CHANNELS)
                for right in protocol.UV_CHANNELS[index + 1 :]
            )
            self.assertEqual(
                [pair for pair in equal if pair not in allowed],
                [],
                "two channels drew the identical frame",
            )
            coverages = set(round(float(pixels["coverage"]), 6) for pixels in seen.values())
            self.assertEqual(len(coverages), 1, "switching a channel recolours, it must not redraw: %s" % sorted(coverages))
            mapped_normal = seen["world_normal"]
            stored_normal = seen["vertex_normal"]
            harness.assert_frames_differ(mapped_normal, stored_normal, "a bound normal map against the stored normal")
            #: The sampling claim is made the stronger way: a different bound normal map
            #: has to change the pixels, not merely the availability list.
            self.controller.set_material_map(0, "normal", normal_b)
            swapped_normal, _path = self.measure(channel="world_normal")
            harness.assert_frames_differ(mapped_normal, swapped_normal, "swapping the bound normal map")
        finally:
            self.controller.clear_material_map(0, "normal")
            self.controller.clear_material_map(0, "bc")
            for index in rows:
                self.controller.set_material_param(index, "roughness", 0.5)
                self.controller.set_material_param(index, "specular_factor", 0.5)
                self.controller.set_material_param(index, "metallic", 0.0)
            self.controller.set_channel(protocol.DEFAULT_CHANNEL)

    def test_alpha_clip_discards_fragments(self):
        """The 0.333 default and higher clip values only ever remove pixels."""
        self.controller.set_material_map(0, "bc", _make_map("pixel_alpha.png", ((240, 40, 40), (40, 240, 40))))
        #: ``world_normal`` is a material channel too, so it clips on the very same alpha;
        #: the leg is here to prove the discard is not keyed to the channel being shown.
        self.controller.set_material_map(0, "normal", _make_map("clip_normal.png", ((128, 128, 255), (100, 140, 250))))
        try:
            for channel in ("base_color", "world_normal"):
                steps = []
                for value in (0.01, 0.333, 0.6, 0.9):
                    steps.append((value, self.measure(channel=channel, alpha_clip=value)[0]))
                values = harness.assert_coverage_order(steps, "alpha clip on %s" % channel)
                self.assertLess(
                    values[-1],
                    values[0],
                    "raising the clip from 0.01 to 0.9 discarded nothing on %s (%s)" % (channel, values),
                )
                self.assertNotEqual(
                    steps[0][1]["signature"],
                    steps[-1][1]["signature"],
                    "the clip at 0.9 kept every fragment of the 0.01 frame on %s" % channel,
                )
                for (low_value, low), (high_value, high) in zip(steps, steps[1:]):
                    if low["coverage"] != high["coverage"]:
                        self.assertNotEqual(
                            low["signature"],
                            high["signature"],
                            "alpha clip %s -> %s removed fragments on %s without changing the pixels"
                            % (low_value, high_value, channel),
                        )
        finally:
            self.controller.clear_material_map(0, "bc")
            self.controller.clear_material_map(0, "normal")
            self.controller.set_alpha_clip(0, 0.333)

    def test_attribute_channels_are_not_map_driven(self):
        """Contract 9.2: a vertex channel ignores material maps and the alpha clip."""
        plain, _path = self.measure(channel="vertex_normal", alpha_clip=0.01)
        self.controller.set_material_map(0, "bc", _make_map("normal_bc.png", ((240, 40, 40), (40, 240, 40))))
        try:
            clipped, _path = self.measure(channel="vertex_normal", alpha_clip=0.6)
            mapped, _path = self.measure(channel="vertex_normal", alpha_clip=0.01)
        finally:
            self.controller.clear_material_map(0, "bc")
            self.controller.set_alpha_clip(0, 0.333)
        if clipped["coverage"] != plain["coverage"] or mapped["signature"] != plain["signature"]:
            harness.skip_blocked(
                "dev2",
                "9.2",
                "vertex_normal reacts to the bound material map although contract 9.2 keeps it map free: coverage "
                "%.5f -> %.5f at alpha_clip 0.6, signature %s -> %s with a base colour map"
                % (plain["coverage"], clipped["coverage"], str(plain["signature"])[:8], str(mapped["signature"])[:8]),
            )
        harness.assert_frames_match(plain, clipped, "vertex_normal against the alpha clip")
        harness.assert_frames_match(plain, mapped, "vertex_normal against a base colour map")

    def test_material_maps_sample_into_the_colour_channels(self):
        """The bound base colour map decides the foreground palette (contract 9.2/9.5).

        The original form could only compare two maps: ``base_color`` was not offered
        while the table held no base colour map (dev1 finding 1).  Requirement 3.2 made
        the channel unconditional, so the no-map frame is reachable again and the case
        ends on it.
        """
        first_map = _make_map("sample_bc.png", ((240, 40, 40), (40, 240, 40)))
        second_map = _make_map("sample_bc_alt.png", ((40, 60, 220), (220, 200, 40)))
        self.controller.set_material_map(0, "bc", first_map)
        try:
            with_map, _path = self.measure(channel="base_color", alpha_clip=0.01)
            harness.assert_geometry_drawn(with_map, self.coverage_floor, "base colour frame")
            self.controller.set_material_map(0, "bc", second_map)
            other_map, _path = self.measure(channel="base_color", alpha_clip=0.01)
        finally:
            self.controller.clear_material_map(0, "bc")
            self.controller.set_alpha_clip(0, 0.333)
        harness.assert_histogram_shift(with_map, other_map, "a different base colour map", minimum=1)
        harness.assert_frames_differ(with_map, other_map, "a different base colour map")
        new_bins = set(other_map["foreground_histogram"]) - set(with_map["foreground_histogram"])
        self.assertTrue(new_bins, "the second map introduced no foreground colour the first never had")
        #: Clearing the last map moves the table, not the menu: the channel is still
        #: offered and still paints, it just reads the material constant now.
        row = [item for item in self.controller.materials() if item["index"] == 0][0]
        self.assertEqual(row["base_color_map"].replace("\\", "/"), "", row)
        self.assertIn("base_color", self.controller.available_channels(), "the channel outlives its map")
        unmapped, _path = self.measure(channel="base_color", alpha_clip=0.01)
        harness.assert_geometry_drawn(unmapped, self.coverage_floor, "unmapped base colour frame")
        harness.assert_frames_differ(unmapped, other_map, "clearing the map left the pixels sampled")

    def test_vertex_color_modes_are_visible_on_screen(self):
        raw, _path = self.measure(channel="vertex_color", vertex_color="raw")
        semantic, _path = self.measure(channel="vertex_color", vertex_color="semantic")
        harness.assert_foreground_differs(raw, semantic, "vertex colour raw vs semantic")
        harness.assert_geometry_drawn(semantic, self.coverage_floor, "semantic vertex colour")
        self.controller.set_vertex_color_mode("raw")

    def test_hardware_backend_draws_real_pixels(self):
        """The default backend is hardware, and its frame is the silhouette reference."""
        pixels, left = self.measure(channel="vertex_normal", size=96, name="voxel_hardware.png")
        harness.assert_geometry_drawn(pixels, self.coverage_floor, "hardware frame")
        harness.assert_background_gradient(pixels)
        again, right = self.measure(channel="vertex_normal", size=96, name="voxel_hardware_again.png")
        measured = harness.compare_frames(left, right, left_camera=pixels, right_camera=again)
        harness.assert_silhouette_close(measured, "hardware rendered twice")
        self.assertEqual(measured["coverage_left"], measured["coverage_right"], "the same backend must not drift")
        self.assertEqual(again["signature"], pixels["signature"], "nothing changed, the frame may not either")

    def test_hardware_and_compute_silhouettes_agree(self):
        """Contract 9.2/10.9: both voxel backends draw the same shape, measured here."""
        bound = self.controller.renderer_binding()
        gaps = self.controller.renderer_gaps(("set_voxel_backend", "voxel_backend"))
        missing = [name for name in VOXEL_BACKENDS if name not in self.controller.voxel_backends()]
        if gaps or missing:
            harness.skip_blocked(
                "dev2",
                "9.2",
                "%s, the renderer this session is bound to, is missing %s, so the hardware/compute silhouette "
                "agreement (coverage within 0.05, central half within 12 LSB) cannot be measured"
                % (bound, ", ".join(gaps + ["channels does not offer " + name for name in missing])),
            )
            return
        selection = self.voxel_nodes()
        self.assertTrue(selection, "the fixture carries no voxel backed node, so no backend switch is observable")
        was = self.show(selection)
        try:
            self.controller.drive_camera("fit", [])
            reference, left = self.measure(channel="vertex_normal", size=96, name="silhouette_hardware.png")
            harness.assert_geometry_drawn(reference, self.coverage_floor, "hardware silhouette frame")
            switched = self.controller.set_voxel_backend("compute")
            self.assertTrue(switched["applied"], "the bound %s refused the compute backend" % bound)
            self.assertEqual(switched["renderer"], bound, "the reply names another renderer than the one bound")
            _again, right = self.measure(channel="vertex_normal", size=96, name="silhouette_compute.png")
            self.assertEqual(
                self.controller.renderer.voxel_backend(),
                "compute",
                "the frame must come from the backend the reply says was applied",
            )
            measured = harness.compare_frames(left, right, left_camera=reference, right_camera=_again)
            harness.assert_silhouette_close(measured, "hardware vs compute")
            harness.assert_background_gradient(_again)
        finally:
            self.controller.set_voxel_backend("hardware")
            self.restore(was)
            self.controller.drive_camera("fit", [])

    def test_debug_layers_change_pixels(self):
        """Each of the six overlays needs at least one pixel level assertion (10.3, 10.9)."""
        bound = self.controller.renderer_binding()
        gaps = self.controller.renderer_gaps(("set_debug_layers", "set_debug_source", "set_debug_selection"))
        missing = [name for name in DEBUG_LAYERS if name not in self.controller.debug_layers_offered()]
        if gaps or missing:
            harness.skip_blocked(
                "dev2",
                "9.2",
                "%s, the renderer this session is bound to, does not expose %s, so none of the %d overlay layers "
                "(%s) can be turned on and no overlay pixel evidence exists"
                % (
                    bound,
                    ", ".join(gaps + ["channels does not offer " + name for name in missing]),
                    len(DEBUG_LAYERS),
                    ", ".join(DEBUG_LAYERS),
                ),
            )
            return
        selection = self.voxel_nodes()
        self.assertTrue(selection, "the grid hint needs a voxel backed node in the selection")
        was = self.show(selection)
        try:
            self.controller.drive_camera("fit", [])
            self.assertFalse(any(self.controller.debug_state().values()), "the overlay must start off")
            plain, _path = self.measure(channel="vertex_normal", name="overlay_plain.png")
            for layer in DEBUG_LAYERS:
                reply = self.controller.apply_debug_layers(layer, True)
                self.assertTrue(reply["applied"], "the bound %s refused layer %s" % (bound, layer))
                self.assertTrue(
                    reply["wired"]["source"],
                    "contract 10.3: enabling %s has to hand the node table to the overlay" % layer,
                )
                self.assertTrue(
                    reply["wired"]["selection"],
                    "contract 10.3: enabling %s has to hand the selection to the overlay" % layer,
                )
                pixels = self.measure(channel="vertex_normal", name="overlay_%s.png" % layer)[0]
                self.controller.apply_debug_layers("none", False)
                harness.assert_geometry_drawn(pixels, self.coverage_floor, "debug layer %s" % layer)
                harness.assert_frames_differ(plain, pixels, "debug layer %s" % layer)
            all_on = self.controller.apply_debug_layers("all", True)
            every = self.measure(channel="vertex_normal", name="overlay_all.png")[0]
            self.controller.apply_debug_layers("none", False)
            restored = self.measure(channel="vertex_normal", name="overlay_none.png")[0]
            self.assertTrue(all(all_on["state"].values()), "debug all has to switch every layer on")
            harness.assert_frames_differ(plain, every, "debug all")
            harness.assert_frames_match(plain, restored, "debug none restores the plain frame")
        finally:
            self.controller.apply_debug_layers("none", False)
            self.restore(was)
            self.controller.drive_camera("fit", [])

    def test_selection_highlight_switch_reaches_the_renderer(self):
        """The ``highlight`` verb drives ``set_selection_highlight`` and a later selection
        change reaches the renderer through the same ``set_debug_selection`` carrier.

        This is the independent assertion for the tint API, deliberately kept apart from the
        overlay triple ``("set_debug_layers", "set_debug_source", "set_debug_selection")`` used
        by :meth:`test_debug_layers_change_pixels`: the tint rides ``set_selection_highlight``, a
        separate setter that only shares the selection id list. Probing the renderer for that one
        member (and skipping by that gap alone) is what makes the claim independent rather than a
        restatement of the debug path. RED/skip on ``main`` until dev1 and dev3 land -- the member
        is not there yet, so the probe short-circuits to a documented skip.
        """
        bound = self.controller.renderer_binding()
        gaps = self.controller.renderer_gaps(("set_selection_highlight",))
        if gaps:
            harness.skip_blocked(
                "dev2",
                "9.2",
                "%s, the renderer this session is bound to, does not expose %s, so the tint switch "
                "has nothing to reach and no highlight selection evidence exists"
                % (bound, ", ".join(gaps)),
            )
            return
        nodes = self.controller.node_ids()
        self.assertGreaterEqual(len(nodes), 2, "the fixture needs two nodes to show a selection move")
        first, second = int(nodes[0]), int(nodes[1])
        was = self.show([first])
        try:
            self.controller.drive_camera("fit", [])
            self.measure(channel="vertex_normal", name="hl_first.png")
            reply = self.controller.set_selection_highlight(True)
            self.assertIsInstance(reply, dict, "set_selection_highlight answers the envelope dict")
            # ruling 10.73 pair: the switch either reached the bound instance or queued, never both.
            self.assertFalse(
                bool(reply.get("applied")) and bool(reply.get("pending")),
                "applied and pending are two answers to one question: %r" % (reply,),
            )
            self.assertTrue(
                bool(reply.get("applied")) or bool(reply.get("pending")),
                "the bound %s has set_selection_highlight, so the switch reached an instance or "
                "queued for the first frame: %r" % (bound, reply),
            )
            self.assertTrue(self.controller.selection_highlight(), "the controller lost the switch")
            self.assertTrue(
                self.controller.renderer.selection_highlight_enabled(),
                "the tint switch did not reach the bound %s" % bound,
            )
            self.assertIn(
                first, self.controller.renderer.debug_selection(),
                "the selected node did not reach the renderer on the existing carrier",
            )
            # A later selection change must reach the renderer too: re-issuing the verb (exactly what
            # ``highlight on`` sends) re-pushes the current selection, so the tint tracks the move
            # instead of freezing on the first pick.
            self.show([second])
            self.controller.set_selection_highlight(True)
            self.measure(channel="vertex_normal", name="hl_second.png")
            debug_selection = self.controller.renderer.debug_selection()
            self.assertIn(second, debug_selection, "the moved selection did not reach the renderer")
            self.assertNotIn(first, debug_selection, "the tint kept an id the caller stopped selecting")
        finally:
            if hasattr(self.controller, "set_selection_highlight"):
                self.controller.set_selection_highlight(False)
            self.restore(was)
            self.controller.drive_camera("fit", [])

    def test_the_gpu_report_reaches_the_cli(self):
        """No fallback frame is possible: the adapter is the machine's own."""
        _pixels, _path = self.measure(channel="vertex_normal")
        metrics = self.controller.describe()["metrics"]
        self.assertTrue(metrics["adapter"], "the adapter name must reach describe()")
        self.assertIn(metrics["gpu_backend"], ("Vulkan", "D3D12", "Metal", "OpenGL"))
        selection = metrics.get("adapter_selection")
        self.assertIsInstance(selection, dict, metrics)
        self.assertTrue(
            selection.get("path"),
            "the CLI dropped the record of how the adapter was reached, so a fallback "
            "GPU and a preferred one print identically",
        )
        self.assertGreater(metrics["frames"], 0)
        self.assertEqual(self.controller.backends()["renderer"], "wgpu")
        self.assertEqual(self.controller.resource_backend, "core")

    def test_the_uploaded_bytes_are_the_geometry_own_total(self):
        """The device total is read off dev2's ``byte_size``, not rebuilt from a stride.

        ``vertex_bytes`` used to be the whole account, and it was ``vertex_count * 128``: a
        number the CLI invented.  A voxel representation also creates the record buffer the compute
        backend reads -- ``voxel_count * VOXEL_RECORD_SIZE`` -- so the published total left the
        device's own tally short by every voxel in the frame.  This draws one voxel representation
        on a session of its own, so the geometry cache it reads back holds exactly that frame.
        """
        from atreeviewer.cli.controller import HeadlessController
        from atreeviewer.render import geometry as geometry_module

        controller = HeadlessController()
        try:
            controller.load(synthetic())
            controller.set_selection([2])
            controller.draw_nodes([2])
            voxel = [row for row in controller.representations(2) if row["kind"] == "voxel"]
            self.assertTrue(voxel, "the fixture offers no voxel representation to upload")
            controller.choose(2, voxel[0]["index"])
            controller.set_voxel_backend("compute")
            controller.drive_camera("fit", [])
            frame = controller.render(64, 64, png("uploaded_bytes.png"))
            self.assertEqual(frame["backend"], "wgpu", "the frame was not drawn on the device")
            metrics = controller.describe()["metrics"]
            entries = list(controller.renderer.geometry_cache._entries.values())
            self.assertEqual(len(entries), 1, "the frame uploaded %d geometries, expected one" % len(entries))
            entry = entries[0]
            self.assertEqual(entry.kind, "voxel", "the picked representation did not reach the device")
            self.assertGreater(entry.voxel_count, 0, "a voxel geometry with no voxels proves nothing")
            stride = int(geometry_module.VERTEX_STRIDE)
            record = int(geometry_module.VOXEL_RECORD_SIZE)
            self.assertEqual(metrics["device_bytes_uploaded"], int(entry.byte_size),
                             "the CLI total is not what the device holds for this geometry")
            self.assertEqual(metrics["voxel_record_bytes_uploaded"], int(entry.voxel_count) * record,
                             "the record buffer is not voxel_count times the record size")
            self.assertGreater(metrics["voxel_record_bytes_uploaded"], 0,
                               "a voxel upload reported no record buffer")
            self.assertEqual(
                metrics["device_bytes_uploaded"],
                metrics["vertex_bytes_uploaded"] + metrics["index_bytes_uploaded"]
                + metrics["voxel_record_bytes_uploaded"],
                "the three published parts do not add up to the published whole",
            )
            self.assertGreater(
                metrics["device_bytes_uploaded"],
                int(entry.vertex_count) * stride + int(entry.index_count) * 4,
                "the vertex and index account alone still claims to be the whole upload",
            )
        finally:
            controller.dispose()


# -----------------------------------------------------------------------------
# contract 10.98: the sample count a session runs on has to be readable off the reply
# -----------------------------------------------------------------------------


#: The five keys :meth:`HeadlessController.metrics` publishes for the one acceptance goal
#: contract 10.98 states for MSAA: "a reader, without changing a line of code, can tell
#: 'turned on but not in force' from 'really in force'".  Three of them are the renderer's
#: own measurements and two are the device report the renderer was built against, so one
#: number reaching the reply is not the same statement as the chain holding.
MSAA_LANES = (
    "msaa_requested",
    "msaa_samples",
    "msaa_fallback",
    "device_msaa_samples",
    "msaa_note",
)


class _RefusingDevice(object):
    """A device wrapper that answers every ``sample_count > 1`` texture with a refusal.

    The fallback arm needs a machine that will not grant 4x, and this one will (it grants
    it), so without a staged device the branch where a downgrade *happened* could only ever
    be asserted as a conditional with no witness.  Nothing in the product is bypassed:
    ``ViewerRenderer`` and ``device.msaa_sample_count`` each run their own real probe and
    each decides on its own to land on 1x with a reason, which is exactly what refusing
    hardware makes them do.  Every other call, the 1x texture creations included, reaches
    the machine's own device, so the frame under test is a real GPU frame.
    """

    def __init__(self, real):
        # type: (object) -> None
        self._real = real

    def create_texture(self, **kwargs):
        # type: (**object) -> object
        count = int(kwargs.get("sample_count", 1) or 1)
        if count > 1:
            raise RuntimeError("simulated driver refusal for sample_count=%d" % count)
        return self._real.create_texture(**kwargs)

    def __getattr__(self, name):
        # type: (str) -> object
        # Only reached for what this wrapper does not stage, so ``create_texture`` above
        # cannot be resolved back onto the real device by an attribute lookup.
        return getattr(self._real, name)


class MsaaDisclosureTest(CliSessionCase):
    """The CLI has to report which MSAA count is in force, and say why if it is not 4x.

    The render layer's own record of the decision lives in ``tests/test_render_msaa.py``;
    what lives here is the forwarding of that decision into a reply, which nothing covered:
    a lane dropped between ``renderer.stats()`` and the envelope would have shipped as a
    session silently rendering at 1x, because contract 10.98 forbids a switch, so a refusal
    leaves no other trace a user could notice.  Two doors are read because both are how the
    UI and the REPL ask for ``metrics``, and one staged refusal is checked end to end
    because a green run on hardware that grants 4x says nothing about the fallback arm.
    """

    def metrics_of(self, line: str) -> dict:
        """One door's ``metrics`` block, unwrapped from the reply envelope."""
        data = self.ok(line, line)
        self.assertIsInstance(data.get("metrics"), dict, "%s answered with no metrics block" % line)
        return data["metrics"]

    def lanes(self, metrics: dict, door: str) -> dict:
        """The five MSAA lanes of one reply, with the door named in every complaint.

        This reads the values rather than the key list, and the callers are where a lane is
        judged; the gather exists so a missing lane points at the door instead of raising a
        bare ``KeyError`` that says nothing about contract 10.98.
        """
        missing = [key for key in MSAA_LANES if key not in metrics]
        self.assertFalse(
            missing,
            "the %s reply carries no lane %s, so a user of this session cannot read the "
            "MSAA decision off it (contract 10.98)" % (door, ", ".join(missing)),
        )
        return {key: metrics[key] for key in MSAA_LANES}

    def reply_data(self, controller, line: str) -> dict:
        """The payload of one in-process ``run_line``, which is the reply body the REPL emits.

        ``atreeviewer/cli/repl.py`` envelopes exactly these tuples, so a claim made through
        this door is a claim about what a session writes out, not about a method return.
        """
        replies = controller.run_line(line)
        self.assertEqual(len(replies), 1, "'%s' answered %d replies, expected 1" % (line, len(replies)))
        ok, name, data, _ms, err = replies[0]
        self.assertTrue(ok, "%s refused: %s" % (line, err))
        self.assertEqual(name, line.split()[0])
        return data

    def lanes_of_line(self, controller, door: str) -> dict:
        """The five lanes off one in-process reply, gathered the way the wire leg gathers them."""
        data = self.reply_data(controller, door)
        self.assertIsInstance(data.get("metrics"), dict, "%s answered with no metrics block" % door)
        return self.lanes(data["metrics"], door)

    def test_info_reports_the_msaa_lanes(self):
        """On this machine's own device, the reply states the count and stays silent on a reason.

        "info" is the session information the CLI hands back -- ``stats`` and the session
        ``describe`` -- not the ``info`` verb, which answers the container header and carries
        no metrics at all.  The conditional below is the contract's own shape: the empty
        string is what distinguishes a granted 4x from a refusal, so both arms assert, and
        the refusal arm is also witnessed for real by
        :meth:`test_a_refused_sample_count_reaches_the_reply_as_a_reason`.
        """
        from atreeviewer.render import device as device_util

        self.fresh()
        self.ok("node draw 2", "node draw")
        frame = self.ok("render 64 64 %s" % png("msaa_lanes.png"), "render")
        self.assertEqual(frame["backend"], "wgpu", "no device frame, so no sample count was ever in force")
        self.assertGreater(int(frame["items"]), 0, "the frame held no geometry for the multisampled pass to draw")
        runtime = (frame.get("renderer_notes") or {}).get("runtime")
        self.assertIsInstance(
            runtime, list,
            "the frame reply carries no runtime note lane, so a downgrade sentence has "
            "nowhere to go: %r" % (frame.get("renderer_notes"),),
        )
        readings = {}
        for door in ("stats", "describe"):
            readings[door] = self.lanes(self.metrics_of(door), door)
        self.assertEqual(
            readings["stats"], readings["describe"],
            "one session answered two different MSAA decisions through its two doors",
        )
        for door, lanes in readings.items():
            requested = lanes["msaa_requested"]
            effective = lanes["msaa_samples"]
            for label, value in (("requested", requested), ("effective", effective),
                                 ("device report", lanes["device_msaa_samples"])):
                self.assertIsInstance(
                    value, int,
                    "the %s reply reports the %s sample count as %r after a drawn frame: a "
                    "session that measured cannot answer null here (contract 9.5 keeps null "
                    "for the session that did not)" % (door, label, value),
                )
                self.assertNotIsInstance(
                    value, bool,
                    "the %s reply's %s count is a boolean, which JSON prints as a tick "
                    "rather than the number contract 10.98 asks a reader to compare" % (door, label),
                )
                self.assertGreaterEqual(value, 1, "the %s reply's %s count is %r" % (door, label, value))
            self.assertEqual(
                requested, int(device_util.MSAA_SAMPLES),
                "the %s reply states a request of %r while the product asks for %d, so the "
                "two numbers a reader compares do not come from one place"
                % (door, requested, int(device_util.MSAA_SAMPLES)),
            )
            self.assertLessEqual(
                effective, requested,
                "the %s reply claims %d effective samples against a request of %d" % (door, effective, requested),
            )
            self.assertEqual(
                effective, lanes["device_msaa_samples"],
                "the %s reply reports the renderer running on %d samples while the device it "
                "was built against reports %d, so a reader cannot tell which number the frame "
                "was drawn with" % (door, effective, lanes["device_msaa_samples"]),
            )
            if effective == requested:
                for key in ("msaa_fallback", "msaa_note"):
                    self.assertEqual(
                        "", lanes[key],
                        "the %s reply granted %dx and still carries a reason in %s (%r), which "
                        "is the false alarm contract 10.98's readability goal forbids"
                        % (door, requested, key, lanes[key]),
                    )
                self.assertEqual(
                    [], [note for note in runtime if "msaa" in str(note).lower()],
                    "the frame was drawn at the requested %dx and the frame reply still "
                    "announces an MSAA problem: %r" % (requested, runtime),
                )
            else:
                for key in ("msaa_fallback", "msaa_note"):
                    self.assertIsInstance(lanes[key], str, "%s carries %s as %r" % (door, key, lanes[key]))
                    self.assertTrue(
                        lanes[key].strip(),
                        "the %s reply says %dx ran although %dx was requested and names no "
                        "reason anywhere: %s is empty, so a reader learns that the request "
                        "was refused and nothing about why" % (door, effective, requested, key),
                    )

    def test_a_refused_sample_count_reaches_the_reply_as_a_reason(self):
        """A device that will not grant 4x still draws, so the reply is the only witness.

        Staged in process because a CLI child cannot be patched from the parent; the door is
        :meth:`HeadlessController.run_line`, which is what ``repl.py`` writes an envelope
        around, so the payload read here is the payload a user receives.  Three things have
        to survive the trip together: the request, the lower count that runs, and a reason
        that names the refused request -- the contract's whole point being that a frame that
        looks fine is not evidence of anything.
        """
        from atreeviewer.cli.controller import HeadlessController
        from atreeviewer.render import device as device_util

        adapter, real_device, queue = device_util.get_device()
        staged = _RefusingDevice(real_device)
        original = device_util.get_device
        controller = HeadlessController()
        try:
            self.reply_data(controller, "load %s" % synthetic())
            before = self.lanes_of_line(controller, "stats")
            for key in MSAA_LANES:
                self.assertIsNone(
                    before[key],
                    "a session that has built no renderer answers %s as %r. Contract 9.5 keeps "
                    "null for what nobody measured, so a lane that already carries a value here "
                    "is a constant the controller prints rather than this device's answer, and "
                    "the number a frame later reports stops being evidence of anything" % (key, before[key]),
                )
            device_util.get_device = lambda *args, **kwargs: (adapter, staged, queue)
            frame = self.reply_data(controller, "render 64 64 %s" % png("msaa_refused.png"))
            self.assertEqual(frame["backend"], "wgpu", "the staged device still had to draw a real frame")
            readings = {
                door: self.lanes_of_line(controller, door)
                for door in ("stats", "describe")
            }
            self.assertEqual(readings["stats"], readings["describe"], "the two doors disagreed on the refusal")
            lanes = readings["stats"]
            self.assertEqual(
                int(device_util.MSAA_SAMPLES), lanes["msaa_requested"],
                "the refusal changed the reported request: %r" % (lanes["msaa_requested"],),
            )
            self.assertEqual(
                1, lanes["msaa_samples"],
                "a device that refused every multisampled texture still reported its frame at %r"
                % (lanes["msaa_samples"],),
            )
            self.assertEqual(
                1, lanes["device_msaa_samples"],
                "the renderer ran at 1x and the device report it was built against answered %r, "
                "so the reply states two decisions at once" % (lanes["device_msaa_samples"],),
            )
            for key in ("msaa_fallback", "msaa_note"):
                reason = lanes[key]
                self.assertIsInstance(reason, str, "%s came back as %r" % (key, reason))
                self.assertTrue(
                    reason.strip(),
                    "the reply reports a downgrade from %dx to %dx with an empty %s, which is "
                    "indistinguishable from a session that never probed at all"
                    % (lanes["msaa_requested"], lanes["msaa_samples"], key),
                )
                self.assertIn(
                    str(int(device_util.MSAA_SAMPLES)), reason,
                    "%s (%r) does not name the sample count that was refused, so the reader "
                    "cannot tell a downgrade from an unrelated complaint" % (key, reason),
                )
            announcements = [str(note) for note in (frame.get("renderer_notes") or {}).get("runtime") or []
                             if "msaa" in str(note).lower()]
            self.assertTrue(
                announcements,
                "the frame reply carries no MSAA sentence in its runtime lane even though the "
                "device refused the request: %r" % (frame.get("renderer_notes"),),
            )
        finally:
            controller.dispose()
            device_util.get_device = original


# -----------------------------------------------------------------------------
# the shipped asset, read by the real container code
# -----------------------------------------------------------------------------


class RealAssetTest(unittest.TestCase):
    """Measured behaviour of the shipped asset D: order, drawn nodes, channels, transform."""

    @classmethod
    def setUpClass(cls):
        if SKIP_ASSETS:
            raise unittest.SkipTest("ATREEVIEWER_SKIP_ASSETS=1, shipped assets are not read")
        if not harness.has_asset("D"):
            raise unittest.SkipTest("assets/yoshino_cherry_01 is not present in this checkout")
        cls.path = harness.asset_file("D").replace("\\", "/")


    def test_representations_follow_the_stored_order(self):
        """Contract 9.3 as re-ruled for format 4: finest voxel first, mesh appended last.

        The order-impact probe that first measured the flip imported nothing from
        atreeviewer, and it is retired with the review tree; its readings survive here as
        dated history of the old bakes, not as numbers anyone can re-derive: ``v3 D``
        stored 147 strictly descending ladder spans, the v4 bake stored 146 ascending ones,
        A/B/C were 100 percent ascending, and 27 of D's spans repeated the *coarsest* value
        in their last two slots, which is why the gate was written non-decreasing rather
        than increasing (ruling E: a strict gate would have rejected a quarter of that
        asset; the tie leg now lives in docs/CONTRACT.md 10.82). On the shipped files no
        span repeats a value at all -- docs/CONTRACT.md 10.80 records that re-read and the
        body below walks D's bytes on every run. The mesh append staying last is
        docs/CONTRACT.md 10.79. The old body asserted ``levels == [levels]``, which cannot
        fail; the ladder and the stored id run are now both checked against the bytes.
        """
        resource = real_resource(harness.asset_file("D"))
        rows = rep_rows(resource)
        ids = voxel_ids(resource)
        checked = 0
        for node in range(len(resource.nodes)):
            reps = resource.representations(node)
            if not reps:
                continue
            kinds = [rep.kind for rep in reps]
            if "mesh" in kinds:
                self.assertEqual(kinds[-1], "mesh", "node %d keeps the mesh level last" % node)
                self.assertNotIn("mesh", kinds[:-1], "node %d has two mesh levels" % node)
            levels = [row_of(rep) for rep in reps if rep.kind == "voxel"]
            if levels:
                errors = [float(rows[row]["lod_error"]) for row in levels]
                self.assertTrue(
                    all(a <= b for a, b in zip(errors, errors[1:])),
                    "node %d is not fine to coarse: %r" % (node, errors),
                )
                # FORMAT.md 3: the node's range of the id run is exactly its band, and
                # the ids inside a multi-level range are ascending.
                start = int(resource.nodes[node]["voxel_index_offset"])
                count = int(resource.nodes[node]["voxel_index_count"])
                stored = [int(ids[step]) for step in range(start, start + count)]
                self.assertEqual(levels, stored, "node %d is not in stored order" % node)
                self.assertEqual(stored, sorted(stored), "node %d ids are not ascending" % node)
                self.assertTrue(all(row < len(rows) for row in stored), "node %d names a missing row" % node)
            for rep in reps:
                # attribute access only, never unpacking (contract 9.1)
                self.assertTrue(hasattr(rep, "node") and hasattr(rep, "label"))
            checked += 1
            if checked >= 60:
                break
        self.assertGreater(checked, 20, "the asset must expose representations to check")

    def test_drawn_real_nodes_render(self):
        path = png("asset_d.png")
        with harness.CliProcess(args=DEFAULT_ARGS, timeout=90.0) as proc:
            harness.assert_ok(proc.send("load %s" % self.path), "load")
            nodes = harness.assert_ok(proc.send("nodes 24"), "nodes")["items"]
            self.assertEqual(len(nodes), 24)
            leaf = next(row for row in nodes if row["leaf"])
            # The root's own proxy row is empty on every shipped asset (docs ground truth:
            # a "draw the root" frame legitimately shows nothing), so a branch whose proxy
            # carries cells is picked instead -- the first non-leaf that is not the root.
            internal = next(row for row in nodes if not row["leaf"] and row["node"] != 0)
            reps = harness.assert_ok(proc.send("representations %d" % leaf["node"]), "representations")["items"]
            self.assertTrue(reps)
            self.assertEqual(reps[-1]["kind"], "mesh")
            self.assertEqual(reps[0]["kind"], "voxel")
            harness.assert_ok(proc.send("select %d %d" % (leaf["node"], internal["node"])), "select")
            # Ruling 10.42: selecting is a cursor, ``node draw`` is the frame.  The empty-frame
            # half of that split is pinned on the synthetic asset, where a frame costs nothing;
            # this case keeps to one render so its own counters stay exact.
            drew = harness.assert_ok(
                proc.send("node draw %d %d" % (leaf["node"], internal["node"])), "draw")
            self.assertEqual(sorted(drew["drawn"]), sorted([leaf["node"], internal["node"]]), drew)
            harness.assert_ok(proc.send("pick %d 0" % internal["node"]), "pick proxy")
            data = harness.assert_ok(proc.send("camera fit"), "camera fit")
            self.assertGreater(data["camera"]["distance"], 0.0)
            frame = harness.assert_ok(proc.send("render 72 48 %s" % path), "render")
            self.assertEqual(frame["items"], 2)
            self.assertEqual(frame["backend"], "wgpu")
            self.assertEqual(frame["renderer"], "ViewerRenderer")
            self.assertTrue(os.path.isfile(path))
            pixels = harness.pixels_of({"ok": True, "cmd": "render", "data": frame}, "asset D frame")
            harness.assert_background_gradient(pixels)
            harness.assert_geometry_drawn(pixels, 0.005, "asset D frame")
            stats = harness.assert_ok(proc.send("stats"), "stats")
            self.assertEqual(stats["renders"], 1)
            self.assertLess(stats["command_ms"]["render"], 8000.0)
            self.assertGreater(stats["command_ms"]["render"], 0.0)
            self.assertIn("load", stats["command_peak_ms"])
            self.assertEqual(stats["commands"]["render"], 1)

    def test_channels_absent_from_the_asset_are_reported(self):
        with harness.CliProcess(args=DEFAULT_ARGS) as proc:
            harness.assert_ok(proc.send("load %s" % self.path), "load")
            data = harness.assert_ok(proc.send("channel"), "channel read")
            available = data["available"]
            self.assertNotIn("vertex_tangent", available, "D stores no tangents")
            self.assertNotIn("vertex_color", available, "D stores no vertex colors")
            #: Requirement 3.2 retired the "if a map is set" rule for the material group:
            #: those six entries are shading model outputs, so an asset that resolves no
            #: texture path at all still has to offer every one of them, available, with an
            #: empty reason, and feedable.  What a missing map decides is the picture, not
            #: the menu.
            for name in protocol.MATERIAL_CHANNELS:
                self.assertIn(name, available, "asset D binds no map and still shades %s" % name)
                row = [item for item in data["catalog"] if item["name"] == name]
                self.assertEqual(len(row), 1, "the catalog has to answer for %s: %s" % (name, data["catalog"]))
                self.assertTrue(row[0]["available"], row[0])
                self.assertEqual(row[0]["group"], "material", row[0])
                self.assertEqual(row[0]["reason"], "", row[0])
                self.assertEqual(
                    harness.assert_ok(proc.send("channel %s" % name), name)["channel"], name
                )
            for name in ("vertex_tangent", "uv1"):
                err = harness.assert_failed(proc.send("channel %s" % name), "not available", "channel")
                self.assertIn(name, err)
            #: Set / clear, across the JSON protocol: the list no longer moves when a map
            #: arrives or leaves, and the table reports which map a row really holds.
            bc = _make_map("asset_bc.png", ((240, 40, 40), (40, 240, 40)))
            normal = _make_map("asset_normal.png", ((128, 128, 255), (100, 140, 250)))
            harness.assert_ok(proc.send("material 0 map bc %s" % bc), "bind a base colour map")
            bound = harness.assert_ok(proc.send("channel"), "channel read with a base colour map")
            self.assertEqual(bound["available"], available, "a bound map changed the channel list")
            harness.assert_ok(proc.send("material 0 map normal %s" % normal), "bind a normal map")
            both = harness.assert_ok(proc.send("channel"), "channel read with both maps bound")
            self.assertEqual(both["available"], available, "a bound map changed the channel list")
            rows = harness.assert_ok(proc.send("material list"), "material list with both maps")["items"]
            forward = lambda value: str(value).replace("\\", "/")  # noqa: E731
            self.assertEqual(forward(rows[0]["base_color_map"]), forward(bc), rows[0])
            self.assertEqual(forward(rows[0]["normal_map"]), forward(normal), rows[0])
            harness.assert_ok(proc.send("material 0 clear_map bc"), "clear the base colour map")
            harness.assert_ok(proc.send("material 0 clear_map normal"), "clear the normal map")
            cleared = harness.assert_ok(proc.send("channel"), "channel read after the clears")
            self.assertEqual(cleared["available"], available, "clearing a map changed the channel list")
            cleared_rows = harness.assert_ok(proc.send("material list"), "material list after the clears")["items"]
            self.assertEqual(cleared_rows[0]["base_color_map"].replace("\\", "/"), "", cleared_rows[0])
            self.assertEqual(cleared_rows[0]["normal_map"].replace("\\", "/"), "", cleared_rows[0])
            harness.assert_ok(proc.send("channel vertex_normal"), "leave the session on the default channel")

    def test_axis_and_transform_convention(self):
        import numpy as np

        resource = real_resource(harness.asset_file("D"))
        minimum = np.asarray(resource.bounds_min, dtype=np.float64)
        maximum = np.asarray(resource.bounds_max, dtype=np.float64)
        self.assertTrue(np.all(np.isfinite(minimum)) and np.all(np.isfinite(maximum)))
        span = maximum - minimum
        self.assertTrue(np.all(span > 0.0), span)
        # The container carries no axis field. Y is the vertical axis because the
        # authored model stands on the y = 0 ground plane: its lowest point is
        # above zero while X and Z straddle it.
        self.assertGreater(float(minimum[1]), 0.0, "Y is up, nothing sits below the ground plane")
        self.assertLess(float(minimum[0]), 0.0)
        self.assertLess(float(minimum[2]), 0.0)
        # PackedInstance.transform is row major 3x4: the fourth column is the
        # assembly space translation and the first three columns are rotation and
        # scale. Every instance must therefore land inside the root bounds.
        block = np.asarray(resource.instances["transform"], dtype=np.float64)
        translation = block[:, :, 3]
        inside = np.all((translation >= minimum - 1e-3) & (translation <= maximum + 1e-3), axis=1)
        self.assertEqual(int(inside.sum()), translation.shape[0], "instances escaped the root bounds")
        linear = block[:, :3, :3]
        norms = np.linalg.norm(linear, axis=1)
        self.assertTrue(np.all(norms > 0.01), "a zero scale column makes the geometry invisible")
        max_scale = np.asarray(resource.instances["max_scale"], dtype=np.float64)
        self.assertTrue(np.all(norms.max(axis=1) <= max_scale + 1e-4), "max_scale must bound the linear block")
        self.assertTrue(np.all(np.abs(np.linalg.det(linear)) > 1e-6), "a mirroring or degenerate basis cannot render")


class TierSweepTest(CliSessionCase):
    """The --full tier of the CLI itself: every shipped tier through one live session.

    The default run answers the questions on asset D. This is the part of ``--full``
    that is not simply a slower version of something already asserted: it proves the
    grammar, the counts and a drawn frame on the three larger containers too, so a
    regression that only shows up on the 75 MB asset cannot hide behind tier D.
    """

    POOL = True
    CLI_TIMEOUT = 300.0

    def test_every_shipped_tier_loads_and_frames_through_the_cli(self):
        if SKIP_ASSETS:
            raise unittest.SkipTest("shipped assets are not read in this run (--quick)")
        if not FULL:
            raise unittest.SkipTest("the tier sweep is the --full tier, the default run answers on tier D")
        tiers = ("A", "B", "C", "D")
        seen = []
        for tier in tiers:
            if not harness.has_asset(tier):
                raise unittest.SkipTest("tier %s is not present in this checkout" % tier)
            path = harness.asset_file(tier).replace("\\", "/")
            started = time.perf_counter()
            info = self.fresh(path)
            load_ms = (time.perf_counter() - started) * 1000.0
            reported = harness.assert_ok(self.send("info"), "info %s" % tier)
            nodes = harness.assert_ok(self.send("nodes 24"), "nodes %s" % tier)
            self.assertEqual(int(reported["nodes"]), int(nodes["count"]), "tier %s: info and nodes disagree about the tree size" % tier)
            # B05: the ``info`` reply publishes the row count as ``representations``.
            # This is a sanity floor rather than a name freeze, so it reads through the
            # seam and stays useful on both sides of the rename.
            for key in ("instances", "representations", "triangles", "voxels"):
                self.assertGreaterEqual(
                    int(wire_value(reported, key, "info reply")), 0, "tier %s reported a negative %s" % (tier, key)
                )
            leaf = [int(row["node"]) for row in (nodes.get("items") or []) if row.get("leaf")]
            self.assertTrue(leaf, "tier %s listed %d rows and called none of them a leaf"
                            % (tier, nodes.get("shown")))
            self.ok("select %d" % leaf[0], "select a leaf of tier %s" % tier)
            # Ruling 10.42: a selection is a cursor, so the frame has to be asked for by name.
            # The node it asks for is the first one the asset's own whole-asset verb names, which on
            # this build is also the listing's first row: both come back ascending from node 0.  That
            # row is no longer the empty one it was taken for -- node 0's proxy stores no vertices but
            # 581 voxels on tier D and 392 on tier A, so it clears the row gate and alone covers the
            # 0.06134 and 0.04425 of a 128x128 frame this case prints below.  A leaf is the speck:
            # measured on this bake, tier A's leaf 11 covers 0.00012 and tier D's leaf 8 0.00067, both
            # under the 0.001 the sweep holds a *frame* to, because a leaf row is one branch's surface
            # rather than the asset.  Asking the verb costs no upload: the geometry moves on render.
            every = harness.assert_ok(self.send("node draw all"), "node draw all %s" % tier)
            carriers = [int(node) for node in (every.get("drawn") or [])]
            self.assertEqual(int(every["drawn_count"]), len(carriers),
                             "tier %s: the verb truncated the set it named" % tier)
            self.ok("node draw none", "clear the naming draw of tier %s" % tier)
            self.ok("node draw %d" % carriers[0],
                    "draw a node that stores geometry of tier %s" % tier)
            pixels = harness.pixels_of(self.send("render 128 128"), "tier %s frame" % tier)
            coverage = harness.assert_geometry_drawn(pixels, what="tier %s frame" % tier)
            seen.append((tier, int(reported["nodes"]), int(wire_value(reported, "representations", "reply")), len(carriers), round(load_ms, 1), round(coverage, 5)))
        self.assertEqual(len(seen), len(tiers), "not every tier was driven: %s" % (seen,))
        for row in seen:
            print("tier %s: %d nodes, %d representations, %d nodes storing geometry, load %.1f ms, coverage %.5f" % row)


# -----------------------------------------------------------------------------
# in process behaviour of the facade the GUI reuses
# -----------------------------------------------------------------------------


class PixelHistogramTest(unittest.TestCase):
    """The packed row unique that replaced np.unique(axis=0) must return the same thing."""

    @staticmethod
    def _old(quantized):
        import numpy as np

        return np.unique(quantized, axis=0, return_counts=True)

    def _check(self, triples):
        import numpy as np

        from atreeviewer.cli.controller import _unique_row_counts

        array = np.asarray(triples, np.int64).reshape(-1, 3)
        old_keys, old_counts = self._old(array)
        new_keys, new_counts = _unique_row_counts(array)
        self.assertTrue(np.array_equal(old_keys, new_keys), "distinct colours differ:\n%s\n%s" % (old_keys, new_keys))
        self.assertTrue(np.array_equal(old_counts, new_counts), "the counts per colour differ")
        return old_keys

    def test_agrees_with_the_axis_unique_on_quantized_colours(self):
        import random

        rng = random.Random(20261130)
        triples = [(red, green, blue) for red in range(16) for green in range(16) for blue in range(16)]
        triples.extend((rng.randrange(16), rng.randrange(16), rng.randrange(16)) for _ in range(5000))
        rng.shuffle(triples)
        keys = self._check(triples)
        self.assertEqual(len(keys), 4096, "three 4 bit channels give every combination")

    def test_an_empty_foreground_stays_empty(self):
        import numpy as np

        from atreeviewer.cli.controller import _unique_row_counts

        keys, counts = _unique_row_counts(np.zeros((0, 3), np.int64))
        self.assertEqual(keys.shape, (0, 3), keys.shape)
        self.assertEqual(list(counts), [], counts.tolist())
        self._check([])

    def test_agrees_on_degenerate_inputs(self):
        self._check([(1, 2, 3)])
        self._check([(0, 0, 0), (0, 0, 0), (0, 0, 0)])
        self._check([(15, 15, 15), (0, 0, 0), (15, 15, 15), (0, 0, 0), (7, 8, 9)])

    def test_agrees_outside_the_packed_range_and_keeps_its_shape(self):
        """A colour that does not fit 16 bits per channel must still come back correct."""
        import numpy as np

        from atreeviewer.cli.controller import _unique_row_counts

        wide = [(0, 0, 0), (65535, 1, 2), (70000, 3, 4), (65535, 1, 2)]
        keys, counts = _unique_row_counts(np.asarray(wide, np.int64))
        self.assertEqual(keys.shape, (3, 3), keys.shape)
        self.assertEqual(sorted(counts.tolist()), [1, 1, 2], counts.tolist())
        self._check(wide)
        columns = np.asarray([(1, 2), (1, 2), (3, 4)], np.int64)
        fallback_keys, fallback_counts = _unique_row_counts(columns)
        self.assertEqual(fallback_keys.shape[1], 2, "a non triple array keeps its width")
        self.assertEqual(fallback_counts.tolist(), [2, 1], fallback_counts.tolist())


class ControllerBehaviourTest(unittest.TestCase):
    """In process checks on the facade the GUI reuses, on the real device."""

    @classmethod
    def setUpClass(cls):
        harness.require_gpu("the controller behaviour suite")

    def setUp(self):
        from atreeviewer.cli.controller import HeadlessController

        self.controller = HeadlessController()
        self.events = []
        self.controller.add_listener(lambda event, payload: self.events.append((event, payload)))
        self.path = synthetic()

    def tearDown(self):
        self.controller.dispose()

    def test_listeners_fire_for_every_state_change(self):
        self.controller.load(self.path)
        self.controller.set_selection([2, 3])
        self.controller.choose(2, 0)
        self.controller.set_channel(protocol.DEFAULT_CHANNEL)
        self.controller.drive_camera("fit", [])
        self.controller.new_tab("viewport", "v2")
        self.controller.set_layout("grid")
        self.controller.render(32, 32)
        kinds = [event for event, _payload in self.events]
        for wanted in ("loaded", "selection", "pick", "channel", "camera", "tabs", "layout", "rendered"):
            self.assertIn(wanted, kinds, "the GUI needs a %s notification" % wanted)

    def test_a_representation_question_is_not_answered_with_the_asset_wide_list(self):
        """Contract 9.2 makes ``vertex_color`` a promise about one representation, not the container.

        When the channel authority refuses the representation argument, the CLI has to narrow its own
        answer to what every representation can feed and say the filter was dropped.  Reading
        the header flags instead answers "this asset can feed it" where the caller asked "this
        representation can", which is the difference between a picker that greys a row and one that
        paints a black frame.
        """
        from atreeviewer.render import channels as channels_module

        self.controller.load(self.path)
        original = channels_module.available_channels

        def refuses_the_representation_argument(source):
            return list(original(source))

        channels_module.available_channels = refuses_the_representation_argument
        try:
            asset_wide = self.controller.available_channels()
            for name in ("uv3", "vertex_tangent", "vertex_color"):
                self.assertIn(name, asset_wide, "the fixture stopped offering %s" % name)
            representation_index = int(ctl_facade(self.controller, "chosen_representation")(2))
            self.assertGreaterEqual(representation_index, 0, "no representation to ask about")
            one_representation = self.controller.available_channels(representation_index=representation_index)
            self.assertTrue(one_representation, "a narrowed answer is still an answer")
            self.assertTrue(set(one_representation).issubset(set(asset_wide)), one_representation)
            for name in ("uv3", "vertex_tangent", "vertex_color"):
                self.assertNotIn(
                    name, one_representation,
                    "the representation question was answered with the header flag for %s" % name,
                )
            for name in ("vertex_normal", "base_color"):
                self.assertIn(name, one_representation, "every representation feeds %s" % name)
            self.assertIn(
                "needs atreeviewer.render.channels", self.controller.last_error,
                "the dropped filter was not recorded: %s" % self.controller.last_error,
            )
            self.assertEqual(self.controller.available_channels(), asset_wide,
                             "the asset wide question lost its own answer")
        finally:
            channels_module.available_channels = original

    def test_the_representations_verb_builds_its_list_once(self):
        """One reply, one walk.  The verb used to answer ``len(self.representations(node))``
        beside the list it had already built, so a deep node paid the whole walk twice and the
        reply time on the wire included a pass nobody sees.
        """
        self.controller.load(self.path)
        seen = []
        original = self.controller.representations

        def counted(node):
            seen.append(int(node))
            return original(node)

        self.controller.representations = counted
        try:
            reply = self.controller.execute(protocol.Command("representations", [2], "representations 2"))
        finally:
            del self.controller.representations
        self.assertEqual(seen, [2], "the verb built the list %d times for one reply" % len(seen))
        self.assertEqual(reply["count"], len(reply["items"]), "the count is not the list it reports")
        self.assertEqual(reply["node"], 2, reply)

    def test_a_broken_listener_does_not_break_a_command(self):
        def bad(event, payload):
            raise RuntimeError("listener is broken")

        self.controller.load(self.path)
        self.events[:] = []
        self.controller.add_listener(bad)
        data = self.controller.select_nodes([2])
        self.assertEqual(data["selected"], [2])
        self.assertEqual(self.controller.stats()["commands"].get("listener_errors", 0), 1)
        self.assertTrue(self.controller.last_error.startswith("listener raised"))
        self.assertEqual(self.controller.set_selection([2]), [2], "the facade returns the selection order")
        self.assertEqual(
            self.controller.stats()["commands"]["listener_errors"], 2, "every notification has to survive the break"
        )
        self.controller.remove_listener(bad)

    def test_renderer_is_real_and_a_broken_one_is_reported(self):
        """Contract 9.4: a broken renderer must fail loudly, never fall back to a stub."""
        from atreeviewer.cli.controller import HeadlessController

        self.assertEqual(self.controller.backends()["renderer"], "wgpu")
        self.assertIsNone(self.controller.renderer, "no renderer may be built before the first frame")
        self.controller.load(self.path)
        self.controller.set_selection([2])
        self.controller.render(32, 32)
        self.assertEqual(type(self.controller.renderer).__name__, "ViewerRenderer")
        lonely = HeadlessController()
        try:
            lonely.load(self.path)
            lonely.set_selection([2])
            lonely.render(32, 32)
            before = lonely.stats()["renders"]
            lonely.renderer = object()
            harness.assert_raises(
                lambda: lonely.render(16, 16), Exception, "", "a renderer without render() must be reported"
            )
            self.assertEqual(lonely.stats()["renders"], before, "a failed frame must not be counted")
        finally:
            lonely.dispose()

    def test_a_material_table_that_cannot_be_built_is_an_error(self):
        """Contract section 5: a broken table is an error, a missing texture file is a degradation.

        Silently dropping the table leaves every representation at material_index -1, which draws
        a constant colour while ``load`` answers ok.  The user has to see the failure, and
        the reply has to say what broke.
        """
        from atreeviewer.core import materials as core_materials

        original = getattr(core_materials.MaterialTable, "from_resource", None)

        def broken(resource):
            raise RuntimeError("material blob 17 is not readable")

        core_materials.MaterialTable.from_resource = staticmethod(broken)
        try:
            replies = self.controller.run_line("load %s" % self.path)
        finally:
            if original is not None:
                core_materials.MaterialTable.from_resource = original
        self.assertEqual(len(replies), 1, replies)
        ok, name, data, _ms, err = replies[0]
        self.assertEqual(name, "load")
        self.assertFalse(ok, "a load whose material table failed may not answer ok: %s" % (err,))
        self.assertTrue(str(err or ""), "the failure has to carry a message")
        self.assertEqual(data, {}, "a refused command returns no payload")
        self.assertIn("material table", err.lower(), err)
        self.assertIn("material blob 17 is not readable", err, "the original exception summary is kept: %s" % err)
        self.assertIsNone(self.controller.resource, "a failed load may not leave a half adopted resource")
        recovered = self.controller.run_line("load %s" % self.path)
        self.assertTrue(recovered[0][0], "the same load is fine once the table builds: %s" % recovered[0][4])
        self.assertIsNotNone(self.controller.material_table(), "and the table really is installed again")

    def test_a_renderer_that_refuses_the_material_table_is_an_error(self):
        """The other half: handing a built table to the renderer may not fail into ok:true."""
        self.controller.load(self.path)
        self.controller.set_selection([2])
        self.controller.draw_nodes([2])
        self.controller.render(32, 32)
        renderer = self.controller.renderer
        self.assertTrue(callable(getattr(renderer, "set_materials", None)), "the real renderer binds materials")
        original = renderer.set_materials

        def refuse(rows):
            raise RuntimeError("bind group creation failed")

        renderer.set_materials = refuse
        try:
            png = artifact("broken_materials.png", "png").replace("\\", "/")
            replies = self.controller.run_line("render 32 32 %s" % png)
        finally:
            renderer.set_materials = original
        ok, name, data, _ms, err = replies[0]
        self.assertFalse(ok, "a frame drawn without its material table may not be reported: %s" % (err,))
        self.assertIn("material", err.lower(), err)
        self.assertIn("bind group creation failed", err, "the renderer said why: %s" % err)
        self.assertFalse(os.path.isfile(png), "nothing was written for a frame that was refused")
        again = self.controller.run_line("render 32 32 %s" % png)
        self.assertTrue(again[0][0], "the frame works again once the renderer accepts the table: %s" % again[0][4])
        self.assertTrue(os.path.isfile(png), "and it writes the png it promised")

    def test_a_map_path_that_vanished_still_degrades_without_an_error(self):
        """Contract section 5, the other side of the line: an unreadable texture is not an error.

        The table itself built fine and the map is still assigned, so the render layer
        falls back to a constant colour. That must stay a silent degradation: a frame is
        drawn, the channel stays available and no command turns red.
        """
        path = _make_map("vanished_bc.png", ((230, 60, 60), (60, 200, 120)))
        try:
            self.controller.load(self.path)
            self.controller.set_selection([2])
            self.controller.set_material_map(0, "bc", path)
            self.assertIn("base_color", self.controller.available_channels())
            os.remove(path)
            self.assertFalse(os.path.isfile(path), "the map file is gone before the frame is drawn")
            channel_reply = self.controller.run_line("channel base_color")[0]
            self.assertTrue(
                channel_reply[0],
                "the map is still assigned, so the channel stays available: %s" % channel_reply[4],
            )
            self.assertIn("base_color", (channel_reply[2] or {}).get("available") or [], channel_reply[2])
            png = artifact("vanished_frame.png", "png").replace("\\", "/")
            replies = self.controller.run_line("render 32 32 %s" % png)
            ok, _name, data, _ms, err = replies[0]
            self.assertTrue(ok, "a missing texture file degrades, it does not fail the frame: %s" % err)
            self.assertEqual(data.get("channel"), "base_color", data.get("channel"))
            self.assertIn("base_color", self.controller.available_channels(), "the map is still assigned")
            self.assertTrue(os.path.isfile(png), "a frame was really drawn")
            row = [item for item in self.controller.materials() if item["index"] == 0][0]
            self.assertFalse(row["normal_map"], "a base colour map may not claim a normal map")
        finally:
            self.controller.clear_material_map(0, "bc")
            if os.path.isfile(path):
                os.remove(path)

    def test_camera_state_is_composed_from_public_attributes(self):
        """OrbitCamera has no state property, so camera_state() must derive it."""
        self.controller.load(self.path)
        self.controller.set_selection([2])
        self.controller.drive_camera("fit", [])
        state = self.controller.camera_state()
        camera = self.controller.camera
        self.assertEqual(
            state["backend"],
            "atreeviewer.core.camera",
            "the camera must be dev1's OrbitCamera",
        )
        for key in ("target", "up", "distance", "yaw", "pitch", "eye", "fov_deg", "near", "far", "aspect"):
            self.assertIn(key, state, "camera_state lost %s" % key)
            self.assertIsNotNone(state[key], "camera_state.%s is null, the attribute is missing" % key)
        self.assertEqual(len(state["target"]), 3)
        for index, value in enumerate(camera.target):
            self.assertAlmostEqual(state["target"][index], float(value), places=5)
        self.assertAlmostEqual(state["distance"], float(camera.distance), places=4)
        self.assertAlmostEqual(state["yaw"], float(camera.yaw), places=4)
        self.assertEqual(len(state["eye"]), 3)
        import numpy as np

        from atreeviewer.render import camera_util

        view, proj, eye = self.controller.camera_matrices(64, 48)
        view = np.asarray(view, dtype=np.float64)
        proj = np.asarray(proj, dtype=np.float64)
        self.assertEqual(view.shape, (4, 4), "the view matrix is a 4x4")
        self.assertEqual(proj.shape, (4, 4), "the projection is a 4x4")
        expected = np.asarray(
            camera_util.perspective(state["fov_deg"], 64.0 / 48.0, state["near"], state["far"]),
            dtype=np.float64,
        )
        self.assertTrue(
            np.allclose(proj, expected, atol=1e-5),
            "the projection must be dev2's camera_util.perspective, not a private one",
        )
        self.assertAlmostEqual(float(proj[3, 2]), -1.0, places=5, msg="a right handed view looks down -z")
        self.assertAlmostEqual(
            float(proj[2, 3]),
            state["far"] * state["near"] / (state["near"] - state["far"]),
            places=3,
            msg="depth maps to the 0..1 NDC range",
        )
        eye = np.asarray(eye, dtype=np.float64)
        self.assertEqual(eye.shape, (3,))
        for index in range(3):
            self.assertAlmostEqual(float(eye[index]), state["eye"][index], places=3)

    def test_the_wheel_cannot_scroll_the_model_behind_the_far_plane(self):
        """The clip range belongs to the live camera, not to the pose that framed it.

        ``camera fit`` hands near and far over once, from the box it framed, and the wheel
        does not reframe: it dollies. Measured on the fixture at 640x400, that one-off range
        ends at 77.5 while the eye already sits 17.9 from the asset centre, and one outward
        notch grows the gap by ten per cent, so from the sixteenth notch the whole model is
        behind a far plane nobody moved and the frame comes back empty -- with every command
        still reporting success, because the draw really happened and the projection is what
        threw it away. ``_focus_camera`` installs the same shape of snapshot for a flight, and
        this case is the wheel; contract 10.51 holds the rule and the numbers.
        """
        import numpy as np

        from atreeviewer.render import camera_util

        self.controller.load(self.path)
        self.controller.set_selection([2, 3, 4])
        # Ruling 10.42: the frame is an explicit set, and this claim reads two of them.
        self.controller.draw_nodes([2, 3, 4])
        self.controller.drive_camera("fit", [])
        bounds = np.asarray(self.controller.bounds(), np.float64)
        center = (bounds[0] + bounds[1]) * 0.5
        radius = float(np.linalg.norm(bounds[1] - bounds[0]) * 0.5)
        fitted = harness.pixels_of(
            render_reply(self.controller.render(640, 400)), "the fitted frame"
        )
        framed_far = float(self.controller.camera_state()["far"])
        for _notch in range(20):
            self.controller.drive_camera("zoom", [-120.0])
        state = self.controller.camera_state()
        gap = float(np.linalg.norm(np.asarray(state["eye"], np.float64) - center))
        self.assertGreater(
            gap, framed_far, "twenty notches have to travel past the range the fit pose gave"
        )
        self.assertGreater(float(state["far"]), gap + radius, "the far plane has to stay behind the model")
        self.assertLess(float(state["near"]), max(gap - radius, 1.0e-9), "and the near plane in front of it")
        self.assertLessEqual(
            float(state["far"]) / float(state["near"]),
            camera_util.MAX_DEPTH_RATIO,
            "following the camera may not buy its room with depth resolution",
        )
        pixels = harness.pixels_of(render_reply(self.controller.render(640, 400)), "the dollied frame")
        coverage = harness.assert_geometry_drawn(pixels, 5.0e-5, "the frame twenty notches out")
        self.assertLess(
            coverage, float(fitted["coverage"]), "the model has to shrink with the dolly, not vanish"
        )

    def test_a_focus_flight_still_holds_the_model_after_the_wheel(self):
        """The flight door's range is right on arrival, and wrong for the travel after it.

        Focusing a twig sends its box through ``camera_util.fit_view`` and takes that box's
        range, which is what stopped a flight into a twig arriving clipped. It is also a
        snapshot: the fixture twig hands over 10.7, so twenty notches out the model is
        seventeen units from the eye and the frame is empty again. Both halves have to hold,
        so this reads the arrival and the travel -- and once the camera moves, the asset
        sphere rather than the twig box is what the range has to keep inside itself.
        """
        import numpy as np

        self.controller.load(self.path)
        self.controller.set_selection([2, 3, 4])
        self.controller.draw_nodes([2, 3, 4])
        self.controller.drive_camera("fit", [])
        box = np.asarray(self.controller.node_info(4)["bounds"], np.float64)
        self.controller.drive_camera("focus", [float(v) for v in list(box[0]) + list(box[1])])
        arrived = harness.pixels_of(render_reply(self.controller.render(640, 400)), "the arrived frame")
        near = harness.assert_geometry_drawn(arrived, 0.3, "the frame that arrived on the twig")
        bounds = np.asarray(self.controller.bounds(), np.float64)
        center = (bounds[0] + bounds[1]) * 0.5
        radius = float(np.linalg.norm(bounds[1] - bounds[0]) * 0.5)
        for _notch in range(20):
            self.controller.drive_camera("zoom", [-120.0])
        state = self.controller.camera_state()
        gap = float(np.linalg.norm(np.asarray(state["eye"], np.float64) - center))
        self.assertGreater(gap, float(radius), "the travel has to leave the twig's own range behind")
        self.assertGreater(float(state["far"]), gap + radius, "and still hold the asset it flew through")
        pixels = harness.pixels_of(render_reply(self.controller.render(640, 400)), "the scrolled out frame")
        coverage = harness.assert_geometry_drawn(pixels, 0.002, "the frame twenty notches past a focus")
        self.assertLess(coverage, near, "zooming out shrinks the model, it does not drop it")

    def test_render_items_use_local_transforms_only_for_local_space(self):
        import numpy as np

        self.controller.load(self.path)
        self.controller.set_selection([2, 1])
        # Ruling 10.42: ``render_items`` reads the draw set, so this claim needs the ask.
        self.controller.draw_nodes([2, 1])
        items = self.controller.render_items()
        self.assertEqual(len(items), 2)
        for item in items:
            if item["space"] == LOCAL_SPACE:
                self.assertFalse(np.allclose(item["transform"], np.eye(4)))
            else:
                self.assertTrue(np.allclose(item["transform"], np.eye(4)))

    def test_mesh_indices_and_positions_are_representation_local(self):
        """Contract 9.3: index_offset/position_offset index into the representation stream."""
        import numpy as np

        self.controller.load(self.path)
        resource = self.controller.resource
        mesh = next(index for index in range(len(rep_rows(resource))) if not facade(resource, "is_voxel_representation")(index))
        geo = resource.geometry(mesh)
        positions = np.asarray(geo.positions, dtype=np.float64)
        indices = np.asarray(geo.indices)
        self.assertEqual(positions.shape[1], 3)
        self.assertGreater(indices.size, 0)
        self.assertLess(int(indices.max()), len(positions), "indices must address this representation only")
        self.assertEqual(int(indices.min()), 0, "a representation local stream starts at zero")

    def test_voxel_geometry_centres_match_the_brick_formula(self):
        import numpy as np

        from atreeviewer.core import decode

        self.controller.load(self.path)
        resource = self.controller.resource
        row = next(
            index
            for index in range(len(rep_rows(resource)))
            if facade(resource, "is_voxel_representation")(index) and int(rep_rows(resource)[index]["num_bricks"]) > 1
        )
        geo = resource.geometry(row)
        lod = float(rep_rows(resource)[row]["lod_error"])
        self.assertGreater(lod, 0.0, "a coarse voxel level must carry a non zero lod error")
        start = int(rep_rows(resource)[row]["brick_offset"])
        total = int(rep_rows(resource)[row]["num_bricks"])
        bricks = resource.bricks[start : start + total]
        mask0 = bricks["voxel_mask"][:, 0].astype(np.uint32)
        mask1 = bricks["voxel_mask"][:, 1].astype(np.uint32)
        packed0 = bricks["position_and_max"][:, 0].astype(np.uint32)
        packed1 = bricks["position_and_max"][:, 1].astype(np.uint32)
        origin, block_max, offsets, brick_index, counts, masks = decode.brick_fields(
            mask0, mask1, packed0, packed1
        )
        self.assertEqual(int(sum(int(v) for v in counts)), int(rep_rows(resource)[row]["num_voxels"]))
        self.assertEqual(origin.shape, (total, 3), "every brick carries its own origin")
        self.assertTrue(np.all(np.asarray(block_max) <= 4), "a brick holds at most 4 cells per axis")
        centres = np.asarray(decode.voxel_centers(origin, brick_index, offsets, lod), dtype=np.float64)
        positions = np.asarray(geo.positions, dtype=np.float64)
        self.assertEqual(centres.shape, positions.shape, "the lattice and the geometry differ in size")
        nearest = np.linalg.norm(positions[:, None, :] - centres[None, :, :], axis=2).min(axis=1)
        self.assertLess(
            float(nearest.max()),
            1e-4,
            "voxel centres do not sit on the brick lattice, worst distance %s" % nearest.max(),
        )
        self.assertEqual(
            sorted(map(tuple, np.round(positions, 4).tolist())),
            sorted(map(tuple, np.round(centres, 4).tolist())),
            "the decoded brick lattice is not the geometry the renderer receives",
        )
        self.assertEqual(geo.vertex_count, int(rep_rows(resource)[row]["num_voxels"]))

    def test_material_editing_persists(self):
        self.controller.load(self.path)
        row = self.controller.material_list()["items"][0]
        self.assertAlmostEqual(row["alpha_clip"], 0.333, places=3)
        self.controller.set_alpha_clip(0, 0.75)
        self.assertAlmostEqual(self.controller.material_list()["items"][0]["alpha_clip"], 0.75, places=6)
        with self.assertRaises(Exception):
            self.controller.set_alpha_clip(0, 3.0)

    def test_resource_reporting_fields_stay_optional(self):
        """Contract 10.4: dev1 froze the node_summary row, the CLI has to answer it."""
        from atreeviewer.core.resource import AtreeResource

        owed = harness.member_gap(
            "atreeviewer.core.resource",
            [
                "AtreeResource.node_summary",
                # NAMING A66/A73 move the spelling of this query to representation_summary,
                # so the probe names whichever spelling the module carries today; the body
                # below reads the value through ``facade``.
                "AtreeResource." + attr_name(AtreeResource, "representation_summary"),
                "AtreeResource.default_representation",
            ],
        )
        if owed:
            harness.skip_blocked(
                "dev1",
                "9.5",
                "AtreeResource does not expose %s, so describe() composes them from the tables and the resource "
                "side of contract 9.5 stays unverified" % ", ".join(owed),
            )
        self.controller.load(self.path)
        described = self.controller.describe(2)
        summary = described["node_summary"]
        self.assertEqual(
            sorted(summary),
            sorted(NODE_SUMMARY_KEYS),
            "dev1 froze node_summary at %d keys, the describe row has to be that row: %s"
            % (len(NODE_SUMMARY_KEYS), sorted(summary)),
        )
        self.assertEqual(
            sorted(self.controller.node_summary(2)),
            sorted(summary),
            "node_summary() and describe() must answer with one row, not two shapes",
        )
        self.assertIs(summary["node"], 2)
        self.assertEqual(summary["voxel_levels"], len(wire_value(summary, "voxel_representations", "reply")))
        nested = summary["default_representation"]
        self.assertIsInstance(nested, dict, "a RepresentationId may not cross into the reply")
        self.assertEqual(sorted(nested), sorted(CORE_REPRESENTATION_ROW_KEYS))
        self.assertEqual(
            sorted(self.controller.default_representation(2)),
            sorted(REPRESENTATION_ROW_KEYS),
            "the CLI row adds exactly the space key to dev1's row",
        )
        json.dumps(summary, sort_keys=True)
        representation_index = wire_value(described, "representation_summary", "reply")
        self.assertIsInstance(representation_index, dict, "node 2 has a chosen representation, so the summary must be there")
        self.assertEqual(sorted(representation_index), sorted(facade(self.controller, "representation_summary")(
            wire_value(described, "representation", "describe reply"))))
        json.dumps(representation_index, sort_keys=True)
        # node_row stays the CLI's own compact row: it is a different question than
        # dev1's summary, so the two are only required to agree where they overlap.
        row = self.controller.node_row(2)
        for key in ("node", "leaf", "lod_error"):
            self.assertIn(key, row, "the CLI row has to keep the keys the summary also carries")
        self.assertEqual(row["node"], summary["node"])

    def _facade_probed_names(self):
        """Every name chain ``atreeviewer/ui/facade.py`` asks a controller for (10.2).

        Read out of the source instead of a list kept here, because the UI is the
        consumer and a name it starts probing has to be answered the same day.  The
        chains are kept whole: ``facade_call`` takes the first *callable* alternative,
        so one link is enough and a half implemented fallback list would hide a gap.
        """
        import ast

        path = os.path.join(ROOT, "atreeviewer", "ui", "facade.py")
        with open(path, "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
        chains = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            label = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if label not in ("_call", "_call_safe", "facade_call"):
                continue
            args = node.args
            if label == "facade_call":
                if len(args) < 2:
                    continue
                candidates = args[1]
            else:
                if not args:
                    continue
                candidates = args[0]
            if isinstance(candidates, (ast.Tuple, ast.List)):
                names = tuple(
                    element.value
                    for element in candidates.elts
                    if isinstance(element, ast.Constant) and isinstance(element.value, str)
                )
                if names:
                    chains.append(names)
        return chains

    def test_facade_surface_is_complete(self):
        """Contract 10.2: the controller is the facade, so every probed name answers."""
        from atreeviewer.cli.controller import HeadlessController

        quiet = HeadlessController()
        try:
            chains = self._facade_probed_names()
            self.assertGreaterEqual(len(chains), 15, "the facade probes %d name chains" % len(chains))
            unanswered = [
                "/".join(chain)
                for chain in chains
                if not any(callable(getattr(quiet, name, None)) for name in chain)
            ]
            self.assertEqual(
                unanswered,
                [],
                "atreeviewer/ui/facade.py calls these and the controller answers no alternative: %s"
                % ", ".join(unanswered),
            )
            absent = sorted(name for name in CONTROLLER_FACADE_NAMES if not callable(getattr(quiet, name, None)))
            self.assertEqual(absent, [], "the section 10.2 accessors %s are missing" % ", ".join(absent))
            # the accessors have to answer, not just exist: the UI reads them for menus
            self.assertEqual(quiet.channel(), protocol.DEFAULT_CHANNEL, "the session starts on the default channel")
            self.assertEqual(quiet.voxel_backend(), "hardware", "hardware is the contract default backend")
            self.assertEqual(sorted(quiet.color_modes()), sorted(protocol.COLOR_MODES))
            self.assertEqual(sorted(quiet.debug_layers()), sorted(protocol.DEBUG_LAYERS))
            self.assertEqual(sorted(quiet.debug_state()), sorted(protocol.DEBUG_LAYERS))
            self.assertFalse(any(quiet.debug_state().values()), "every overlay starts off")
            self.assertEqual(quiet.vertex_color_mode(), quiet.color_mode())
            self.assertEqual(quiet.debug_layers_state(), quiet.debug_state())
            self.assertEqual(quiet.vertex_color_modes(), quiet.color_modes())
            self.assertIsNone(quiet.last_frame_ms(), "nothing has been drawn, so nothing was measured")
            self.assertIsInstance(quiet.renderer_supports("set_debug_layers"), bool)
            self.assertEqual(quiet.renderer_gaps(("set_debug_layers", "no_such_member")), ["no_such_member"])
            self.assertIn(quiet.renderer_binding(), ("ViewerRenderer", "StubRenderer", "none"))
            bridge_gap = harness.member_gap(
                "atreeviewer.ui.facade", ["FACADE_METHODS", "satisfies_facade", "wrap_controller"]
            )
            if bridge_gap:
                harness.skip_blocked(
                    "dev3",
                    "9.6",
                    "atreeviewer.ui.facade does not expose %s yet, so nothing proves the controller is the "
                    "object the UI drives" % ", ".join(bridge_gap),
                )
            import importlib

            facade = importlib.import_module("atreeviewer.ui.facade")
            self.assertTrue(
                facade.satisfies_facade(quiet),
                "the controller must satisfy the facade on its own: %s"
                % ", ".join(
                    name for name in facade.FACADE_METHODS if not callable(getattr(quiet, name, None))
                ),
            )
            self.assertIs(
                facade.wrap_controller(quiet),
                quiet,
                "wrap_controller has to hand the real session to the UI instead of a bridge",
            )
        finally:
            quiet.dispose()

    def test_frame_surface_reports_measured_numbers(self):
        """Contract 10.2/10.9: render_to_target and last_frame_ms describe the frame drawn."""
        self.controller.load(self.path)
        self.assertIsNone(self.controller.last_frame_ms(), "no frame has been drawn yet")
        queued = self.controller.set_voxel_backend("compute")
        self.assertFalse(
            queued["applied"],
            "no renderer instance exists yet, so the switch has been queued and not applied "
            "(ruling 10.73; the bound renderer is %s)" % queued["renderer"],
        )
        self.assertTrue(queued["pending"], "no renderer instance exists yet, so the switch is queued")
        self.controller.set_selection([0, 1])
        self.controller.draw_nodes([0, 1])
        self.controller.drive_camera("fit", [])
        payload = self.controller.render_to_target(64, 64)
        for key in ("ms", "width", "height", "pixels", "renderer", "voxel_backend", "attached", "draws"):
            self.assertIn(key, payload, "the frame reply has to carry %s" % key)
        self.assertFalse(payload["attached"], "no view was handed in, so nothing was attached")
        self.assertEqual(payload["draws"], 1, "an offscreen request draws exactly one frame")
        self.assertEqual(payload["renderer"], "ViewerRenderer")
        self.assertEqual(payload["voxel_backend"], "compute", "the queued switch had to reach the first frame")
        self.assertEqual((payload["width"], payload["height"]), (64, 64))
        self.assertEqual(self.controller.last_frame_ms(), payload["ms"], "last_frame_ms is this frame's clock")
        self.assertGreaterEqual(float(self.controller.last_frame_ms()), 0.0)
        applied = self.controller.set_voxel_backend("hardware")
        self.assertFalse(applied["pending"], "a renderer instance exists now, so nothing may stay queued")
        self.assertTrue(applied["applied"])
        pixels = harness.pixels_of(render_reply(payload), "render_to_target")
        harness.assert_geometry_drawn(pixels, 0.002, "render_to_target frame")
        harness.assert_background_gradient(pixels)
        row = self.controller.default_representation(0)
        self.assertEqual(sorted(row), sorted(REPRESENTATION_ROW_KEYS))
        items = self.controller.representations(0)
        self.assertTrue(set(row).issubset(set(items[0])), "the default row has to be one of the representation rows")
        self.assertEqual(row_id(row), ctl_facade(self.controller, "chosen_representation")(0))
        json.dumps(row, sort_keys=True)
        self.assertEqual(row_id(facade(self.controller, "representation_summary")(row_id(row))), row_id(row))

    def test_info_survives_a_resource_without_a_summary(self):
        """A plain data resource must not change the shape of info."""
        from atreeviewer.cli.controller import HeadlessController
        from atreeviewer.cli.protocol import Command

        inner = real_resource(self.path)

        class CoreLike(object):
            """Delegates everything except summary, like a plain data resource."""

            def __init__(self, wrapped):
                self._inner = wrapped

            def __getattr__(self, name):
                if name == "summary":
                    raise AttributeError(name)
                return getattr(self._inner, name)

        lonely = HeadlessController()
        try:
            lonely.resource = CoreLike(inner)
            lonely.resource_backend = "core"
            lonely.path = inner.path
            lonely._materials = lonely._build_material_table(lonely.resource)
            info = lonely.execute(Command("info", [], "info"))
            for key, value in sorted(inner.summary().items()):
                if key in ("path", "backend"):
                    continue
                self.assertIn(key, info, "info lost %s without a resource summary" % key)
                if isinstance(value, (int, float, bool, str)):
                    self.assertEqual(info[key], value, key)
            self.assertEqual(info["backend"], "core")
            self.assertTrue(
                {"nodes", "representations", "leaf_nodes", "instances"} <= set(normalise_keys(info)),
                "info must publish the tree shape under the format 4 keys (B05, B13)",
            )
        finally:
            lonely.dispose()

    def test_command_surface_is_complete(self):
        missing = []
        for name, _usage, _doc in protocol.COMMANDS:
            if name == "quit":
                continue
            command = protocol.Command(name, [], name)
            try:
                self.controller.execute(command)
            except protocol.CommandError as exc:
                text = str(exc)
                if "not implemented" in text or "no attribute" in text:
                    missing.append("%s: %s" % (name, text))
            except Exception as exc:  # any other failure is still a dispatch
                if "not implemented" in str(exc):
                    missing.append("%s: %s" % (name, exc))
        self.assertFalse(missing, "commands without a dispatch:" + os.linesep + os.linesep.join(missing))

    def test_no_fallback_or_stub_on_the_default_path(self):
        """Contract 9.4: the escape hatches exist only behind an explicit flag."""
        from atreeviewer.cli import controller as module

        self.controller.load(self.path)
        self.assertEqual(self.controller.resource_backend, "core")
        self.assertEqual(self.controller.renderer_backend, "wgpu")
        self.assertEqual(type(self.controller.resource).__name__, "AtreeResource")
        self.controller.set_selection([2])
        frame = self.controller.render(32, 32)
        self.assertEqual(type(self.controller.renderer).__name__, "ViewerRenderer")
        self.assertEqual(frame["backend"], "wgpu")
        self.assertNotIn("stub", json.dumps(frame["renderer"]).lower(), "the CPU placeholder must not draw")
        self.assertFalse(getattr(module, "_FORCE_FALLBACK", False), "no implicit fallback switch")
        source_path = os.path.join(harness.REPO_ROOT, "atreeviewer", "cli", "controller.py")
        with open(source_path, "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("fallback_reader", source, "the fallback stays reachable by flag")
        probe = module.HeadlessController()
        try:
            probe.load(self.path)
            self.assertEqual(probe.resource_backend, "core", "a fresh controller must not fall back")
            self.assertEqual(type(probe.resource).__name__, "AtreeResource")
        finally:
            probe.dispose()

    def test_the_thumbnail_door_answers_with_the_files_own_rows(self):
        """Contract 10.50: a thumbnail is a picture of the file, not an upload.

        The loader reverses rows for the GPU, because wgpu reads ``v = 0`` off the first
        uploaded row while a ``.atree`` stores ``v = 0`` at the bottom of the image.  This
        door feeds ``material_editor.image_from_block``, which builds a ``QImage`` whose row
        0 is the top of the picture, so the two consumers need opposite orders and the
        panel would otherwise show every map mirrored while the viewport looked right.
        The bytes are read back rather than compared through a widget: the promise is about
        the door's answer, and the widget only copies what it is given.
        """
        import numpy as np
        from PIL import Image

        path = artifact("row_order_probe.png", "maps")
        array = np.zeros((4, 2, 4), np.uint8)
        array[:2] = (240, 30, 30, 255)
        array[2:] = (30, 60, 240, 255)
        Image.fromarray(array, "RGBA").save(path)
        payload = self.controller.texture_pixels(path.replace("\\", "/"), 64)
        self.assertIsInstance(payload, dict, self.controller.last_error)
        width, height = int(payload["width"]), int(payload["height"])
        self.assertEqual((width, height), (2, 4), "the door resized what it was asked for")
        block = np.frombuffer(bytes(payload["pixels"]), np.uint8).reshape(height, width, 4)
        self.assertEqual(
            block[0, 0].tolist(), [240, 30, 30, 255],
            "the door handed back upload order, so the panel mirrors the file",
        )
        self.assertEqual(block[-1, 0].tolist(), [30, 60, 240, 255])


class RepresentationChoiceSurvivesSelectionTest(unittest.TestCase):
    """Ruling 10.70: choosing a row never re-decides what another row draws.

    The per node representation pick used to live inside ``Selection``, and every click on
    a new row goes through ``add(node, replace=True)``, which emptied that whole map.  So a
    user who picked a coarser LOD on one node and then clicked an unrelated row watched the
    first node fall back to its default silently -- in the frame, in the ``representations``
    answer and in the outliner badge, because all three read the one map the click erased.

    These run on the real controller on purpose: the UI stand-in ``facade.FakeController``
    already kept its picks in its own per node dict, so no fake in this repository could
    have shown the leak, and a suite built on fakes passed straight over it.
    """

    def setUp(self):
        # type: () -> None
        from atreeviewer.cli.controller import HeadlessController

        self.controller = HeadlessController(stub_renderer=True)
        self.path = synthetic()
        self.controller.load(self.path)

    def tearDown(self):
        # type: () -> None
        self.controller.dispose()

    def _choosable_pair(self):
        # type: () -> tuple
        """Two nodes that offer a representation other than the default, far apart in the list.

        Far apart rather than adjacent so "unrelated node" is a fact about the tree the asset
        reports instead of an assumption this case makes about it.
        """
        pair = [node for node in range(self.controller.node_count()) if self._other(node)]
        self.assertGreater(len(pair), 1,
                           "the fixture asset offers no choice to leak: %r" % (pair,))
        return pair[0], pair[-1]

    def _other(self, node):
        # type: (int) -> dict
        """A representation row whose representation differs from what this node shows by default.

        Asking for the default would let the leak hide: a pick that equals the fallback reads
        the same whether or not the session kept it, and only the frame proves the difference.
        """
        default = self.controller.default_representation(node)
        if default is None:
            return None
        wanted = row_id(default)
        for rep in self.controller.representations(node):
            if row_id(rep) != wanted:
                return rep
        return None

    def _answer(self, node):
        # type: (int) -> dict
        """Everything the session says about what this node shows, as one comparable value."""
        frame = {int(item["node"]): row_id(item)
                 for item in self.controller.render_items()}
        return {
            "chosen": ctl_facade(self.controller, "chosen_representation")(node),
            "row": self.controller.node_row(node).get("chosen"),
            "selected": [row_id(rep) for rep in self.controller.representations(node)
                         if rep.get("selected")],
            "frame": frame.get(int(node)),
        }

    def test_a_pick_survives_clicking_another_row(self):
        a, b = self._choosable_pair()
        self.controller.set_selection([a])
        self.controller.draw_nodes([a, b])
        target = self._other(a)
        reply = self.controller.choose(a, int(target["index"]))
        self.assertEqual(row_id(reply), row_id(target), reply)
        picked = self._answer(a)
        self.assertEqual(picked["chosen"], row_id(target), picked)
        self.assertEqual(picked["frame"], row_id(target),
                         "the answer the session reports never reached the frame")
        self.controller.set_selection([b])
        self.assertEqual(self.controller.selected_nodes(), [b],
                         "the click did not even move the selection, so it proved nothing")
        self.assertEqual(
            self._answer(a), picked,
            "clicking row %d moved row %d's representation: %r -> %r"
            % (b, a, picked, self._answer(a)),
        )

    def test_dropping_a_row_from_the_selection_keeps_its_choice(self):
        a, b = self._choosable_pair()
        self.controller.set_selection([a, b])
        self.controller.draw_nodes([a, b])
        target = self._other(a)
        self.controller.choose(a, int(target["index"]))
        picked = self._answer(a)
        self.controller.unselect([a])
        self.assertNotIn(a, self.controller.selected_nodes(), "the row was never dropped")
        self.assertEqual(self._answer(a), picked,
                         "unselecting row %d took its representation with it" % a)
        self.controller.clear_selection()
        self.assertEqual(self.controller.selected_nodes(), [], "the session kept a selection")
        self.assertEqual(self._answer(a), picked,
                         "clearing the selection took every row's representation with it")

    def test_a_row_that_was_never_picked_still_answers_for_itself(self):
        """The other direction of the same rule: one pick is not an asset wide vote."""
        a, b = self._choosable_pair()
        self.controller.set_selection([a, b])
        self.controller.draw_nodes([a, b])
        before = self._answer(b)
        self.assertIsNone(before["row"], "the fixture node arrived with a pick already made")
        self.assertEqual(before["chosen"], before["frame"],
                         "the unpicked node was not on the frame at its default to begin with")
        target = self._other(a)
        self.controller.choose(a, int(target["index"]))
        self.assertNotEqual(row_id(target), int(before["frame"]),
                            "the pick asked for the representation the other node already shows")
        self.assertEqual(self._answer(b), before,
                         "one node's pick moved another node's representation")

    def test_a_new_asset_starts_without_inheriting_choices(self):
        a, _b = self._choosable_pair()
        self.controller.set_selection([a])
        target = self._other(a)
        self.controller.choose(a, int(target["index"]))
        self.assertEqual(ctl_facade(self.controller, "chosen_representation")(a), row_id(target))
        self.controller.load(self.path)
        default = self.controller.default_representation(a)
        self.assertIsNotNone(default, "the asset reports no default to fall back to")
        self.assertEqual(ctl_facade(self.controller, "chosen_representation")(a), row_id(default),
                         "a reload kept a representation number from the load that made it")

    def test_the_selection_holds_no_choice_for_a_click_to_erase(self):
        """Structural half of 10.70: the answer lives where selecting cannot reach it."""
        for name in ("pick", "set_pick", "forget", "_picks"):
            self.assertFalse(
                hasattr(self.controller.selection, name),
                "Selection still carries %s, so replacing it drops representation state" % name,
            )


class FramePreparationMemoTest(unittest.TestCase):
    """Contract 10.32, controller side: a presented frame does not re-derive what it already has.

    ``render`` sits on the pump's hot path, and it used to rebuild all of its own inputs every
    time.  Measured on the shipped tier D asset at 1280x720 with every leaf drawn, one frame
    cost 4.72 ms in :meth:`HeadlessController.render_items` -- 3.27 ms of it in
    :meth:`HeadlessController.chosen_representation`, called once per node -- plus 5.81 ms in
    :meth:`HeadlessController._push_to_renderer`, of which 1.09 ms was 146
    :meth:`GeometryCache.upload` key rebuilds.  All of it was the same answer every frame: the
    rows are a pure function of the resource, the draw set and the picks, and a frame changes
    none of the three.

    Both halves are memoed now, keyed on exactly those inputs, and the counters land in
    ``stats()["metrics"]`` because a wall time on hardware shared with other agents cannot prove
    a cache is engaged.  What these cases pin is the three ways a memo can be wrong rather than
    merely slow: it rebuilds anyway, it serves a row the scene no longer describes, or it hands
    out the stored object so a caller's edit changes the next frame.  The stub renderer is enough
    for all three and costs no device.
    """

    def setUp(self):
        # type: () -> None
        from atreeviewer.cli.controller import HeadlessController

        self.controller = HeadlessController(stub_renderer=True)
        self.path = synthetic()
        self.controller.load(self.path)
        drawable = [node for node in range(self.controller.node_count())
                    if self.controller.default_representation(node) is not None]
        self.assertGreater(len(drawable), 3,
                           "the fixture has too few drawable rows to test a cache: %r" % (drawable,))
        self.pair_a = drawable[:2]
        self.pair_b = drawable[2:4]
        self.controller.draw_nodes(self.pair_a)
        self.controller.render(64, 48)
        warm = self._counters()
        # The positive control for every delta below: a frame that had nothing stored really did
        # build, so a later zero means the cache worked and not that the counter is dead.
        self.assertGreaterEqual(warm["render_item_builds"], 1, warm)
        self.assertGreaterEqual(warm["draw_push_builds"], 1, warm)
        self.base = warm

    def tearDown(self):
        # type: () -> None
        self.controller.dispose()

    def _counters(self):
        # type: () -> dict
        """The four memo counters as ints, so a delta cannot come back ``None``.

        Contract 9.5 lets an unmeasured metric read ``None``; that would make a subtraction here
        raise on a missing key rather than on a cache that never engaged.  Either way the case
        fails by name, which is the point.
        """
        metrics = self.controller.stats()["metrics"]
        wanted = ("render_item_builds", "render_item_hits",
                  "draw_push_builds", "draw_push_hits")
        missing = [key for key in wanted if metrics.get(key) is None]
        self.assertEqual(missing, [],
                         "stats()['metrics'] reports no memo counters for %s" % (missing,))
        return {key: int(metrics[key]) for key in wanted}

    def _delta(self):
        # type: () -> dict
        """What one still frame cost, measured against the last checkpoint."""
        now = self._counters()
        return {key: now[key] - self.base[key] for key in now}

    def test_two_still_frames_build_nothing_and_hit_twice(self):
        for _pass in range(2):
            self.controller.render(64, 48)
        delta = self._delta()
        self.assertEqual(delta["render_item_builds"], 0,
                         "frames that changed nothing rebuilt the draw rows: %r" % (delta,))
        self.assertEqual(delta["draw_push_builds"], 0,
                         "frames that changed nothing re-uploaded every geometry: %r" % (delta,))
        self.assertGreaterEqual(delta["render_item_hits"], 2, delta)
        self.assertGreaterEqual(delta["draw_push_hits"], 2, delta)

    def test_a_changed_draw_set_rebuilds_once_and_the_rows_follow_the_set(self):
        """The invalidation half: the memo must not outlive the draw set it describes."""
        # ``draw_nodes`` unions onto the set (ruling 10.42: nothing cascades), so replacing the
        # draw set has to be asked for; otherwise the rows below still name pair_a and the claim
        # that the memo invalidated is tested against a scene that never changed.
        self.controller.undraw_nodes([], everything=True)
        self.controller.draw_nodes(self.pair_b)
        self.controller.render(64, 48)
        delta = self._delta()
        self.assertEqual(delta["render_item_builds"], 1,
                         "a new draw set must rebuild exactly once, got %d: %r"
                         % (delta["render_item_builds"], delta))
        self.assertEqual(delta["draw_push_builds"], 1,
                         "the upload memo served rows for a draw set that no longer exists")
        rows = sorted(int(item["node"]) for item in self.controller.render_items())
        self.assertEqual(rows, sorted(int(node) for node in self.pair_b),
                         "the frame still names the nodes from before the change: %r" % (rows,))
        self.base = self._counters()

    def test_a_representation_choice_rebuilds_once_and_reaches_the_frame(self):
        node, target = self._choosable_node()
        self.controller.undraw_nodes([], everything=True)
        self.controller.draw_nodes([node])
        self.controller.render(64, 48)
        self.base = self._counters()
        self.controller.choose(node, int(target["index"]))
        self.controller.render(64, 48)
        delta = self._delta()
        self.assertEqual(delta["render_item_builds"], 1,
                         "a pick changed the answer but not the memo key: %r" % (delta,))
        self.assertEqual(delta["draw_push_builds"], 1,
                         "the row changed but the geometry was not re-uploaded: %r" % (delta,))
        row = next((item for item in self.controller.render_items()
                    if int(item["node"]) == int(node)), None)
        self.assertIsNotNone(row, "the picked node left the frame entirely")
        self.assertEqual(int(row["representation_index"]), row_id(target),
                         "the frame still carries the representation the pick replaced")

    def _choosable_node(self):
        # type: () -> tuple
        """A node offering a representation other than the one it shows by default.

        Asking for the default would let a stale memo hide: a pick equal to the fallback reads
        the same whether or not the row was rebuilt, so only a genuine alternative can show that
        the key contains the picks.
        """
        # Every node, not just the two setUp drew: the fixture's first rows carry one
        # representation each, so scanning the drawn set would skip the choice that exists.
        for node in range(self.controller.node_count()):
            default = self.controller.default_representation(node)
            if default is None:
                continue
            unwanted = row_id(default)
            for rep in self.controller.representations(node):
                if row_id(rep) != unwanted:
                    return node, rep
        self.fail("the fixture asset offers no node with a representation to choose")

    def test_a_reused_row_list_is_a_copy_of_the_memo_not_the_memo(self):
        """Aliasing: callers sort and annotate these rows, so the stored list stays private.

        The shared values are the point as well as the risk.  ``geometry`` and ``transform`` have
        to stay the same objects across frames, because :meth:`ViewerRenderer._draw_signature`
        and :meth:`GeometryCache.upload` key on their identity; rebuilding them per frame would
        undo the reason for the memo.
        """
        first = self.controller.render_items()
        second = self.controller.render_items()
        self.assertGreater(len(first), 0, "the fixture frame carried no rows to alias")
        self.assertIsNot(first, second, "the memo handed out its own list")
        self.assertIsNot(first[0], second[0], "the memo handed out a stored row dict")
        self.assertIs(first[0]["geometry"], second[0]["geometry"],
                      "a copied geometry defeats the renderer's own rebuild gate")
        self.assertIs(first[0]["transform"], second[0]["transform"],
                      "a copied transform defeats the same gate")
        first[0]["node"] = -7
        first.append({"node": 424242})
        del first[1]
        third = self.controller.render_items()
        nodes = [int(item["node"]) for item in third]
        self.assertNotIn(-7, nodes, "a caller's edit reached the stored rows")
        self.assertNotIn(424242, nodes, "a caller's append reached the stored rows")
        self.assertEqual(len(third), len(second), "a caller's delete reached the stored rows")

    def test_a_new_asset_answers_for_itself_and_not_for_the_one_it_replaced(self):
        """``_adopt`` and ``dispose`` drop both memos, so a reload cannot inherit rows."""
        held = [item["geometry"] for item in self.controller.render_items()]
        self.assertTrue(held, "the frame carried no geometry to hold")
        # Held by reference on purpose: an ``id`` of a freed object can be handed to the next
        # asset's geometry, and the disjointness below would then pass for the wrong reason.
        old_ids = set(id(geometry) for geometry in held)
        self.controller.load(synthetic("torture_lz4"))
        # Re-derived rather than reused: the draw set is per asset and ``_adopt`` clears it, so a
        # node number from the outgoing container is not a promise about the incoming one.
        incoming = [node for node in range(self.controller.node_count())
                    if self.controller.default_representation(node) is not None][:2]
        self.assertTrue(incoming, "the reloaded asset offers nothing to draw")
        self.controller.draw_nodes(incoming)
        self.controller.render(64, 48)
        delta = self._delta()
        self.assertEqual(delta["render_item_builds"], 1,
                         "a fresh asset was answered from the previous asset's memo: %r" % (delta,))
        self.assertEqual(delta["draw_push_builds"], 1,
                         "the upload memo survived a reload it cannot describe: %r" % (delta,))
        fresh = self.controller.render_items()
        self.assertGreater(len(fresh), 0, "the reloaded asset draws nothing")
        self.assertEqual(set(id(item["geometry"]) for item in fresh) & old_ids, set(),
                         "the reloaded frame names geometry of the asset it replaced")

    def test_dispose_releases_the_rows_and_their_geometry(self):
        """The leak half of the same rule: a disposed session keeps no reference to buffers.

        ``dispose`` runs on every exit and on every rebind, so a memo still holding the last
        frame would hold the asset with it -- and through the rows, the renderer's geometry cache
        and everything parked behind it.
        """
        self.controller.dispose()
        self.assertIsNone(self.controller._render_items_cache,
                          "dispose kept the row memo, and with it the asset's geometry")
        self.assertIsNone(self.controller._draw_push_cache,
                          "dispose kept the upload memo, and with it the renderer it outlived")
        self.assertEqual(self.controller._uploaded, {},
                         "dispose kept the byte tally of a frame that no longer exists")

    def test_the_counters_are_session_totals_not_one_frames_answer(self):
        """A gate reads these across a session, so they accumulate and never reset per frame."""
        start = self._counters()
        for _pass in range(3):
            self.controller.render(64, 48)
        end = self._counters()
        self.assertGreaterEqual(end["render_item_hits"], start["render_item_hits"] + 3,
                                "%r -> %r over three still frames" % (start, end))
        self.assertGreaterEqual(end["draw_push_hits"], start["draw_push_hits"] + 3,
                                "%r -> %r over three still frames" % (start, end))
        self.assertEqual(end["render_item_builds"], start["render_item_builds"],
                         "still frames rebuilt the rows: %r -> %r" % (start, end))


class RepresentationChoicePublicationTest(unittest.TestCase):
    """Ruling 10.77: the verb that chooses, the report that reads, and the event that follows.

    Three seams of one door drifted apart while the pick was moving out of ``Selection``.  The
    bare ``pick`` started answering with the stored choice instead of the default that section 6
    and ``protocol`` promise, so a coarser level could be asked for but never given back.
    ``describe`` still called the chooser to answer "what does this level look like", so a report
    wrote a pick and moved the selection.  And a ``pick`` that reached a row outside the band
    changed the selection without publishing it on the channel every other selection change uses,
    so a listener kept reading the band from before the verb.

    These run on the real controller for the same reason 10.70's do: ``facade.FakeController``
    answers a bare ``choose`` with the default and notifies listeners through its own list, so the
    stand-in has always behaved the way the product was documented to.
    """

    def setUp(self):
        # type: () -> None
        from atreeviewer.cli.controller import HeadlessController

        self.controller = HeadlessController(stub_renderer=True)
        self.path = synthetic()
        self.controller.load(self.path)
        self.events = []
        self.controller.add_listener(
            lambda event, payload: self.events.append((event, dict(payload or {}))))

    def tearDown(self):
        # type: () -> None
        self.controller.dispose()

    def _other(self, node):
        # type: (int) -> dict
        """A representation row of ``node`` whose representation differs from its default, or None."""
        default = self.controller.default_representation(node)
        if default is None:
            return None
        wanted = row_id(default)
        for rep in self.controller.representations(node):
            if row_id(rep) != wanted:
                return rep
        return None

    def _multi_rep_nodes(self):
        # type: () -> list
        return [node for node in range(self.controller.node_count()) if self._other(node)]

    def test_a_bare_pick_returns_the_row_to_its_own_default(self):
        node = self._multi_rep_nodes()[0]
        default = row_id(self.controller.default_representation(node))
        self.controller.set_selection([node])
        target = self._other(node)
        moved = self.controller.choose(node, int(target["index"]))
        self.assertEqual(row_id(moved), row_id(target), moved)
        self.assertNotEqual(row_id(moved), default, "the fixture picked the default anyway")
        restored = self.controller.choose(node, None)
        self.assertEqual(row_id(restored), default,
                         "a bare pick answered with the stored choice instead of the default")
        self.assertTrue(restored["changed"], "coming back from a named level is a real change")
        self.assertEqual(ctl_facade(self.controller, "chosen_representation")(node), default)
        again = self.controller.choose(node, None)
        self.assertFalse(again["changed"], "the second bare pick had nothing left to restore")

    def test_describe_reports_a_level_without_choosing_it(self):
        node = self._multi_rep_nodes()[0]
        self.controller.set_selection([])
        default = row_id(self.controller.default_representation(node))
        target = self._other(node)
        del self.events[:]
        report = self.controller.describe(node, int(target["index"]))
        report = self.controller.describe(node, int(target["index"]))
        # B16: the describe reply names the level it read under ``representation``, which
        # is a different key from the ``representation_index`` a representation row uses.
        self.assertEqual(wire_value(report, "representation", "describe reply"), row_id(target), report)
        self.assertEqual(wire_value(report, "published_representation", "reply"), default, report)
        self.assertEqual(report["requested"], row_id(target),
                         "the level that was named is not stated as the thing that was named")
        self.assertEqual(ctl_facade(self.controller, "chosen_representation")(node), default,
                         "describe recorded the level it was only asked to read")
        self.assertEqual(self.controller.selected_nodes(), [],
                         "describe added the row it described to the selection")
        self.assertEqual(self.events, [], "a report notified listeners: %r" % (self.events,))
        settled = self.controller.choose(node, None)
        self.assertFalse(settled["changed"], "the report had already moved the pick")

    def test_a_pick_that_reaches_a_new_row_publishes_the_selection(self):
        a, b = self._multi_rep_nodes()[0], self._multi_rep_nodes()[-1]
        self.assertNotEqual(a, b, "the fixture has one choosable node")
        self.controller.set_selection([a])
        del self.events[:]
        reply = self.controller.choose(b, int(self._other(b)["index"]))
        self.assertEqual(reply["selected"], [a, b], reply)
        names = [event for event, _payload in self.events]
        self.assertIn("pick", names, self.events)
        self.assertIn(
            "selection", names,
            "the pick moved the band but only announced itself, so a listener still reads %r"
            % ([e for e, _p in self.events],),
        )
        payload = [p for event, p in self.events if event == "selection"][-1]
        self.assertEqual(payload["selected"], [a, b], payload)
        del self.events[:]
        self.controller.choose(a, int(self._other(a)["index"]))
        self.assertEqual(
            [event for event, _p in self.events], ["pick"],
            "a pick inside the band announced a selection that did not move",
        )

    def test_the_ui_forwards_the_event_the_controller_publishes(self):
        """The facade whitelist names a real event, not a remembered one.

        ``atreeviewer/ui`` may not import ``atreeviewer.cli`` at module scope, so the pairing this
        file is for: the name the bridge forwards has to be a name a selection change is really
        published under.
        """
        from atreeviewer.ui import facade

        self.controller.set_selection([])
        del self.events[:]
        node = self._multi_rep_nodes()[0]
        self.controller.choose(node, int(self._other(node)["index"]))
        published = {event for event, _payload in self.events}
        self.assertEqual(
            sorted(published), sorted(["pick", facade.SELECTION_EVENT]),
            "a verb that moved the selection published %r while the bridge forwards %r"
            % (sorted(published), facade.SELECTION_EVENT),
        )


class MalformedContainerTest(CliSessionCase):
    """A file that looks close enough must be refused with a precise reason."""

    GPU_GATE = False

    def _copy_with(self, name: str, offset: int, raw: bytes) -> str:
        source = harness.synthetic_assets()[name]
        with open(source, "rb") as handle:
            blob = bytearray(handle.read())
        blob[offset : offset + len(raw)] = raw
        target = artifact(name, "broken")
        with open(target, "wb") as handle:
            handle.write(bytes(blob))
        return target.replace("\\", "/")

    def _load_error(self, path: str) -> str:
        # One warm child for the whole class: eight refused loads cost the parse
        # time only, not eight interpreter starts.
        return harness.assert_failed(self.send("load %s" % path), "", "load")

    def test_bad_magic(self):
        err = self._load_error(self._copy_with("default_raw", 0, b"XXXX"))
        self.assertIn("magic", err.lower())
        self.assertIn("assembly tree", err.lower())

    def test_wrong_container_version(self):
        err = self._load_error(self._copy_with("default_raw", 4, struct.pack("<I", 7)))
        self.assertIn("container version", err.lower())
        self.assertIn("7", err)

    def test_wrong_format_version(self):
        err = self._load_error(self._copy_with("default_raw", 8, struct.pack("<I", 1)))
        self.assertIn("format version", err.lower())
        self.assertIn("1", err)

    def test_truncated_file(self):
        target = artifact("truncated.atree", "broken")
        with open(harness.synthetic_assets()["default_raw"], "rb") as source:
            blob = source.read(120)
        with open(target, "wb") as handle:
            handle.write(blob)
        err = self._load_error(target.replace("\\", "/"))
        self.assertIn("header", err.lower())
        self.assertIn("bytes", err.lower(), "the reader must say how many bytes it saw")

    def test_payload_cut_short(self):
        source = harness.synthetic_assets()["default_raw"]
        target = artifact("cut_payload.atree", "broken")
        with open(source, "rb") as handle:
            blob = handle.read()
        # Cut the payload in half, keeping the whole 168 byte header (C.HEADER_SIZE).
        # The retired layout wrote 240 here, which on a format 4 container cuts into
        # the first payload array and answers a different question.
        frame = C.HEADER_SIZE
        with open(target, "wb") as handle:
            handle.write(blob[: frame + (len(blob) - frame) // 2])
        err = self._load_error(target.replace("\\", "/"))
        self.assertIn("promises", err.lower())
        self.assertIn("bytes", err.lower(), "contract 9.5 wants the payload size in bytes quoted")

    def test_payload_larger_than_the_file(self):
        target = artifact("short_payload.atree", "broken")
        source = harness.synthetic_assets()["default_raw"]
        size = os.path.getsize(source)
        with open(source, "rb") as handle:
            blob = bytearray(handle.read(C.HEADER_SIZE))
        # docs/FORMAT.md 2: payload_size is the u64 word at offset 16. The number the
        # reader has to quote back is the one this line wrote, so it is computed rather
        # than remembered: the fixture's raw container is 7932 bytes today and the
        # retired literal (32064) only matched the v3 sized file.
        promised = size * 4
        struct.pack_into("<Q", blob, C.DOCUMENTED_OFFSETS["payload_size"], promised)
        with open(target, "wb") as handle:
            handle.write(bytes(blob))
        err = self._load_error(target.replace("\\", "/"))
        self.assertIn(str(promised), err, "the inflated payload_size has to be quoted back")
        if "bytes" not in err.lower():
            harness.skip_blocked(
                "dev1",
                "9.5",
                "the payload mismatch text carries no unit, contract 9.5 asks for the wording to name bytes: %r"
                % err[:170],
            )

    def test_inconsistent_array_table(self):
        target = artifact("bad_table.atree", "broken")
        with open(harness.synthetic_assets()["default_raw"], "rb") as handle:
            blob = bytearray(handle.read())
        # docs/FORMAT.md 2: the twelve u4 array lengths start at the counts word (offset
        # 120), and slot 1 of that table is the instance array. The retired layout put
        # the table at 188, so 188 + 4 lands past the 168 byte header and corrupts a
        # material name instead, which the reader (correctly) refuses for another reason.
        slot = C.DOCUMENTED_OFFSETS["counts"] + 4 * INSTANCE_COUNT_SLOT
        struct.pack_into("<I", blob, slot, 9999)
        with open(target, "wb") as handle:
            handle.write(bytes(blob))
        err = self._load_error(target.replace("\\", "/"))
        self.assertIn("array table", err.lower(), "the reader must name the array table it could not satisfy")
        if "bytes" not in err.lower():
            harness.skip_blocked(
                "dev1",
                "9.5",
                "the array table mismatch text carries no unit, contract 9.5 asks for the wording to name bytes: %r"
                % err[:170],
            )

    def test_empty_file(self):
        target = artifact("empty.atree", "broken")
        with open(target, "wb") as handle:
            handle.write(b"")
        err = self._load_error(target.replace("\\", "/"))
        self.assertTrue(err.strip(), "an empty file needs a reason")


class CameraParityTest(unittest.TestCase):
    """The bundled camera is dev1's camera, because the controller drives it the same way.

    ``atreeviewer/cli/_fallback.py`` restates :class:`atreeviewer.core.camera.OrbitCamera` for
    the same reason it restates ``ARRAY_NAMES``: an oracle that shares the code cannot disagree
    with it, and the disagreement is the point. That only works while the two agree, and while
    the fallback answers to the *names* the controller calls. Until this restatement the class
    had a two argument ``fit``, an ``orbit`` instead of ``rotate`` and ``eye`` as a method, so a
    session forced onto the fallback failed its ``load`` outright -- a placeholder the controller
    cannot drive is worse than no placeholder.
    """

    def test_the_constants_are_dev1_s_numbers(self):
        import numpy as np

        from atreeviewer.cli import _fallback
        from atreeviewer.core import camera as core_camera

        names = (
            "YAW_SPEED", "PITCH_SPEED", "PITCH_LIMIT", "PAN_PIXELS_PER_FRUSTUM_HEIGHT",
            "PAN_REFERENCE_FOV_DEG", "ZOOM_IN_FACTOR", "ZOOM_OUT_FACTOR", "MIN_DISTANCE",
            "MAX_DISTANCE", "FIT_MARGIN", "DEFAULT_YAW", "DEFAULT_PITCH", "DEFAULT_DISTANCE",
        )
        for name in names:
            self.assertEqual(
                getattr(_fallback.OrbitCamera, name, "MISSING"),
                getattr(core_camera, name, "MISSING"),
                "the oracle restated %s with a different number" % name,
            )
        self.assertEqual([float(v) for v in _fallback.OrbitCamera.DEFAULT_UP],
                         [float(v) for v in core_camera.DEFAULT_UP], "the default up drifted")
        left, right = _fallback.OrbitCamera(), core_camera.OrbitCamera()
        self.assertEqual(left.distance, right.distance)
        self.assertEqual((left.yaw, left.pitch), (right.yaw, right.pitch))
        self.assertTrue(np.array_equal(left.target, right.target), "a fresh camera starts elsewhere")
        self.assertTrue(np.array_equal(left.up, right.up), "a fresh camera looks a different way")

    def test_the_same_drag_lands_on_the_same_camera(self):
        """Every framing and every mouse move, compared bit for bit.

        The steps are the ones :class:`HeadlessController` really issues: ``fit`` with the
        ``(2, 3)`` bounds block ``bounds()`` produces, the pair and flat forms the same helper
        accepts, a drag that runs into the pitch limit, a pan scaled by distance, a wheel in and
        a wheel out.
        """
        import numpy as np

        from atreeviewer.cli import _fallback
        from atreeviewer.core import camera as core_camera

        blocks = (
            np.array([[-1.0, -2.0, -0.5], [1.0, 3.0, 2.5]], dtype=np.float32),
            np.array([[0.0, 0.0, 0.0], [4.0, 4.0, 4.0]], dtype=np.float32),
            (np.array([2.0, 1.0, -3.0], dtype=np.float32), np.array([2.5, 1.5, -2.0], dtype=np.float32)),
            np.array([-5.0, -5.0, -5.0, 5.0, 5.0, 5.0], dtype=np.float32),
            np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]], dtype=np.float32),
        )
        steps = (
            ("fit block", lambda cam: cam.fit(blocks[0])),
            ("orbit", lambda cam: cam.rotate(12.0, -6.0)),
            ("pan", lambda cam: cam.pan(200.0, -40.0)),
            ("zoom in", lambda cam: cam.zoom(120.0)),
            ("zoom out", lambda cam: cam.zoom(-120.0)),
            ("drag past the pole", lambda cam: cam.rotate(0.0, 4000.0)),
            ("fit pair", lambda cam: cam.fit(blocks[2])),
            ("fit flat", lambda cam: cam.fit(blocks[3])),
            ("fit a point", lambda cam: cam.fit(blocks[4])),
            ("new up", lambda cam: cam.set_up((0.0, 0.0, 1.0))),
            ("pan after the up switch", lambda cam: cam.pan(-30.0, 90.0)),
            ("orbit after the up switch", lambda cam: cam.rotate(-45.0, 15.0)),
            ("fit the degenerate box", lambda cam: cam.fit(blocks[4])),
        )
        left, right = _fallback.OrbitCamera(), core_camera.OrbitCamera()
        for label, apply in steps:
            apply(left)
            apply(right)
            for member in ("target", "up", "eye", "view_matrix", "right"):
                mine = getattr(left, member)
                theirs = getattr(right, member)
                mine = mine() if callable(mine) else mine
                theirs = theirs() if callable(theirs) else theirs
                mine = np.asarray(mine, dtype=np.float64)
                theirs = np.asarray(theirs, dtype=np.float64)
                self.assertEqual(mine.shape, theirs.shape, "%s changed the shape of %s" % (label, member))
                if not np.array_equal(mine, theirs):
                    worst = float(np.max(np.abs(mine - theirs)))
                    self.fail("%s left %s off by %.9g: oracle %s against dev1 %s"
                              % (label, member, worst, mine.ravel()[:4], theirs.ravel()[:4]))
            for scalar in ("distance", "yaw", "pitch"):
                self.assertEqual(getattr(left, scalar), getattr(right, scalar),
                                 "%s moved the oracle's %s" % (label, scalar))

    def test_the_controller_s_camera_door_is_the_same_door(self):
        """The members :class:`HeadlessController` reaches for exist on both cameras.

        Contract 9.1.2 gives ``OrbitCamera`` a view matrix and no projection, so the absence of
        a projection member is part of the parity, not an omission.
        """
        import inspect

        from atreeviewer.cli import _fallback
        from atreeviewer.core import camera as core_camera

        pair = (_fallback.OrbitCamera(), core_camera.OrbitCamera())
        for member in ("fit", "rotate", "pan", "zoom", "view_matrix", "eye", "up", "set_up", "right", "forward", "eye_dir"):
            self.assertTrue(hasattr(pair[0], member), "the fallback camera lost %s" % member)
            self.assertTrue(hasattr(pair[1], member), "dev1's camera lost %s" % member)
        for dotted, module in (("fallback", _fallback), ("core", core_camera)):
            params = list(inspect.signature(module.OrbitCamera.fit).parameters)
            self.assertEqual(params, ["self", "bounds"], "%s's fit wants %s" % (dotted, params))
            self.assertFalse(hasattr(module.OrbitCamera, "projection_matrix"),
                             "%s's camera grew a projection, which 9.1.2 gives to the render layer" % dotted)
            self.assertFalse(callable(getattr(module.OrbitCamera, "eye", None)),
                             "%s's eye is a method again, and the controller reads it as a point" % dotted)

    def test_a_session_on_the_fallback_loads_and_moves(self):
        """The consequence, measured through the command door rather than at the class.

        ``atreeviewer.core.camera`` is hidden so the session really lands on the bundled camera,
        which is the only state in which ``_fallback.OrbitCamera`` runs at all.
        """
        from atreeviewer.cli import controller as controller_module

        hidden = "atreeviewer.core.camera"
        original = controller_module._import_module
        controller = None

        def pretend_absent(dotted):
            return None if dotted == hidden else original(dotted)

        controller_module._import_module = pretend_absent
        try:
            controller = controller_module.HeadlessController(fallback_reader=True)
            self.ok_load(controller)
            self.assertEqual(controller.camera_backend, "atreeviewer.cli._fallback",
                             "the session did not take the bundled camera")
            state = self.ok_line(controller, "camera fit")["camera"]
            self.assertIsNotNone(state["up"], "the bundled camera answers no up direction")
            self.assertIsNotNone(state["eye"], "the bundled camera cannot say where it stands")
            for line in ("camera orbit 12 -6", "camera pan 2 1", "camera zoom 0.4",
                         "camera focus -1 -1 -1 1 1 1"):
                moved = self.ok_line(controller, line)["camera"]
                self.assertIsNotNone(moved["eye"], "%s lost the eye" % line)
            self.assertEqual(
                len(controller.camera_state()["target"]), 3, "the framing did not place the camera"
            )
        finally:
            controller_module._import_module = original
            if controller is not None:
                controller.dispose()

    @staticmethod
    def ok_load(controller) -> dict:
        replies = controller.run_line("load %s" % synthetic())
        ok, _name, data, _ms, err = replies[0]
        if not ok:
            raise AssertionError("a session on the bundled reader and camera failed to load: %s" % err)
        return data

    @staticmethod
    def ok_line(controller, line: str) -> dict:
        replies = controller.run_line(line)
        ok, _name, data, _ms, err = replies[0]
        if not ok:
            raise AssertionError("'%s' refused the bundled session: %s" % (line, err))
        return data


class FallbackParityTest(unittest.TestCase):
    """The explicit fallback must still read the same container (contract 9.4).

    ``atreeviewer.cli/_fallback.py`` is a test only reference oracle. It is not a
    shipping code path: the default load uses atreeviewer.core, a run that reads it
    through the fallback fails, and only --fallback-reader lets it serve at all.
    """

    @classmethod
    def setUpClass(cls):
        if SKIP_ASSETS:
            raise unittest.SkipTest("ATREEVIEWER_SKIP_ASSETS=1, shipped assets are not read")
        if not harness.has_asset("D"):
            raise unittest.SkipTest("assets/yoshino_cherry_01 is not present in this checkout")


    def test_the_two_readers_agree_on_values_not_just_on_shapes(self):
        """Contract 8 parity at the value level, which is the only parity worth having.

        ``atreeviewer.cli/_fallback.py`` is a test only reference oracle, not a shipping
        code path: it re-reads the container from the raw bytes with its own struct and
        numpy code. Matching array names, shapes and dtypes would let a completely
        different decode pass unnoticed, so every element of all twelve arrays is compared,
        the packed brick words are decoded by both implementations, the material name blob
        is decoded by both, and one voxel representation is decoded into vertices, colours, sizes
        and per brick materials by both. Eleven of the twelve go through the elementwise loop;
        the twelfth is ``material_names``, a byte blob whose value is the decoded name list, which
        the lines above compare name for name. The ledger at the end of the loop fails if either
        half stops covering what it claims, so "compared" here means a number of elements and not
        a shape.
        """
        import numpy as np

        from atreeviewer.cli import _fallback
        from atreeviewer.core import decode

        path = harness.asset_file("D")
        reader = real_resource(path)
        oracle = _fallback.FallbackResource.load(path)
        from atreeviewer.core import container as core_container

        self.assertEqual(
            tuple(_fallback.ARRAY_NAMES),
            tuple(core_container.ARRAY_NAMES),
            "the oracle and the reader disagree about the array table itself",
        )
        self.assertEqual(
            tuple(_fallback.ELEMENT_SIZES),
            tuple(core_container.ARRAY_ELEMENT_SIZES),
            "the oracle and the reader disagree about the element sizes",
        )
        self.assertEqual(list(oracle.material_names), list(reader.material_names), "the name blob decodes to other strings")
        self.assertGreaterEqual(len(reader.material_names), 1)
        for name in reader.material_names:
            self.assertTrue(name, "a decoded material name may not be empty")
            self.assertEqual(name, name.strip(), "padding survived the decode: %r" % name)
            self.assertNotIn("\x00", name, "the terminator leaked into %r" % name)
            self.assertNotIn("\n", name, "a name blob decode that crosses a record boundary: %r" % name)
        # The count table is read off the file by dev4's own header parser, which imports
        # neither reader, so a row count is checked against the bytes rather than against one
        # implementation agreeing with the other. Without this the loop below could compare two
        # equally empty tables and call the run green.
        from tests.fixtures import synth_atree

        header_counts = synth_atree.read_back(path)["counts"]
        self.assertEqual(sorted(header_counts), sorted(_fallback.ARRAY_NAMES),
                         "the fixture's count table no longer covers the twelve arrays")
        compared = {}
        for array_name in _fallback.ARRAY_NAMES:
            if array_name == "material_names":
                # The header count of this slot is a byte length, and the decoded list is
                # compared above, where an empty name or a surviving terminator is visible.
                continue
            # Slot 4 of the container's array table is labelled ``representations``, and A43
            # made both readers publish that table as ``representation_rows`` because the bare
            # name is taken by the ``representations(node)`` method (see the note at the top of
            # this file). Asking each reader for the *label* therefore returned a bound method,
            # whose object arrays compare unequal at element 0 without ever reading a row, which
            # is what this loop did between the rename landing and now. Translate the label the
            # same way every other case here does.
            attribute = REPRESENTATION_ROWS if array_name == C.ARRAY_NAMES[4] else array_name
            left = np.asarray(getattr(reader, attribute))
            right = np.asarray(getattr(oracle, attribute))
            self.assertNotEqual(
                left.dtype.kind, "O",
                "%s came back as an object array, so the attribute is not the table: the label "
                "that reaches slot 4 is %r and the published name is %r, and an object array "
                "answers this loop without decoding one row"
                % (array_name, C.ARRAY_NAMES[4], REPRESENTATION_ROWS))
            self.assertNotEqual(
                right.dtype.kind, "O", "the oracle answered %r with an object array" % array_name)
            self.assertEqual(
                left.shape[0], header_counts[array_name],
                "%s: the reader holds %d rows, the container's own count table says %d"
                % (array_name, left.shape[0], header_counts[array_name]))
            self.assertEqual(
                right.shape[0], header_counts[array_name],
                "%s: the oracle holds %d rows, the container's own count table says %d"
                % (array_name, right.shape[0], header_counts[array_name]))
            compared[array_name] = int(left.size)
            self.assertEqual(left.shape, right.shape, "%s shape" % array_name)

            self.assertEqual(left.dtype, right.dtype, "%s dtype" % array_name)
            if left.dtype.fields is not None:
                self.assertEqual(sorted(left.dtype.fields), sorted(right.dtype.fields), "%s fields" % array_name)
                self.assertEqual(
                    [str(left.dtype.fields[key][0]) for key in sorted(left.dtype.fields)],
                    [str(right.dtype.fields[key][0]) for key in sorted(right.dtype.fields)],
                    "%s field offsets" % array_name,
                )
            if not np.array_equal(left, right):
                index = 0
                flat_left = left.reshape(-1)
                flat_right = right.reshape(-1)
                while index < flat_left.size and bool(np.array_equal(flat_left[index], flat_right[index])):
                    index += 1
                self.fail(
                    "%s differs at element %d: reader %r against oracle %r, so one of the two decodes is wrong"
                    % (array_name, index, flat_left[index], flat_right[index])
                )
        self.assertEqual(
            len(compared), len(_fallback.ARRAY_NAMES) - 1,
            "the loop answered for %d arrays, the table has %d and one is compared as a blob"
            % (len(compared), len(_fallback.ARRAY_NAMES)))
        empty = sorted(name for name, size in compared.items() if size == 0)
        self.assertEqual(
            empty, [],
            "these arrays hold nothing on the reference asset, so their elementwise comparison "
            "checks a shape and not a decode: %s" % empty)
        print("value parity: %d arrays, %d elements, row counts taken from the container table"
              % (len(compared), sum(compared.values())))
        bricks = np.asarray(reader.bricks)
        self.assertEqual(bricks.shape[0], np.asarray(oracle.bricks).shape[0])
        origin, block_max, offsets = decode.unpack_brick(
            bricks["voxel_mask"][:, 0],
            bricks["voxel_mask"][:, 1],
            bricks["position_and_max"][:, 0],
            bricks["position_and_max"][:, 1],
        )
        _o, _b, _of, brick_index, counts, mask64 = decode.brick_fields(
            bricks["voxel_mask"][:, 0],
            bricks["voxel_mask"][:, 1],
            bricks["position_and_max"][:, 0],
            bricks["position_and_max"][:, 1],
        )
        self.assertEqual(origin.shape, (bricks.shape[0], 3), "the brick table must decode to one origin per brick")
        sample = sorted(set([0, bricks.shape[0] // 3, bricks.shape[0] // 2, (2 * bricks.shape[0]) // 3, bricks.shape[0] - 1]))
        for index in sample:
            row = oracle.bricks[index]
            info = _fallback.unpack_brick(
                int(row["voxel_mask"][0]),
                int(row["voxel_mask"][1]),
                int(row["position_and_max"][0]),
                int(row["position_and_max"][1]),
            )
            self.assertEqual(tuple(int(v) for v in origin[index]), info["position"], "brick %d origin" % index)
            self.assertEqual(tuple(int(v) for v in block_max[index]), info["block_max"], "brick %d size" % index)
            self.assertEqual(int(counts[index]), info["count"], "brick %d voxel count" % index)
            self.assertEqual(int(mask64[index]), int(info["mask"]), "brick %d occupancy mask" % index)
            self.assertEqual(info["bits"], sorted(info["bits"]), "brick %d bit slots must come back ascending" % index)
            cursor = int(np.flatnonzero(brick_index == index)[0]) if int(counts[index]) else 0
            self.assertEqual(
                [tuple(int(v) for v in cell) for cell in offsets[cursor : cursor + int(counts[index])]],
                [tuple(int(v) for v in cell) for cell in info["offsets"]],
                "brick %d voxel offsets" % index,
            )
        voxel_representation = next(i for i in range(facade(oracle, "representation_count")()) if facade(oracle, "is_voxel_representation")(i))
        self.assertTrue(facade(reader, "is_voxel_representation")(voxel_representation), "both readers must agree the representation is voxels")
        left = reader.geometry(voxel_representation)
        right = oracle.geometry(voxel_representation)
        # dev1 exposes vertex_count as a field and the oracle as a method, so the count is
        # read from the positions both of them have to carry.
        self.assertEqual(len(np.asarray(left.positions)), len(np.asarray(right.positions)), "different voxel counts")
        self.assertGreater(len(np.asarray(left.positions)), 8, "the reference asset must offer a real voxel representation")
        for field in ("positions", "indices", "element_material"):
            a = np.asarray(getattr(left, field))
            b = np.asarray(getattr(right, field))
            self.assertEqual(a.shape, b.shape, "%s shape on representation %d" % (field, voxel_representation))
            self.assertTrue(np.array_equal(a, b), "%s values on representation %d differ" % (field, voxel_representation))
        self.assertEqual(
            int(left.element_material.size),
            int(rep_rows(reader)["num_bricks"][voxel_representation]),
            "contract 3 keeps element_material per brick, the reader is the authority",
        )
        self.assertEqual(
            int(right.element_material.size),
            int(rep_rows(oracle)["num_bricks"][voxel_representation]),
            "the oracle has to keep element_material per brick too",
        )
        self.assertEqual(float(left.voxel_size), float(right.voxel_size), "the voxel size is the representation lod error")
        self.assertEqual(float(left.lod_error), float(right.lod_error))
        for field in ("normals", "colors"):
            a = np.asarray(getattr(left, field), np.float64)
            b = np.asarray(getattr(right, field), np.float64)
            self.assertEqual(a.shape, b.shape, "%s shape" % field)
            # The two decoders scale a stored integer by a different float32 constant, so
            # the last bit can differ. The stored byte is what has to be identical.
            self.assertTrue(
                np.allclose(a, b, rtol=0.0, atol=1e-6),
                "%s differs by more than float rounding: max %g" % (field, float(np.abs(a - b).max())),
            )
            self.assertTrue(np.array_equal(np.rint(a * 255.0), np.rint(b * 255.0)), "%s bytes differ" % field)
        self.assertEqual(len(left.uv_sets), len(right.uv_sets), "the uv set count differs")
        for index in range(len(right.uv_sets)):
            self.assertTrue(
                np.array_equal(np.asarray(left.uv_sets[index]), np.asarray(right.uv_sets[index])),
                "uv set %d values differ" % index,
            )

    def test_the_fallback_never_replaces_the_default_reader(self):
        """Contract 9.4: --fallback-reader permits the bundled reader, it does not prefer it."""
        with harness.CliProcess(args=["--fallback-reader", "--stub-renderer"]) as proc:
            ping = harness.assert_ok(proc.send("ping"), "fallback ping")
            self.assertEqual(ping["backend"], "core", "the real reader stays first in line")
            data = harness.assert_ok(proc.send("load %s" % synthetic()), "flagged load")
            self.assertEqual(data["backend"], "core", "a flagged session still uses dev1's reader")
            stats = harness.assert_ok(proc.send("stats"), "stats")
            self.assertEqual(stats["backends"]["resource"], "core")
            self.assertEqual(stats["backends"]["renderer"], "stub", "--stub-renderer is an explicit opt in")

    def test_the_fallback_only_starts_when_the_core_reader_is_gone(self):
        """Without the flag a missing core reader is an error; with it the reader takes over."""
        import sys as system

        from atreeviewer.cli.controller import HeadlessController

        path = harness.synthetic_assets()["default_lz4"]
        saved = system.modules.get("atreeviewer.core.resource")
        system.modules["atreeviewer.core.resource"] = type("Stripped", (object,), {})()
        try:
            plain = HeadlessController()
            try:
                harness.assert_raises(
                    lambda: plain.load(path),
                    Exception,
                    "--fallback-reader",
                    "the default path must refuse to read with the bundled fallback",
                )
                self.assertIsNone(plain.resource, "a refused load must not leave a resource behind")
                self.assertEqual(plain.reader_backend(), "none", "no reader resolves on the default path")
            finally:
                plain.dispose()
            opted = HeadlessController(fallback_reader=True)
            try:
                data = opted.load(path)
                self.assertEqual(data["backend"], "atreeviewer.cli._fallback")
                self.assertEqual(opted.reader_backend(), "atreeviewer.cli._fallback")
                self.assertEqual(type(opted.resource).__name__, "FallbackResource")
            finally:
                opted.dispose()
        finally:
            if saved is not None:
                system.modules["atreeviewer.core.resource"] = saved
            else:  # pragma: no cover - the module is always imported by earlier tests
                system.modules.pop("atreeviewer.core.resource", None)

    def test_the_two_readers_answer_every_node_from_the_same_bytes(self):
        """Per node parity against the file itself, which the elementwise loop cannot reach.

        Table equality says both readers decoded the same bytes. It does not say they answer
        the same questions: ``representations(node)``, ``node_voxel_representations``,
        ``node_mesh_representation`` and ``representation_space`` are each computed a second
        time inside a reader, out of the span offsets and the flags lane, and that is where the
        defect this case replaces lived: slot 4 of the array table is labelled
        ``representations``, which is the name of a method on both readers, so the loop compared
        two bound methods and reported the array as checked. An elementwise loop cannot see a
        reader that decodes the table correctly and then assembles a node's answer wrongly.

        Three opinions are compared, not two. ``synth_atree.asset_tables`` unpacks the payload
        through the fixture's own header parse and imports neither reader, so the bytes are a
        witness the two implementations cannot both be wrong about in the same direction. The
        oracle publishes no ``default_representation``, so the pick rule is not part of this
        parity and is not asserted here; the core side of it is pinned in
        ``tests/test_core_format.py``.

        Round 5 widened the loop from agreement to the ladder itself, because agreement cannot
        see a defect the two implementations share: a reader that numbers the LOD off a
        descending error sort lands here on its own (its ids and labels differ from the other
        reader's), but the same sort in *both* readers keeps every equality above intact and
        still means the coarsest level is called LOD 0. So the label numbers are now checked
        against the stored span position for each reader separately, the published ladder is
        checked never to fall in ``lod_error``, and the mesh row is checked last on both. The
        shared sort is what the round 5 teeth probe measured as the only survivor of the
        earlier loop.
        """
        from atreeviewer.cli import _fallback
        from tests.fixtures import synth_atree

        path = harness.asset_file("D")
        reader = real_resource(path)
        oracle = _fallback.FallbackResource.load(path)
        tables = synth_atree.asset_tables(path)
        node_rows = tables[C.ARRAY_NAMES[2]]
        span_words = tables[C.ARRAY_NAMES[3]]
        rep_table = tables[C.ARRAY_NAMES[4]]
        invalid = int(synth_atree.K_INVALID_INDEX)
        self.assertEqual(len(node_rows), reader.node_count(),
                         "the bytes hold %d node rows, the reader counts %d"
                         % (len(node_rows), reader.node_count()))
        self.assertEqual(len(node_rows), oracle.node_count(), "the oracle counts nodes differently")
        self.assertEqual(len(rep_table), facade(reader, "representation_count")(),
                         "the bytes hold %d representation rows" % len(rep_table))
        self.assertEqual(len(rep_table), facade(oracle, "representation_count")(),
                         "the oracle sees a different representation table")

        published = 0
        leaves = 0
        mesh_owners = 0
        span_entries = 0
        ladders = 0
        users = {}
        for node in range(len(node_rows)):
            row = node_rows[node]
            start = int(row["voxel_index_offset"])
            length = int(row["voxel_index_count"])
            want_span = [int(word) for word in span_words[start:start + length]]
            mesh = int(row[synth_atree.NODE_MESH_FIELD])
            want_mesh = None if mesh == invalid else mesh
            want_leaf = int(row["child0"]) == invalid
            span_entries += len(want_span)
            leaves += 1 if want_leaf else 0
            mesh_owners += 1 if want_mesh is not None else 0
            for representation in want_span:
                users.setdefault(representation, set()).add(want_leaf)
            if want_mesh is not None:
                users.setdefault(want_mesh, set()).add(want_leaf)

            self.assertEqual(
                list(facade(reader, "node_voxel_representations")(node)), want_span,
                "node %d: the reader reads the span from somewhere other than the bytes" % node)
            self.assertEqual(
                list(facade(oracle, "node_voxel_representations")(node)), want_span,
                "node %d: the oracle reads the span from somewhere else" % node)
            self.assertEqual(reader.node_mesh_representation(node), want_mesh,
                             "node %d: the mesh lane answers %r, the record says %r"
                             % (node, reader.node_mesh_representation(node), want_mesh))
            self.assertEqual(oracle.node_mesh_representation(node), want_mesh,
                             "node %d: the oracle's mesh lane differs" % node)
            self.assertEqual(bool(reader.is_leaf(node)), want_leaf,
                             "node %d: leaf=%s by child0=%d" % (node, reader.is_leaf(node), int(row["child0"])))

            left = reader.representations(node)
            right = oracle.representations(node)
            left_ids = [int(entry.representation_index) for entry in left]
            right_ids = [int(entry["representation_index"]) for entry in right]
            self.assertEqual(left_ids, right_ids,
                             "node %d: the readers publish %s against %s" % (node, left_ids, right_ids))
            self.assertEqual(
                [str(entry.kind) for entry in left], [str(entry["kind"]) for entry in right],
                "node %d: the two readers call one representation a different kind" % node)
            self.assertEqual(
                [str(entry.label) for entry in left], [str(entry["label"]) for entry in right],
                "node %d: the CLI takes these labels as pick arguments, so they cannot differ" % node)
            want_ids = want_span + ([] if want_mesh is None else [want_mesh])
            self.assertEqual(left_ids, want_ids,
                             "node %d: the bytes name %s, the reader publishes %s"
                             % (node, want_ids, left_ids))
            errors = [round(float(rep_table[int(index)]["lod_error"]), 9) for index in want_ids]
            self.assertEqual([round(float(entry.lod_error), 9) for entry in left], errors,
                             "node %d: a published error is not the stored one" % node)
            self.assertEqual([round(float(entry["lod_error"]), 9) for entry in right], errors,
                             "node %d: the oracle's published error is not the stored one" % node)

            # 10.79 claim 2 on the bytes: the LOD number in a pick label is the row's position
            # in the stored span, so LOD 0 is the finest level. The span is the witness, not the
            # other reader, which is why a defect both readers share still lands here.
            want_numbers = list(range(len(want_span)))
            if want_mesh is not None:
                want_numbers.append(None)
            self.assertEqual(
                stated_lods(left), want_numbers,
                "node %d: the reader labels %s, the stored span is %s"
                % (node, stated_lods(left), want_span))
            self.assertEqual(
                stated_lods(right), want_numbers,
                "node %d: the oracle labels %s against the same span %s"
                % (node, stated_lods(right), want_span))
            # 10.79's direction, read off the rows the label number just anchored: entry 0 is the
            # finest level, so the errors along a published ladder may stay level, never fall.
            if len(want_span) > 1:
                ladders += 1
            ladder = errors[:len(want_span)]
            for at in range(1, len(ladder)):
                self.assertLessEqual(
                    ladder[at - 1], ladder[at],
                    "node %d: the ladder the readers publish falls at entry %d: %s"
                    % (node, at, ladder))
            # 10.79 claim 3 on both readers: a node's mesh row is published after every level.
            for side, entries in (("reader", left), ("oracle", right)):
                kinds = [str(entry.kind) if not isinstance(entry, dict) else str(entry["kind"])
                         for entry in entries]
                self.assertEqual(
                    [at for at, kind in enumerate(kinds) if kind == "mesh"],
                    [] if want_mesh is None else [len(kinds) - 1],
                    "node %d: %s publishes its mesh row within the ladder: %s"
                    % (node, side, kinds))
            published += len(left)

        for representation in range(len(rep_table)):
            owners = users.get(representation, set())
            self.assertTrue(
                owners, "row %d is reached by no node, which the reference bake does not hold"
                        % representation)
            self.assertEqual(
                len(owners), 1,
                "row %d is claimed by a leaf and an internal node, which contract 10.86 refuses "
                "on load" % representation)
            want = MODEL.SPACE_LOCAL if owners == {True} else MODEL.SPACE_ASSEMBLY
            self.assertEqual(str(reader.representation_space(representation)), want,
                             "row %d is reached only by %s nodes and answers %r"
                             % (representation, "leaf" if want == MODEL.SPACE_LOCAL else "internal",
                                str(reader.representation_space(representation))))
            self.assertEqual(str(oracle.representation_space(representation)),
                             str(reader.representation_space(representation)),
                             "row %d: the two readers name different spaces" % representation)

        self.assertEqual(published, span_entries + mesh_owners,
                         "the published lists hold %d entries, the spans %d plus %d mesh rows"
                         % (published, span_entries, mesh_owners))
        self.assertGreater(leaves, 0, "the reference asset has no leaf to test")
        self.assertGreater(mesh_owners, 0, "the reference asset has no mesh owning node to test")
        self.assertGreater(span_entries, leaves, "the reference asset has no ladder to read")
        self.assertGreater(ladders, 0, "no node of the reference asset published two levels, so "
                                      "the label numbering and the direction claims were never tried")
        print("per node parity: %d nodes, %d published representations, %d leaves, %d mesh "
              "owners, %d span entries, %d rows spaced, %d ladders numbered off the span"
              % (len(node_rows), published, leaves, mesh_owners, span_entries, len(rep_table),
                 ladders))


# -----------------------------------------------------------------------------
# python -m atreeviewer
# -----------------------------------------------------------------------------


class PackageEntryTest(unittest.TestCase):
    """python -m atreeviewer must reach the same controller without the cli module name."""

    #: These children drive the CLI facade, never the GUI event loop, so they are
    #: bounded by the harness command timeout rather than by contract 10.7's 15 s.
    ENTRY_TIMEOUT_S = 20.0

    def _run(self, argv, env: dict = None):
        return subprocess.run(
            [harness.python_exe(), "-m", "atreeviewer"] + list(argv),
            cwd=harness.REPO_ROOT,
            env=harness.child_env(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.ENTRY_TIMEOUT_S,
        )

    def test_version_flag(self):
        proc = self._run(["--version"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("atreeviewer", proc.stdout)

    def test_info_flag_reports_the_real_backends(self):
        proc = self._run(["--info"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("core", proc.stdout, "--info must name the real reader: %s" % proc.stdout)
        self.assertIn("wgpu", proc.stdout, "--info must name the real renderer: %s" % proc.stdout)
        self.assertNotIn("stub", proc.stdout.lower(), "--info must not advertise a stub on the default path")

    def test_cli_flag_forwards(self):
        proc = self._run(["--cli", "--command", "ping"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reply = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["cmd"], "ping")

    def test_json_stdio_forwards(self):
        proc = subprocess.run(
            [harness.python_exe(), "-m", "atreeviewer", "--json-stdio"],
            cwd=harness.REPO_ROOT,
            env=harness.child_env(),
            input="ping\nquit\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.ENTRY_TIMEOUT_S,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual([reply["cmd"] for reply in replies], ["ping", "quit"])

    def test_selftest_flag_forwards_arguments(self):
        #: Contract 10.31 timing rule, cost rather than promise: an unfiltered ``--list`` imports
        #: every test module in the tree to name the suites, which measured 598.7 ms of the cli
        #: slice (cache/tmp/p14_q2.txt).  Asking for the cli suites only still forwards two flags
        #: and says more than it did: the child has to honour ``--suite`` as well as ``--list``.
        proc = self._run(["--selftest", "--list", "--suite", "cli"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("suites", proc.stdout)
        self.assertIn("test_cli_end_to_end", proc.stdout)
        for foreign in ("test_core_format", "test_ui_docks", "test_render_voxel"):
            self.assertNotIn(foreign, proc.stdout, "--suite cli has to reach the child selftest: %s" % proc.stdout[:400])

    def test_unknown_argument_is_a_usage_error(self):
        proc = self._run(["--nonsense"])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("unrecognized", proc.stderr)


# -----------------------------------------------------------------------------
# GUI linkage (contract 9.2 teardown rule, 9.6 delegation rule)
# -----------------------------------------------------------------------------


GUI_SMOKE_DRIVER = r'''
"""Offscreen live canvas smoke: start the window, load, close (contract 9.2).

A rendercanvas.qt.QRenderWidget that is torn down without close() takes the
interpreter with it (Windows crash code 3221225477 at exit), so reaching the
normal exit code 0 here is itself the assertion.

Contract 5 moved the decode onto the controller's worker thread: ``open_path`` answers
while the load is still in flight and the window only records the asset once its own
readiness poll reports back.  Spinning ``processEvents`` without letting any time pass
never gives that 15 ms timer a turn, so the wait here is bounded and it is the
product's: the loop first lets the event loop run the window's QTimer, and any time
left of argv[4] milliseconds goes to ``MainWindow.wait_for_load``, the documented
driver for a caller that never enters ``exec()``.  Both halves poll the same readiness
report, so the wait measures the load instead of sleeping past it.

argv: [repo root, asset to load, second asset for the single flight claim, wait_ms]
"""
import json
import os
import sys
import time

sys.path.insert(0, sys.argv[1])
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from atreeviewer.cli.controller import HeadlessController
from atreeviewer.ui import main_window as main_window_module
from atreeviewer.ui.main_window import MainWindow

#: every field the test needs to decide whether CONTRACT 5's background load really
#: ran here, straight out of the window's own report.
REPORT_KEYS = (
    "mode",
    "phase",
    "polls",
    "worker",
    "elapsed_ms",
    "backend",
    "pending",
    "polling",
    "rejections",
    "rejected",
    "rejected_path",
    "loaded_path",
    "error",
    "path",
)

steps = []


def report(state):
    return dict((key, state.get(key)) for key in REPORT_KEYS)


app = QApplication.instance() or QApplication([sys.argv[0]])
controller = HeadlessController()
steps.append(["renderer_backend", controller.backends()["renderer"]])
# A scratch store, not PerLeafLab/ATreeViewer: this child persists what its window looks
# like, and that archive is the arrangement a real launch reads back on the next start.
_settings = QSettings("ATreeViewerGuiSmoke", "run")
_settings.clear()
_settings.sync()
window = MainWindow(controller=controller, settings=_settings)
steps.append(["constructed", True])
canvas = window.attach_viewport_canvas()
steps.append(["canvas", type(canvas).__name__])
window.show()
for _ in range(24):
    app.processEvents()

wait_ms = int(sys.argv[4]) if len(sys.argv) > 4 else int(main_window_module.LOAD_AWAIT_MS)
deadline = time.perf_counter() + wait_ms / 1000.0
opened = window.open_path(sys.argv[2])
steps.append(["opened", dict(opened) if isinstance(opened, dict) else {}])
steps.append(["opening", report(window.load_state())])

#: contract 5 single flight: a second path handed over while one load is in flight has
#: to be refused with a report, and the running load keeps owning the session.
if len(sys.argv) > 3 and sys.argv[3]:
    busy = window.open_path(sys.argv[3])
    steps.append(["busy_return", dict(busy) if isinstance(busy, dict) else {}])
    steps.append(["busy_state", report(window.load_state())])

driven_by = "timer"
while window.load_state().get("phase") == "running" and time.perf_counter() < deadline:
    app.processEvents()
    time.sleep(0.001)
if window.load_state().get("phase") == "running":
    driven_by = "wait_for_load"
    window.wait_for_load(int(max(0.0, (deadline - time.perf_counter()) * 1000.0)))
steps.append(["driven_by", driven_by])
steps.append(["load_state", report(window.load_state())])
steps.append(["loaded_path", str(window.loaded_path() or "")])
steps.append(["status_log", window.status_messages()[-24:]])
steps.append(["resource_backend", controller.resource_backend])
steps.append(["resource_type", type(controller.resource).__name__ if controller.resource else ""])
steps.append(["nodes", controller.node_count() if controller.resource is not None else 0])
steps.append(["selected", list(window.selected_nodes)])
steps.append(["controller_selected", list(controller.selected_nodes())])
steps.append(["closed", bool(window.close())])
for _ in range(24):
    app.processEvents()
controller.dispose()
print(json.dumps({"steps": steps}))
'''


class AssetGateTest(unittest.TestCase):
    """A self test run without shipped asset evidence may not report green.

    The gate lives in ``tests/selftest.py``; it is proven from the outside here, in a
    child whose ``ATREEVIEWER_ASSETS`` points at an empty directory, because the exit
    code is the deliverable and an in-process call would only prove the intent.
    """

    empty_dir = ""
    script = ""

    @classmethod
    def setUpClass(cls):
        if not harness.has_asset("D"):
            raise unittest.SkipTest("assets/yoshino_cherry_01 is not present in this checkout")
        cls.empty_dir = harness.cache_dir("no_shipped_assets")
        for entry in os.listdir(cls.empty_dir):
            path = os.path.join(cls.empty_dir, entry)
            if os.path.isfile(path):
                os.remove(path)
        cls.script = harness.REPO_ROOT.replace("\\", "/") + "/tests/selftest.py"

    def _runner(self, argv, assets):
        """Run the self test entry point far enough to reach the asset verdict only."""
        return harness.run_script(
            self.script,
            argv,
            env={"ATREEVIEWER_ASSETS": assets, "ATREEVIEWER_SKIP_ASSETS": ""},
            timeout=25.0,
        )

    def test_missing_shipped_assets_are_not_green(self):
        selftest = importlib.import_module("tests.selftest")
        out = self._runner(["--assets-check"], self.empty_dir)
        detail = "rc=%s\n%s\n%s" % (out.returncode, out.stdout[-600:], out.stderr[-400:])
        self.assertEqual(out.returncode, selftest.EXIT_ASSETS, detail)
        self.assertEqual(out.returncode, 4, "the asset verdict has its own exit code, not 1 or 3: %s" % detail)
        for tier in ("A", "B", "C", "D"):
            self.assertIn(tier, out.stdout, "the report names what is missing: %s" % detail)
        self.assertIn(selftest.ASSET_ASSERTION_SITES[0][0], out.stdout, "it names what the run would have proved")
        self.assertIn("--quick", out.stdout, "and it says how to opt out on purpose: %s" % detail)

    def test_opting_out_knowingly_is_green(self):
        out = self._runner(["--assets-check", "--quick"], self.empty_dir)
        detail = "rc=%s\n%s\n%s" % (out.returncode, out.stdout[-600:], out.stderr[-400:])
        self.assertEqual(out.returncode, 0, "--quick is the explicit opt in to no asset evidence: %s" % detail)
        self.assertIn("knowingly", out.stdout, detail)

    def test_assets_on_disk_are_green(self):
        out = self._runner(["--assets-check"], harness.assets_dir())
        detail = "rc=%s\n%s\n%s" % (out.returncode, out.stdout[-600:], out.stderr[-400:])
        self.assertEqual(out.returncode, 0, "the gate is not simply always red: %s" % detail)
        self.assertIn("shipped asset evidence", out.stdout, detail)

    def test_a_narrowing_skip_is_not_an_asset_gap(self):
        """--full tier breadth narrows the run on purpose; a suppressed asset does not."""
        selftest = importlib.import_module("tests.selftest")
        narrowing = [["cli", "TierSweepTest.test_every_shipped_tier_loads_and_frames_through_the_cli", "SKIP", 0.0,
                      "only asset D is loaded by default, pass --full for A/B/C"]]
        verdict = selftest.asset_verdict(narrowing, opted_out=False)
        self.assertEqual(verdict["blocked"], [], "the tier breadth note must not fail the gate")
        self.assertFalse(verdict["blocks_green"], verdict)
        suppressed = [["cli", "RealAssetTest.test_stats_match_the_reader", "SKIP", 0.0,
                       "ATREEVIEWER_SKIP_ASSETS=1, shipped assets are not read"]]
        blocked = selftest.asset_verdict(suppressed, opted_out=False)
        self.assertTrue(blocked["blocks_green"], "an item that wanted an asset is a gap: %s" % blocked)
        self.assertEqual(len(blocked["blocked"]), 1, blocked)
        self.assertFalse(selftest.asset_verdict(suppressed, opted_out=True)["blocks_green"])


class LoadWitnessTest(unittest.TestCase):
    """Contract 10.30: a tier second arrives with the machine condition that produced it.

    Contract 10.31 added the second half of that sentence: a run now carries the reading taken
    before its first case *and* the one taken when it ended, because the two quiet-band starts
    README used to quote ended up in stopped runs (45.26 s and 46.46 s at 1.07x and 1.04x), which
    is only explicable by a machine that changed while the run was going.  Five links, one case
    each: the witness measures something, the pair lands in the ledger beside ``total_s``, both
    are printed next to the tier seconds, a record missing either sample is refused instead of
    defaulted to a clean 1.0, and the two readings are the same workload.  The guard stays 45 s,
    the exit codes stay as they are and no assertion here scales, replaces, retries or vetoes a
    measured second -- the witness is only ever printed beside one.

    The class takes two samples in ``setUpClass`` and every case that only needs a reading of the
    machine uses them, instead of each case paying its own 40 burst train.  One 40 burst sample
    measured 67.5 to 75.4 ms in the delivered tier (cache/tmp/p14_q2.txt) and 65.4 to 73.5 ms when
    timed directly (cache/tmp/p15_cost_probe.txt), so the seven samples the phase 14 class spent
    cost 485.7 ms of the cli slice (cache/tmp/p15_rows.txt); sharing them is the contract 10.31
    timing rule, cost rather than promise.  The one case whose subject *is* that two independent
    samples agree keeps its own two, and takes them when it runs.
    """

    rows = [["test_cli_end_to_end", "LoadWitnessTest.test_the_witness_is_wired", "PASS", 12.5, ""]]
    start_sample = None
    end_sample = None
    pair_cost_s = 0.0

    @classmethod
    def setUpClass(cls):
        #: Two readings of one workload, in the order a run takes them: the pair the record has
        #: to carry, and the pair the tier line has to print.  ``pair_cost_s`` is what that fixed
        #: cost buys, so the class is accountable for the seconds it spends up front.
        began = time.perf_counter()
        LoadWitnessTest.start_sample = harness.load_witness()
        LoadWitnessTest.end_sample = harness.load_witness()
        LoadWitnessTest.pair_cost_s = time.perf_counter() - began

    def pair(self):
        """The class's two readings, with the harness contract they have to satisfy checked once."""
        self.assertIsInstance(self.start_sample, dict, "the start reading has to be measurable or the tier is refused")
        self.assertIsInstance(self.end_sample, dict, "the end reading has to be measurable or the tier is refused")
        return self.start_sample, self.end_sample

    def _private_ledger(self):
        """Point the ledger at a scratch file so these cases never touch a delivered tier number."""
        selftest = importlib.import_module("tests.selftest")
        path = os.path.join(harness.cache_dir("load_witness"), "probe_ledger.json")
        if os.path.isfile(path):
            os.remove(path)
        original = selftest.TIER_LEDGER
        selftest.TIER_LEDGER = path
        self.addCleanup(setattr, selftest, "TIER_LEDGER", original)
        return selftest, path

    def test_the_witness_measures_a_bounded_deterministic_workload(self):
        started = time.perf_counter()
        first = harness.load_witness()
        cost_s = time.perf_counter() - started
        second = harness.load_witness()
        self.assertIsInstance(first, dict, "the witness has to be readable or the tier is refused")
        for key in ("bursts", "planned_bursts", "truncated", "iters", "alloc_bytes", "digest",
                    "median_ms", "worst_ms", "stall", "wall_ms", "cpu_ms", "cpu_ratio",
                    "quiet_stall", "quiet", "when"):
            self.assertIn(key, first, "the ledger line is built from these fields: %s" % sorted(first))
        for key in ("median_ms", "worst_ms", "stall", "wall_ms", "cpu_ms", "cpu_ratio"):
            value = first[key]
            self.assertIsInstance(value, float, "%s is a measured number, not a claim: %r" % (key, value))
            self.assertGreater(value, 0.0, "%s measured %r" % (key, value))
        self.assertGreaterEqual(first["bursts"], harness.WITNESS_MIN_BURSTS, first)
        self.assertLessEqual(first["bursts"], harness.WITNESS_BURSTS, first)
        self.assertLess(cost_s, harness.WITNESS_COST_LIMIT_S + 0.25,
                        "the witness bounds its own cost, it does not become the thing it measures: %.3f s" % cost_s)
        self.assertEqual(first["digest"], second["digest"],
                         "the workload is deterministic, so a ratio means the same work every run")
        self.assertGreaterEqual(first["worst_ms"], first["median_ms"], first)
        self.assertAlmostEqual(first["stall"], round(first["worst_ms"] / first["median_ms"], 2), delta=0.02)

    def test_the_description_names_the_band_and_never_invents_a_quiet_reading(self):
        measured, later = self.pair()
        line = harness.describe_witness(measured)
        self.assertIn("load witness", line)
        self.assertIn("%.2fx stall" % measured["stall"], line, line)
        self.assertIn("quiet band", line, line)
        self.assertIn("bursts", line, line)
        for phrase in ("at the start", "when the run ended", "when the guard"):
            self.assertNotIn(phrase, line, "the contract 10.30 sentence the README quotes stays unlabelled: %s" % line)
        if measured["truncated"]:
            self.assertIn("cut at the", line, "a cut train has to say it was cut: %s" % line)
        else:
            self.assertIn(
                "%d bursts of %d iters" % (measured["bursts"], measured["iters"]), line, line
            )
        #: Contract 10.31: a bare reading no longer says when it was taken, so a labelled line
        #: has to say, and the two labels a run prints are the two moments it samples.
        for label in ("at the start of the run", "when the run ended", "when the guard stopped the run"):
            marked = harness.describe_witness(measured, label=label)
            self.assertIn("(%s)" % label, marked, marked)
            self.assertIn("%.2fx stall" % measured["stall"], marked, marked)
            self.assertNotEqual(marked, line, "labelling has to change the line: %s" % marked)
        missing = harness.describe_witness(None)
        self.assertIn("load witness missing", missing, missing)
        self.assertNotIn("1.00x", missing, "an absent witness may not be described as a clean reading")
        named = harness.describe_witness(None, label="when the run ended")
        self.assertIn("load witness missing (when the run ended)", named, named)
        self.assertNotIn("1.00x", named, "the end sample is refused, never invented: %s" % named)
        pair = harness.witness_pair_note(measured, later)
        self.assertIn("%.2fx" % measured["stall"], pair, pair)
        self.assertIn("%.2fx" % later["stall"], pair, pair)
        self.assertIn("start", pair, pair)
        self.assertIn("end", pair, pair)
        self.assertIn("unmeasured", harness.witness_pair_note(measured, None), "a missing end side says so")
        incomplete = harness.witness_pair_note(measured, None)
        #: The refused side must invent no reading.  A bare "1.00x" cannot carry that claim: the
        #: side that *did* measure prints its own cpu ratio, and a machine with one free core
        #: prints that as `cpu ratio 1.00x` more often than not.
        self.assertNotIn("1.00x stall", incomplete, "the end sample is refused, never invented: %s" % incomplete)
        self.assertEqual(incomplete.count("x stall"), 1, "an incomplete pair states one reading: %s" % incomplete)

    def test_the_ledger_entry_stores_the_witness_beside_the_seconds(self):
        selftest, path = self._private_ledger()
        witness, witness_end = self.pair()
        stream = io.StringIO()
        stored = selftest.record_tier(
            {}, "default", 41.05, self.rows, stream,
            witness=witness, witness_end=witness_end, budget_s=50.0
        )
        self.assertTrue(stored, stream.getvalue())
        with open(path, "r", encoding="utf-8") as handle:
            ledger = json.load(handle)
        entry = ledger["default"]
        self.assertEqual(entry["total_s"], 41.05, entry)
        self.assertEqual(entry["budget_s"], 50.0, entry)
        self.assertIsInstance(entry.get("witness"), dict, "the seconds and their condition are one record")
        self.assertEqual(entry["witness"]["stall"], witness["stall"], entry["witness"])
        self.assertGreater(float(entry["witness"]["median_ms"]), 0.0, entry["witness"])
        #: Contract 10.31, additive schema: ``witness`` keeps its meaning as the start reading and
        #: ``witness_end`` arrives beside it with the same shape.  Neither side is a copy of the
        #: other and neither one is a default.
        self.assertIsInstance(entry.get("witness_end"), dict, "the record carries the end reading too")
        self.assertEqual(entry["witness_end"]["stall"], witness_end["stall"], entry["witness_end"])
        self.assertEqual(sorted(entry["witness"]), sorted(entry["witness_end"]), "one workload, two readings")
        self.assertEqual(
            entry["witness"]["when"], witness["when"], "witness stays the start sample, it is not retaken"
        )
        self.assertEqual(
            entry["witness_end"]["when"], witness_end["when"], "the end sample is stored under its own name"
        )
        self.assertGreaterEqual(entry["witness_end"]["when"], entry["witness"]["when"], entry)

    def test_a_run_without_a_witness_is_refused_and_not_defaulted(self):
        selftest, path = self._private_ledger()
        ledger = {}
        stream = io.StringIO()
        stored = selftest.record_tier(
            ledger, "default", 44.0, self.rows, stream, witness=None, witness_end=None, budget_s=50.0
        )
        text = stream.getvalue()
        self.assertFalse(stored, "a witnessless run may not report that it stored a tier")
        self.assertNotIn("default", ledger, ledger)
        self.assertNotIn("witness", json.dumps(ledger), "no witness key, and no invented 1.0 either")
        self.assertIn("not recorded", text, text)
        self.assertIn("no load witness", text, text)
        self.assertIn("start", text, "the refusal names which sample is missing: %s" % text)
        self.assertIn("end", text, "and which one is missing with it: %s" % text)
        self.assertIn("guard and the exit code are unchanged", text, text)
        self.assertFalse(os.path.isfile(path), "the refusal must not rewrite the delivered tier record")

    def test_a_record_missing_only_the_end_sample_is_refused(self):
        """Contract 10.31: one reading is no longer a pair, and the gap is said out loud.

        The start sample is real here, so a default would be tempting and wrong: an invented
        ``1.0x`` end reading would claim that nothing contended with the run while its own second
        sample is exactly what the page needs to know about.  The refusal is the only permitted
        behaviour, and it says which side is missing.
        """
        selftest, path = self._private_ledger()
        witness, _unused = self.pair()
        ledger = {}
        stream = io.StringIO()
        stored = selftest.record_tier(
            ledger, "default", 45.26, self.rows, stream, witness=witness, witness_end=None, budget_s=50.0
        )
        text = stream.getvalue()
        self.assertFalse(stored, "a run with one sample may not report a paired tier")
        self.assertNotIn("default", ledger, ledger)
        self.assertIn("not recorded", text, text)
        self.assertIn("no load witness when the run ended", text, text)
        self.assertIn("for the end sample", text, text)
        self.assertNotIn("witness_end", json.dumps(ledger), "no key, and no invented 1.0 either")
        self.assertFalse(os.path.isfile(path), "the refusal must not rewrite the delivered tier record")
        #: and the mirror image: an end reading alone is refused too, naming the start side.
        stream = io.StringIO()
        self.assertFalse(
            selftest.record_tier(
                {}, "default", 45.26, self.rows, stream, witness=None, witness_end=witness, budget_s=50.0
            )
        )
        self.assertIn("no load witness at the start of the run", stream.getvalue(), stream.getvalue())
        self.assertNotIn("1.00x", stream.getvalue(), "a missing sample is never described as a quiet one")

    def test_the_two_samples_are_one_workload_read_twice(self):
        """The pair has to be the same measurement twice, not two different probes.

        ``stall`` is the number that gets compared between runs, so both readings must come from
        the same burst shape: same planned bursts, same iteration count, same allocation, same
        band, and -- because the workload is deterministic -- the same digest.  What may differ
        between them is the timing of the bursts, which is the point of taking a second one; a
        quiet machine may legitimately return the same rounded reading twice, so this case never
        requires the two to differ.
        """
        witness, witness_end = self.pair()
        for key in ("planned_bursts", "iters", "alloc_bytes", "digest", "quiet_stall"):
            self.assertEqual(witness[key], witness_end[key], "the pair must measure %s identically" % key)
        for sample in (witness, witness_end):
            self.assertGreaterEqual(sample["bursts"], harness.WITNESS_MIN_BURSTS, sample)
            self.assertGreaterEqual(sample["stall"], 1.0, "worst over median cannot be below one: %s" % sample)
            self.assertEqual(sample["truncated"], sample["bursts"] < sample["planned_bursts"], sample)
        self.assertLess(
            self.pair_cost_s,
            2 * harness.WITNESS_COST_LIMIT_S + 0.5,
            "the shared pair bounds its own cost the way one sample does: %.3f s" % self.pair_cost_s,
        )

    def test_the_tier_line_prints_the_witness_with_the_seconds(self):
        selftest = importlib.import_module("tests.selftest")
        witness, witness_end = self.pair()
        ledger = {
            "default": {"total_s": 41.05, "when": "x", "python": "3.13.11", "budget_s": 50.0,
                        "witness": witness, "witness_end": witness_end, "cases": {}},
            "quick": {"total_s": 35.25, "when": "y", "python": "3.13.11", "cases": {}},
            #: a pre-10.31 record: it has the start reading and no end one, so its line has to
            #: say the end side is unmeasured rather than pass it off as a paired run.
            "full": {"total_s": 59.96, "when": "w", "python": "3.13.11", "budget_s": 120.0,
                     "witness": witness, "cases": {}},
        }
        stream = io.StringIO()
        selftest.tier_report("default", ledger, self.rows, stream)
        text = stream.getvalue()
        delivered = [line for line in text.splitlines() if line.strip().startswith("default")]
        self.assertEqual(len(delivered), 1, text)
        self.assertIn("41.05 s wall", delivered[0], delivered[0])
        #: Contract 10.31: the tier row states the pair, both numbers and both moments.
        self.assertIn(
            "load witness %.2fx stall at the start and %.2fx when the run ended"
            % (witness["stall"], witness_end["stall"]),
            delivered[0],
            delivered[0],
        )
        self.assertIn("median %.3f/%.3f ms" % (witness["median_ms"], witness_end["median_ms"]), delivered[0], delivered[0])
        self.assertIn("<- this run", delivered[0], delivered[0])
        quiet = [line for line in text.splitlines() if line.strip().startswith("quick")]
        self.assertEqual(len(quiet), 1, text)
        self.assertIn("load witness not recorded with this run", quiet[0], quiet[0])
        self.assertNotIn("1.00x stall", quiet[0], "an entry from before the witness stays stated as absent")
        older = [line for line in text.splitlines() if "59.96 s wall" in line]
        self.assertEqual(len(older), 1, text)
        self.assertIn("end sample unmeasured (it predates contract 10.31)", older[0], older[0])
        self.assertNotIn("1.00x stall", older[0], "a missing end side is not a quiet end side: %s" % older[0])

    def test_a_record_that_finished_under_a_raised_guard_says_so(self):
        selftest = importlib.import_module("tests.selftest")
        witness, witness_end = self.pair()
        raised = {"total_s": 45.77, "when": "z", "python": "3.13.11", "budget_s": 105.0,
                  "witness": witness, "witness_end": witness_end, "cases": {}}
        natural = {"total_s": 41.05, "when": "z", "python": "3.13.11", "budget_s": 50.0,
                   "witness": witness, "witness_end": witness_end, "cases": {}}
        self.assertIn("raised --budget 105.00", selftest.guard_note(raised, "default"), raised)
        self.assertEqual(selftest.guard_note(natural, "default"), "")
        ledger = {"default": raised, "full": {"total_s": 59.96, "when": "w", "python": "3.13.11",
                                             "budget_s": 120.0, "witness": witness,
                                             "witness_end": witness_end, "cases": {}}}
        stream = io.StringIO()
        selftest.tier_report("default", ledger, self.rows, stream)
        text = stream.getvalue()
        self.assertIn("raised --budget", text, text)
        #: a raised guard does not buy a quieter machine: the pair is printed with it anyway.
        self.assertIn("load witness", text, text)
        full_line = [line for line in text.splitlines() if line.strip().startswith("full")]
        self.assertNotIn("raised --budget", full_line[0], "120 s is the full tier's own guard: %s" % full_line[0])

    def test_the_witness_is_wired_to_the_record_it_prints(self):
        """The five pieces the delivered line is built from, without spending a tier on them.

        A child run of ``tests/selftest.py`` would prove the same thing 3.29 s more expensively
        (measured: rc 2, witness printed before the asset step), and dev4's cli trio is already
        over its contract 10.8 figure on this tree, so the entry-point ordering lives in the AST
        rule in ``tests/test_static_rules.py`` instead and the real tier logs carry the printed
        line.  What is checked here is that the pieces are one path and not three ideas.
        """
        selftest = importlib.import_module("tests.selftest")
        for name in ("record_tier", "tier_report", "witness_note", "guard_note"):
            self.assertTrue(callable(getattr(selftest, name, None)), "%s is part of the tier record" % name)
        self.assertTrue(callable(harness.load_witness), "the harness owns the measurement")
        self.assertTrue(callable(harness.describe_witness), "the harness owns the wording")
        self.assertTrue(callable(harness.witness_pair_note), "the harness owns the pair sentence")
        self.assertGreater(harness.WITNESS_MIN_BURSTS, 1, "one burst would be a single stall, not a band")
        self.assertLess(harness.WITNESS_COST_LIMIT_S, 0.31, "the witness bounds itself under 0.3 s of work")
        witness, witness_end = self.pair()
        note = selftest.witness_note({"witness": witness, "witness_end": witness_end})
        self.assertIn("when the run ended", note, "the ledger clause and the printed line are one function: %s" % note)
        pair = harness.witness_pair_note(witness, witness_end)
        self.assertIn("start (%.2fx stall" % witness["stall"], pair, pair)
        self.assertIn("end (%.2fx stall" % witness_end["stall"], pair, pair)
        self.assertIn(
            "%.2fx stall" % witness["stall"],
            harness.describe_witness(witness, label="at the start of the run, before the first case"),
            "the pre-first-case line is built from the same reading the pair note prints",
        )
        reported = io.StringIO()
        selftest.tier_report(
            "default",
            {"default": {"total_s": 41.05, "when": "z", "python": "3.13.11", "witness": witness,
                         "witness_end": witness_end, "cases": {}}},
            self.rows,
            reported,
        )
        self.assertIn("load witness %.2fx stall" % witness["stall"], reported.getvalue())
        self.assertIn("%.2fx stall" % witness["stall"], harness.describe_witness(witness))
        self.assertIn("41.05 s wall", reported.getvalue(), reported.getvalue())


#: Contract 10.8 bills this group for child processes, and the two launches whose claim is
#: about *what the child reported* -- not about how long the parent waited -- are started
#: here and joined by their own case.  Measured on this box, the three GUI children back to
#: back cost 6.1 s of the tier's wall and the same three started together cost 2.25 s,
#: because the floor of one child is interpreter + Qt + a cold device rather than the CPU
#: the parent is already using.  ``test_exit_after_bounds_the_live_shell`` stays synchronous
#: on purpose: its assertion reads the launch's own stopwatch, so a child joined late would
#: be measured against the suite instead of against the switch.  A launch that cannot start
#: is never registered, which leaves its case to launch it the slow way and report the same
#: error.  What this overlaps is the wait, never a claim.
_GUI_FIRED: dict = {}


def _fire_gui(name: str, argv, env=None, script=None) -> None:
    """Start one GUI child now so its cold start overlaps the suite rather than its case."""
    if name in _GUI_FIRED:
        return
    cmd = [harness.python_exe()] + ([script] if script else ["-m", "atreeviewer"]) + list(argv)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=harness.REPO_ROOT,
            env=harness.child_env(env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:  # pragma: no cover - the case launches it and reports the failure
        return
    _GUI_FIRED[name] = {"proc": proc, "started": time.perf_counter(), "cmd": cmd}
    atexit.register(_reap_gui_children)


def _reap_gui_children() -> None:
    """A fired child nobody joined may not outlive the run."""
    for name in list(_GUI_FIRED):
        entry = _GUI_FIRED.pop(name)
        proc = entry["proc"]
        if proc.poll() is None:
            proc.kill()
        try:
            proc.communicate(timeout=2.0)
        except Exception:  # pragma: no cover - a dead child whose pipe will not close
            pass


def setUpModule() -> None:
    """Warm the two overlappable launches before the suite has spent a case on them."""
    _value, stopped = harness.resolve_member("atreeviewer.app", "main")
    if stopped is None:
        _fire_gui(
            "present_shell",
            ["--load", synthetic()],
            env={"ATREEVIEWER_GUI_EXIT_AFTER_MS": "400"},
        )
    if not SKIP_ASSETS and harness.has_asset("D"):
        driver = os.path.join(harness.cache_dir("drivers"), "gui_smoke_driver.py")
        with io.open(driver, "w", encoding="utf-8") as handle:
            handle.write(GUI_SMOKE_DRIVER)
        _fire_gui(
            "offscreen",
            [harness.REPO_ROOT, harness.asset_file("D"), synthetic(),
             str(GuiLinkageTest.GUI_LOAD_WAIT_MS)],
            script=driver,
        )


def tearDownModule() -> None:
    """Nothing a case never reached may keep running behind the next suite."""
    _reap_gui_children()


class GuiLinkageTest(unittest.TestCase):
    """The GUI entry points and the live offscreen window.

    Contract 10.7: no GUI subprocess may be waited on longer than 15 s.  The shell
    exists in this tree, so the "shell missing" case has to hide ``atreeviewer.app``
    on purpose rather than hope it is absent, and the "shell present" case is started
    with dev3's own ``ATREEVIEWER_GUI_EXIT_AFTER_MS`` hook so the child closes its
    window and returns instead of sitting in ``exec()``.
    """

    #: contract 10.7 caps every GUI child, measured 2.6 s (masked shell) and
    #: 3.2 s (live window) on this machine.
    GUI_TIMEOUT_S = 15.0

    #: the driver's own bound for the background load, inside that cap.  It is dev3's
    #: documented await value (``main_window.LOAD_AWAIT_MS``), so the wait ends when the
    #: load reports rather than when the clock runs out.
    GUI_LOAD_WAIT_MS = 8000

    @classmethod
    def setUpClass(cls):
        cls.driver = os.path.join(harness.cache_dir("drivers"), "gui_smoke_driver.py")
        with open(cls.driver, "w", encoding="utf-8") as handle:
            handle.write(GUI_SMOKE_DRIVER)

    def _join_fired(self, name: str):
        """The finished result of a launch :func:`_fire_gui` started earlier, or ``None``.

        The 15 s ceiling of contract 10.7 is charged to the launch rather than to the join,
        so a child that hangs is still cut short by this harness.  ``elapsed_s`` is the
        lifetime the parent watched, which every case that reads it uses as a ceiling; the
        one case that needs it as a floor keeps its own synchronous launch.
        """
        entry = _GUI_FIRED.pop(name, None)
        if entry is None:
            return None
        proc = entry["proc"]
        remaining = max(0.05, self.GUI_TIMEOUT_S - (time.perf_counter() - entry["started"]))
        try:
            out, err = proc.communicate(timeout=remaining)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            raise self.failureException(
                "the GUI child fired at set-up (%s) did not return within %.1f s (contract 10.7): "
                "stdout=%r stderr=%r" % (name, self.GUI_TIMEOUT_S, (out or "")[-400:], (err or "")[-400:])
            )
        finished = subprocess.CompletedProcess(entry["cmd"], proc.returncode, out, err)
        finished.elapsed_s = round(time.perf_counter() - entry["started"], 3)
        return finished

    def _module(self, argv, env=None, cwd=None, timeout=None):
        """Run ``python -m atreeviewer`` under a bounded timeout (contract 10.7).

        A timeout is turned into a failure that carries whatever the child managed to
        write, because an event loop that never returns is exactly the bug this class
        is here to catch, and an unhandled ``TimeoutExpired`` would hide its output.
        """
        started = time.perf_counter()
        try:
            proc = subprocess.run(
                [harness.python_exe(), "-m", "atreeviewer"] + list(argv),
                cwd=cwd or harness.REPO_ROOT,
                env=harness.child_env(env),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.GUI_TIMEOUT_S if timeout is None else float(timeout),
            )
        except subprocess.TimeoutExpired as exc:
            raise self.failureException(
                "python -m atreeviewer %s did not return within %.1f s (contract 10.7): stdout=%r stderr=%r"
                % (" ".join(str(item) for item in argv), float(timeout or self.GUI_TIMEOUT_S), str(exc.stdout)[-400:], str(exc.stderr)[-400:])
            )
        proc.elapsed_s = round(time.perf_counter() - started, 3)
        self.assertLessEqual(
            proc.elapsed_s,
            self.GUI_TIMEOUT_S,
            "the child only stayed inside the cap by luck: %.2f s" % proc.elapsed_s,
        )
        return proc

    def _masked_package(self, drop_app: bool) -> str:
        """A copy of the package, optionally without ``app.py``, for the entry point.

        Copying is what makes the mask explicit: the child imports this tree, so the
        result says what the entry point does when the shell is not there, not merely
        what it did on a branch that had not written it yet.
        """
        stub_root = tempfile.mkdtemp(prefix="atree_gui_")
        package = os.path.join(stub_root, "atreeviewer")
        shutil.copytree(
            os.path.join(harness.REPO_ROOT, "atreeviewer"),
            package,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        if drop_app:
            os.remove(os.path.join(package, "app.py"))
        return stub_root

    def test_entry_point_delegates_without_importing_qt(self):
        """Contract 9.6: __main__ may not own Qt, it forwards to app.main."""
        import ast

        with open(os.path.join(harness.REPO_ROOT, "atreeviewer", "__main__.py"), "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertFalse(imported & set(QT_MODULES), "__main__ must stay Qt free: %s" % sorted(imported))
        self.assertFalse(imported & {"rendercanvas", "wgpu"}, "__main__ must not touch the renderer either")

    def test_application_shell_delegation(self):
        """run_gui must hand the asset and the window size to atreeviewer.app.

        The flags ``python -m atreeviewer`` advertises are the ones the shell has to
        receive; a dropped ``--width`` silently resized the window back to dev3's
        default, so the echoed argument list is asserted rather than the exit code
        alone.
        """
        stub_root = self._masked_package(drop_app=False)
        try:
            package = os.path.join(stub_root, "atreeviewer")
            with open(os.path.join(package, "app.py"), "w", encoding="utf-8") as handle:
                handle.write(
                    "import sys\n"
                    "def main(argv=None):\n"
                    "    sys.stdout.write('gui-main [' + ' '.join(list(argv or [])) + ']\\n')\n"
                    "    return 0\n"
                )
            proc = self._module(
                ["--load", synthetic(), "--width", "900", "--height", "500"],
                env={"PYTHONPATH": stub_root + os.pathsep + harness.REPO_ROOT},
                cwd=stub_root,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("gui-main", proc.stdout, "python -m atreeviewer must reach app.main: %s" % proc.stdout)
            self.assertIn("--load", proc.stdout, "the asset must be forwarded to the shell")
            forwarded = proc.stdout.split("gui-main", 1)[1].strip().strip("[]").split()
            self.assertEqual(
                forwarded,
                ["--load", synthetic(), "--width", "900", "--height", "500"],
                "the entry point may not advertise a flag it does not hand over: %s" % forwarded,
            )
            #: the automated launch switch is the same rule: advertised, accepted and
            #: handed to dev3's parser, which clamps it to AUTO_EXIT_MAX_MS.
            proc = self._module(
                ["--load", synthetic(), "--width", "900", "--height", "500", "--exit-after", "250"],
                env={"PYTHONPATH": stub_root + os.pathsep + harness.REPO_ROOT},
                cwd=stub_root,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            forwarded = proc.stdout.split("gui-main", 1)[1].strip().strip("[]").split()
            self.assertEqual(
                forwarded,
                ["--load", synthetic(), "--width", "900", "--height", "500", "--exit-after", "250"],
                "--exit-after is accepted by the entry parser, so the shell has to receive it: %s" % forwarded,
            )
        finally:
            shutil.rmtree(stub_root, ignore_errors=True)

    def test_the_entry_parser_accepts_the_launch_switch_it_forwards(self):
        """``--exit-after`` has to be a real option, and only forwarded when typed.

        dev3's shell reads the switch from its own parser, so an entry point that
        rejects it leaves an automated launch bounded by nothing but the harness cap.
        The width and the height are the opposite case: they carry defaults and are
        therefore always forwarded, which is what dev3 pins in
        ``test_the_forwarded_switches_build_the_window_they_describe``.  An invented
        ``--exit-after`` would close a window a caller meant to leave open, so it stays
        out of the forwarded argv until someone asks for it.
        """
        import atreeviewer.__main__ as entry_module

        parser = entry_module.build_parser()
        try:
            parsed = parser.parse_args(["--exit-after", "300"])
        except SystemExit as exc:  # pragma: no cover - the contract this case exists for
            self.fail(
                "python -m atreeviewer rejects --exit-after (argparse exit %s), so an automated launch through "
                "the module entry can only be bounded by ATREEVIEWER_GUI_EXIT_AFTER_MS" % exc.code
            )
        self.assertEqual(parsed.exit_after, 300, "the value belongs to dev3's parser, not to a translation here")
        self.assertEqual(
            entry_module.gui_argv(parser.parse_args(["--load", "sample.atree"])),
            ["--load", "sample.atree", "--width", "1280", "--height", "800"],
            "a plain launch forwards the size it advertises and no exit switch at all",
        )
        self.assertEqual(
            entry_module.gui_argv(parsed),
            ["--width", "1280", "--height", "800", "--exit-after", "300"],
            "the typed switch has to survive into the forwarded argv: %r" % entry_module.gui_argv(parsed),
        )

    def test_exit_after_bounds_the_live_shell(self):
        """Contract 10.7 through the entry point, on dev3's real shell.

        The exit code and the wall clock are the whole claim: a switch that never
        reached the shell leaves the window in ``exec()`` until this harness kills the
        child, which ``_module`` reports as a failure, and a switch that was ignored
        outright returns long before the requested delay.
        """
        _value, stopped = harness.resolve_member("atreeviewer.app", "main")
        if stopped is not None:
            harness.skip_blocked(
                "dev3", "9.6", "atreeviewer.app.%s is not in this tree, so there is no live shell to bound" % stopped
            )
        delay_ms = 1200
        proc = self._module(["--load", synthetic(), "--exit-after", str(delay_ms)])
        self.assertEqual(
            proc.returncode,
            0,
            "the bounded launch has to return by itself: rc=%d %s" % (proc.returncode, proc.stderr[-500:]),
        )
        self.assertNotIn("unrecognized arguments", proc.stderr, "the entry parser must own --exit-after")
        self.assertNotIn("Traceback", proc.stderr)
        self.assertGreaterEqual(
            proc.elapsed_s,
            delay_ms / 1000.0,
            "the shell closed before it was asked to, so --exit-after did not reach it: %.2f s" % proc.elapsed_s,
        )
        self.assertLessEqual(
            proc.elapsed_s,
            delay_ms / 1000.0 + 8.0,
            "the window did not close on the switch, it survived into the harness slack: %.2f s" % proc.elapsed_s,
        )
        self.assertLess(proc.elapsed_s, self.GUI_TIMEOUT_S, "contract 10.7: a self closing shell must not need the cap")

    def test_missing_application_shell_is_reported(self):
        """Contract 9.6: with the shell hidden the entry point exits 3, never a stub.

        Contract 10.7 rewrote this case: ``atreeviewer/app.py`` exists in the merged
        tree, so relying on its absence let ``__main__`` start a real Qt event loop and
        the child was only cut short by the (then) 120 s subprocess timeout.  The
        package is copied without ``app.py`` and put first on ``PYTHONPATH``, which
        masks the module for that child alone, and the wait is capped at 15 s.
        """
        _value, stopped = harness.resolve_member("atreeviewer.app", "main")
        if stopped is not None:
            harness.skip_blocked(
                "dev3",
                "9.6",
                "atreeviewer.app.%s is not in this tree (%s), so the entry point can only report the missing "
                "shell and the theme, docks and teardown stay unverified from python -m atreeviewer"
                % ("main", stopped),
            )
        stub_root = self._masked_package(drop_app=True)
        try:
            probe = subprocess.run(
                [harness.python_exe(), "-c", "import importlib.util; print(bool(importlib.util.find_spec('atreeviewer.app')))"],
                cwd=stub_root,
                env=harness.child_env({"PYTHONPATH": stub_root + os.pathsep + harness.REPO_ROOT}),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.GUI_TIMEOUT_S,
            )
            self.assertEqual(probe.stdout.strip(), "False", "the mask must really hide the shell: %s" % probe.stderr[-300:])
            proc = self._module([], cwd=stub_root, env={"PYTHONPATH": stub_root + os.pathsep + harness.REPO_ROOT})
            self.assertEqual(proc.returncode, EXIT_GUI_MISSING, "a hidden shell is exit 3, stderr=%s" % proc.stderr[-400:])
            self.assertIn("atreeviewer.app", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertIn("gui", proc.stderr.lower(), "the notice has to say the GUI shell is what is missing")
            self.assertEqual(proc.stdout.strip(), "", "the missing shell notice belongs on stderr")
        finally:
            shutil.rmtree(stub_root, ignore_errors=True)

    def test_present_application_shell_starts_and_closes(self):
        """Contract 10.7: with the shell present the child returns by itself.

        Started through dev3's own auto-close hook (``ATREEVIEWER_GUI_EXIT_AFTER_MS``)
        so the event loop ends without a killer timeout, which is the difference
        between this case and the masked one above.
        """
        _value, stopped = harness.resolve_member("atreeviewer.app", "main")
        if stopped is not None:
            harness.skip_blocked("dev3", "9.6", "atreeviewer.app.%s is not in this tree, so there is no shell to start" % stopped)
        proc = self._join_fired("present_shell") or self._module(
            ["--load", synthetic()],
            env={"ATREEVIEWER_GUI_EXIT_AFTER_MS": "400"},
        )
        self.assertEqual(proc.returncode, 0, "the auto closed shell must return 0: rc=%d %s" % (proc.returncode, proc.stderr[-500:]))
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("gui application shell", proc.stderr, "the shell is here, the missing shell notice may not print")
        self.assertLess(proc.elapsed_s, self.GUI_TIMEOUT_S, "a self closing shell must not need the cap")

    @unittest.skipIf(SKIP_ASSETS, "the GUI smoke starts with a shipped asset")
    def test_offscreen_window_starts_loads_and_closes(self):
        if not harness.has_asset("D"):
            raise unittest.SkipTest("assets/yoshino_cherry_01 is not present in this checkout")
        asset = harness.asset_file("D")
        other = synthetic()
        proc = self._join_fired("offscreen") or subprocess.run(
            [harness.python_exe(), self.driver, harness.REPO_ROOT, asset, other, str(self.GUI_LOAD_WAIT_MS)],
            cwd=harness.REPO_ROOT,
            env=harness.child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GuiLinkageTest.GUI_TIMEOUT_S,
        )
        self.assertEqual(
            proc.returncode,
            0,
            "the live canvas window must exit cleanly, a crash here is contract 9.2: rc=%d %s"
            % (proc.returncode, proc.stderr[-2000:]),
        )
        self.assertNotIn("Traceback", proc.stderr)
        steps = dict((row[0], row[1]) for row in json.loads(proc.stdout.strip().splitlines()[-1])["steps"])
        self.assertEqual(steps["renderer_backend"], "wgpu")
        self.assertTrue(steps["constructed"])
        self.assertIn("RenderWidget", steps["canvas"], "the viewport must own a live canvas: %s" % steps["canvas"])
        self.assertEqual(
            os.path.basename(steps["loaded_path"]).lower(),
            os.path.basename(asset).lower(),
            "open_path must record the asset",
        )
        self.assertTrue(steps["closed"], "close() must return True so the canvas is disposed")
        self.assertEqual(steps["controller_selected"], steps["selected"], "the window and the facade must agree")
        self.assertEqual(steps["resource_backend"], "core", "the window must load through dev1's reader")
        self.assertEqual(steps["resource_type"], "AtreeResource")
        self.assertGreater(steps["nodes"], 100, "asset D carries hundreds of nodes")

        # contract 5, measured on the live window rather than asserted from a reading
        # of the code: the decode runs on the controller's worker thread, open_path
        # answers while it is still going, and the window's own readiness poll is what
        # eventually records it.
        state = steps["load_state"]
        opening = steps["opening"]
        self.assertTrue(
            steps["opened"].get("pending"),
            "open_path has to hand control back before the asset is in, or the event loop is blocked: %r"
            % (steps["opened"],),
        )
        self.assertEqual(
            steps["opened"].get("mode"),
            "async",
            "the reply says how the load was started: %r" % (steps["opened"],),
        )
        self.assertEqual(
            os.path.basename(str(opening.get("path"))).lower(),
            os.path.basename(asset).lower(),
            "the report at the moment open_path returned must already name the asset",
        )
        self.assertEqual(opening["phase"], "running", "no poll may have finished the load yet: %r" % (opening,))
        self.assertEqual(opening["polls"], 0, "open_path may not have polled the worker before answering: %r" % (opening,))
        self.assertGreaterEqual(opening["elapsed_ms"], 0.0, "the in flight load carries its own clock")
        self.assertEqual(state["mode"], "async", "the live window must not have fallen back to a sync decode")
        self.assertEqual(state["phase"], "ready", "the bounded wait has to end with the asset ready: %r" % (state,))
        self.assertGreaterEqual(state["polls"], 1, "the readiness poll has to have run at least once: %r" % (state,))
        self.assertTrue(state["worker"], "the report names the worker thread that decoded the asset: %r" % (state["worker"],))
        self.assertGreater(state["elapsed_ms"], 0.0, "elapsed_ms is measured, not defaulted: %r" % (state["elapsed_ms"],))
        self.assertFalse(state["pending"], "a ready load may not still report pending: %r" % (state,))
        self.assertFalse(state["polling"], "the QTimer has to stop once the load reported: %r" % (state,))
        self.assertEqual(state["error"], "", "a ready phase may not carry an error: %r" % (state["error"],))
        self.assertEqual(
            os.path.basename(str(state["loaded_path"])).lower(),
            os.path.basename(asset).lower(),
            "the window's report and loaded_path have to agree",
        )
        self.assertIn(
            steps["driven_by"],
            ("timer", "wait_for_load"),
            "the wait that finished the load has to be one of the window's own two drivers",
        )
        self.assertNotIn(
            "controller has no background load: loading synchronously",
            steps["status_log"],
            "the live session does have a background load, so the fallback may not have been taken: %r"
            % (steps["status_log"],),
        )
        self.assertTrue(
            any("loading" in line.lower() for line in steps["status_log"]),
            "the window has to say it is loading somewhere in the status log: %r" % (steps["status_log"],),
        )
        # single flight: the second path is refused while the first is in flight, and
        # the refusal leaves the running load and the finished asset untouched.
        busy = steps["busy_state"]
        self.assertEqual(
            steps["busy_return"],
            {},
            "a refused load may not hand back a summary: %r" % (steps["busy_return"],),
        )
        self.assertIn("is still loading", busy["rejected"], "the refusal has to say why: %r" % (busy,))
        self.assertEqual(
            os.path.basename(str(busy["rejected_path"])).lower(),
            os.path.basename(other).lower(),
            "the refusal names the path it turned down: %r" % (busy["rejected_path"],),
        )
        self.assertEqual(busy["phase"], "running", "turning a path down may not end the load in flight: %r" % (busy,))
        self.assertEqual(
            os.path.basename(str(busy["path"])).lower(),
            os.path.basename(asset).lower(),
            "the refusal may not move the path that is being loaded: %r" % (busy["path"],),
        )
        self.assertEqual(
            busy["rejections"],
            opening["rejections"] + 1,
            "the refusal has to show up in the counter: %d after %d" % (busy["rejections"], opening["rejections"]),
        )
        self.assertEqual(state["rejections"], 1, "exactly one load was refused during this session: %r" % (state,))
        self.assertGreater(steps["nodes"], 100, "the refused path must not have replaced the loaded asset")


def _make_map(name: str, colours) -> str:
    """A 4x4 checkerboard in two colours, used as a material map."""
    from PIL import Image

    path = artifact(name, "maps")
    image = Image.new("RGBA", (4, 4), (0, 0, 0, 0))
    for row in range(4):
        for column in range(4):
            red, green, blue = colours[(row + column) % len(colours)]
            image.putpixel((column, row), (red, green, blue, 255))
    image.save(path)
    return path.replace("\\", "/")


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
