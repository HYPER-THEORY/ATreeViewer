"""HeadlessController: the single programmatic facade of ATreeViewer.

Owner: dev4. Every command of contract section 6 is one method here, and the GUI
(dev/3, contract section 9.6) drives exactly the same object, so a behaviour
proven from the CLI is proven for the GUI as well.

Backend policy after the merge (contract section 9.4): the default path uses the
real collaborators -- ``atreeviewer.core.resource.AtreeResource`` for parsing,
``atreeviewer.core.camera.OrbitCamera`` for the view, ``atreeviewer.render.*``
for channels, device, geometry upload and the ``ViewerRenderer``. The private
``_fallback`` reader and the ``_stub_renderer`` CPU placeholder stay available
only behind an explicit flag (``fallback_reader=True`` / ``stub_renderer=True``
here, ``--fallback-reader`` / ``--stub-renderer`` on the command line) so the
default self test never measures a placeholder.

Cross boundary rules that shape this file:

* contract section 9.1.1: ``RepresentationId`` is a frozen dataclass, it is read
  by attribute, never unpacked and never indexed.
* contract section 9.1.2: ``OrbitCamera`` is view matrix only. The projection
  comes from ``atreeviewer/render/camera_util.py``, and the camera state the CLI
  reports is composed from the public attributes ``target``, ``distance``,
  ``yaw``, ``pitch`` and ``up``.
* contract section 9.5: a metric the active runtime did not report is ``None``
  (JSON ``null``) in ``describe`` and ``stats``, never a fabricated zero.
* contract section 9.6: ``HeadlessController`` satisfies the ``ViewerFacade``
  protocol of ``atreeviewer/ui/facade.py``.

Nothing here imports Qt.
"""

from __future__ import annotations

import hashlib
import importlib
import os
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from atreeviewer.cli import protocol
from atreeviewer.cli.protocol import CommandError

#: Contract section 4 background gradient, top to bottom, in 8 bit RGB.
BACKGROUND_TOP = (189, 195, 199)
BACKGROUND_BOTTOM = (44, 62, 80)

#: Tolerance in 8 bit levels between the analytic gradient and measured pixels.
BACKGROUND_TOLERANCE = 6

_FALBACK_MODULE = "atreeviewer.cli._fallback"

#: How many geometry notes a frame reply carries before it says how many it left out.
GEOMETRY_NOTES_IN_REPLY = 4

#: Bytes in one index element of an uploaded mesh.  Contract section 4 freezes the index
#: dtype as ``uint32``, which is what ``render/geometry.py`` builds every index buffer
#: with; dev2 publishes no byte-width symbol for it, so the count follows the dtype rather
#: than a literal that would read as a number taken from the render layer (10.73).
INDEX_ELEMENT_BYTES = int(np.dtype(np.uint32).itemsize)

#: How long ``wait`` blocks for a pending ``load_async`` when given no argument.
DEFAULT_WAIT_S = 30.0

#: Frame size the renderer warm-up builds at (see :meth:`start_renderer_warmup`).
#: It is deliberately not the window's size: the first real frame resizes the
#: targets, so this only has to be a size ``ViewerRenderer`` accepts, and a small
#: one keeps the buffers it throws away cheap.
WARMUP_WIDTH = 640
WARMUP_HEIGHT = 480

#: Seconds :meth:`HeadlessController.dispose` waits for a warm-up thread that is
#: still building the renderer.  The work itself is the GPU backend's one-time
#: setup, so this only bounds a hung driver; the lock the worker holds is what
#: actually orders teardown against creation.
WARMUP_JOIN_TIMEOUT_S = 5.0

#: Seconds an :meth:`arm_renderer_warmup` worker waits for the window to be on screen
#: before it starts building anyway.  The wait is a favour to the UI thread and not a
#: promise to it: holding the interpreter in a two second import while Qt is still
#: constructing and polishing the window makes the window arrive later than the freeze
#: this warm-up exists to remove, so the thread is armed first and released once the
#: window is up.  A release that never comes has to stop costing the first frame.
WARMUP_ARM_TIMEOUT_S = 2.0

#: The space values a representation may carry, in the words the format contract uses.  The second
#: wave's ruling fixes the pair: the retired space value becomes ``"local"`` and ``"assembly"``
#: is unchanged.  (NAMING 3.2/A09 offers ``"representation"`` for the same slot, so the pair is
#: stated here as constants and in one place: whichever word the leader settles on, dev1's
#: ``core.model``, dev4's fixtures, dev7's ``render/geometry.transform_for`` and this reader move
#: together, and the change is three lines.)  ``render/geometry.transform_for`` obeys them; the
#: CLI is only a reader here, and it reads them to answer one question: does the node's instance
#: matrix place this geometry, or is it already in assembly coordinates?
#: :func:`_space_needs_node_transform` is the only door, and it refuses every other spelling --
#: an unknown space applied as an identity transform is how a shared mesh geometry ends up drawn
#: at the origin forever.
SPACE_LOCAL = "local"
SPACE_ASSEMBLY = "assembly"
SPACES = (SPACE_LOCAL, SPACE_ASSEMBLY)


def _space_needs_node_transform(space: Any) -> bool:
    """Whether one space spelling means "place me with the node's transform".

    ``True`` for :data:`SPACE_LOCAL`, ``False`` for :data:`SPACE_ASSEMBLY`, and a
    :class:`CommandError` for anything else -- including the empty string a geometry carries
    when its space was never resolved.  No branch here guesses: an unknown value is a fact the
    session cannot honour, and drawing the geometry under the wrong matrix would report it as
    a frame that worked.
    """
    text = str(space or "")
    if text == SPACE_LOCAL:
        return True
    if text == SPACE_ASSEMBLY:
        return False
    raise CommandError(
        "unknown representation space '%s', this build transforms %s or %s and never guesses"
        % (text, SPACE_LOCAL, SPACE_ASSEMBLY)
    )


# No retired reply key is read or re-spelled anywhere in this module, and that is a contract
# position rather than an oversight: NAMING 5 rule 7 forbids aliases, gate G1 forbids the retired
# nouns in ``atreeviewer`` outright, and NAMING 5's wave order lands the readers' own rename
# (container -> model -> resource -> fixtures) *before* the CLI layer.  So the CLI states the new
# keys and nothing else: :meth:`HeadlessController._derive_summary` answers ``representations``,
# ``voxel_representations`` and ``mesh_representations`` from the section 3.1 members, and a reader
# that has not renamed its own summary or its own members is a gap that fails by name -- an
# ``AttributeError`` naming the member the reply asked for, a retired count still sitting in the
# dict that reader handed up -- rather than one the CLI hides by re-editing another layer's words
# on the way out.

#: Modules and the member the CLI needs from each, with the owning branch. These
#: strings are what a missing collaborator reports, so the failure is actionable.
_COLLABORATORS: Tuple[Tuple[str, str, str, str], ...] = (
    ("resource", "atreeviewer.core.resource", "AtreeResource", "dev1"),
    ("camera", "atreeviewer.core.camera", "OrbitCamera", "dev1"),
    ("materials", "atreeviewer.core.materials", "MaterialTable", "dev1"),
    ("t3d", "atreeviewer.core.t3d", "load_material_file", "dev1"),
    ("channels", "atreeviewer.render.channels", "available_channels", "dev2"),
    ("camera_util", "atreeviewer.render.camera_util", "perspective", "dev2"),
    ("device", "atreeviewer.render.device", "get_device", "dev2"),
    ("geometry", "atreeviewer.render.geometry", "RenderItem", "dev2"),
    ("renderer", "atreeviewer.render.renderer", "ViewerRenderer", "dev2"),
    ("offscreen", "atreeviewer.render.offscreen", "save_png", "dev2"),
    # The LOD endpoints of one node's ladder.  Ruling D: an .atree file stores
    # voxel levels fine to coarse (LOD0 finest) and appends the mesh after them, so which row
    # is coarsest is the reader's answer and never a position a caller may assume.  dev1 owns
    # the answer; the CLI asks for it.
    ("model", "atreeviewer.core.model", "coarsest_voxel", "dev1"),
    # The one image reader that handles the shipped ``.TGA`` files. Reached only for a
    # material thumbnail, never on the frame path.
    ("image_loader", "atreeviewer.render.materials_gpu", "load_image_rgba", "dev2"),
    # The ARP parameter table (SPEC 3): the key names, kinds, ranges and defaults behind
    # the ``arp`` verb.  The CLI keeps its own copy of the name tuple in
    # ``protocol.ARP_KEYS`` -- which ``tests/test_static_rules.py`` pins against this
    # owner -- so an absent table degrades to a stated gap instead of an import error.
    ("arp_params", "atreeviewer.render.advrender.params", "defaults", "dev1"),
)


def _import_module(dotted: str) -> Optional[Any]:
    """Import a module, returning None when it is absent or incomplete."""
    try:
        return importlib.import_module(dotted)
    except Exception:  # pragma: no cover - depends on sibling branches
        return None


def _collaborator(role: str) -> Any:
    """Return a merged sibling module, or fail naming the owner of the gap."""
    for name, dotted, member, owner in _COLLABORATORS:
        if name != role:
            continue
        module = _import_module(dotted)
        if module is None or not hasattr(module, member):
            raise CommandError(
                "%s is not available: %s has no %s (owner %s)" % (role, dotted, member, owner)
            )
        return module
    raise CommandError("unknown collaborator '%s'" % role)


def _optional(role: str) -> Optional[Any]:
    """Same lookup as _collaborator but None instead of an error."""
    try:
        return _collaborator(role)
    except CommandError:
        return None


#: Material rule values used only when ``atreeviewer.core.materials`` cannot be
#: imported, which is the standalone reader path. Contract 10.21 puts the rule with
#: its owner, so these are fallbacks and not a second authority:
#: ``tests/test_static_rules.py`` pins every entry to the owner's constant and fails
#: when the CLI grows a new rule copy instead of forwarding to one.
_MATERIAL_FALLBACKS: Dict[str, float] = {
    "DEFAULT_ALPHA_CLIP": 0.333,
    "ALPHA_CLIP_MIN": 0.0,
    "ALPHA_CLIP_MAX": 1.0,
}

_MATERIAL_RULE_CACHE: Dict[str, float] = {}


def _material_rule(name: str) -> float:
    """One material constant, read from dev1's module, cached per process."""
    if name not in _MATERIAL_RULE_CACHE:
        module = _optional("materials")
        value = getattr(module, name, None) if module is not None else None
        if value is None:
            value = _MATERIAL_FALLBACKS[name]
        _MATERIAL_RULE_CACHE[name] = float(value)
    return _MATERIAL_RULE_CACHE[name]


def _rep_attr(rep: Any, key: str) -> Any:
    """Read one field of a representation.

    ``atreeviewer.core.model.RepresentationId`` is a frozen dataclass without
    ``__iter__`` (contract section 9.1.1), so tuple unpacking and indexing are
    not options. A plain mapping is accepted too, because the UI hands back the
    dicts this controller produced for it.
    """
    if isinstance(rep, dict):
        return rep.get(key)
    return getattr(rep, key, None)


def _rep_lod_error(rep: Any) -> Optional[float]:
    """One representation's ``lod_error`` as a float, or None when it is unstated."""
    value = _rep_attr(rep, "lod_error")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _rep_is_voxel(rep: Any) -> bool:
    """Whether one representation is a voxel row, from its own answer and not its place."""
    flag = _rep_attr(rep, "is_voxel")
    if isinstance(flag, bool):
        return flag
    return str(_rep_attr(rep, "kind") or "") == "voxel"


class _LadderRow(object):
    """One representation ladder entry wearing the attribute face dev1's helpers read.

    Contract 9.1.1 makes ``RepresentationId`` an attribute-only record, and ruling D puts the
    whole vocabulary of "which end is coarse" behind
    :func:`atreeviewer.core.model.coarsest_voxel` and :func:`~atreeviewer.core.model.finest_voxel`.
    Those two read ``rep.is_voxel`` and ``rep.lod_error``, and the CLI hands them rows of three
    different shapes: the core reader's ``RepresentationId``, the bundled fallback reader's
    ``dict``, and the boundary ``dict`` this controller produced for the UI out of a reply or an
    archive. Handing over a mapping used to fail as ``AttributeError: 'dict' object has no
    attribute 'is_voxel'`` from inside dev1's scan, which is neither typed nor localizable.
    This class is that normalization: one adapter, built by the only door that reads a ladder
    (:func:`_ladder_rows`), carrying ``source`` so the caller still returns the row it was given.
    A row that already answers by attribute is returned untouched, so the core path pays nothing
    and object identity survives a round trip.
    """

    __slots__ = ("is_voxel", "lod_error", "kind", "label", "representation_index", "node", "source")

    def __init__(self, source: Any, kind: str, is_voxel: bool, lod_error: float,
                 representation_index: Optional[int], node: Optional[int], label: str):
        self.source = source
        self.kind = kind
        self.is_voxel = is_voxel
        self.lod_error = lod_error
        self.representation_index = representation_index
        self.node = node
        self.label = label

    def __repr__(self) -> str:
        return "_LadderRow(%r, %s, lod_error=%r)" % (
            self.representation_index, self.kind, self.lod_error,
        )


def _ladder_row(rep: Any, position: int, node: Optional[int] = None) -> _LadderRow:
    """One ladder entry as a :class:`_LadderRow`, refused when it states nothing readable.

    ``node`` names the ladder in the message, because "entry 2 is a dict" is only actionable
    once the reader knows which verb produced it. A row is readable when it says what kind it is
    (``kind`` or a boolean ``is_voxel``) and, for a voxel row, what its error is. A voxel row
    whose error cannot be read is refused rather than ranked: choosing an end of a ladder needs
    a value, and the previous behaviour of keeping such a row as "the last resort" let an
    unreadable row win a comparison it never entered.
    """
    source_node = _rep_attr(rep, "node")
    kind_value = _rep_attr(rep, "kind")
    flag = _rep_attr(rep, "is_voxel")
    if kind_value is None and not isinstance(flag, bool):
        raise CommandError(
            "representation ladder entry %d%s states no kind: %r is neither a representation "
            "record nor a mapping with a 'kind' or 'is_voxel' key"
            % (position, "" if node is None else " of node %d" % int(node), rep)
        )
    kind = str(kind_value or ("voxel" if flag else "mesh"))
    is_voxel = bool(flag) if isinstance(flag, bool) else kind == "voxel"
    lod_error = _rep_lod_error(rep)
    if is_voxel and lod_error is None:
        raise CommandError(
            "representation ladder entry %d%s is a voxel level without a lod_error: %r, so "
            "neither end of its ladder can be named by value"
            % (position, "" if node is None else " of node %d" % int(node), rep)
        )
    index_value = _rep_attr(rep, "representation_index")
    label_value = _rep_attr(rep, "label")
    return _LadderRow(
        rep,
        kind,
        is_voxel,
        0.0 if lod_error is None else float(lod_error),
        None if index_value is None else int(index_value),
        None if source_node is None else int(source_node),
        "" if label_value is None else str(label_value),
    )


def _ladder_rows(reps: Sequence[Any], node: Optional[int] = None) -> List[_LadderRow]:
    """Every entry of one ladder, normalized, each keeping the object it came from.

    Normalization is what lets the model helpers stay the single authority: dev1 refuses a
    mapping outright (``model.ladder_row_error``), so the CLI has to hand over representations
    rather than its own row shape, and it has to do it identically on the standalone path where
    dev1's module cannot be imported at all. A ``RepresentationId`` is wrapped too, because
    :meth:`_LadderRow.source` is what carries the original back to the caller -- the frozen
    record has no field for it, and a row that skipped the wrapper would answer the caller's
    ``.source`` read with an ``AttributeError``.
    """
    return [
        rep if isinstance(rep, _LadderRow) else _ladder_row(rep, position, node)
        for position, rep in enumerate(reps)
    ]


def _representation_endpoint(reps: Sequence[Any], coarsest: bool, node: Optional[int] = None) -> Optional[Any]:
    """The coarsest (``coarsest=True``) or finest voxel row of one ladder, as the caller gave it.

    dev1's authority is used when it can be imported, the local scan when it cannot, and both
    see the same normalized rows, so the two doors cannot disagree about a tie. The row is
    returned in the shape it arrived in, because the callers put it back into a reply, into a
    pick, or into ``render_items``.
    """
    rows = _ladder_rows(reps, node)
    if not rows:
        return None
    module = _optional("model")
    owner = getattr(module, "coarsest_voxel" if coarsest else "finest_voxel", None) if module is not None else None
    if callable(owner):
        picked = owner(rows)
    else:
        picked = _voxel_endpoint(rows, coarsest=coarsest)
    return None if picked is None else picked.source


def _checked_representation_index(value: Any, where: str, node: Optional[int] = None,
                                 resource: Any = None) -> Optional[int]:
    """A representation index this session may act on, refused when it could not name a row.

    ``None`` is the documented "the node resolves to nothing" answer and is passed through, which
    is what lets :meth:`render_items` skip such a row instead of inventing one. A number is only
    usable when it lands inside the table: ``-1`` is both the value a row builder falls back to
    for an index-less representation and the shape an unresolved index takes in an old reply or a
    stale archive, and a structured array happily reads ``-1`` as the last row of the table. Both
    shipped readers refuse it eventually, but they refuse it as ``AtreeFormatError: representation
    index -1 out of range 0..164``, which names no node and no verb, so the check happens here,
    where the node is known and the answer can be a :class:`CommandError`.

    The upper bound is read from the resource when it states one, because a session must not claim
    a row the loaded asset does not have; a reader that gives no count is trusted for the lower
    bound only, which is the whole sentinel problem anyway.
    """
    if value is None:
        return None
    who = "" if node is None else " for node %d" % int(node)
    try:
        index = int(value)
    except (TypeError, ValueError):
        # A pick that is not a number at all is the same class of defect as a marker: it cannot
        # address a row, and letting ValueError escape would reach the CLI reply as an untyped
        # crash instead of a refusal that names the node.
        raise CommandError(
            "%s%s is %r, which is not a representation index this session can resolve"
            % (where, who, value)
        )
    if index < 0:
        raise CommandError(
            "%s%s has no representation to draw: %d is the absent marker, not a row of the table"
            % (where, who, index)
        )
    count: Optional[int] = None
    stated = getattr(resource, "representation_count", None) if resource is not None else None
    if callable(stated):
        try:
            count = int(stated())
        except Exception:
            count = None
    if count is not None and index >= count:
        raise CommandError(
            "%s%s names representation %d, the loaded asset has %d of them (0..%d)"
            % (where, who, index, count, count - 1)
        )
    return index


#: The two channels a representation reference can travel on, and the prefixes that state them
#: on the command line.  ``index`` is a *slot*: the row's place in
#: :meth:`HeadlessController.representations`, which moves whenever a reader lists the ladder in
#: another order.  ``representation_index`` is an *id*: the row's place in the representation
#: table, which does not.  A bare number in the ``pick`` grammar is the slot channel, because
#: that is what :mod:`atreeviewer.cli.protocol` documents and what a person typing ``pick 2 3``
#: means.  A caller that holds an id has to say so, because on the shipped trees an id is almost
#: always a legal slot of the same node and names a different row: measured on the current assets,
#: 94 nodes of tier A, 1 of B, 68 of C and 18 of D carry ladder ids that fall inside their own slot
#: range, and every row of those nodes answers differently on the two channels -- tier C node 8
#: shows it for all 7 of its rows, which is why the outline menu used to pick the neighbour of
#: whatever a person clicked.
SLOT_PREFIX = "slot:"
REPRESENTATION_PREFIX = "rep:"


def _ladder_slot(value: Any, reps: Sequence[Any], node: int) -> int:
    """One ladder slot, refused by name when the ladder has no such place."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise CommandError(
            "the reference for node %d states slot %r, which is not a position in a list"
            % (int(node), value)
        )
    if number < 0 or number >= len(reps):
        raise CommandError(
            "the reference for node %d asks for slot %d, the node lists %d representations "
            "(valid slots 0..%d)" % (int(node), number, len(reps), len(reps) - 1)
        )
    return number


def _explicit_reference(ref: Any, reps: Sequence[Any], node: int, resource: Any) -> Optional[Dict[str, Any]]:
    """The ladder row an *explicit* reference names, or ``None`` when ref states no channel.

    Explicit means the caller said which channel it means rather than handing over a bare
    integer: a mapping carrying ``representation_index`` (the id channel), ``index`` (the slot
    channel) or both, or the command line spellings ``rep:<n>`` and ``slot:<n>``.  A mapping is
    the shape :meth:`representations` already reports per row, so a caller can hand a row back
    and have it addressed by identity.

    Every stated channel is honoured, and they are required to agree about which row they mean.
    A mapping whose slot row and id row are different rows is a caller that mixed the channels --
    the defect this function exists to make unreachable -- so it is refused naming both answers
    instead of resolving to whichever one happened to be checked first.
    """
    stated: Dict[str, Any] = {}
    if isinstance(ref, dict):
        owner = ref.get("node")
        if isinstance(owner, (int, float)) and not isinstance(owner, bool) and int(owner) != int(node):
            raise CommandError(
                "node %d was asked for a representation that belongs to node %d: %r"
                % (int(node), int(owner), ref)
            )
        for key in ("representation_index", "index"):
            if key in ref:
                stated[key] = ref[key]
        if not stated:
            return None
    elif isinstance(ref, str):
        text = ref.strip()
        if text.startswith(REPRESENTATION_PREFIX):
            stated["representation_index"] = text[len(REPRESENTATION_PREFIX):]
        elif text.startswith(SLOT_PREFIX):
            stated["index"] = text[len(SLOT_PREFIX):]
        else:
            return None
    else:
        return None
    picked: Optional[Dict[str, Any]] = None
    if "representation_index" in stated:
        wanted = _checked_representation_index(
            stated["representation_index"], "the requested representation", node, resource)
        for row in reps:
            if wanted is not None and int(row.get("representation_index", -1)) == int(wanted):
                picked = row
                break
        if picked is None:
            raise CommandError(
                "node %d has no representation %s; its ladder ids are %s"
                % (int(node), stated["representation_index"],
                   " ".join(str(int(row.get("representation_index", -1))) for row in reps))
            )
    if "index" in stated:
        number = _ladder_slot(stated["index"], reps, int(node))
        if picked is not None and reps[number] is not picked:
            raise CommandError(
                "the reference for node %d states slot %d and representation %d, which are two "
                "different rows: slot %d of this node is representation %d"
                % (int(node), number, int(picked.get("representation_index", -1)), number,
                   int(reps[number].get("representation_index", -1)))
            )
        picked = reps[number]
    return picked


def _voxel_endpoint(reps: Sequence[Any], coarsest: bool) -> Optional[Any]:
    """The coarsest or finest voxel row of one ladder, decided by ``lod_error`` value.

    Only reached when dev1's :func:`atreeviewer.core.model.coarsest_voxel` and
    :func:`~atreeviewer.core.model.finest_voxel` are not importable, which is the standalone
    and degraded-reader paths.  Two rules of ruling D are visible in the arithmetic: the
    comparison is strict, so a tie keeps the row the ladder lists first -- the smaller LOD
    index, which is what the stored fine-to-coarse order makes the finest of the tied pair --
    and nothing here reads an index off either end of the list.

    It takes the rows :func:`_ladder_rows` produced, so every candidate states a kind and a
    readable error.  The branch that used to keep a row whose error could not be read as "the
    last resort" is gone: an unrung row winning an end it never competed for is the same class of
    silent wrong answer as a positional read, and :func:`_ladder_row` now refuses it where the
    node is still known.
    """
    candidates = [row for row in reps if _rep_is_voxel(row)] or list(reps)
    if not candidates:
        return None
    best: Optional[Any] = None
    best_error: Optional[float] = None
    for row in candidates:
        error = _rep_lod_error(row)
        if error is None:
            raise CommandError(
                "representation ladder entry %s is a voxel level without a readable lod_error, "
                "so %s end of the ladder cannot be named"
                % (row.representation_index, "the coarsest" if coarsest else "the finest")
            )
        if best_error is None or (error > best_error if coarsest else error < best_error):
            best, best_error = row, error
    return best


def _coarsest_voxel(reps: Sequence[Any], node: Optional[int] = None) -> Optional[Any]:
    """dev1's coarsest voxel level of one node's ladder, the only authority for the answer.

    The rows are normalized on the way in and the chosen row comes back in the shape it arrived
    in, so a fallback reader's ``dict`` and the core reader's ``RepresentationId`` get the same
    answer from the same function.
    """
    return _representation_endpoint(reps, coarsest=True, node=node)


def _finest_voxel(reps: Sequence[Any], node: Optional[int] = None) -> Optional[Any]:
    """dev1's finest voxel level of one node's ladder, the only authority for the answer."""
    return _representation_endpoint(reps, coarsest=False, node=node)


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    return [value]


class Selection(object):
    """Ordered set of node indices, and nothing else.

    Ruling 10.70: this used to also hold the per node representation choice, so every
    ``add(node, replace=True)`` -- which is what a click on another row does -- dropped
    the choice for every other node in the session.  A pick now lives on the controller,
    where changing who is selected cannot reach it.
    """

    def __init__(self) -> None:
        self._nodes: List[int] = []

    def nodes(self) -> List[int]:
        return list(self._nodes)

    def clear(self) -> None:
        self._nodes = []

    def add(self, node: int, replace: bool = False) -> None:
        if replace:
            self._nodes = []
        if node not in self._nodes:
            self._nodes.append(int(node))

    def discard(self, node: int) -> bool:
        if node in self._nodes:
            self._nodes.remove(int(node))
            return True
        return False


class _ChannelSource(object):
    """The loaded resource with the controller's live material table hung on it.

    dev2's ``available_channels`` / ``describe_channels`` take exactly two arguments and
    find the material table on the first one (``materials``, ``material_table`` or
    ``viewer_materials``, see ``atreeviewer/render/channels.py:_material_table_of``).  dev1's
    ``AtreeResource`` names none of those, so the resource alone always meant "no table is
    reachable", which made the map channels unconditionally available.  This wrapper carries
    the table the session built and forwards everything else, so whatever per representation
    filters dev2 applies (NAMING 3.5 names them ``representation_is_voxel``,
    ``material_ids_of_representation`` and the row reader) keep working on the real object.  It
    adds no policy of its own: the answer stays dev2's.
    """

    def __init__(self, resource: Any, table: Any) -> None:
        self.__dict__["resource"] = resource
        self.__dict__["materials"] = table

    def __getattr__(self, name: str) -> Any:
        #: Only reached for names this wrapper does not carry, and ``resource`` is always in
        #: ``__dict__``, so the delegation cannot recurse into itself.
        return getattr(self.__dict__["resource"], name)

    def __repr__(self) -> str:
        return "<channel view of %r with %d material(s)>" % (
            type(self.__dict__["resource"]).__name__,
            len(self.materials) if getattr(self.materials, "__len__", None) else 0,
        )


class HeadlessController(object):
    """Session state and the whole command surface."""

    #: Commands that are meaningless before an asset is loaded. The frame verbs are
    #: deliberately absent: contract 10.20 makes the empty viewport a rendered state, and
    #: requirement 1 is the window a user sees before loading anything. `render` and
    #: `render_to_target` are guarded by :meth:`require_frame_session`, which keeps the
    #: refusal for a decode that is still running and names the GPU cause when the device
    #: cannot be created. ``tests/test_static_rules.py`` pins both lists, so a frame verb
    #: cannot quietly move back into the refusing set.
    #:
    #: ``camera`` is absent for the same reason ``render`` is, and ruling 10.39 says so by
    #: name: the sky of 10.38 is a world ray, so before an asset arrives dragging the
    #: window is the only way to see it at all. :meth:`drive_camera` therefore takes the
    #: frame guard, and only the two verbs that place the camera from geometry refuse --
    #: ``fit`` has nothing to frame, and ``focus`` answers with the box it was handed.
    REQUIRES_ASSET = (
        "info",
        "describe",
        "nodes",
        "node",
        "representations",
        "select",
        "unselect",
        "pick",
        "channel",
        "vertex_color",
        "voxel_backend",
        "voxel_granularity",
        "debug",
        "material",
    )

    #: The commands that answer an empty session with a real frame.
    FRAME_VERBS = ("render", "render_to_target")

    def __init__(
        self,
        renderer: Optional[Any] = None,
        fallback_reader: bool = False,
        stub_renderer: bool = False,
    ) -> None:
        env = os.environ
        self.allow_fallback_reader = bool(fallback_reader or env.get("ATREEVIEWER_FALLBACK_READER"))
        self.resource: Optional[Any] = None
        self.resource_backend: str = "none"
        self.path: Optional[str] = None
        self.last_error: str = ""
        self.selection = Selection()
        #: Ruling 10.42: the nodes the user asked to draw.  An allow list, empty after a
        #: load, because drawing is an explicit action now -- selecting a row no longer
        #: decides what the viewport holds.  The ruling deletes the hidden deny list this
        #: used to be, together with the parent map its cascade walked.
        self._drawn: set = set()
        #: Ruling 10.70: node -> the representation index the UI picked for it.  A choice about
        #: *what* to draw, not about *what* is selected, so it lives here instead of inside
        #: ``Selection``: re-selecting a row must not quietly change another row's
        #: representation.  A node absent from this map falls back to
        #: ``default_representation``, and only a new asset or a teardown resets it.
        self._picks: Dict[int, int] = {}
        #: Memo for :meth:`render_items` as ``(resource, (drawn, picks), rows)`` and the two
        #: counters the gate is judged on. Contract 10.32 puts the rebuild on every presented
        #: frame; an unchanged draw set must cost a key comparison, not 146 row builds.
        self._render_items_cache: Optional[Tuple[Any, Tuple[Any, Any], Tuple[Dict[str, Any], ...]]] = None
        self._render_item_builds = 0
        self._render_item_hits = 0
        #: Memo for the geometry-upload half of :meth:`_push_to_renderer`, as
        #: ``(renderer, signature, prepared, uploaded, pinned rows)`` plus its two
        #: counters.  The renderer goes in by identity, not by ``id``, and the rows are
        #: kept alive here: both are what stop a recycled address from being read as the
        #: live one after a teardown or a reload.
        self._draw_push_cache: Optional[Tuple[Any, Any, Tuple[Any, ...], Dict[str, Any], Tuple[Dict[str, Any], ...]]] = None
        self._draw_push_builds = 0
        self._draw_push_hits = 0
        self._channel: str = self._default_channel()
        self._vertex_color_mode: str = "raw"
        self._voxel_backend: str = "hardware"
        #: What one drawn voxel box stands for (contract 10.67): ``voxel`` is an
        #: occupied cell, ``voxel_brick`` is one stored ``PackedBrick`` at its own
        #: ``origin .. origin + block_max`` range.  Unlike the backend this is applied
        #: where the buffers are built, not where they are drawn, so it travels into
        #: ``cache.upload`` below.
        self._voxel_granularity: str = "voxel"
        self._debug_layers: Dict[str, bool] = {}
        #: Whether the selected nodes' own representations carry the theme-green tint
        #: that shows through geometry (dev2's ``set_selection_highlight``).  Off by
        #: default and never remembered across sessions; it is not a debug layer and
        #: shares nothing with the ``selection_hull`` overlay (contract 9.2's six-name
        #: list is untouched), so this one field is the whole session state.
        self._selection_highlight: bool = False
        #: The ARP request, held here and replayed into whatever renderer exists (SPEC 7.3).
        #: ``_arp_state`` starts at the owner table's complete default state -- an empty
        #: dict when the table is not in the tree, which the ``arp`` reply reports as a
        #: gap rather than as a guess -- and ``_arp_enabled`` is the session's switch, off
        #: until someone asks. Neither is read by any non-ARP path.
        self._arp_enabled: bool = False
        self._arp_state: Dict[str, Any] = self._arp_defaults()
        self.tabs: List[Dict[str, Any]] = []
        self.layout: str = "tabs"

        # rendering ---------------------------------------------------------
        self.renderer: Optional[Any] = renderer
        self._renderer_owned: bool = False
        self._renderer_size: Tuple[int, int] = (0, 0)
        self._pixel_format: str = ""
        #: CPU wall clock ms of the last frame this session really drew (10.2).
        self._last_frame_ms: Optional[float] = None
        self.stub_renderer: bool = bool(
            stub_renderer or renderer is not None or env.get("ATREEVIEWER_RENDERER", "").strip().lower() == "stub"
        )
        self.renderer_backend: str = "stub" if self.stub_renderer else self._probe_renderer()
        self._device_report: Dict[str, Any] = {}

        # camera ------------------------------------------------------------
        self._camera: Optional[Any] = None
        self.camera_backend: str = "none"
        self.fov_deg: float = 50.0
        self.aspect: float = 1.0
        self.near: float = 0.01
        self.far: float = 1000.0
        self.camera_revision: int = 0
        #: ``(resource, (center, radius))`` for the content sphere the clip range is
        #: measured against, kept so a camera drag does not re-read the asset bounds.
        #: Keyed by the resource, so a load of another file misses and re-reads.
        self._depth_sphere: Optional[Tuple[Any, Tuple[Any, float]]] = None

        # bookkeeping -------------------------------------------------------
        self._materials: Optional[Any] = None
        self._material_sources: Dict[int, str] = {}
        self._listeners: List[Callable[[str, Dict[str, Any]], None]] = []
        self._selection_listeners: List[Callable[[List[int]], None]] = []
        self._next_tab = 0
        self._counters: Dict[str, int] = {}
        self._timings: Dict[str, float] = {}
        self._peaks: Dict[str, float] = {}
        self._loads = 0
        self._renders = 0
        self._errors = 0
        self._session_start = time.time()
        self._stats: Dict[str, float] = {}
        self._last_frame: Dict[str, Any] = {}
        self._uploaded: Dict[str, int] = {}

        # asynchronous loading ----------------------------------------------
        self._async_lock = threading.Lock()
        self._async: Optional[Dict[str, Any]] = None

        # renderer warm-up ---------------------------------------------------
        # ``_render_lock`` guards building the renderer, so a worker thread can do
        # it while the UI thread is drawing (see :meth:`start_renderer_warmup`).
        # ``_warmup_lock`` guards only the report, which the pump reads on tick.
        self._render_lock = threading.Lock()
        self._warmup_lock = threading.Lock()
        self._warmup: Optional[Dict[str, Any]] = None
        #: Set by :meth:`dispose` under ``_render_lock``: a warm-up that has not
        #: built anything yet must not build a renderer into a closed session.
        self._renderer_closed: bool = False

    # -- collaborator resolution ------------------------------------------------

    def _probe_renderer(self) -> str:
        module = _optional("renderer")
        if module is None:
            return "none"
        if _optional("device") is None:
            return "no device"
        return "wgpu"

    def _resource_loader(self):
        """Return (class, backend name). The fallback reader is opt in only."""
        module = _optional("resource")
        if module is not None:
            return module.AtreeResource, "core"
        if self.allow_fallback_reader:
            fallback = importlib.import_module(_FALBACK_MODULE)
            return fallback.FallbackResource, _FALBACK_MODULE
        raise CommandError(
            "no resource reader: atreeviewer.core.resource.AtreeResource is missing "
            "and the bundled fallback reader is only used with --fallback-reader"
        )

    def _camera_module(self):
        module = _optional("camera")
        if module is not None:
            return module, "atreeviewer.core.camera"
        if self.allow_fallback_reader:
            fallback = importlib.import_module(_FALBACK_MODULE)
            return fallback, _FALBACK_MODULE
        raise CommandError(
            "no camera: atreeviewer.core.camera.OrbitCamera is missing "
            "and the bundled fallback camera is only used with --fallback-reader"
        )

    def reader_backend(self) -> str:
        """Which reader this session resolves to (contract 9.4).

        Before a load this is the reader the default path picks, so ``ping`` can
        prove that ``atreeviewer.core.resource`` is really in use. Once a resource
        exists the answer is the reader that produced it. The bundled fallback is
        only reported when ``--fallback-reader`` was given and the core reader is
        missing.
        """
        if self.resource is not None:
            return self.resource_backend
        if _optional("resource") is not None:
            return "core"
        if self.allow_fallback_reader:
            return _FALBACK_MODULE
        return "none"

    def backends(self) -> Dict[str, str]:
        channels_module = _optional("channels")
        return {
            "resource": self.resource_backend,
            "camera": self.camera_backend,
            "renderer": self.renderer_backend,
            "channels": "atreeviewer.render.channels" if channels_module is not None else "internal",
            "materials": "core" if _optional("materials") is not None else "internal",
            "python": ".".join(str(v) for v in sys.version_info[:3]),
        }

    #: contract section 9.6: the UI reads the same facade the CLI drives.
    @property
    def loaded_path(self) -> Optional[str]:
        return self.path

    # -- listener plumbing for the GUI ----------------------------------------

    def add_listener(self, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def add_selection_listener(self, callback: Callable[[List[int]], None]) -> None:
        if callback not in self._selection_listeners:
            self._selection_listeners.append(callback)

    def notify(self, event: str, payload: Optional[Dict[str, Any]] = None) -> None:
        data = {} if payload is None else payload
        for listener in list(self._listeners):
            try:
                listener(event, data)
            except Exception as exc:  # a broken listener must not break a command
                self._counters["listener_errors"] = self._counters.get("listener_errors", 0) + 1
                self.last_error = "listener raised %s: %s" % (type(exc).__name__, exc)
        if event == "selection":
            nodes = [int(node) for node in data.get("selected", [])]
            for listener in list(self._selection_listeners):
                try:
                    listener(nodes)
                except Exception as exc:
                    self._counters["listener_errors"] = self._counters.get("listener_errors", 0) + 1
                    self.last_error = "listener raised %s: %s" % (type(exc).__name__, exc)

    # -- asset ------------------------------------------------------------------

    def load(self, path: str) -> Dict[str, Any]:
        if not path:
            raise CommandError("load needs a path")
        loader, backend = self._resource_loader()
        self.resource_backend = backend
        started = time.perf_counter()
        try:
            resource = loader.load(path)
        except Exception as exc:
            # Reported by raising: :meth:`execute` owns the error counter, so bumping it here
            # as well made one failed load cost two errors.
            raise CommandError("%s: %s" % (type(exc).__name__, self._one_line(exc)))
        elapsed = (time.perf_counter() - started) * 1000.0
        return self._adopt(resource, path, elapsed)

    @staticmethod
    def _one_line_text(text: Any) -> str:
        """``_one_line`` for a sentence instead of an exception.

        ``_one_line`` answers an empty message with the class name, which is the right
        fallback for a bare ``raise`` and the wrong one for a reported reason: a session
        with nothing to say about ARP would otherwise read ``gaps: ["str"]``.
        """
        return " ".join(str(text).split())

    @staticmethod
    def _one_line(exc: BaseException) -> str:
        text = str(exc).strip().replace("\r", " ").replace("\n", " ")
        return text if text else type(exc).__name__

    def load_async(self, path: str) -> Dict[str, Any]:
        """Start a background load; readiness is reported by info and wait."""
        if not path:
            raise CommandError("load_async needs a path")
        with self._async_lock:
            if self._async is not None and self._async["thread"].is_alive():
                raise CommandError(
                    "an async load of %s is still running, run 'wait' first"
                    % str(self._async["path"]).replace("\\", "/")
                )
            loader, backend = self._resource_loader()
            record: Dict[str, Any] = {
                "path": path,
                "state": "running",
                "resource": None,
                "error": "",
                "backend": backend,
                "started": time.perf_counter(),
            }
            thread = threading.Thread(
                target=self._load_worker, args=(loader, path, record), name="atreeviewer-load", daemon=True
            )
            record["thread"] = thread
            self._async = record
            self.resource_backend = backend
        thread.start()
        return {
            "pending": True,
            "path": os.path.abspath(str(path)).replace("\\", "/"),
            "backend": backend,
            "state": "running",
            "thread": thread.name,
        }

    def _load_worker(self, loader: Any, path: str, record: Dict[str, Any]) -> None:
        try:
            resource = loader.load(path)
        except Exception as exc:  # the session must survive a failed background load
            record["error"] = "%s: %s" % (type(exc).__name__, self._one_line(exc))
            record["state"] = "failed"
            return
        if resource is None:
            # A loader that hands back nothing is a failure it never named, so the reason is
            # written here instead of leaving wait with "async load failed: " and no cause.
            record["error"] = "the %s loader returned no resource" % record.get("backend", "resource")
            record["state"] = "failed"
            return
        record["resource"] = resource
        record["state"] = "ready"

    def _poll_async(self) -> None:
        """Adopt a finished background load so info and the next command see it.

        Adoption is the whole point of the exercise. The decode runs on its own thread, and
        while the installed resource stayed ``None`` every data verb answered ``no asset
        loaded`` for a session that already held a parsed asset -- the documented workflow in
        section 6 ("readiness is reported by info and wait") was unreachable without calling
        ``wait``, because ``wait`` was the only door that installed the resource. The reply
        ``_adopt`` builds is kept on the record so a later ``wait`` still answers with the
        load numbers rather than with an empty idle reply.

        ``_adopt`` runs outside ``_async_lock``: it builds the material table and refits the
        camera, and both come back through ``require_resource``, which polls here. The
        ``adopting`` state is what keeps that re-entry, or a second thread, out of a second
        adoption of the same resource.
        """
        harvest: Optional[Tuple[Dict[str, Any], Any, str, float]] = None
        with self._async_lock:
            record = self._async
            if record is not None and record["state"] == "running":
                if record["thread"].is_alive():
                    return
                record["elapsed_ms"] = round((time.perf_counter() - record["started"]) * 1000.0, 3)
                if record.get("resource") is not None:
                    record["state"] = "ready"
                else:
                    record["state"] = "failed"
                    if not record.get("error"):
                        record["error"] = "the load thread stopped without a result"
            if record is not None and record["state"] == "ready":
                harvest = (record, record["resource"], record["path"], float(record.get("elapsed_ms", 0.0)))
                record["resource"] = None
                record["state"] = "adopting"
        if harvest is None:
            return
        record, resource, path, elapsed = harvest
        try:
            data = self._adopt(resource, path, elapsed)
        except Exception as exc:
            with self._async_lock:
                record["state"] = "failed"
                record["error"] = self._one_line(exc)
            return
        with self._async_lock:
            record["reply"] = data
            record["state"] = "adopted"
            if self._async is record:
                self._async = None

    def wait(self, timeout_s: Optional[float] = None) -> Dict[str, Any]:
        limit = DEFAULT_WAIT_S if timeout_s is None else float(timeout_s)
        if limit <= 0.0:
            raise CommandError("wait timeout must be a positive number of seconds")
        with self._async_lock:
            record = self._async
        if record is None:
            return {"pending": False, "ready": self.resource is not None, "waited_ms": 0.0, "state": "idle"}
        started = time.perf_counter()
        deadline = started + limit
        while record["thread"].is_alive() and time.perf_counter() < deadline:
            time.sleep(0.002)
        self._poll_async()
        waited = round((time.perf_counter() - started) * 1000.0, 3)
        with self._async_lock:
            state = str(record.get("state", "running"))
            error = str(record.get("error", ""))
            reply = record.get("reply")
        if state == "running":
            raise CommandError("the async load of %s is still running after %.3f s" % (record["path"].replace("\\", "/"), limit))
        if state == "failed":
            with self._async_lock:
                if self._async is record:
                    self._async = None
            raise CommandError("async load failed: %s" % (error or "the load thread stopped without a result"))
        data = dict(reply or {})
        # A load adopted by an earlier command still answers with its own numbers here, which
        # is why the reply is rebuilt from the stored record instead of re-adopting.
        data.setdefault("path", str(record["path"]).replace("\\", "/"))
        data["pending"] = False
        data["waited_ms"] = waited
        data["state"] = "ready"
        return data

    def _adopt(self, resource: Any, path: str, elapsed_ms: float) -> Dict[str, Any]:
        """Install a freshly parsed resource and rebuild every derived state.

        The material table is built first: if it cannot be built the load has to fail
        before anything is installed, otherwise the controller would keep a half adopted
        resource whose frames render without materials while the command answered ok.
        """
        table = self._build_material_table(resource)
        self.resource = resource
        self.path = os.path.abspath(str(path))
        self._loads += 1
        self._stats["last_load_ms"] = round(float(elapsed_ms), 3)
        self.selection.clear()
        self._drawn = set()
        # A representation row number means something inside one resource, so a choice carried
        #: to the next asset would be an answer about a node that never asked it.
        self._picks = {}
        # Both frame memos name the outgoing asset's geometry objects and the renderer
        # whose cache holds its buffers, so a new asset drops them instead of waiting for
        # their identity keys to disagree.  This is also what stops ``dispose`` from
        # pinning a device the session has already handed back.
        self._render_items_cache = None
        self._draw_push_cache = None
        self._materials = table
        #: Row -> .T3D path, so the editor can say which file a row came from.  The
        #: material table itself holds no provenance: dev1's MaterialParams stores the
        #: values a .T3D carried, not where they came from.
        self._material_sources: Dict[int, str] = {}
        self._reset_camera(resource)
        available = self.available_channels()
        if self._channel not in available:
            self._channel = available[0] if available else self._default_channel()
        self._reset_tabs()
        self._last_frame = {}
        self._uploaded = {}
        summary = self.summary()
        self.notify("loaded", {"path": self.path.replace("\\", "/"), "summary": summary})
        counts = summary.get("counts") if isinstance(summary.get("counts"), dict) else {}
        return {
            "path": self.path.replace("\\", "/"),
            "backend": self.resource_backend,
            "load_ms": round(float(elapsed_ms), 3),
            "nodes": summary.get("nodes"),
            "representations": summary.get("representations"),
            "voxel_representations": summary.get("voxel_representations"),
            "mesh_representations": summary.get("mesh_representations"),
            "leaf_nodes": summary.get("leaf_nodes"),
            "instances": counts.get("instances", summary.get("instances")),
            "materials": summary.get("material_names", []),
            "format_version": summary.get("format_version"),
            "container_version": summary.get("container_version"),
            "compressed": summary.get("compressed"),
            "num_tex_coords": summary.get("num_tex_coords"),
            "has_tangents": summary.get("has_tangents"),
            "has_vertex_colors": summary.get("has_vertex_colors"),
            "channels": available,
        }

    def _build_material_table(self, resource: Any) -> Any:
        """Use dev1's MaterialTable so the renderer and the UI share one truth.

        A table that cannot be built is an error, not a degradation.  Falling back to
        ``None`` here leaves every representation at ``material_index`` -1 in the render layer,
        which draws a constant colour while ``load`` still answers ok: the user has no way
        to see that the material data was never used.  This is deliberately different from
        a texture file that is missing on disk, which contract section 5 keeps as a silent
        degradation to a constant colour - there the table itself built fine.
        """
        module = _optional("materials")
        names = [str(name) for name in _as_list(getattr(resource, "material_names", []))]
        if module is None:
            raise CommandError(
                "atreeviewer.core.materials is not available, so the %d material names of this "
                "resource cannot be built into a table" % len(names)
            )
        try:
            if hasattr(module.MaterialTable, "from_resource"):
                table = module.MaterialTable.from_resource(resource)
                if list(table.names) == names or not names:
                    return table
                # The resource carries its own name list, so rebuild from it rather than
                # argue with the derived table. Still inside the try: a rebuild that throws
                # is the failure this method has to report.
            return module.MaterialTable(names)
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(
                "building the material table failed (%s: %s), so materials cannot be used; "
                "the resource names %s"
                % (type(exc).__name__, self._one_line(exc), ", ".join(names) or "none")
            )

    def _reset_tabs(self) -> None:
        self.tabs = []
        self._next_tab = 0
        for kind, title in (("hierarchy", "hierarchy"), ("viewport", "viewport"), ("material", "materials")):
            self.tabs.append({"index": self._next_tab, "kind": kind, "title": title, "visible": True})
            self._next_tab += 1

    def _running_load(self) -> Optional[Dict[str, Any]]:
        """The background decode still in flight, or None. One poll, one message source."""
        self._poll_async()
        with self._async_lock:
            record = self._async
        if record is not None and record["state"] == "running":
            return record
        return None

    @staticmethod
    def _running_load_message(record: Dict[str, Any]) -> str:
        return "the async load of %s is still running, run 'wait' first" % str(record["path"]).replace("\\", "/")

    def require_resource(self) -> Any:
        record = self._running_load()
        if self.resource is None:
            if record is not None:
                raise CommandError(self._running_load_message(record))
            raise CommandError("no asset loaded, run 'load <path>' first")
        return self.resource

    def require_frame_session(self) -> None:
        """Guard for the frame verbs: an empty session draws, a running decode does not.

        Requirement 1 together with 4.3 says the window the user first sees is 1280x800 and
        its background is the sky-to-ground gradient, and contract 10.20 makes that gradient
        a *rendered* frame with an empty draw list rather than a widget background. So a
        frame request must not ask for a resource: ``render_items`` already answers ``[]``
        for an empty session, and dev2 proved the renderer paints the gradient behind an
        empty list (``EmptyViewportFrameTest.test_the_frame_after_the_last_geometry_is_pure_gradient``).

        Two refusals survive, both one line rather than a traceback: a background decode
        that has not finished and has nothing to show yet (the frame would be neither the
        empty scene nor a loaded one), and a machine that cannot give up a wgpu device,
        which :meth:`_create_renderer` reports through
        ``atreeviewer.render.device.get_device`` - the single availability entry point
        (contract 10.17). The device is created lazily on this first frame request, never
        when the REPL starts or a window opens. A session that already holds an asset keeps
        drawing it while a second file decodes, exactly as before.
        """
        record = self._running_load()
        if record is not None and self.resource is None:
            raise CommandError(self._running_load_message(record))

    def _check_node(self, resource: Any, node: int) -> int:
        total = self.node_count()
        index = int(node)
        if not 0 <= index < total:
            raise CommandError("node %d is out of range, the asset has %d nodes" % (index, total))
        return index

    def node_count(self) -> int:
        resource = self.require_resource()
        counter = getattr(resource, "node_count", None)
        if callable(counter):
            return int(counter())
        nodes = getattr(resource, "nodes", None)
        if nodes is not None:
            return int(len(nodes))
        summary = getattr(resource, "summary", None)
        if callable(summary):
            try:
                return int(summary().get("nodes", 0))
            except Exception:
                pass
        raise CommandError("the resource exposes neither node_count() nor nodes")

    def summary(self) -> Dict[str, Any]:
        resource = self.require_resource()
        data: Dict[str, Any] = {}
        own = getattr(resource, "summary", None)
        if callable(own):
            try:
                data = dict(own())
            except Exception as exc:  # a half finished reader must not hide the facts
                self.last_error = "resource.summary(): %s" % self._one_line(exc)
                data = {}
        derived = self._derive_summary(resource)
        for key, value in derived.items():
            if data.get(key) in (None, "", (), [], {}):
                data[key] = value
        if "material_names" not in data and "materials" in data:
            data["material_names"] = list(data["materials"])
        data["backend"] = self.resource_backend
        if self.path:
            data["path"] = self.path.replace("\\", "/")
        return data

    def _derive_summary(self, resource: Any) -> Dict[str, Any]:
        """Header and hierarchy facts rebuilt from the contract section 3 names."""

        out: Dict[str, Any] = {}

        def put(key: str, getter: Any) -> None:
            try:
                value = getter()
            except Exception:
                return
            if value is not None:
                out[key] = value

        for key in (
            "container_version",
            "format_version",
            # NAMING B15: no builder version.  The header has no such field, so the CLI does
            # not ask for one and does not carry a key that can only ever be null.
            "flags",
            "compressed",
            "payload_size",
            "num_materials",
            "num_tex_coords",
            "normal_bits",
            "uv_bits",
            "has_tangents",
            "has_vertex_colors",
            "voxel_materials_mask",
        ):
            put(key, lambda key=key: getattr(resource, key, None))
        if "compressed" not in out and out.get("flags") is not None:
            out["compressed"] = bool(int(out["flags"]) & 1)
        put("material_names", lambda: [str(v) for v in _as_list(resource.material_names)])
        put("bounds_min", lambda: [float(v) for v in resource.bounds_min])
        put("bounds_max", lambda: [float(v) for v in resource.bounds_max])
        put("lod_sphere", lambda: [float(v) for v in resource.lod_sphere])
        put("nodes", lambda: int(resource.node_count()))
        # NAMING B13: the summary counts the representation table three ways.  dev1 owns the
        # table (``representation_count``, ``is_voxel_representation`` and the row reader
        # ``representation``), and the CLI reads only those: there is no attribute name a reader
        # is required to publish for the whole table, so a per row read is the one door
        # that cannot be a second opinion about the layout.
        rep_total = None
        try:
            rep_total = int(resource.representation_count())
        except Exception:  # pragma: no cover - a resource with no representation table
            rep_total = None
        instances = getattr(resource, "instances", None)
        if instances is not None:
            try:
                out["instances"] = int(len(instances))
            except Exception:  # pragma: no cover - exotic instance table
                pass
        if rep_total is not None:
            voxel = 0
            voxels = 0
            triangles = 0
            summed = False
            for index in range(rep_total):
                try:
                    is_voxel = bool(resource.is_voxel_representation(index))
                except Exception:  # pragma: no cover - exotic representation table
                    is_voxel = False
                if is_voxel:
                    voxel += 1
                # ``voxels`` and ``triangles`` are the volumes the VRAM and decode cases scale
                # with, so they are worth one row read each.  They are published only once some
                # row answered, because a zero from a table that never replied reads as an empty
                # asset rather than an unreadable one.
                try:
                    row = resource.representation(index)
                    if is_voxel:
                        voxels += int(row["num_voxels"])
                    else:
                        triangles += int(row["num_tris"])
                    summed = True
                except Exception:  # pragma: no cover - exotic representation table
                    continue
            out["representations"] = rep_total
            out["voxel_representations"] = voxel
            out["mesh_representations"] = rep_total - voxel
            if summed:
                out["voxels"] = voxels
                out["triangles"] = triangles
        # NAMING B14 and 3.3: the retired inventory is deleted, not re-expressed.  The format has
        # no such column, so the question it once answered -- how many distinct source surfaces
        # does this asset instance -- is already ``mesh_representations``.  Where a caller needs the
        # nodes that reference one row, the answer is ``representation_nodes``, published under a
        # plural node name, and never as a set of ids under a retired one.
        bricks = getattr(resource, "bricks", None)
        if bricks is not None:
            try:
                out["bricks"] = int(len(bricks))
            except Exception:  # pragma: no cover
                pass
        if "material_names" in out:
            out["materials"] = list(out["material_names"])
        try:
            total_nodes = int(out.get("nodes", 0))
            leaf = int(sum(1 for index in range(total_nodes) if resource.is_leaf(index)))
            out["leaf_nodes"] = leaf
            out["internal_nodes"] = total_nodes - leaf
        except Exception:  # pragma: no cover - a resource without a hierarchy
            pass
        counts = getattr(resource, "counts", None)
        merged: Dict[str, Any] = dict(counts) if isinstance(counts, dict) else {}
        # NAMING B05/B13: the counts table the reply carries speaks the viewer word whatever the
        # reader's own table is called.  The reader wins a key it states -- it owns the number --
        # and the CLI only fills what is missing, so ``representations`` and
        # ``voxel_representation_indices`` are present for a script even while the layer under it
        # still names them otherwise.  ``voxel_representation_indices`` is NAMING A44, the renamed
        # attribute this reads.  ``info``'s ``arrays`` rows name the same sections straight out of
        # the container's ``ARRAY_NAMES``, so those two spellings only agree once A01/A02 land in
        # ``core/container.py``.
        for key in ("instances", "nodes", "representations"):
            if merged.get(key) is None and key in out:
                merged[key] = int(out[key])
        for key, attribute in (("bricks", "bricks"), ("voxel_representation_indices", "voxel_representation_indices")):
            try:
                length = int(len(getattr(resource, attribute)))
            except Exception:
                continue
            if merged.get(key) is None:
                merged[key] = length
        if merged:
            out["counts"] = merged
        spans = self._array_table(resource)
        if spans:
            out["arrays"] = spans
        return out

    @staticmethod
    def _array_table(resource: Any) -> List[Dict[str, Any]]:
        """The section 3 array table, rebuilt from the header spans.

        ``AtreeResource.summary()`` owns this list, but a resource that cannot
        finish its own summary still has a decoded header, so ``info`` keeps the
        byte layout instead of dropping a field the GUI and the docs promise.
        """
        header = getattr(resource, "header", None)
        rows: List[Dict[str, Any]] = []
        for span in _as_list(getattr(header, "spans", None)):
            to_dict = getattr(span, "to_dict", None)
            if callable(to_dict):
                try:
                    raw = dict(to_dict())
                except Exception:  # pragma: no cover - a broken span is worse than none
                    return []
            else:
                raw = {
                    key: getattr(span, key, None)
                    for key in ("index", "name", "count", "element_size", "byte_offset", "byte_size")
                }
            try:
                rows.append(
                    {
                        "index": int(raw["index"]),
                        "name": str(raw["name"]),
                        "count": int(raw["count"]),
                        "element_size": int(raw["element_size"]),
                        "byte_offset": int(raw["byte_offset"]),
                        "byte_size": int(raw["byte_size"]),
                    }
                )
            except (KeyError, TypeError, ValueError):
                return []
        return rows

    # -- nodes and representations ----------------------------------------------

    def node_ids(self) -> List[int]:
        """Facade method: every node index, root first."""
        return list(range(self.node_count()))

    def bounds(self) -> Optional[Tuple[List[float], List[float]]]:
        """Facade method: the ((min), (max)) pair the viewport fits itself to."""
        if self.resource is None:
            return None
        try:
            return (
                [float(v) for v in self.resource.bounds_min],
                [float(v) for v in self.resource.bounds_max],
            )
        except Exception:
            derived = self._derive_summary(self.resource)
            if "bounds_min" in derived and "bounds_max" in derived:
                return (derived["bounds_min"], derived["bounds_max"])
        return None

    def _node_voxel_representations(self, resource: Any, row: Any, node: int) -> List[int]:
        """The node's own voxel rows, from the reader's door or from the span it stores.

        NAMING 3.1 puts ``node_voxel_representations`` on the reader and that answer is what this
        replies with.  A reader that has not published it yet still keeps the span in the node
        table, and the span is the whole of the answer -- ``voxel_index_offset`` for
        ``voxel_index_count`` rows, in stored order -- so reading those two columns states the
        same fact instead of adding a second opinion.  Nothing here reaches for a retired
        spelling: the fallback is the stored column pair, not the old member name.
        """
        getter = getattr(resource, "node_voxel_representations", None)
        if callable(getter):
            return [int(v) for v in _as_list(getter(int(node)))]
        start = _row_int(row, "voxel_index_offset")
        count = _row_int(row, "voxel_index_count")
        if start is None or count is None or count <= 0:
            return []
        return list(range(int(start), int(start) + int(count)))

    def node_row(self, node: int) -> Dict[str, Any]:
        resource = self.require_resource()
        self._check_node(resource, node)
        row = resource.nodes[int(node)]
        children = [int(child) for child in _as_list(resource.node_children(int(node)))]
        instance = resource.node_instance(int(node))
        mesh = (
            resource.node_mesh_representation(int(node))
            if callable(getattr(resource, "node_mesh_representation", None))
            else _row_int(row, "mesh_representation_index")
        )
        reps = self.representations(int(node))
        return {
            "node": int(node),
            "leaf": bool(resource.is_leaf(int(node))),
            "children": children,
            "child0": int(row["child0"]),
            "child1": int(row["child1"]),
            "instance": instance,
            "mesh_representation": mesh,
            "voxel_representations": self._node_voxel_representations(resource, row, int(node)),
            "mip_level": int(row["mip_level"]),
            "lod_error": float(row["lod_error"]),
            "parent_lod_error": float(row["parent_lod_error"]),
            "bounds": [[float(v) for v in row["bounds_min"]], [float(v) for v in row["bounds_max"]]],
            "lod_sphere": [float(v) for v in row["lod_sphere"]],
            # The outliner's fallback bundle sweep reads representation_count and falls back
            # to len(representations), so this key is a list of rows, never a count.
            "representations": reps,
            "representation_count": len(reps),
            "chosen": self._picked_representation(int(node)),
            # Ruling 10.42: the row's toggle reads this, and ``nodes`` carries it so a script
            # sees the draw set directly instead of re-deriving it from a deny list.
            "drawn": self.is_drawn(int(node)),
        }

    def node_info(self, node: int) -> Dict[str, Any]:
        """Facade method: the row the hierarchy sweep builds an outliner line from."""
        return self.node_row(node)

    def nodes(self, limit: Optional[int] = None) -> Dict[str, Any]:
        resource = self.require_resource()
        total = self.node_count()
        cap = total if limit is None else max(0, min(int(limit), total))
        items = [self.node_row(node) for node in range(cap)]
        return {"count": total, "shown": cap, "limit": limit, "items": items}

    def representations(self, node: int) -> List[Dict[str, Any]]:
        """One node's representations, in the order the container stores them (ruling C).

        That order is voxel levels from LOD0 (the finest) upward and then the mesh row, so the
        list is not monotonic in detail and the last row is not "the finest" in general.  Which
        row is the default is therefore asked of :meth:`default_representation`, never read off
        an end of this list.  Each row states the two channels it can be addressed by: ``index``
        is its place in this list, which is what a bare ``pick <number>`` resolves first, and
        ``representation_index`` is its id in the representation table, which is what
        :func:`_explicit_reference` and the outline menu route on.
        """
        resource = self.require_resource()
        self._check_node(resource, node)
        reps = list(resource.representations(int(node)))
        default = self.default_representation(int(node))
        default_rep_index = None if default is None else int(default["representation_index"])
        chosen = self._picked_representation(int(node))
        out: List[Dict[str, Any]] = []
        for index, rep in enumerate(reps):
            item = self._representation_row(int(node), rep)
            rep_index = int(item["representation_index"])
            item["index"] = index
            # Three answers, in this order: the user's pick, then the default the reader
            # derives from the stored values, then nothing.  The last case is deliberate --
            # with neither a pick nor a default, no row of this list is selected, because
            # falling back to an end of the list would claim a level the asset never named.
            wanted = chosen if chosen is not None else default_rep_index
            item["selected"] = wanted is not None and rep_index == int(wanted)
            item["default"] = default_rep_index is not None and rep_index == default_rep_index
            out.append(item)
        return out

    def _representation_lod_error(self, index: int) -> Optional[float]:
        if self.resource is None or index is None or index < 0:
            return None
        try:
            return float(self.resource.representation(int(index))["lod_error"])
        except Exception:
            return None

    def _representation_row(self, node: int, rep: Any) -> Dict[str, Any]:
        """One representation as the dict the CLI and UI boundaries agree on (10.1).

        Every value is read by attribute name, never by unpacking or subscripting,
        so dev1's frozen ``RepresentationId`` stays a core internal: the keys and
        their order match ``representations`` entries exactly.
        """
        # Contract 10.1 freezes ``representation_index`` as a key every row carries, so a row
        # that does not state one is not a row with a missing field: it is a row this session
        # cannot address. Turning it into ``-1`` here was what let the absent marker travel
        # onwards -- into a pick, into ``render_items``, and into a structured array, where ``-1``
        # is the last table entry. Refusing it at the door keeps the reply shape intact and makes
        # the failure name the node and the row that caused it.
        stated_index = _rep_attr(rep, "representation_index")
        if stated_index is None:
            raise CommandError(
                "node %d handed back a representation that states no representation_index: %r"
                % (int(node), rep)
            )
        rep_index = _checked_representation_index(
            stated_index, "node %d's representation list" % int(node), node, self.resource
        )
        kind = str(_rep_attr(rep, "kind") or "")
        label = _rep_attr(rep, "label")
        owner = _rep_attr(rep, "node")
        lod_error = self._representation_lod_error(rep_index)
        if lod_error is None:
            reported = _rep_attr(rep, "lod_error")
            lod_error = float(reported) if isinstance(reported, (int, float)) and not isinstance(reported, bool) else None
        is_voxel = _rep_attr(rep, "is_voxel")
        return {
            "node": int(owner) if owner is not None else int(node),
            "representation_index": rep_index,
            "kind": kind,
            "label": str(label) if label else "node %s %s representation %s" % (node, kind, rep_index),
            "lod_error": lod_error,
            "is_voxel": bool(is_voxel) if isinstance(is_voxel, bool) else kind == "voxel",
            "space": self._representation_space(rep_index),
        }

    def default_representation(self, node: int) -> Optional[Dict[str, Any]]:
        """The representation drawn for ``node`` when the user chose nothing.

        Contract section 9.5 freezes the rule and section 10.1 the shape: dev1 owns
        the heuristic (coarsest voxel level for a branch, the mesh for a leaf that
        has one, else the finest voxel level) and this boundary answers with a dict
        carrying ``node, representation_index, kind, label, lod_error, is_voxel, space``.
        The local fallback below only runs while ``AtreeResource.default_representation``
        is missing, and its result goes through the same row builder, so neither the
        UI nor the CLI can see a dataclass.
        """
        resource = self.require_resource()
        index = self._check_node(resource, node)
        own = getattr(resource, "default_representation", None)
        if callable(own):
            try:
                rep = own(index)
            except CommandError:
                raise
            except Exception as exc:
                raise CommandError(
                    "AtreeResource.default_representation refused node %d: %s: %s"
                    % (index, type(exc).__name__, self._one_line(exc))
                )
            if rep is None or _rep_attr(rep, "representation_index") is None:
                return None
            return self._representation_row(index, rep)
        reps = list(resource.representations(index))
        if not reps:
            return None
        # Degraded copy of dev1's rule, reached only when the resource has no
        # default_representation.  It mirrors atreeviewer/core/resource.py in the *rule* and
        # takes the two endpoints from dev1's helpers: a branch takes the coarsest voxel level,
        # a leaf that owns a mesh takes that mesh, anything else takes its finest voxel level.
        # Which row is coarsest or finest is an answer about ``lod_error`` values, never a place
        # in the list, because the file stores voxel levels fine to coarse and appends the mesh
        # after them (docs/CONTRACT.md 10.79), and because equal errors on adjacent levels are
        # what the tie-break of 10.80 exists for -- common on the retired bake, absent from the
        # shipped tiers, both readings recorded there.
        # tests/test_static_rules.py compares this branch against the owner's answer node by
        # node, so the copy cannot drift into a second opinion.
        if not bool(resource.is_leaf(index)):
            picked = _coarsest_voxel(reps, index)
        else:
            picked = next((rep for rep in reps if str(_rep_attr(rep, "kind")) == "mesh"), None)
            if picked is None:
                picked = _finest_voxel(reps, index)
        if picked is None:
            return None
        return self._representation_row(index, picked)

    def _match_representation(self, node: int, ref: Any) -> Dict[str, Any]:
        """Resolve a representation reference against one node's list and nothing else.

        Read-only: it records no pick, touches no selection and notifies no listener, so
        a report can use it.  The matching order is the one the CLI grammar promises:
        exact label, then a kind that names one row, then a list index, then a representation
        index.

        ``ref`` None is the node's default representation, which is what section 6 and
        :data:`atreeviewer.cli.protocol` promise for a bare ``pick``.  The stored choice is
        deliberately not consulted here (ruling 10.77): it is what ``pick <label>`` writes,
        not what ``pick`` repeats, and reading it first made the bare verb unable to get back.

        The two reference channels are kept apart, which is what makes the outline menu able to
        address a row of a ladder whose ids are not its slots: :func:`_explicit_reference` reads
        an id or a slot only when the caller named the channel, and a bare number keeps the
        documented meaning of ``protocol`` -- a slot first, an id when no slot reaches it.
        """
        self.require_resource()
        reps = self.representations(node)
        if not reps:
            raise CommandError("node %d has no representation" % int(node))
        explicit = _explicit_reference(ref, reps, int(node), self.resource)
        if explicit is not None:
            return explicit
        if ref is None:
            # ``representations`` already marked which row is this node's default, and that row
            # is the answer -- the alternative of taking an end of the list is exactly what
            # ruling D forbids, because the stored order runs fine to coarse with the mesh last.
            for rep in reps:
                if rep.get("default"):
                    return rep
            fallback = _finest_voxel(reps, int(node))
            if fallback is not None:
                return fallback
        text = str(ref).strip()
        match: Optional[Dict[str, Any]] = None
        for rep in reps:
            if text and str(rep.get("label", "")) == text:
                match = rep
                break
        if match is None and text in protocol.KINDS:
            by_kind = [rep for rep in reps if rep.get("kind") == text]
            if len(by_kind) == 1:
                match = by_kind[0]
            elif by_kind:
                raise CommandError(
                    "'%s' matches %d representations of node %d, pick one by index: %s"
                    % (text, len(by_kind), int(node), " ".join(str(rep["index"]) for rep in by_kind))
                )
        if match is None:
            try:
                number = int(text, 0)
            except ValueError:
                raise CommandError("unknown representation '%s' for node %d" % (text, int(node)))
            if 0 <= number < len(reps):
                match = reps[number]
            else:
                for rep in reps:
                    if int(rep.get("representation_index", -1)) == number:
                        match = rep
                        break
        if match is None:
            # Both channels are named in the refusal, because the number a caller typed is
            # usually legal on one of them and the caller has to be able to see which.
            raise CommandError(
                "representation '%s' does not belong to node %d, which has slots 0..%d and "
                "representations %s" % (
                    text, int(node), len(reps) - 1,
                    " ".join(str(int(row.get("representation_index", -1))) for row in reps))
            )
        return match

    def choose(self, node: int, ref: Any) -> Dict[str, Any]:
        """Resolve a representation by list index, representation index or label, and record it.

        ``ref`` may be None, which means the default representation of the node.  A caller that
        means one channel in particular states it -- ``{"representation_index": id}`` (or the row
        :meth:`representations` handed out) and ``rep:<id>`` for the id, ``{"index": slot}`` and
        ``slot:<slot>`` for the list position -- so a ladder whose ids are also legal slots cannot
        be resolved against the wrong row; see :func:`_explicit_reference`.
        """
        match = self._match_representation(int(node), ref)
        return self._apply_choice(int(node), match)

    def _apply_choice(self, node: int, match: Dict[str, Any]) -> Dict[str, Any]:
        # The pick is recorded for the life of the session, so an unusable index has to be
        # refused here rather than downstream: every consumer of ``_picks`` -- ``render_items``,
        # ``describe``, the outline -- assumes a recorded pick is drawable. ``choose`` reached this
        # method only through ``_match_representation``, which reads the boundary rows, so the
        # common failure is a row that states no index at all, and the marker it used to carry
        # was -1.
        rep_index = _checked_representation_index(
            match["representation_index"], "the requested representation", node, self.resource
        )
        previous = self.chosen_representation(node)
        # Ruling 10.70: the choice belongs to the node, not to the act of
        # selecting it, so it is recorded outside Selection -- clicking another
        # row cannot take this node's representation away.
        self._picks[int(node)] = int(rep_index)
        moved = node not in self.selection.nodes()
        if moved:
            self.selection.add(node)
        self.notify("pick", {"node": node, "representation_index": rep_index, "kind": match.get("kind")})
        if moved:
            # Ruling 10.77: a verb that moves the selection publishes it on the channel the
            # selection has, not only on its own name.  ``select_nodes``, ``unselect`` and
            # ``clear_selection`` all announce a settled selection; this one did not, so a
            # listener kept reading the row set from before the pick.
            self.notify("selection", {"selected": self.selection.nodes()})
            self._sync_highlight_selection()
        return {
            "node": node,
            "representation_index": rep_index,
            "kind": str(match.get("kind", "")),
            "label": str(match.get("label", "")),
            "lod_error": match.get("lod_error"),
            "space": self._representation_space(rep_index),
            "changed": previous != rep_index,
            "selected": self.selection.nodes(),
        }

    def _representation_space(self, index: Optional[int]) -> Optional[str]:
        """The space one representation is drawn in, read from its owner (NAMING A50).

        ``None`` means the reader would not say, which :meth:`render_items` treats as an
        unresolved space and refuses -- the geometry is never placed by a guess.
        """
        if self.resource is None or index is None or int(index) < 0:
            return None
        reader = getattr(self.resource, "representation_space", None)
        if not callable(reader):
            # A reader with no space authority at all (a stand-in, an older bundled
            # reader) is not a refusal: :meth:`render_items` then asks the geometry row,
            # and if neither answers the frame fails naming the space it got.
            return None
        try:
            return str(reader(int(index)))
        except Exception as exc:
            # The owner refused to say. Nothing is guessed here -- the space is left
            # unresolved, which makes the frame fail -- but the reason is kept, because
            # without it the only trace of a raising reader is the generic
            # "unknown representation space ''" naming no cause.
            self.last_error = "representation_space: %s" % self._one_line(exc)
            return None

    def selected_nodes(self) -> List[int]:
        return self.selection.nodes()

    def set_selection(self, nodes: Sequence[int], toggle: bool = False) -> List[int]:
        """Facade method: replace (or toggle) the selection, return the order."""
        self.select_nodes(nodes, toggle=toggle)
        return self.selection.nodes()

    def select_nodes(self, nodes: Sequence[int], toggle: bool = False) -> Dict[str, Any]:
        resource = self.require_resource()
        total = self.node_count()
        cleaned: List[int] = []
        for node in nodes:
            index = int(node)
            if not 0 <= index < total:
                raise CommandError("node %d is out of range, the asset has %d nodes" % (index, total))
            if index not in cleaned:
                cleaned.append(index)
        if toggle:
            for index in cleaned:
                if not self.selection.discard(index):
                    self.selection.add(index)
        else:
            if cleaned:
                self.selection.add(cleaned[0], replace=True)
                for index in cleaned[1:]:
                    self.selection.add(index)
            else:
                self.selection.clear()
        selected = self.selection.nodes()
        self.notify("selection", {"selected": selected})
        self._sync_highlight_selection()
        return {"selected": selected, "added": cleaned, "count": len(selected)}

    def clear_selection(self) -> Dict[str, Any]:
        self.selection.clear()
        self.notify("selection", {"selected": []})
        self._sync_highlight_selection()
        return {"selected": []}

    def unselect(self, nodes: Sequence[int]) -> Dict[str, Any]:
        if not nodes:
            return self.clear_selection()
        for node in nodes:
            self.selection.discard(int(node))
        self.notify("selection", {"selected": self.selection.nodes()})
        self._sync_highlight_selection()
        return {"selected": self.selection.nodes()}

    # -- the draw set --------------------------------------------------------------
    #
    # Ruling 10.42 replaces the hidden deny list with an allow list.  The old pair of
    # concepts cost the user the one thing an outliner is for: clicking a row to look at
    # it rewrote what the viewport held, and a click on the empty space below the last row
    # emptied the frame.  Drawing is now an explicit action on the row's toggle, the set
    # starts empty with the asset, and nothing cascades -- a branch draws its own
    # representation and its children keep theirs, which is the only reading under which
    # "the toggle says what is on screen" stays true for every row at the same time.

    def _child_links(self, node: int) -> List[int]:
        resource = self.resource
        try:
            return [int(c) for c in _as_list(resource.node_children(int(node)))]
        except Exception:
            return []

    def subtree_of(self, node: int) -> List[int]:
        """``node`` plus every descendant, ascending.

        dev1's projection answers this with one gather when the reader exposes it; the
        walk through ``node_children`` is the fallback for a reader that does not.
        """
        resource = self.require_resource()
        index = self._check_node(resource, node)
        getter = getattr(resource, "hierarchy_projection", None)
        if callable(getter):
            try:
                projection = getter()
                rows = projection.descendants(int(projection.row_of_node[index]))
                return sorted(int(n) for n in projection.node_at_row[rows])
            except Exception:
                pass
        out = {index}
        stack = [index]
        total = self.node_count()
        while stack and len(out) <= total:
            for child in self._child_links(stack.pop()):
                if child not in out:
                    out.add(child)
                    stack.append(child)
        return sorted(out)

    def is_drawn(self, node: int) -> bool:
        """Whether the user put this node on the frame.  Nothing is drawn until they do."""
        return int(node) in self._drawn

    def drawn_nodes(self) -> List[int]:
        """The draw set, ascending."""
        return sorted(int(n) for n in self._drawn)

    def _root_nodes(self) -> List[int]:
        """Every node with no parent, ascending.

        dev1's projection answers this directly; the sweep of ``node_children`` is the
        fallback for a reader that exposes nothing else, and both give the same list.
        """
        resource = self.resource
        if resource is None:
            return []
        getter = getattr(resource, "hierarchy_projection", None)
        if callable(getter):
            try:
                projection = getter()
                return sorted(int(n) for n in projection.node_at_row[projection.root_rows])
            except Exception:
                pass
        total = self.node_count()
        child: set = set()
        for node in range(total):
            child.update(self._child_links(node))
        return [node for node in range(total) if node not in child]

    def draw_nodes(self, nodes: Sequence[int], subtree: bool = False) -> Dict[str, Any]:
        """Put nodes on the frame.  ``subtree`` is the explicit bulk form of the same ask.

        Nothing cascades in either direction: a branch draws its own representation and
        says nothing about its children, which is the only reading under which a row's
        toggle tells the truth about that row.
        """
        resource = self.require_resource()
        targets: List[int] = []
        for node in nodes:
            index = self._check_node(resource, node)
            targets.extend(self.subtree_of(index) if subtree else [index])
        added = [int(n) for n in sorted(set(targets)) if int(n) not in self._drawn]
        self._drawn.update(int(n) for n in targets)
        return self._draw_reply("draw", added, subtree=bool(subtree))

    def undraw_nodes(self, nodes: Sequence[int], subtree: bool = False,
                     everything: bool = False) -> Dict[str, Any]:
        """Take nodes off the frame.  ``everything`` ignores the node list."""
        self.require_resource()
        if everything:
            removed = self.drawn_nodes()
            self._drawn = set()
            return self._draw_reply("clear", removed, subtree=False)
        targets: List[int] = []
        for node in nodes:
            index = self._check_node(self.resource, node)
            targets.extend(self.subtree_of(index) if subtree else [index])
        removed = [int(n) for n in sorted(set(targets)) if int(n) in self._drawn]
        for node in removed:
            self._drawn.discard(node)
        return self._draw_reply("undraw", removed, subtree=bool(subtree))

    def toggle_drawn(self, nodes: Sequence[int], subtree: bool = False) -> Dict[str, Any]:
        """Flip each node: on where it was off, off where it was on.

        The row toggle asks for a flip rather than for an absolute state so the controller
        stays the only place that knows what is drawn.  A row that painted itself from its
        own last-known value is exactly how the old panel came to disagree with the frame.
        """
        resource = self.require_resource()
        wanted: List[int] = []
        for node in nodes:
            index = self._check_node(resource, node)
            wanted.extend(self.subtree_of(index) if subtree else [index])
        unique = sorted(set(int(n) for n in wanted))
        turned_on = [n for n in unique if n not in self._drawn]
        turned_off = [n for n in unique if n in self._drawn]
        self._drawn.update(turned_on)
        for node in turned_off:
            self._drawn.discard(node)
        return self._draw_reply("toggle", turned_on + turned_off, subtree=bool(subtree))

    def _row_stores_geometry(self, node: int) -> bool:
        """Whether the row this node would draw holds any vertices or voxels at all.

        "Has a chosen row" and "puts something on the frame" would differ only on a row
        that stores neither, which the format permits and no shipped tier does: across A, B, C
        and D every tree closes on a voxel proxy, so on them this gate skips nothing at all.
        """
        chosen = self.chosen_representation(node)
        if chosen is None:
            return False
        record = self.resource.representation(int(chosen))
        return int(record["num_verts"]) > 0 or int(record["num_voxels"]) > 0

    def draw_all(self) -> Dict[str, Any]:
        """Put the whole asset on the frame: every node whose row stores something.

        Format 4 closed a tree with the representation the root itself carried, so naming the
        roots named the asset.  Format 5 closes each tree with a coarse voxel proxy that stores
        no vertices, and it gives every other node a row of its own: measured on the shipped
        bakes, all 296 of tier D's 296 nodes and all 1240 of tier C's store geometry, and the
        root's proxy is among them -- it holds voxels rather than vertices, so it passes.
        Descending from the roots and stopping at the first row that stores anything therefore
        names the 1 root of D's 296 nodes and leaves the rest unpainted, so the nodes are named
        one by one.  A row that stores nothing is skipped because it uploads an empty geometry.

        What the frame can then hold is the device's question, not this verb's: the draw set is
        uncapped on purpose (ruling 10.42), and an upload that does not fit refuses with the
        representation it reached.  Measured on this machine at the shipped 1 GiB cache, tier D's
        naming renders (its 296 nodes share 153 rows, and tests/test_cli_draw_cover.py paints them),
        while tier C's 623 distinct rows refuse after the cache has evicted 894 records and sits at
        1 072 110 336 of its 1 073 741 824 bytes, and tier A's 1187 refuse after 157 evictions at
        1 026 487 440.  The representation a refusal names is not stable across runs -- 0, 15 and 22
        in three reads of tier A -- because the cache reaches the ceiling from whichever end the
        renderer uploads last.  The session keeps answering afterwards: the same tier A process then
        drew 3 storing nodes for coverage 0.04199 and 64 for 0.04427, and refused again at 256, which
        is the recovery 10.35 states and the reason this verb names a set rather than sizing one.
        """
        self.require_resource()
        targets: List[int] = [
            node for node in range(self.node_count()) if self._row_stores_geometry(node)
        ]
        if not targets:
            targets = [int(node) for node in self._root_nodes()]
        return self.draw_nodes(sorted(targets))

    def _draw_reply(self, action: str, changed: List[int], subtree: bool) -> Dict[str, Any]:
        drawn = self.drawn_nodes()
        self.notify(
            "draw",
            {"action": action, "changed": list(changed), "subtree": bool(subtree),
             "drawn": drawn},
        )
        return {
            "action": action,
            "subtree": bool(subtree),
            "changed": list(changed),
            "changed_count": len(changed),
            "drawn": drawn,
            "drawn_count": len(drawn),
            "nodes": self.node_count(),
            "selected": self.selection.nodes(),
        }

    def draw_state(self) -> Dict[str, Any]:
        """The state the row toggles paint from and the status line reads."""
        return {
            "drawn": self.drawn_nodes(),
            "drawn_count": len(self._drawn),
            "nodes": self.node_count() if self.resource is not None else 0,
        }

    def _picked_representation(self, node: int) -> Optional[int]:
        """The representation index the user picked for this node, or None while it has no pick.

        Ruling 10.70: this answer outlives the selection it was made from, so the
        rows the outliner reads stay the rows the user left behind.
        """
        return self._picks.get(int(node))

    def chosen_representation(self, node: int) -> Optional[int]:
        """The one representation index this node will draw, or ``None`` when it resolves to nothing.

        Both answers are read through the boundary row builder, so this never subscripts dev1's
        frozen ``RepresentationId``: :meth:`default_representation` sends every row -- core record,
        fallback mapping, or a dict that came back from an archive -- through
        :meth:`_representation_row`, which reads by attribute name (contract 9.1.1) and hands back
        a ``dict``. Reading the core dataclass here directly would be the ``TypeError`` this door
        was reported for, so the row builder stays the only place a representation changes shape.

        What the door adds is the range check. A pick is stored state that outlives the verb that
        wrote it (ruling 10.70), and a default is a value derived from the file, so either can be
        the absent marker on a session whose reader stated no index. Returning ``-1`` here would
        send it to ``geometry()`` and ``representation_space()``, where a negative index is the
        last row of the table on a bare array; the refusal therefore happens before any of those
        calls and names the node.
        """
        self.require_resource()
        index = self._check_node(self.resource, node)
        pick = self._picked_representation(index)
        if pick is not None:
            return _checked_representation_index(pick, "the recorded pick", index, self.resource)
        default = self.default_representation(index)
        if default is None:
            return None
        return _checked_representation_index(
            default.get("representation_index"), "the default representation", index, self.resource
        )

    def render_items(self) -> List[Dict[str, Any]]:
        """(node, representation_index, geometry, transform) for every node in the draw set.

        Ruling 10.42 moved this off the selection: what is on the frame is its own state,
        so looking at a row cannot empty the viewport and a click below the last row
        cannot either.  A node in the set whose representation the session cannot resolve
        is skipped rather than guessed at, which is why the outline reports the drawn count
        and the item count as two numbers instead of assuming they agree.

        Contract 10.32 puts this on the presented-frame path, so it is memoed.  The pump
        calls it once per frame and rebuilt all 146 rows every time: measured 4.72 ms
        median of nine at 1280x720 on tier D, of which 3.27 ms was
        :meth:`chosen_representation` alone.  The key is the whole set of inputs the body
        reads -- the resource object, the draw set and the recorded picks -- because every
        value it produces is a pure function of those three:
        :meth:`chosen_representation` is ``_picks`` then the resource's default,
        ``resource.geometry`` and :meth:`_representation_space` are indexed by the
        representation, and ``geometry_module.transform_for`` is a function of
        (resource, node, representation).  Selection, channel, mip, voxel granularity and
        camera appear nowhere in the body, so none of them can stale the entry.

        The stored rows are handed back as fresh list and fresh dicts -- the body always
        built new objects, and a caller that sorts or annotates its copy must not reach the
        memo -- while the ``geometry`` and ``transform`` values inside them stay the shared
        objects the geometry cache keys on, which is what lets the renderer's own
        :meth:`ViewerRenderer._draw_signature` gate keep skipping.  The entry also pins the
        resource, so a cached ``id(geometry)`` cannot be read as the address of a dead
        object that CPython handed to somebody else.
        """
        if self.resource is None:
            return []
        key = (
            tuple(sorted(int(node) for node in self._drawn)),
            tuple(sorted((int(node), int(rep)) for node, rep in self._picks.items())),
        )
        cached = self._render_items_cache
        if cached is not None and cached[0] is self.resource and cached[1] == key:
            self._render_item_hits += 1
            return [dict(row) for row in cached[2]]
        items = self._build_render_items()
        self._render_items_cache = (self.resource, key, tuple(items))
        self._render_item_builds += 1
        return [dict(row) for row in items]

    def _build_render_items(self) -> List[Dict[str, Any]]:
        """Uncached body of :meth:`render_items`; see that method for the contract."""
        if self.resource is None:
            return []
        geometry_module = _optional("geometry")
        items: List[Dict[str, Any]] = []
        for node in self.drawn_nodes():
            rep_index = self.chosen_representation(int(node))
            if rep_index is None:
                # No pick and no default is the documented "this row resolves to nothing", so the
                # node is left off the frame and the drawn count reports the difference. A number
                # that cannot address a row is not the same case and does not come here:
                # chosen_representation refuses it.
                continue
            geometry = self.resource.geometry(int(rep_index))
            # The owner's answer about space is the authority; a geometry that carries the same
            # word is the fallback for a reader that will not say.  Either way the value is
            # classified before a transform is chosen: an unrecognised spelling -- including the
            # retired one and the empty string of a row no node references -- raises rather than
            # leaving the identity matrix in the item, which is how a local space representation
            # used to get drawn at the assembly origin and reported as a frame that worked.
            space = self._representation_space(int(rep_index))
            if space is None:
                space = str(getattr(geometry, "space", "") or "")
            needs_node_transform = _space_needs_node_transform(space)
            transform = np.eye(4, dtype=np.float32)
            if geometry_module is not None and hasattr(geometry_module, "transform_for"):
                try:
                    transform = np.asarray(
                        geometry_module.transform_for(self.resource, int(node), int(rep_index)),
                        np.float32,
                    )
                except Exception as exc:
                    # The transform authority refused this pair. Recording it and then building
                    # the matrix by hand was the fail-open half of the frame path: the node's own
                    # instance matrix is exactly what ``transform_for`` declines to apply (an
                    # assembly space proxy would be transformed twice, and an unreadable space has
                    # no rule at all), so substituting it drew the geometry where the refusal said
                    # it must not go, and the frame still reported success. ``last_error`` keeps
                    # the reason for the status line, and the command fails naming node,
                    # representation and cause.
                    self.last_error = "transform_for: %s" % self._one_line(exc)
                    raise CommandError(
                        "the transform authority refused node %d representation %d: %s: %s"
                        % (int(node), int(rep_index), type(exc).__name__, self._one_line(exc))
                    )
            elif needs_node_transform:
                transform = np.asarray(self.resource.node_transform(int(node)), dtype=np.float32)
            items.append(
                {
                    "node": int(node),
                    "representation_index": int(rep_index),
                    "geometry": geometry,
                    "transform": transform,
                    "space": space,
                    "kind": str(getattr(geometry, "kind", "")),
                    "label": str(getattr(geometry, "kind", "")),
                }
            )
        return items

    # -- channels ----------------------------------------------------------------

    def _default_channel(self) -> str:
        """The channel a session starts on, taken from dev2's catalog.

        Contract 9.2 names it and the CLI has the same answer in
        :data:`protocol.DEFAULT_CHANNEL`; the protocol value is the fallback only for
        a session that has no render layer to ask.
        """
        module = _optional("channels")
        name = getattr(module, "DEFAULT_CHANNEL", None) if module is not None else None
        return str(name) if name in protocol.CHANNELS else protocol.DEFAULT_CHANNEL

    def channel_source(self, table: Any = None) -> Any:
        """The object handed to dev2's channel authority (contract 9.2, dev1 finding 1).

        ``render/channels.py`` reaches a material table through the object it is given: it
        looks for ``materials`` / ``material_table`` / ``viewer_materials`` on it, and only
        then can ``map_presence`` say whether a base color or normal map is actually
        assigned.  dev1's ``AtreeResource`` exposes none of those names, so passing the
        resource alone kept ``known`` false forever, so an asset with no textures at all was
        reported exactly like one whose maps were simply not reachable.  The controller owns
        the live table, so it wraps the resource here instead of asking either sibling to
        change:
        every other attribute, including the per representation predicates dev2 reads, is
        forwarded untouched, which keeps the per representation answer dev2 computes correct as
        well.
        """
        if self.resource is None:
            return None
        table = self._materials if table is None else table
        if table is None:
            # No table was built: the asset wide question has to keep dev2's documented
            # degradation, so the bare resource goes through and says "nothing is known".
            return self.resource
        return _ChannelSource(self.resource, table)

    def available_channels(self, representation_index: Optional[int] = None) -> List[str]:
        """Channels the asset can feed, optionally filtered to one representation.

        dev2's ``available_channels(resource, representation_index=None)`` is the authority, so
        a missing tangent stream is reported rather than drawn as a silent black.  The internal
        fallback only answers the asset wide question: when dev2 is absent and a representation
        filter was asked for, ``last_error`` says the filter was dropped instead of guessing
        which attributes one representation carries.
        """
        if self.resource is None:
            return list(protocol.CHANNELS)
        module = _optional("channels")
        if module is not None:
            source = self.channel_source()
            try:
                if representation_index is None:
                    names = module.available_channels(source)
                else:
                    names = module.available_channels(source, int(representation_index))
            except TypeError as exc:
                self.last_error = "available_channels: %s" % self._one_line(exc)
                if representation_index is None:
                    try:
                        names = module.available_channels(source)
                    except Exception as retry:
                        self.last_error = "available_channels: %s" % self._one_line(retry)
                        names = []
                else:
                    # The second argument is dev2's per representation door (section 9.2: a voxel
                    # representation always exposes ``vertex_color``, a mesh one only under the
                    # header flag). A module that refuses it cannot say what *this* row feeds, so
                    # the question falls to the narrowed answer below rather than being answered
                    # with the asset wide list the one argument form reports.
                    names = []
            except Exception as exc:
                self.last_error = "available_channels: %s" % self._one_line(exc)
                names = []
            names = [str(name) for name in names]
            if names:
                return names
        if representation_index is not None:
            # The per representation answer belongs to dev2 (section 9.2: a voxel representation
            # always exposes ``vertex_color``, a mesh one only when the header flag is set). The
            # header flags this fallback reads describe the container, not one row, so a filter
            # built from them would answer "the asset can feed it" where the caller asked "this
            # representation can feed it". Only what every representation can answer is claimed,
            # and the dropped filter is recorded rather than hidden.
            self.last_error = (
                "available_channels: the representation %d filter needs atreeviewer.render.channels"
                % int(representation_index)
            )
            names = list(protocol.UNCONDITIONAL_CHANNELS)
            names.extend(self._material_channels())
            return [name for name in protocol.CHANNELS if name in names]
        flags = self.summary()
        names = list(protocol.UNCONDITIONAL_CHANNELS)
        if flags.get("has_tangents"):
            names.append("vertex_tangent")
        if flags.get("has_vertex_colors"):
            names.append("vertex_color")
        for index in range(int(flags.get("num_tex_coords", 0) or 0)):
            names.append("uv%d" % index)
        names.extend(self._material_channels())
        return [name for name in protocol.CHANNELS if name in names]

    def _material_channels(self) -> List[str]:
        """The evaluated material channels, in catalog order.

        They are listed whether or not a map is bound: contract section 5 degrades a
        missing map to the constant color rather than hiding the channel, and the same
        answer has to come back when dev2's module is absent, or the CLI would promise
        a narrower list than the viewport shows.
        """
        module = _optional("channels")
        names = getattr(module, "MATERIAL_CHANNELS", None) if module is not None else None
        if names:
            return [str(name) for name in names]
        return list(protocol.MATERIAL_CHANNELS)

    def channel_catalog(self) -> List[Dict[str, Any]]:
        """Per channel availability with the reason a channel is missing."""
        module = _optional("channels")
        if module is not None and self.resource is not None and hasattr(module, "describe_channels"):
            try:
                return [dict(row) for row in module.describe_channels(self.channel_source())]
            except Exception as exc:
                self.last_error = "describe_channels: %s" % self._one_line(exc)
        available = self.available_channels()
        return [
            {
                "name": name,
                "available": name in available,
                "reason": "" if name in available else self._channel_reason(name),
            }
            for name in protocol.CHANNELS
        ]

    def set_channel(self, name: str) -> Dict[str, Any]:
        if name not in protocol.CHANNELS:
            raise CommandError("unknown channel '%s', available: %s" % (name, " ".join(self.available_channels())))
        available = self.available_channels()
        if name not in available:
            reason = self._channel_reason(name)
            raise CommandError("channel '%s' is not available: %s (available: %s)" % (name, reason, " ".join(available)))
        state = self._take_render_option("channel", name)
        self._last_frame = {}
        self.notify("channel", {"channel": name})
        return {
            "channel": name,
            "available": available,
            "exclusive": True,
            "applied": state["applied"],
            "pending": state["pending"],
            "renderer": self._bound_renderer_name(),
        }

    def _channel_reason(self, name: str) -> str:
        flags = self.summary() if self.resource is not None else {}
        if name == "vertex_tangent" and not flags.get("has_tangents"):
            return "the asset carries no tangents"
        if name == "vertex_color" and not flags.get("has_vertex_colors"):
            return "the asset carries no vertex colors"
        if name.startswith("uv"):
            try:
                wanted = int(name[2:])
            except ValueError:
                return "malformed uv channel name"
            return "the asset has %s UV set(s)" % flags.get("num_tex_coords", 0)
        if name in self._material_channels():
            # Every material channel is always listed; a refusal here means the name
            # asked for is not one of them.
            return "the asset has no material table" if self._materials is None else ""
        return "the asset lacks the attribute"

    # -- vertex color, voxel backend and debug overlay ----------------------------
    #
    # ``atreeviewer/ui/facade.py`` probes the read accessors below, so they are the
    # documented read side of the session state.  Every one of them reports what a
    # CLI verb already stored or asks the sibling module that owns the answer: the
    # controller never re-decides a channel set, a backend or an overlay here.

    def channel(self) -> str:
        """The channel the next frame is drawn with."""
        return str(self._channel)

    def color_modes(self) -> List[str]:
        """Vertex colour modes dev2's channel catalog offers."""
        return self._offered_names("color_modes", protocol.COLOR_MODES)

    def color_mode(self) -> str:
        """The vertex colour mode this session is set to."""
        return str(self._vertex_color_mode)

    def vertex_color_modes(self) -> List[str]:
        return self.color_modes()

    def vertex_color_mode(self) -> str:
        return self.color_mode()

    def set_color_mode(self, mode: str) -> Dict[str, Any]:
        """Facade name for the vertex colour switch; forwards to dev2 unchanged."""
        return self.set_vertex_color_mode(mode)

    def voxel_backend(self) -> str:
        """The voxel backend, preferring what the renderer reports over the request."""
        reported = self._reported_voxel_backend(self.renderer) if self.renderer is not None else None
        return str(reported or self._voxel_backend)

    def voxel_granularity(self) -> str:
        """The drawn voxel granularity, preferring what the renderer reports."""
        reported = (self._reported_voxel_granularity(self.renderer)
                    if self.renderer is not None else None)
        return str(reported or self._voxel_granularity)

    def debug_layers(self) -> List[str]:
        """Overlay layer names dev2 offers; the on/off map is ``debug_state``."""
        return self.debug_layers_offered()

    def debug_state(self) -> Dict[str, bool]:
        """Per layer on/off state, always all six names so the UI needs no default."""
        return {name: bool(self._debug_layers.get(name, False)) for name in protocol.DEBUG_LAYERS}

    def debug_layers_state(self) -> Dict[str, bool]:
        return self.debug_state()

    def _renderer_object(self) -> Optional[Any]:
        """The renderer a render option is meant to reach, object or class.

        A render option set before the first frame is not lost: the session state
        holds it and ``_push_to_renderer`` applies it when the renderer appears, which
        is what the reply's ``pending`` says.  ``applied`` is narrower and means a live
        instance took the call, so ``--stub-renderer`` answers ``false`` for a member the
        CPU placeholder does not have as well as for a switch it merely has queued.
        """
        if self.renderer is not None:
            return self.renderer
        if self.stub_renderer:
            from atreeviewer.cli import _stub_renderer

            return _stub_renderer.StubRenderer
        module = _optional("renderer")
        if module is None or _optional("device") is None:
            return None
        return getattr(module, "ViewerRenderer", None)

    def _renderer_has(self, name: str) -> bool:
        binding = self._renderer_object()
        return callable(getattr(binding, name, None)) if binding is not None else False

    def _bound_renderer_name(self) -> str:
        """Name of the renderer the session is bound to, so a refusal is traceable."""
        binding = self._renderer_object()
        if binding is None:
            return "none"
        return str(binding.__name__ if isinstance(binding, type) else type(binding).__name__)

    def renderer_binding(self) -> str:
        """Public half of the section 10.9 probe: which renderer is bound now."""
        return self._bound_renderer_name()

    def renderer_supports(self, name: Any) -> bool:
        """Public half of the section 10.9 probe: does that renderer have ``name``.

        A sequence is accepted too and means "every one of them", which is how the
        tests ask about a whole verb family in one probe.
        """
        if isinstance(name, (list, tuple, set, frozenset)):
            return all(self._renderer_has(str(single)) for single in name)
        return self._renderer_has(str(name))

    def renderer_gaps(self, names: Sequence[str]) -> List[str]:
        """Probe form of ``renderer_supports``: the members that are missing right now.

        A blocked reason has to name the renderer that is actually bound and the
        member that is actually absent (contract 10.9), so this is the answer the
        tests are allowed to print.
        """
        return [str(single) for single in names if not self._renderer_has(str(single))]

    #: The four render switches that each hold one value: the session field they own and
    #: the renderer member they are handed to.  Kept as a table so the family has one
    #: ordering rule (``_take_render_option``) instead of four copies that can drift.
    _RENDER_SWITCHES = {
        "channel": ("_channel", "set_channel"),
        "vertex_color_mode": ("_vertex_color_mode", "set_vertex_color_mode"),
        "voxel_backend": ("_voxel_backend", "set_voxel_backend"),
        "voxel_granularity": ("_voxel_granularity", "set_voxel_granularity"),
        # The ARP pair.  The state is one field because the renderer's setter takes one
        # complete table (SPEC 7.1), and a key at a time would let a rejected write leave a
        # half applied state behind -- which is exactly what apply-then-record forbids.
        "arp_enable": ("_arp_enabled", "set_arp_enabled"),
        "arp_params": ("_arp_state", "set_arp_params"),
    }

    def _apply_render_option(self, name: str, *args: Any) -> Dict[str, bool]:
        """Forward one render option to the renderer bound by ``_renderer_object``.

        The reply distinguishes the three real cases, and only the first one is
        ``applied``: the member ran on a live renderer instance, or it is ``pending``
        because the bound renderer has it while no instance exists yet (so
        ``_push_to_renderer`` reaches it with the stored value), or the bound renderer has
        no such member at all and neither flag is set.  ``applied`` and ``pending`` are
        never both true: a queued option describes a frame nobody has drawn, so calling it
        applied is the same claim 10.71 refuses for an unmeasured value.
        """
        if not self._renderer_has(name):
            return {"applied": False, "pending": False}
        if self.renderer is None:
            return {"applied": False, "pending": True}
        setter = getattr(self.renderer, name)
        try:
            setter(*args)
        except Exception as exc:
            raise CommandError("the renderer refused %s: %s" % (name, self._one_line(exc)))
        return {"applied": True, "pending": False}

    def _take_render_option(self, switch: str, value: Any) -> Dict[str, bool]:
        """Hand one switch value to the renderer, and record it only once he took it.

        The ordering is the whole point, and it is the reason all four verbs come through
        here rather than each writing its own session field: ``_push_to_renderer`` uploads
        geometry built from the *recorded* value and replays it into a renderer that appears
        later, so a session that recorded a choice the renderer refused answers
        ``applied: false`` over a picture the user was told it did not get.  Asking first
        means a refusal leaves nothing behind but the ``CommandError``.

        A ``pending`` switch does record -- a render option set before the first frame is
        not lost, which is what the ``renderer``/``applied``/``pending`` triple 10.67 wired
        here is for -- and a switch the bound renderer has no member for records as the
        session's request while its reply says it was not applied.
        """
        field, member = self._RENDER_SWITCHES[switch]
        state = self._apply_render_option(member, value)
        setattr(self, field, value)
        return state

    def set_vertex_color_mode(self, mode: str) -> Dict[str, Any]:
        if mode not in protocol.COLOR_MODES:
            raise CommandError("vertex_color mode must be raw or semantic, got '%s'" % mode)
        state = self._take_render_option("vertex_color_mode", mode)
        self.notify("vertex_color", {"mode": mode})
        return {
            "vertex_color": mode,
            "applied": state["applied"],
            "pending": state["pending"],
            "renderer": self._bound_renderer_name(),
            "semantic_encoding": "rgb*(0.6,0.6,0.15), blue=stored alpha",
        }

    def _offered_names(self, getter: str, fallback) -> list:
        """Ask dev2's channel catalog for a list, fall back to the protocol grammar."""
        module = _optional("channels")
        names = list(fallback)
        if module is not None and hasattr(module, getter):
            try:
                names = [str(value) for value in getattr(module, getter)()]
            except Exception:
                names = list(fallback)
        return names

    def voxel_backends(self) -> list:
        return self._offered_names("voxel_backends", protocol.VOXEL_BACKENDS)

    def voxel_granularities(self) -> list:
        return self._offered_names("voxel_granularities", protocol.VOXEL_GRANULARITIES)

    def debug_layers_offered(self) -> list:
        return self._offered_names("debug_layers", protocol.DEBUG_LAYERS)

    def set_voxel_backend(self, backend: str) -> Dict[str, Any]:
        if backend not in protocol.VOXEL_BACKENDS:
            raise CommandError("voxel backend must be hardware or compute, got '%s'" % backend)
        offered = self.voxel_backends()
        if backend not in offered:
            reason = self._voxel_backend_reason(backend, _optional("channels"))
            raise CommandError("voxel backend '%s' is not available: %s" % (backend, reason))
        if not self._renderer_has("set_voxel_backend") and backend != "hardware":
            raise CommandError(
                "voxel backend '%s' is not available: %s has no set_voxel_backend "
                "(owner dev2, contract 9.2)" % (backend, self._bound_renderer_name())
            )
        state = self._take_render_option("voxel_backend", backend)
        self.notify("voxel_backend", {"backend": backend})
        return {
            "voxel_backend": backend,
            "applied": state["applied"],
            "pending": state["pending"],
            "renderer": self._bound_renderer_name(),
            "offered": offered,
            "default": "hardware",
        }

    def set_voxel_granularity(self, unit: str) -> Dict[str, Any]:
        """Choose whether a voxel box stands for a cell or for a brick.

        The reply has ``set_voxel_backend``'s shape on purpose: the same
        ``applied``/``pending`` pair, because a choice made before the first frame
        lives in session state until ``_push_to_renderer`` reaches the renderer with
        it.  Neither name can be unavailable -- both are arithmetic over data the
        decoder already unpacks, so neither needs a device feature -- which is why
        there is no ``_voxel_granularity_reason`` next to the backend's.  A renderer
        that cannot report the granularity still draws ``voxel``, the untouched
        default, so only a brick request needs a runtime that can be told about it.
        """
        if not self._granularity_is_known(unit):
            raise CommandError(
                "voxel granularity must be voxel or voxel_brick, got '%s'" % unit)
        offered = self.voxel_granularities()
        if unit not in offered:
            raise CommandError(
                "voxel granularity '%s' is not available: the renderer does not offer it"
                % unit)
        if not self._renderer_has("set_voxel_granularity") and unit != "voxel":
            raise CommandError(
                "voxel granularity '%s' is not available: %s has no set_voxel_granularity "
                "(owner dev2, contract 9.2)" % (unit, self._bound_renderer_name()))
        state = self._take_render_option("voxel_granularity", unit)
        self.notify("voxel_granularity", {"granularity": unit})
        return {
            "voxel_granularity": unit,
            "applied": state["applied"],
            "pending": state["pending"],
            "renderer": self._bound_renderer_name(),
            "offered": offered,
            "default": "voxel",
        }

    def _granularity_is_known(self, unit: Any) -> bool:
        """dev2's own box-unit predicate, with the CLI grammar as the only fallback.

        Contract section 4 lists ``is_voxel_granularity`` as the public predicate for
        ``VOXEL_GRANULARITY_NAMES``, and 10.67 says ``render/channels.py`` owns the two
        names.  Asking it rather than testing a copy here is what keeps the CLI and the
        renderer to one list; ``protocol.VOXEL_GRANULARITIES`` speaks only for a session
        that cannot reach the render layer at all, and
        ``tests/test_static_rules.py`` pins the three lists together.
        """
        module = _optional("channels")
        predicate = getattr(module, "is_voxel_granularity", None) if module is not None else None
        if callable(predicate):
            return bool(predicate(unit))
        return str(unit) in protocol.VOXEL_GRANULARITIES

    def _voxel_backend_reason(self, backend: str, module: Any) -> str:
        if backend != "compute":
            return "the renderer does not offer it"
        if module is None:
            return "atreeviewer.render.channels is missing (owner dev2)"
        if _import_module("atreeviewer.render.voxel_compute") is None:
            return "atreeviewer/render/voxel_compute.py does not exist (owner dev2, contract 9.2)"
        return "the active adapter cannot run the compute backend"

    def _debug_wanted(self, flags: Optional[Dict[str, bool]] = None) -> bool:
        wanted = self.debug_state() if flags is None else flags
        return any(bool(wanted.get(name)) for name in protocol.DEBUG_LAYERS)

    def _apply_debug_overlay(self, flags: Optional[Dict[str, bool]] = None) -> Dict[str, bool]:
        """Push the overlay flags, and the source and selection they read (10.3).

        ``set_debug_layers`` alone draws nothing: dev2's node layers read a node
        table and the selection aware layers need the selected ids, so whenever any
        layer is on the controller feeds both.  Doing it here rather than in the UI
        is what makes ``debug bvh_box on`` change pixels from the CLI and from the
        GUI menu through the same path.

        The selection also feeds the highlight: ``set_debug_selection`` is the one
        carrier dev2 agreed to for the selected ids, so a session with the highlight
        on and every debug layer off still has to hand the ids over.  The node table
        stays debug-only -- the tint reads the selection, never the source.

        ``flags`` is the map to hand over when the caller has not recorded its change
        yet -- the verbs push first and record only what the renderer took, so the
        prospective map is what gets drawn (contract 10.73).
        """
        wanted = self.debug_state() if flags is None else dict(flags)
        result = {"applied": False, "pending": False, "source": False, "selection": False}
        if not self._renderer_has("set_debug_layers"):
            return result
        if self.renderer is None:
            result["pending"] = True
            return result
        renderer = self.renderer
        feeds: List[Tuple[str, Any]] = []
        if self._debug_wanted(wanted):
            feeds.append(("set_debug_source", self.resource))
        if self._debug_wanted(wanted) or self._selection_highlight_wanted():
            feeds.append(("set_debug_selection", self.selected_nodes()))
        for name, value in feeds:
            member = getattr(renderer, name, None)
            if not callable(member):
                continue
            try:
                member(value)
                result["source" if name.endswith("source") else "selection"] = True
            except Exception as exc:
                self.last_error = "%s: %s" % (name, self._one_line(exc))
        state = self._apply_render_option("set_debug_layers", wanted)
        result["applied"] = state["applied"]
        result["pending"] = state["pending"]
        return result

    def set_debug_layer(self, layer: str, enabled: bool) -> Dict[str, Any]:
        if layer not in protocol.DEBUG_LAYERS:
            raise CommandError("unknown debug layer '%s', expected: %s" % (layer, " ".join(protocol.DEBUG_LAYERS)))
        offered = self.debug_layers_offered()
        if enabled and not self._renderer_has("set_debug_layers"):
            raise CommandError(
                "debug layer '%s' cannot be enabled: %s has no set_debug_layers "
                "(owner dev2, contract 9.2)" % (layer, self._bound_renderer_name())
            )
        if enabled and offered and layer not in offered:
            raise CommandError(
                "debug layer '%s' is not offered by atreeviewer.render.channels.debug_layers(): %s"
                % (layer, " ".join(offered))
            )
        wanted = self.debug_state()
        wanted[layer] = bool(enabled)
        overlay = self._apply_debug_overlay(wanted)
        self._debug_layers[layer] = bool(enabled)
        self.notify("debug", {"layer": layer, "enabled": bool(enabled)})
        return {
            "layer": layer,
            "enabled": bool(enabled),
            "applied": overlay["applied"],
            "pending": overlay["pending"],
            "renderer": self._bound_renderer_name(),
            "wired": {"source": overlay["source"], "selection": overlay["selection"]},
            "offered": offered,
            "state": self.debug_state(),
        }

    def apply_debug_layers(self, target: str, enabled: bool) -> Dict[str, Any]:
        if target == "all":
            results = {}
            for layer in protocol.DEBUG_LAYERS:
                results[layer] = self.set_debug_layer(layer, enabled)
            first = next(iter(results.values()), {})
            return {
                "target": "all",
                "enabled": bool(enabled),
                "layers": results,
                "applied": all(bool(row.get("applied")) for row in results.values()),
                "pending": bool(first.get("pending")),
                "renderer": self._bound_renderer_name(),
                "wired": dict(first.get("wired") or {}),
                "state": self.debug_state(),
            }
        if target == "none":
            if enabled:
                raise CommandError("the debug target 'none' can only be turned off")
            overlay = self._apply_debug_overlay(
                dict((name, False) for name in protocol.DEBUG_LAYERS))
            for layer in protocol.DEBUG_LAYERS:
                self._debug_layers[layer] = False
            self.notify("debug", {"target": "none", "enabled": False})
            return {
                "target": "none",
                "enabled": False,
                "state": self.debug_state(),
                "applied": overlay["applied"],
                "pending": overlay["pending"],
                "renderer": self._bound_renderer_name(),
                "wired": {"source": overlay["source"], "selection": overlay["selection"]},
            }
        return self.set_debug_layer(target, enabled)

    # -- selection highlight ----------------------------------------------------------

    def _selection_highlight_wanted(self) -> bool:
        """Whether the tint rides the selection right now (session request, not report)."""
        return bool(self._selection_highlight)

    def selection_highlight(self) -> bool:
        """The switch as this session holds it; dev2's tally is ``selection_highlight_state``."""
        return bool(self._selection_highlight)

    def selection_highlight_state(self) -> Dict[str, Any]:
        """What the renderer says about the tint: ``enabled``, ``records``, ``matched``, ``skipped``.

        Contract 9.5 with 10.73: the numbers are dev2's measurement, so an absent
        renderer answers the honest empty state rather than dressing the session's
        request up as a report.  The request itself is ``selection_highlight`` and
        ``state``'s key of the same name.
        """
        empty = {"enabled": False, "records": 0, "matched": 0, "skipped": 0}
        renderer = self.renderer
        getter = getattr(renderer, "selection_highlight_state", None) if renderer is not None else None
        if not callable(getter):
            return empty
        try:
            reported = dict(getter())
        except Exception as exc:
            self.last_error = "selection_highlight_state: %s" % self._one_line(exc)
            return empty
        state = dict(empty)
        state["enabled"] = bool(reported.get("enabled", False))
        for key in ("records", "matched", "skipped"):
            try:
                state[key] = int(reported.get(key, 0))
            except (TypeError, ValueError):
                state[key] = 0
        return state

    def _apply_selection_highlight(self, enabled: Optional[bool] = None) -> Dict[str, bool]:
        """Push the tint flag and the selected ids it reads to dev2.

        The flag goes through ``_apply_render_option``, so the reply tells the three
        real cases apart (applied, pending before the first frame, refused for want of
        a member) the same way every other render switch does.  The ids ride
        ``set_debug_selection``, dev2's one carrier for the selection -- handed over
        only while the tint is on, because a session nobody asked to tint has no
        reason to move that list.  ``enabled`` is the prospective value for callers
        that have not recorded yet, the 10.73 ordering ``set_debug_layer`` follows.
        """
        wanted = self._selection_highlight if enabled is None else bool(enabled)
        result = {"applied": False, "pending": False, "selection": False}
        if not self._renderer_has("set_selection_highlight"):
            return result
        if self.renderer is None:
            result["pending"] = True
            return result
        state = self._apply_render_option("set_selection_highlight", wanted)
        result["applied"] = state["applied"]
        result["pending"] = state["pending"]
        if wanted and self._renderer_has("set_debug_selection"):
            member = getattr(self.renderer, "set_debug_selection", None)
            if callable(member):
                try:
                    member(self.selected_nodes())
                    result["selection"] = True
                except Exception as exc:
                    self.last_error = "set_debug_selection: %s" % self._one_line(exc)
        return result

    def set_selection_highlight(self, enabled: bool) -> Dict[str, Any]:
        """Turn the selected nodes' through-geometry tint on or off.

        Same ordering as :meth:`set_debug_layer` (10.73): the verb pushes the
        prospective value first, records what the renderer was handed, then notifies.
        Turning off never needs a member the bound renderer lacks -- a session that
        cannot tint still has to be able to state that it did not -- while turning on
        against such a renderer is refused naming it, the contract 9.2 probe route.
        """
        wanted = bool(enabled)
        if wanted and not self._renderer_has("set_selection_highlight"):
            raise CommandError(
                "selection highlight cannot be enabled: %s has no set_selection_highlight "
                "(owner dev2, contract 9.2)" % self._bound_renderer_name())
        overlay = self._apply_selection_highlight(wanted)
        self._selection_highlight = wanted
        self.notify("selection_highlight", {"enabled": wanted, "selection": self.selected_nodes()})
        return {
            "enabled": wanted,
            "applied": overlay["applied"],
            "pending": overlay["pending"],
            "selection": overlay["selection"],
            "renderer": self._bound_renderer_name(),
            "state": self.selection_highlight_state(),
        }

    def _sync_highlight_selection(self) -> None:
        """Hand the tint its ids the moment the selection settles, not only next frame.

        Ruling 10.3 pushes the selection on every frame already; a click should move
        the tint without waiting for one.  This touches no draw set (10.42): it feeds
        dev2's selection carrier and nothing else.
        """
        if self._selection_highlight_wanted():
            self._apply_selection_highlight()

    # -- arp (SPEC 7.3, owner dev8) ------------------------------------------------

    #: The ARP key that is also the session switch: the table's ``enable`` lane is what
    #: the shader reads (spelled ``arp_enable`` there, SPEC 13) and the controller's
    #: ``_arp_enabled`` is what the renderer branch reads, so one verb moves both.
    ARP_SWITCH_KEY = "enable"

    def _arp_owner(self) -> Tuple[Optional[Any], str]:
        """``(params module, reason)``: the table the key grammar and the values come from."""
        try:
            return _collaborator("arp_params"), ""
        except CommandError as exc:
            return None, self._one_line(str(exc))

    def _arp_defaults(self) -> Dict[str, Any]:
        """The complete default state from the owner table, empty when it is not there."""
        module, _reason = self._arp_owner()
        if module is None:
            return {}
        try:
            return dict(module.defaults())
        except Exception:
            return {}

    def arp_keys(self) -> Tuple[str, ...]:
        """The key names, taken from the owner table and falling back to the grammar."""
        module, _reason = self._arp_owner()
        if module is not None:
            try:
                return tuple(str(name) for name in module.ARP_PARAM_NAMES)
            except Exception:
                pass
        return tuple(protocol.ARP_KEYS)

    def arp_enabled(self) -> bool:
        """Whether the session asked for the ARP frame path."""
        return bool(self._arp_enabled)

    def arp_state(self) -> Dict[str, Any]:
        """The stored ARP state as a copy, so a panel cannot write through it."""
        return dict(self._arp_state)

    def _arp_sync_flags(self) -> Tuple[bool, bool]:
        """The ``applied``/``pending`` pair for the request the session already holds.

        Same three cases as ``_apply_render_option`` answers after a call: the member ran on
        a live renderer, the bound renderer has it and no instance exists yet so
        ``_push_to_renderer`` will replay it, or nothing in this build can take the request
        and both flags are false -- which the availability block has to explain.
        """
        if not self._renderer_has("set_arp_params"):
            return False, False
        if self.renderer is None:
            return False, True
        return True, False

    def arp_availability(self) -> Dict[str, Any]:
        """Why the switch did, is waiting to, or cannot do anything.

        Three separate gaps have to be tellable apart, because a panel that only sees
        ``applied: false`` cannot say which one it is in: the parameter table is not in the
        tree, the bound renderer has no ARP members at all, or a renderer took the request
        and could not build the side pipeline. The last one is read back off the renderer's
        own ``stats()["arp"]["reason"]``, which is where dev8's seam writes it.
        """
        module, reason = self._arp_owner()
        gaps: List[str] = []
        if module is None:
            gaps.append(reason or "the arp parameter table is not available")
        if not self._renderer_has("set_arp_enabled"):
            gaps.append("%s has no set_arp_enabled, so an arp request cannot reach a frame"
                        % self._bound_renderer_name())
        renderer_reason = self._arp_renderer_reason()
        if renderer_reason:
            gaps.append(renderer_reason)
        return {
            "table": bool(module is not None),
            "keys": len(self.arp_keys()),
            "renderer": self._bound_renderer_name(),
            "switch": bool(self._renderer_has("set_arp_enabled")),
            "pending": self._arp_sync_flags()[1],
            "enabled": bool(self._arp_enabled),
            "gaps": gaps,
            "reason": "; ".join(gaps),
        }

    def _arp_renderer_reason(self) -> str:
        """The renderer's own ARP sentence, or empty when nobody is bound to answer."""
        renderer = self.renderer
        door = getattr(renderer, "stats", None)
        if renderer is None or not callable(door):
            return ""
        try:
            section = (door() or {}).get("arp") or {}
        except Exception:
            return ""
        if not isinstance(section, dict):
            return ""
        return self._one_line_text(str(section.get("reason") or ""))

    def _arp_entry(self, module: Optional[Any], name: str) -> Dict[str, Any]:
        """One key's declaration as the CLI answers it: label, kind, range, default."""
        if module is None:
            return {"name": name, "known": False}
        spec = None
        try:
            spec = module.spec(name)
        except Exception:
            spec = None
        if spec is None:
            return {"name": name, "known": False}
        entry = {
            "name": name,
            "known": True,
            "group": str(getattr(spec, "group", "") or ""),
            "kind": str(getattr(spec, "kind", "") or ""),
            "label": str(getattr(spec, "label", "") or name),
            "default": getattr(spec, "default", None),
        }
        for field in ("minimum", "maximum", "step", "choices", "description"):
            value = getattr(spec, field, None)
            if value is not None:
                entry[field] = value
        return entry

    def _arp_text(self, module: Optional[Any], name: str, value: Any) -> str:
        """The canonical spelling of one value, which is what a panel writes back."""
        if module is None:
            return str(value)
        try:
            return str(module.format_value(name, value))
        except Exception:
            return str(value)

    def _arp_reply(self, name: Optional[str] = None, value: Any = None,
                   applied: Optional[bool] = None, pending: Optional[bool] = None,
                   note: str = "") -> Dict[str, Any]:
        """The one reply shape every ``arp`` answer is built from (SPEC 7.3).

        ``state`` is the whole stored table, so a caller that set one key can read the
        others back from the same reply; ``values`` is that table in the canonical text form
        the protocol can carry. ``value`` is the key the call named, and for a bare ``arp``
        the whole table, because that is what the call asked for.
        """
        module, reason = self._arp_owner()
        state = self.arp_state()
        if applied is None or pending is None:
            # A read answers with the state of the request, not with a flat false: a caller
            # that asks "what is the table" is entitled to know whether what it gets back is
            # what a frame is drawing.
            synced_applied, synced_pending = self._arp_sync_flags()
            if applied is None:
                applied = synced_applied
            if pending is None:
                pending = synced_pending
        data: Dict[str, Any] = {
            "enabled": bool(self._arp_enabled),
            "state": state,
            "values": dict((key, self._arp_text(module, key, stored))
                           for key, stored in sorted(state.items())),
            "keys": list(self.arp_keys()),
            "applied": bool(applied),
            "pending": bool(pending),
            "renderer": self._bound_renderer_name(),
            "availability": self.arp_availability(),
            "reason": note or reason,
        }
        if name is None:
            data["value"] = state
            if module is not None:
                data["defaults"] = dict(module.defaults())
                data["groups"] = [str(group) for group in module.ARP_GROUPS]
        else:
            data["key"] = name
            data["value"] = state.get(name, value)
            data["text"] = self._arp_text(module, name, state.get(name, value))
            entry = self._arp_entry(module, name)
            entry["value"] = state.get(name, value)
            entry["text"] = data["text"]
            data["param"] = entry
        return _json_safe(data)

    def _arp_gap(self) -> str:
        """Fail the way the contract wants a missing owner named, not with an import trace."""
        module, reason = self._arp_owner()
        if module is not None:
            return ""
        return reason or "the arp parameter table is not available"

    def arp(self, name: Any = None, value: Any = None) -> Dict[str, Any]:
        """Read the ARP table, read one key, or move one key.

        ``arp`` answers the whole state; ``arp <key>`` one key with its declaration;
        ``arp <key> <value>`` sets it. A set is applied to the renderer before it is
        recorded (10.73), so a refusal leaves the stored table exactly as it was and the
        reply that a successful call would have carried is replaced by one line of ASCII.
        """
        gap = self._arp_gap()
        if gap:
            # A bare read still has an answer for a session with no table: the switch, the
            # renderer name and the gap. Only a write refuses, because there is no grammar
            # left to validate a value against.
            if name is None:
                return self._arp_reply(note=gap)
            raise CommandError(gap)
        module, _reason = self._arp_owner()
        if name is None:
            return self._arp_reply()
        # Not ``str(name)``: a key has to be text the caller chose.  Stringifying let an
        # argument whose ``__str__`` spells a declared key move that key from the console
        # door, which is the same hole ``params.coerce`` had on the value side.
        if not isinstance(name, str):
            raise CommandError("arp keys must be text, got %s" % type(name).__name__)
        key = name.strip()
        if key not in self.arp_keys():
            raise CommandError(
                "unknown arp parameter '%s'; arp takes %d keys, 'arp' lists them"
                % (key, len(self.arp_keys())))
        if value is None:
            return self._arp_reply(name=key)
        try:
            coerced = module.coerce(key, value)
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError(self._one_line(str(exc)) or "arp refused that value")
        applied = False
        pending = False
        if key == self.ARP_SWITCH_KEY:
            # The switch and the table lane move together: a session that set "enable"
            # without arming the branch would show a table ARP frame that never runs.
            state = self._take_render_option("arp_enable", bool(coerced))
            applied = applied or state["applied"]
            pending = pending or state["pending"]
        state = dict(self._arp_state)
        state[key] = coerced
        result = self._take_render_option("arp_params", state)
        applied = applied or result["applied"]
        pending = pending or result["pending"]
        self.notify("arp", {"key": key, "value": coerced,
                            "enabled": bool(self._arp_enabled)})
        return self._arp_reply(name=key, value=coerced,
                               applied=applied, pending=pending)

    def set_arp_param(self, name: Any, value: Any = None) -> Dict[str, Any]:
        """The facade door: one key, same ordering and same reply as ``arp <key> <value>``.

        A missing value is refused rather than read as a guess: ``arp <key>`` with no value
        is a *read*, and a panel that means to write has to say with what.
        """
        if name is None:
            raise CommandError("set_arp_param needs a key")
        if value is None:
            raise CommandError("set_arp_param needs a value for '%s'" % str(name))
        return self.arp(name, value)

    def reset_arp(self, key: Any = None) -> Dict[str, Any]:
        """Back to the table's defaults, for one key or for all of them.

        ``all`` and ``*`` are the whole table; anything else has to be a key the table
        declares. Resetting the ``enable`` lane resets the session switch with it, which is
        the only way a panel can be sure it did not leave the branch armed on defaults.
        """
        gap = self._arp_gap()
        if gap:
            raise CommandError(gap)
        module, _reason = self._arp_owner()
        if key is not None and not isinstance(key, str):
            raise CommandError("arp reset keys must be text, got %s" % type(key).__name__)
        name = "" if key is None else key.strip().lower()
        whole = name in ("", "all", "*")
        if not whole and name not in self.arp_keys():
            raise CommandError(
                "unknown arp parameter '%s'; arp reset takes a key, all or *" % name)
        if whole:
            state = dict(module.defaults())
        else:
            state = dict(self._arp_state)
            state[name] = module.default(name)
        applied = False
        pending = False
        if whole or name == self.ARP_SWITCH_KEY:
            switch = self._take_render_option(
                "arp_enable", bool(state.get(self.ARP_SWITCH_KEY, False)))
            applied = applied or switch["applied"]
            pending = pending or switch["pending"]
        result = self._take_render_option("arp_params", state)
        applied = applied or result["applied"]
        pending = pending or result["pending"]
        self.notify("arp", {"key": name or "all",
                            "value": state.get(name) if not whole else state,
                            "enabled": bool(self._arp_enabled)})
        return self._arp_reply(
            name=None if whole else name,
            applied=applied, pending=pending,
            note="reset %s to the table default" % (name or "all"))

    # -- camera --------------------------------------------------------------------

    @property
    def camera(self) -> Any:
        if self._camera is None:
            module, dotted = self._camera_module()
            self.camera_backend = dotted
            self._camera = module.OrbitCamera()
            if self.resource is not None:
                self._fit_camera(self._camera)
        return self._camera

    def _reset_camera(self, resource: Any) -> None:
        module, dotted = self._camera_module()
        self.camera_backend = dotted
        self._camera = module.OrbitCamera()
        self._fit_camera(self._camera)

    def _fit_camera(self, camera: Any) -> None:
        """Frame the asset and take near, far and the projection from dev2."""
        bounds = self.bounds()
        self.camera_revision += 1
        if bounds is None:
            return
        try:
            camera.fit(np.asarray(bounds, np.float32))
        except Exception as exc:
            raise CommandError("camera fit refused the asset bounds: %s" % self._one_line(exc))
        util = _optional("camera_util")
        if util is None:
            return
        try:
            view, proj, eye, near, far = util.fit_view(np.asarray(bounds, np.float32), aspect=self.aspect, fov_y_deg=self.fov_deg)
            self.near = float(near)
            self.far = float(far)
        except Exception as exc:
            self.last_error = "fit_view: %s" % self._one_line(exc)

    def _focus_camera(self, camera: Any, args: Sequence[float]) -> Dict[str, Any]:
        """Frame one box, given as two corners.

        ``fit`` only ever frames the asset, so a request to look at one node used to mean the
        UI wrote the camera object itself -- which left ``near`` and ``far`` on the asset's
        depth range, so a flight into a twig arrived with the twig clipped away.  This verb
        sends the box through the same ``camera.fit`` and ``camera_util.fit_view`` as ``fit``,
        so the framing rule and the depth range stay on this side of the boundary and the GUI
        and the CLI cannot drift apart (CONTRACT.md 9.6, 10.36).
        """
        if len(args) < 6:
            raise CommandError("camera focus needs 6 numbers, the two box corners")
        flat = [float(v) for v in args[:6]]
        if not bool(np.all(np.isfinite(np.asarray(flat, np.float64)))):
            raise CommandError("camera focus needs finite box corners")
        low = np.minimum(flat[:3], flat[3:])
        high = np.maximum(flat[:3], flat[3:])
        box = np.asarray([low, high], np.float32)
        self.camera_revision += 1
        try:
            camera.fit(box)
        except Exception as exc:
            raise CommandError("camera focus refused the box: %s" % self._one_line(exc))
        util = _optional("camera_util")
        if util is None:
            return {"action": "focus", "bounds": [list(low), list(high)],
                    "camera": self.camera_state()}
        try:
            view, proj, eye, near, far = util.fit_view(box, aspect=self.aspect, fov_y_deg=self.fov_deg)
            self.near = float(near)
            self.far = float(far)
        except Exception as exc:
            self.last_error = "fit_view: %s" % self._one_line(exc)
        self.notify("camera", {"action": "focus", "bounds": [list(low), list(high)]})
        return {"action": "focus", "bounds": [list(low), list(high)],
                "camera": self.camera_state(),
                "projection": "camera_util.perspective"}

    def camera_box(self) -> Optional[List[List[float]]]:
        """The box the current view frames, as far as an orbit state can say so.

        ``OrbitCamera.fit`` maps many boxes onto one ``(target, distance)`` pair, so the
        inverse can only answer with *a* box: the axis aligned cube on the same center whose
        diagonal sends ``fit`` back to the same distance.  That is all the outliner's camera
        flight needs -- it interpolates between this box and the node's, so the framing
        constant (:data:`atreeviewer.core.camera.FIT_MARGIN`) is never copied to the UI side.
        ``None`` when the camera is not the core orbit camera, and the caller flies at once.
        """
        camera = self.camera
        module, _dotted = self._camera_module()
        margin = float(getattr(module, "FIT_MARGIN", 0.0) or 0.0)
        try:
            target = [float(v) for v in np.asarray(camera.target, np.float64).reshape(3)]
            distance = float(camera.distance)
        except Exception:
            return None
        if margin <= 0.0 or not np.all(np.isfinite(target + [distance])) or distance <= 0.0:
            return None
        half = (distance / margin) / (2.0 * (3.0 ** 0.5))
        return [[target[i] - half for i in range(3)],
                [target[i] + half for i in range(3)]]

    def _content_sphere(self) -> Optional[Tuple[Any, float]]:
        """``(center, radius)`` of everything this session may be asked to draw.

        The asset bounds are what the viewport can ever hold, so they, and not the box
        the camera happens to frame, are what the clip range has to be measured against:
        a range fitted to a twig leaves the rest of the tree outside it. Cached per
        resource because the wheel and the drag ask for the range on every frame.
        ``None`` for an empty session or a bounds block the read layer will not give.
        """
        resource = self.resource
        if resource is None:
            self._depth_sphere = None
            return None
        cached = self._depth_sphere
        if cached is not None and cached[0] is resource:
            return cached[1]
        util = _optional("camera_util")
        bounds = self.bounds()
        value: Optional[Tuple[Any, float]] = None
        if util is not None and bounds is not None:
            try:
                center, radius = util.bounds_center_radius(np.asarray(bounds, np.float32))
                value = (np.asarray(center, np.float64).reshape(3), float(radius))
            except Exception as exc:
                self.last_error = "bounds_center_radius: %s" % self._one_line(exc)
        self._depth_sphere = (resource, value)
        return value

    def refresh_depth_range(self) -> Tuple[float, float]:
        """Put ``near``/``far`` where the camera actually is, and return them.

        ``camera fit`` and ``camera focus`` hand the depth range over once, from the pose
        that framed the box, and the wheel does not reframe: it dollies. Once the orbit
        distance passes that one-off ``far`` the whole model sits behind the far plane, and
        the viewport answers a couple of extra notches with an empty frame. ``_focus_camera``
        was written against the same shape -- the box's own range is what stopped a flight
        into a twig arriving clipped -- and it fixed the arrival, not the travel. So the
        range is re-derived per frame from the live eye to content gap through dev2's policy
        (:meth:`camera_matrices` is the only door a projection reaches the renderer through,
        and this runs behind it).
        A session with no asset, or with a dev2 module that predates ``depth_range``, keeps
        the framed values instead of failing the frame.
        """
        util = _optional("camera_util")
        sphere = self._content_sphere()
        if util is None or sphere is None:
            return float(self.near), float(self.far)
        center, radius = sphere
        try:
            eye = np.asarray(self.camera.eye, np.float64).reshape(3)
        except Exception:
            return float(self.near), float(self.far)
        gap = float(np.linalg.norm(eye - center))
        if not bool(np.isfinite(gap)):
            return float(self.near), float(self.far)
        try:
            near, far = util.depth_range(gap, radius)
        except Exception as exc:
            self.last_error = "depth_range: %s" % self._one_line(exc)
            return float(self.near), float(self.far)
        self.near = float(near)
        self.far = float(far)
        return self.near, self.far

    def drive_camera(self, action: str, args: Sequence[float]) -> Dict[str, Any]:
        # An empty session is a state, not an error (CONTRACT.md 10.22), and the camera
        # belongs to that state: requirement 4.3's gradient is anchored to world up, so the
        # first thing a user does with a window that has no asset in it is drag it and watch
        # the horizon move. Gating this on a resource made that drag land on a camera nobody
        # renders with. The relative verbs need nothing but the orbit state, so they take the
        # frame guard instead: a decode that has not finished still refuses, and the two
        # verbs that place the camera from geometry say so when there is no geometry.
        self.require_frame_session()
        camera = self.camera
        if action == "fit":
            if self.bounds() is None:
                raise CommandError("camera fit needs an asset to frame, run 'load <path>' first")
            self._fit_camera(camera)
            self.notify("camera", {"action": "fit"})
            return {"action": "fit", "camera": self.camera_state(), "projection": "camera_util.perspective"}
        if action == "focus":
            return self._focus_camera(camera, args)
        mover = {"orbit": "rotate", "pan": "pan", "zoom": "zoom"}.get(action)
        if mover is None:
            raise CommandError("unknown camera action '%s', expected fit|focus|orbit|pan|zoom" % action)
        need = 1 if action == "zoom" else 2
        if len(args) < need:
            raise CommandError("camera %s needs %d number(s)" % (action, need))
        values = [float(v) for v in args[:need]]
        # The command door filters the text; this one guards the numbers, because the UI's
        # drag and wheel handlers call this method directly. ``_focus_camera`` has held its
        # own copy of this rule since 10.36 and the three movers never did, so a non-finite
        # delta arrived through the CLI grammar alone (CONTRACT.md 10.76).
        if not all(protocol.is_finite(value) for value in values):
            raise CommandError("camera %s needs finite numbers, got %s" % (action, values))
        try:
            getattr(camera, mover)(*values)
        except AttributeError as exc:
            raise CommandError("the camera lacks %s: %s" % (mover, self._one_line(exc)))
        self.camera_revision += 1
        self.notify("camera", {"action": action, "values": values})
        return {"action": action, "values": values, "camera": self.camera_state()}

    def camera_state(self) -> Dict[str, Any]:
        """Session camera state, composed from the public OrbitCamera attributes.

        Contract section 9.1.2: ``OrbitCamera`` is view matrix only, so the CLI
        builds the description itself instead of asking the camera to serialize.
        The clip pair is refreshed first, so a reply never reports a range an earlier
        pose was framed with while the frame is drawn with another one.
        """
        camera = self.camera
        self.refresh_depth_range()
        state: Dict[str, Any] = {"backend": self.camera_backend, "revision": int(self.camera_revision)}
        for key in ("target", "up"):
            try:
                state[key] = [float(v) for v in np.asarray(getattr(camera, key), np.float64).reshape(3)]
            except Exception:
                state[key] = None
        for key in ("distance", "yaw", "pitch"):
            try:
                state[key] = float(getattr(camera, key))
            except Exception:
                state[key] = None
        try:
            state["eye"] = [float(v) for v in np.asarray(camera.eye, np.float64).reshape(3)]
        except Exception:
            state["eye"] = None
        state["fov_deg"] = float(self.fov_deg)
        state["near"] = float(self.near)
        state["far"] = float(self.far)
        state["aspect"] = float(self.aspect)
        return state

    def camera_matrices(self, width: int, height: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(view, proj, eye) for one frame. Projection is dev2's, never our own."""
        camera = self.camera
        util = _optional("camera_util")
        if util is None:
            raise CommandError("no projection source: atreeviewer.render.camera_util is missing (owner dev2)")
        aspect = float(width) / float(max(1, int(height)))
        self.aspect = aspect
        self.refresh_depth_range()
        view = np.asarray(camera.view_matrix(), np.float32)
        proj = np.asarray(util.perspective(self.fov_deg, aspect, self.near, self.far), np.float32)
        eye = np.asarray(np.zeros(3, np.float32) if camera.eye is None else camera.eye, np.float32)
        return view, proj, eye

    # -- materials -----------------------------------------------------------------

    def material_names(self) -> List[str]:
        if self._materials is not None:
            try:
                return [str(name) for name in self._materials.names]
            except Exception:
                pass
        if self.resource is not None:
            return [str(name) for name in _as_list(getattr(self.resource, "material_names", []))]
        return []

    def _double_sided_of(self, index: int, params: Dict[str, Any]) -> Optional[bool]:
        """Row value of ``double_sided``: dev1's resolved accessor first (contract 10.4).

        ``MaterialTable.double_sided`` documents a bool that is never ``None``, so the
        row follows it when the table has it.  The parameter dict is the fallback, and
        an unresolved tri-state stays null there rather than becoming a fabricated
        ``False``: a value nobody measured is reported as missing, not as off.
        """
        if self._materials is not None:
            accessor = getattr(self._materials, "double_sided", None)
            if callable(accessor):
                try:
                    value = accessor(int(index))
                except Exception:
                    value = None
                if value is not None:
                    return bool(value)
        raw = params.get("double_sided")
        return None if raw is None else bool(raw)

    def materials(self) -> List[Dict[str, Any]]:
        """Facade method: the rows the material editor and ``material list`` show."""
        names = self.material_names()
        mask = 0
        if self.resource is not None:
            try:
                mask = int(getattr(self.resource, "voxel_materials_mask", 0) or 0)
            except Exception:
                mask = 0
        rows: List[Dict[str, Any]] = []
        for index, name in enumerate(names):
            params: Dict[str, Any] = {}
            if self._materials is not None:
                try:
                    params = dict(self._materials.params(index).to_dict())
                except Exception:
                    params = {}
            rows.append(
                {
                    "index": index,
                    "name": name,
                    "short_name": str(name).rsplit("/", 1)[-1],
                    "base_color_map": params.get("base_color_map_path") or "",
                    "normal_map": params.get("normal_map_path") or "",
                    "alpha_clip": float(params.get("alpha_clip", _material_rule("DEFAULT_ALPHA_CLIP"))),
                    "double_sided": self._double_sided_of(index, params),
                    #: The shading model and its parameters, the same spelling
                    #: ``MaterialParams.to_dict`` uses, so the editor and the CLI read
                    #: one shape.
                    "model": str(params.get("model") or "standard"),
                    "params": dict(params.get("params") or {}),
                    "source_material": self._material_sources.get(index, ""),
                    "used_by_voxels": bool((mask >> index) & 1),
                }
            )
        return rows

    def material_list(self) -> Dict[str, Any]:
        rows = self.materials()
        table = self._materials
        return {
            "count": len(rows),
            "items": rows,
            "table": "core" if table is not None else "internal",
            #: contract 10.9: a refusal has to name the object it probed, so the reply
            #: carries the class that is really in front of the CLI, not just a role.
            "table_class": str(type(table).__name__) if table is not None else "list",
        }

    def _material_row(self, index: int) -> Dict[str, Any]:
        rows = self.materials()
        if not rows:
            raise CommandError("no material table, load an asset first")
        if not 0 <= int(index) < len(rows):
            raise CommandError("material index %d out of range, the asset has %d materials" % (int(index), len(rows)))
        return rows[int(index)]

    #: contract section 6 spells the map slots bc and normal, dev1's MaterialTable
    #: uses its own MAP_BASE_COLOR / MAP_NORMAL values; this is the only bridge.
    _MAP_SLOTS = {"bc": ("base_color", "bc"), "normal": ("normal",)}

    def _map_kind(self, slot: str) -> str:
        module = _optional("materials")
        accepted = tuple(str(v) for v in getattr(module, "MAP_KINDS", ())) if module is not None else ()
        preferred = self._MAP_SLOTS[slot]
        if module is not None:
            constant = "MAP_BASE_COLOR" if slot == "bc" else "MAP_NORMAL"
            value = getattr(module, constant, None)
            if isinstance(value, str) and (not accepted or value in accepted):
                return value
        for candidate in preferred:
            if not accepted or candidate in accepted:
                return candidate
        return slot

    def set_material_map(self, index: int, slot: str, path: str) -> Dict[str, Any]:
        row = self._material_row(index)
        if slot not in ("bc", "normal"):
            raise CommandError("material map slot must be bc or normal, got '%s'" % slot)
        if not path:
            raise CommandError("material map needs a path, use 'clear_map' to unset one")
        resolved = os.path.abspath(path)
        if not os.path.isfile(resolved):
            raise CommandError("no such image file: %s" % resolved.replace("\\", "/"))
        if self._materials is not None:
            try:
                self._materials.set_map(int(index), self._map_kind(slot), resolved)
            except Exception as exc:
                raise CommandError("MaterialTable.set_map: %s" % self._one_line(exc))
        self._invalidate_frame()
        key = "base_color_map" if slot == "bc" else "normal_map"
        payload = {"index": row["index"], "name": row["name"], "slot": slot, key: resolved.replace("\\", "/")}
        self.notify("material", payload)
        return payload

    def clear_material_map(self, index: int, slot: str) -> Dict[str, Any]:
        row = self._material_row(index)
        if slot not in ("bc", "normal"):
            raise CommandError("material map slot must be bc or normal, got '%s'" % slot)
        if self._materials is not None:
            try:
                self._materials.set_map(int(index), self._map_kind(slot), None)
            except Exception as exc:
                raise CommandError("MaterialTable.set_map: %s" % self._one_line(exc))
        self._invalidate_frame()
        key = "base_color_map" if slot == "bc" else "normal_map"
        payload = {"index": row["index"], "name": row["name"], "slot": slot, key: "", "cleared": True}
        self.notify("material", payload)
        return payload

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        row = self._material_row(index)
        low = _material_rule("ALPHA_CLIP_MIN")
        high = _material_rule("ALPHA_CLIP_MAX")
        if not low <= float(value) <= high:
            raise CommandError("alpha_clip must be within %g..%g, got %s" % (low, high, value))
        if self._materials is not None:
            try:
                self._materials.set_alpha_clip(int(index), float(value))
            except Exception as exc:
                raise CommandError("MaterialTable.set_alpha_clip: %s" % self._one_line(exc))
        self._invalidate_frame()
        payload = {"index": row["index"], "name": row["name"], "alpha_clip": float(value), "default": _material_rule("DEFAULT_ALPHA_CLIP")}
        self.notify("material", payload)
        return payload

    def double_sided_gap(self) -> Dict[str, Any]:
        """Live probe of the per material double sided write path (contract 10.9).

        A refusal may only name a member that is missing at this moment, so the
        table it talks about, its setter and the renderer side are each probed here
        instead of being quoted from the note that first found the gap.  ``gap`` is
        empty exactly when ``material <i> double_sided`` can be applied.
        """
        module = _optional("materials")
        table: Any = self._materials if self._materials is not None else getattr(module, "MaterialTable", None)
        gap: List[str] = []
        table_name = "none"
        if table is None:
            gap.append("atreeviewer.core.materials.MaterialTable")
        else:
            table_name = str(table.__name__ if isinstance(table, type) else type(table).__name__)
            if not callable(getattr(table, "set_double_sided", None)):
                gap.append("%s.set_double_sided" % table_name)
        renderer = self._renderer_object()
        if renderer is not None and not callable(getattr(renderer, "set_two_sided", None)):
            gap.append("%s.set_two_sided" % self._bound_renderer_name())
        return {"gap": gap, "table": table_name, "renderer": self._bound_renderer_name()}

    def set_double_sided(self, index: int, enabled: bool) -> Dict[str, Any]:
        row = self._material_row(index)
        setter = getattr(self._materials, "set_double_sided", None) if self._materials is not None else None
        if not callable(setter):
            probe = self.double_sided_gap()
            raise CommandError(
                "double_sided is not editable per material: %s is missing (owner dev1, contract 9.5); only "
                "the global %s.set_two_sided exists and switching every material at once is not what "
                "'material <i> double_sided' means"
                % (
                    " or ".join(probe["gap"]) or "%s.set_double_sided" % probe["table"],
                    probe["renderer"],
                )
            )
        try:
            setter(int(index), bool(enabled))
        except Exception as exc:
            raise CommandError("MaterialTable.set_double_sided: %s" % self._one_line(exc))
        self._invalidate_frame()
        #: applied is not the call returning, it is dev1's own accessor reporting the
        #: value back, so a table that silently ignores the setter cannot claim success.
        readback = self._double_sided_of(int(index), {})
        payload = {
            "index": row["index"],
            "name": row["name"],
            "double_sided": bool(enabled),
            "readback": readback,
            "applied": readback is not None and bool(readback) == bool(enabled),
            "pending": self.renderer is None,
            "renderer": self._bound_renderer_name(),
        }
        self.notify("material", payload)
        return payload

    # -- shading model, parameters and .T3D materials -------------------------------

    def material_models(self) -> List[Dict[str, Any]]:
        """Every shading model with the parameters it exposes.

        The editor builds its sliders from this rather than from a copy of
        ``PARAM_SPECS``, so a parameter added in dev1's table reaches the UI without a
        second edit and the CLI cannot advertise a slider the renderer ignores.
        """
        module = _optional("materials")
        if module is None:
            return []
        color_kind = str(getattr(module, "COLOR", "color"))
        rows: List[Dict[str, Any]] = []
        for model in _as_list(getattr(module, "MODELS", ())):
            specs: List[Dict[str, Any]] = []
            try:
                declared = module.model_params(model)
            except Exception:
                declared = []
            for spec in declared:
                default = spec.default
                if spec.kind == color_kind:
                    default = [float(component) for component in default]
                else:
                    default = float(default)
                specs.append({
                    "name": str(spec.name),
                    "label": str(spec.label),
                    "kind": str(spec.kind),
                    "default": default,
                    "min": float(spec.minimum),
                    "max": float(spec.maximum),
                    "step": float(spec.step),
                    # What the value does, from the same row that states its range, so a
                    # parameter cannot reach the editor as a slider with no sentence.
                    "description": str(getattr(spec, "description", "") or ""),
                })
            rows.append({
                "name": str(model),
                "label": str(getattr(module, "MODEL_LABELS", {}).get(model, model)),
                "double_sided": getattr(module, "MODEL_DOUBLE_SIDED", {}).get(model),
                "params": specs,
            })
        return rows

    def set_material_model(self, index: int, model: str) -> Dict[str, Any]:
        row = self._material_row(index)
        table = self._materials
        setter = getattr(table, "set_model", None) if table is not None else None
        if not callable(setter):
            raise CommandError(
                "the shading model is not editable: %s has no set_model (owner dev1)"
                % (type(table).__name__ if table is not None else "no material table")
            )
        try:
            applied = setter(int(index), str(model))
        except Exception as exc:
            raise CommandError("MaterialTable.set_model: %s" % self._one_line(exc))
        self._invalidate_frame()
        payload = {"index": row["index"], "name": row["name"], "model": str(applied),
                   "params": dict(self._material_params(index))}
        self.notify("material", payload)
        return payload

    def _material_params(self, index: int) -> Dict[str, Any]:
        if self._materials is None:
            return {}
        try:
            return dict(self._materials.params(int(index)).params)
        except Exception:
            return {}

    def _param_spec(self, name: str) -> Any:
        module = _optional("materials")
        specs = getattr(module, "PARAM_SPEC", None) if module is not None else None
        spec = specs.get(name) if isinstance(specs, dict) else None
        if spec is None:
            known = ", ".join(sorted(specs)) if isinstance(specs, dict) else ""
            raise CommandError(
                "unknown material parameter '%s'%s" % (name, ", expected: " + known if known else "")
            )
        return spec

    def set_material_param(self, index: int, name: str, values: Any) -> Dict[str, Any]:
        row = self._material_row(index)
        spec = self._param_spec(name)
        # The command line hands over tokens, the UI hands over numbers.  Both are
        # read the same way here so neither caller has to know which one exists.
        if isinstance(values, (str, bytes, int, float)):
            values = [values]
        tokens = [str(token) for token in _as_list(values)]
        color_kind = str(getattr(_optional("materials"), "COLOR", "color"))
        if spec.kind == color_kind:
            if len(tokens) not in (3, 4):
                raise CommandError(
                    "%s needs three numbers r g b, got %d" % (name, len(tokens))
                )
            value: Any = []
            for token in tokens[:3]:
                try:
                    value.append(float(token))
                except ValueError:
                    raise CommandError("%s needs a number, got '%s'" % (name, token))
        else:
            if len(tokens) != 1:
                raise CommandError("%s needs one number, got %d" % (name, len(tokens)))
            try:
                value = float(tokens[0])
            except ValueError:
                raise CommandError("%s needs a number, got '%s'" % (name, tokens[0]))
        setter = getattr(self._materials, "set_param", None) if self._materials is not None else None
        if not callable(setter):
            raise CommandError(
                "material parameters are not editable: %s has no set_param (owner dev1)"
                % (type(self._materials).__name__ if self._materials is not None else "no material table")
            )
        try:
            stored = setter(int(index), str(spec.name), value)
        except Exception as exc:
            raise CommandError("MaterialTable.set_param: %s" % self._one_line(exc))
        self._invalidate_frame()
        payload = {"index": row["index"], "name": row["name"], "param": str(spec.name),
                   "label": str(spec.label), "value": stored,
                   "params": dict(self._material_params(index))}
        self.notify("material", payload)
        return payload

    def reset_material(self, index: int) -> Dict[str, Any]:
        row = self._material_row(index)
        setter = getattr(self._materials, "reset_params", None) if self._materials is not None else None
        if not callable(setter):
            raise CommandError("no material table can reset parameters, load an asset first")
        try:
            params = dict(setter(int(index)))
        except Exception as exc:
            raise CommandError("MaterialTable.reset_params: %s" % self._one_line(exc))
        self._invalidate_frame()
        payload = {"index": row["index"], "name": row["name"], "params": params}
        self.notify("material", payload)
        return payload

    def load_material(self, index: int, path: str) -> Dict[str, Any]:
        """Apply one ``.T3D`` material instance to one row.

        The row is the caller's choice, not the file's: the names a ``.T3D`` carries
        belong to the source scene and have no reliable correspondence to the material
        names baked into an ``.atree``.  Parameters the viewer has no math for are
        dropped and listed in ``ignored`` of the reply, which is the only place the
        loss becomes visible.
        """
        row = self._material_row(index)
        if not path:
            raise CommandError("material load needs a .T3D path")
        resolved = os.path.abspath(path)
        if not os.path.isfile(resolved):
            raise CommandError("no such material file: %s" % resolved.replace("\\", "/"))
        module = _optional("t3d")
        if module is None:
            raise CommandError(
                "atreeviewer.core.t3d is not available, so .T3D materials cannot be read (owner dev1)"
            )
        roots: List[str] = []
        if self.path:
            roots.append(os.path.dirname(os.path.abspath(self.path)))
        try:
            material = module.load_material_file(resolved, roots)
        except Exception as exc:
            raise CommandError("cannot read material file: %s" % self._one_line(exc))
        setter = getattr(self._materials, "load_material", None) if self._materials is not None else None
        if not callable(setter):
            raise CommandError(
                "the material table cannot take a .T3D: %s has no load_material (owner dev1)"
                % (type(self._materials).__name__ if self._materials is not None else "no material table")
            )
        try:
            applied = dict(setter(int(index), material) or {})
        except Exception as exc:
            raise CommandError("MaterialTable.load_material: %s" % self._one_line(exc))
        self._invalidate_frame()
        self._material_sources[int(index)] = resolved.replace("\\", "/")
        payload = {
            "index": row["index"],
            "name": row["name"],
            "source": resolved.replace("\\", "/"),
            "material": str(getattr(material, "name", "") or ""),
            "model": str(getattr(material, "model", "") or ""),
            "applied": applied,
            "maps": {
                "base_color": str(getattr(material, "params", {}).get("base_color_map") or ""),
                "normal": str(getattr(material, "params", {}).get("normal_map") or ""),
            },
            "ignored": [str(word) for word in _as_list(getattr(material, "ignored", []))],
            "params": dict(self._material_params(index)),
        }
        self.notify("material", payload)
        return payload

    #: The sentence a scan answers with when there is nothing to bind, per case.  These
    #: are the ways ``material autoload`` can do nothing *after* it was accepted, and the
    #: standing rule is that a switch which did nothing has to say which of them it was:
    #: "0 bound" is not an answer, the reason under it is.  An asset with no material
    #: rows is not in this table because that one is a refusal, not an empty result.  The
    #: middle two are the distinction contract section 5 asks a caller to be able to make
    #: -- a bake that never wrote a ``Material`` folder is not a bake whose folder turned
    #: out empty -- and each one names the folder it actually looked at.
    _AUTOLOAD_EMPTY = (
        ("no_read", "%s holds .T3D files and none of them parsed; the per-file errors are "
                    "under unreadable"),
        ("no_t3d", "%s holds no .T3D file"),
        ("no_sidecar_dir",
         "no Material folder beside the loaded asset and no directory was named, so %s was "
         "scanned instead and it holds no .T3D file either"),
        ("no_folder",
         "no Material folder beside %s and no directory was named, so there was nothing to "
         "scan at all"),
    )

    def _autoload_empty_reason(self, payload, found, failures, module) -> str:
        """Which empty-handed case a scan hit, said with the folder it checked.

        Three of these look identical in the one field a caller reads first (``bound``
        empty) and say three different things about the bake, so the sentence has to carry
        the folder name rather than only the outcome.
        """
        templates = dict(self._AUTOLOAD_EMPTY)
        searched = [str(item) for item in (payload.get("searched") or [])]
        listed = ", ".join(item.replace("\\", "/") for item in searched)
        if found:
            return templates["no_read"] % listed
        sidecar = str(getattr(module, "SIDECAR_DIR_NAME", "Material")).lower()
        has_sidecar = any(os.path.basename(item).lower() == sidecar for item in searched)
        if payload.get("explicit") or has_sidecar:
            return templates["no_t3d"] % (listed or "(no directory)")
        if searched:
            return templates["no_sidecar_dir"] % listed
        anchor = os.path.dirname(os.path.abspath(self.path)) if self.path else ""
        return templates["no_folder"] % (anchor.replace("\\", "/") or "(no loaded asset)")

    def autoload_dirs(self, directory: str = "") -> List[str]:
        """The folders ``material autoload`` would scan, best first, and why.

        An explicit ``directory`` is one directory and nothing else -- a caller who
        names a folder gets that folder, not the caller's guess about what beside it.
        With none given, :func:`atreeviewer.core.t3d.sidecar_dirs` offers
        ``<asset dir>/Material`` and then ``<asset dir>``, dropping whichever does not
        exist, which is what lets the reply tell "the folder is not there" apart from
        "the folder is there and nothing in it matched".
        """
        if str(directory or "").strip():
            return [os.path.abspath(str(directory))]
        anchor = os.path.abspath(self.path) if self.path else ""
        module = _optional("t3d")
        if module is not None and anchor:
            try:
                return [str(item) for item in module.sidecar_dirs(anchor)]
            except Exception:
                pass
        base = os.path.dirname(anchor) if anchor else ""
        out: List[str] = []
        for candidate in (os.path.join(base, "Material"), base):
            if candidate and os.path.isdir(candidate) and candidate not in out:
                out.append(candidate)
        return out

    def autoload_materials(self, directory: str = "") -> Dict[str, Any]:
        """Bind the sidecar ``.T3D`` files of one folder to the material rows.

        This is the opt-in half of ``material <i> load <path>``: it discovers the
        instances a bake left beside the asset and picks the row for each, so a caller
        does not have to name two files by hand to see the asset's own colours.  What it
        is *not* is automatic.  ``load`` never calls it, and an asset with a complete
        ``Material/`` folder next to it keeps its empty maps and its flat colours until
        somebody asks, because the shipped contract treats a texture as viewer state the
        operator chose.

        The choice is the interesting part and it is reported, not hidden: the reply
        carries the rule text, the score each binding won on and the sentence each signal
        contributed, plus every row left unbound, every file left unused, and every place
        two rows wanted the same file.  ``material <i> load <path>`` overrides any of it.
        """
        rows = self.materials()
        if not rows:
            raise CommandError(
                "material autoload needs a loaded asset with material rows; nothing is "
                "loaded, so there is no row a sidecar .T3D could be bound to"
            )
        table = self._materials
        binder = getattr(table, "autoload_materials", None)
        if not callable(binder):
            raise CommandError(
                "autoload is not available: %s has no autoload_materials (owner dev1), so "
                "no row can be matched for you; name each one with 'material <i> load <path>'"
                % (type(table).__name__ if table is not None else "no material table")
            )
        module = _optional("t3d")
        if module is None:
            raise CommandError(
                "atreeviewer.core.t3d is not available, so .T3D materials cannot be read (owner dev1)"
            )

        wanted = str(directory or "").strip()
        searched = self.autoload_dirs(wanted)
        if wanted and not os.path.isdir(searched[0]):
            raise CommandError(
                "no such material directory: %s" % searched[0].replace("\\", "/")
            )
        asset_dir = os.path.dirname(os.path.abspath(self.path)) if self.path else ""
        roots = [asset_dir] if asset_dir and os.path.isdir(asset_dir) else []

        found: List[str] = []
        failures: List[Dict[str, str]] = []
        materials: List[Any] = []
        for folder in searched:
            try:
                here = [str(item) for item in module.find_material_files(folder)]
            except Exception as exc:
                failures.append({
                    "file": folder.replace("\\", "/"),
                    "error": "%s: %s" % (type(exc).__name__, self._one_line(exc)),
                })
                continue
            if not here:
                continue
            loaded, errors = module.load_material_dir(folder, roots)
            found.extend(here)
            materials.extend(loaded)
            failures.extend(errors)
            break

        payload: Dict[str, Any] = {
            "directory": searched[0].replace("\\", "/") if searched else "",
            "searched": [item.replace("\\", "/") for item in searched],
            "explicit": bool(wanted),
            "found": [item.replace("\\", "/") for item in found],
            "read": len(materials),
            "unreadable": failures,
            "rule": "",
            "bound": [],
            "unbound_rows": [],
            "unused_candidates": [],
            "collisions": [],
            "contested": [],
            #: contract section 5, the line the whole diagnosis of a flat frame turns on:
            #: a map that is empty because nobody looked is not a map the bake never
            #: wrote, and this says which of the two a row is.
            "maps_missing": [],
            "reason": "",
        }
        if not materials:
            payload["reason"] = self._autoload_empty_reason(payload, found, failures, module)
            self.notify("material", payload)
            return payload

        plan = dict(binder(materials) or {})
        payload["rule"] = str(plan.get("rule") or "")
        short_of = {int(item["index"]): str(item.get("short_name") or "") for item in rows}
        for binding in _as_list(plan.get("bindings")):
            row = dict(binding or {})
            index = int(row.get("row", -1))
            source = str(row.get("file") or "")
            if source and 0 <= index < len(rows):
                self._material_sources[index] = source
            gap: Dict[str, str] = {}
            material = materials[int(row.get("candidate", 0))] if row.get("candidate") is not None else None
            if material is not None:
                try:
                    gap = dict(module.texture_gap(material) or {})
                except Exception:
                    gap = {}
            row["maps_missing"] = dict(gap)
            row["short_name"] = short_of.get(index) or str(row.get("short_name") or "")
            row["params"] = dict(self._material_params(index)) if 0 <= index < len(rows) else {}
            if material is not None:
                row["ignored"] = [str(word) for word in
                                  _as_list(getattr(material, "ignored", []))]
            payload["bound"].append(row)
            for slot, name in gap.items():
                payload["maps_missing"].append({
                    "row": index, "slot": slot, "texture": str(name),
                    "why": "the .T3D names this map and no file of that name was found "
                           "in the folders searched",
                })
        payload["unbound_rows"] = list(_as_list(plan.get("unbound_rows")))
        payload["unused_candidates"] = list(_as_list(plan.get("unused_candidates")))
        payload["collisions"] = list(_as_list(plan.get("collisions")))
        payload["contested"] = list(_as_list(plan.get("contested")))
        if payload["bound"]:
            payload["reason"] = "%d of %d row(s) bound from %d instance(s) in %s" % (
                len(payload["bound"]), len(rows), len(materials),
                payload["directory"] or "(no directory)")
        else:
            payload["reason"] = (
                "%d instance(s) read and none of them agrees with a row: the best score "
                "each row reached and the sentences behind it are in unbound_rows"
                % len(materials))

        if payload["bound"]:
            self._invalidate_frame()
        self.notify("material", payload)
        return payload

    def material_table(self) -> Any:
        """The real MaterialTable handed to the renderer, or the mirror rows."""
        if self._materials is not None:
            return self._materials
        return self.materials()

    def sync_materials(self) -> Dict[str, Any]:
        """Hand the material table to the renderer that is about to draw.

        ``_push_to_renderer`` already does this inside the controller's own frame path,
        but the desktop viewport takes the documented canvas door
        (``ViewerRenderer.render_to_canvas``), which never enters it. An edit made in the
        material panel is therefore visible in the next frame only when somebody pushes
        the table, and after an edit the UI asks here. The renderer's own sync gate
        (contract 10.32) drops a table that resolves to what it already bound, so the ask
        costs no texture work when nothing moved.

        Reporting is honest rather than optimistic: ``pushed`` says whether a table
        reached a live renderer, and ``reason`` names the gap when it did not.
        """
        renderer = self.renderer
        if renderer is None:
            return {"pushed": False, "rows": 0, "reason": "no renderer is built yet"}
        setter = getattr(renderer, "set_materials", None)
        if not callable(setter):
            return {"pushed": False, "rows": 0,
                    "reason": "%s has no set_materials" % type(renderer).__name__}
        if self._materials is None:
            return {"pushed": False, "rows": 0, "reason": "no material table, load an asset first"}
        try:
            rows = self.renderer_materials()
            setter(rows)
        except Exception as exc:
            return {"pushed": False, "rows": 0,
                    "reason": "%s: %s" % (type(exc).__name__, self._one_line(exc))}
        return {"pushed": True, "rows": len(self.materials()), "reason": ""}

    def clear_double_sided(self, index: int) -> Dict[str, Any]:
        """Drop one row's explicit shading answer so the asset's own rule returns.

        dev1's ``MaterialTable.set_double_sided`` documents ``None`` as clearing the
        explicit value, which makes the name rule answer that row again. That is what a
        reset of the shading switch has to mean: not the opposite of the tick, and not a
        viewer-invented default, but the answer the material carried before it was edited.
        """
        row = self._material_row(index)
        setter = getattr(self._materials, "set_double_sided", None) if self._materials is not None else None
        if not callable(setter):
            probe = self.double_sided_gap()
            raise CommandError(
                "the shading answer cannot be cleared: %s is missing (owner dev1)"
                % (" or ".join(probe["gap"]) or "%s.set_double_sided" % probe["table"])
            )
        try:
            stands = setter(int(index), None)
        except Exception as exc:
            raise CommandError("MaterialTable.set_double_sided: %s" % self._one_line(exc))
        self._invalidate_frame()
        payload = {"index": row["index"], "name": row["name"],
                   "double_sided": None, "resolved": bool(stands), "cleared": True}
        self.notify("material", payload)
        return payload

    def texture_pixels(self, path: str, max_size: int = 64) -> Optional[Dict[str, Any]]:
        """Decode one texture small enough to be shown as a thumbnail.

        The pixels live behind dev2's loader, which is the only reader for the shipped
        ``.TGA`` files; the UI tier may not import the render layer, so this door hands
        over the decoded block, its size and the native size and nothing else. ``None``
        is the answer that says the session cannot serve a thumbnail at all -- no loader,
        no file, undecodable image -- which the panel reads as "draw no thumbnail", the
        same way it reads a model catalog it cannot ask.

        ``flip_rows=False`` because a thumbnail is a picture of the file and not a
        texture: the panel puts these bytes straight into a ``QImage``, whose row 0 is the
        top of the image, while the loader's default order exists to satisfy a GPU that
        reads ``v = 0`` off the first uploaded row (contract 10.50).  Leaving the default
        here would mirror every map in the material editor.
        """
        module = _optional("image_loader")
        if module is None:
            return None
        text = str(path or "").strip()
        if not text:
            return None
        resolved = os.path.abspath(text.replace("/", os.sep))
        if not os.path.isfile(resolved):
            return None
        try:
            pixels, size, original = module.load_image_rgba(
                resolved, int(max_size), flip_rows=False
            )
        except Exception:
            return None
        try:
            data = bytes(bytearray(pixels.tobytes()))
        except Exception:
            return None
        return {"pixels": data, "width": int(size[0]), "height": int(size[1]),
                "original_width": int(original[0]), "original_height": int(original[1]),
                "path": resolved.replace("\\", "/")}

    def _invalidate_frame(self) -> None:
        self._last_frame = {}

    # -- tabs and layout --------------------------------------------------------------

    def new_tab(self, kind: str, title: Optional[str] = None) -> Dict[str, Any]:
        if kind not in protocol.TABS:
            raise CommandError("unknown tab kind '%s', expected %s" % (kind, " ".join(protocol.TABS)))
        tab = {
            "index": self._next_tab,
            "kind": kind,
            "title": title if title else "%s %d" % (kind, self._next_tab),
            "visible": True,
        }
        self._next_tab += 1
        self.tabs.append(tab)
        self.notify("tabs", {"tabs": self.tab_list()})
        return {"tabs": self.tab_list(), "added": tab["index"]}

    def tab_list(self) -> List[Dict[str, Any]]:
        return [dict(tab) for tab in self.tabs]

    def _tab(self, index: int) -> Dict[str, Any]:
        for tab in self.tabs:
            if tab["index"] == int(index):
                return tab
        raise CommandError("no tab with index %d" % int(index))

    def set_tab_visible(self, index: int, visible: bool) -> Dict[str, Any]:
        tab = self._tab(index)
        tab["visible"] = bool(visible)
        self.notify("tabs", {"tabs": self.tab_list()})
        return {"tabs": self.tab_list(), "index": tab["index"], "visible": tab["visible"]}

    def set_layout(self, mode: str) -> Dict[str, Any]:
        if mode not in protocol.LAYOUTS:
            raise CommandError("unknown layout '%s', expected %s" % (mode, " ".join(protocol.LAYOUTS)))
        self.layout = mode
        self.notify("layout", {"layout": mode})
        return {"layout": mode}

    # -- rendering ----------------------------------------------------------------------

    def render(
        self,
        width: int,
        height: int,
        png_path: Optional[str] = None,
        pixel_evidence: bool = True,
    ) -> Dict[str, Any]:
        """Draw one frame and report it (contract 10.2, ruling 10.32 interface 3).

        ``pixel_evidence`` decides whether the frame is *measured* as well as drawn.  A
        measured frame downloads its pixels and runs the whole frame statistics, which is what
        every pixel assertion in the CLI suites and both acceptance doors read, so measuring is
        the default and the ``render`` verb, the PNG write and ``tools/visual_acceptance.py`` all
        keep it.  An interactive frame only has to reach the screen: the pump asks with
        ``False``, and then no download and no full-frame numpy pass happens at all.  The reply
        always states which of the two it is with an explicit ``"pixel_evidence"`` key, so an
        absent ``pixels`` block is a request that was never made and never a measurement that
        went missing.  A ``png_path`` always downloads the frame, because a file cannot be written
        from a buffer this method was asked not to read.

        Three of the reply's timings are clocks and one is a device.  ``ms`` is this door's own
        end to end wall clock, ``submit_ms`` brackets the call into the renderer, ``cpu_ms`` is
        the number the renderer timed around its encode and submit, and ``gpu_wait_ms`` is the
        only one that talks about the GPU: how long after the submit the frame's completion
        sentinel came back.  A frame that asks for pixel evidence (or a PNG) is waited on, so
        ``gpu_wait_ms`` is a number there; the pump's unmeasured paint is not, and answers
        ``None``.  ``ATREEVIEWER_GPU_WAIT=0`` turns the waiting off for every frame.
        """
        self.require_frame_session()
        width = int(width)
        height = int(height)
        if not (1 <= width <= 8192 and 1 <= height <= 8192):
            raise CommandError("render size %dx%d is out of range 1..8192" % (width, height))
        #: Ruling 10.32: the frame clock starts here, so ``ms`` is the wall clock of the whole
        #: frame this session produced - draw list, upload, camera and material push, submit,
        #: and the download and statistics when the frame asked for them.
        started = time.perf_counter()
        items = self.render_items()
        # Contract 10.20: an empty draw list is a rendered frame, not an error. The
        # renderer owns the background pass, so the CLI has to be able to ask for the
        # empty scene - that is the only way requirement 1's startup viewport and the
        # state after the last selection is cleared can be measured here. Dev2 proved
        # the draw-list-empty gradient on main (tests/test_render_channels.py
        # EmptyViewportFrameTest); this line is the CLI half of the same ruling. The
        # empty *session* (no asset at all) reaches that same line, which is what the
        # user sees before loading anything: tests/test_cli_empty_session.py.
        renderer = self._ensure_renderer(width, height)
        self._push_to_renderer(renderer, items, width, height)
        # Only a frame this door is asked to *measure* waits on the device: the sentinel costs
        # a measured frame little (its pixels are downloaded and blocked on anyway) and would
        # cost the pump its async submit, so the pump's ``pixel_evidence=False`` paint gets
        # ``gpu_wait_ms: null`` instead of a stall.
        self._set_frame_gpu_wait(renderer, bool(pixel_evidence or png_path))
        submitted = time.perf_counter()
        try:
            reported = renderer.render()
        except Exception as exc:
            raise CommandError("render failed: %s: %s" % (type(exc).__name__, self._one_line(exc)))
        submit_ms = (time.perf_counter() - submitted) * 1000.0
        # Contract 9.5: a renderer that does not time has no number, and 0.0 is a number.
        # "the GPU took no measurable time" and "nothing was measured" have to stay apart in
        # the reply, the same way ``readback_ms`` below already keeps them apart.
        #
        # Two numbers, and the old key named the wrong one. ``render()`` answers with CPU wall
        # clock around the encode and the submit call, so that is what ``cpu_ms`` says;
        # ``gpu_wait_ms`` is the device side reading -- the milliseconds from just before the
        # submit until the frame's completion sentinel was readable -- and it is ``None`` for a
        # frame nobody waited on. The key that used to carry the CPU number was ``gpu_ms``,
        # measured at 2.6 ms on a frame whose own completion wait inside the same reply was
        # 43 ms; it is retired rather than redefined, so a reader of an old transcript cannot
        # mistake the new field for the old one.
        cpu_ms = float(reported) if isinstance(reported, (int, float)) else None
        gpu_wait_ms: Optional[float] = None
        waiter = getattr(renderer, "last_gpu_wait_ms", None)
        if callable(waiter):
            try:
                waited = waiter()
            except Exception:
                waited = None
            if isinstance(waited, (int, float)):
                gpu_wait_ms = float(waited)
        self._renders += 1
        #: An unmeasured frame has no download and no statistics, so those two stages report
        #: ``None`` (contract 9.5: an unmeasured value is never dressed up as a zero).
        readback_ms: Optional[float] = None
        stats_ms: Optional[float] = None
        pixels: Optional[Dict[str, Any]] = None
        frame: Optional[np.ndarray] = None
        if pixel_evidence or png_path:
            marked = time.perf_counter()
            frame = self._read_frame(renderer)
            readback_ms = round((time.perf_counter() - marked) * 1000.0, 3)
        if pixel_evidence:
            marked = time.perf_counter()
            pixels = self._frame_pixels(frame, width, height)
            stats_ms = round((time.perf_counter() - marked) * 1000.0, 3)
        total_ms = (time.perf_counter() - started) * 1000.0
        self._stats["last_render_ms"] = round(total_ms, 3)
        self._last_frame_ms = round(total_ms, 3)
        payload: Dict[str, Any] = {
            "width": width,
            "height": height,
            "renderer": type(renderer).__name__,
            "backend": self.renderer_backend,
            #: The state the frame was drawn from, so a reader never has to guess whether
            #: ``items: 0`` means "nothing selected" or "nothing loaded". Both are rendered
            #: states with the gradient behind them (requirement 1 plus 4.3).
            "asset": None if self.resource is None else str(self.path or ""),
            "items": len(items),
            #: The renderer's own CPU wall clock for this frame: encode plus the ``submit``
            #: call. This is what the reply used to call ``gpu_ms``, and it was never a
            #: statement about the device.
            "cpu_ms": None if cpu_ms is None else round(cpu_ms, 3),
            #: The honest GPU number: milliseconds from just before ``queue.submit`` until the
            #: frame's completion sentinel came back from the device. ``None`` whenever nobody
            #: waited -- an injected renderer, ``ATREEVIEWER_GPU_WAIT=0``, or a probe the driver
            #: refused -- and never a dressed up zero (contract 9.5).
            "gpu_wait_ms": None if gpu_wait_ms is None else round(gpu_wait_ms, 3),
            "ms": round(total_ms, 3),
            #: The stages ``ms`` is made of, so a slow frame can be attributed without
            #: a second run: the render call (CPU encode, submit, and the completion wait when
            #: the probe is on), the pixel download, the frame statistics.
            "submit_ms": round(submit_ms, 3),
            "readback_ms": readback_ms,
            "stats_ms": stats_ms,
            "pixel_evidence": bool(pixel_evidence),
            "channel": self._channel,
            "vertex_color_mode": self._vertex_color_mode,
            "voxel_backend": self._reported_voxel_backend(renderer),
            "voxel_granularity": self._reported_voxel_granularity(renderer),
            "debug_layers": self._reported_debug_layers(renderer),
            "vertices": self._uploaded.get("vertices"),
            "indices": self._uploaded.get("indices"),
            "geometry_notes": self._uploaded.get("notes", []),
            # The renderer records a silent substitution, a declined voxel range or a
            # truncated table in its own note lists, and until now those lists had no
            # reader outside tests. Contract 9.5: they are surfaced by source, so an
            # empty list means "that lane answered for itself" rather than "nobody asked".
            "renderer_notes": self._renderer_notes(renderer),
        }
        if pixels is not None:
            payload["pixels"] = pixels
        if png_path:
            try:
                payload["png"] = self._write_png(frame, png_path, width, height)
            except CommandError:
                raise
            except Exception as exc:
                raise CommandError("could not write '%s': %s: %s" % (png_path, type(exc).__name__, self._one_line(exc)))
        self._last_frame = payload
        self.notify("rendered", {key: value for key, value in payload.items() if key != "pixels"})
        return payload

    def _reported_voxel_granularity(self, renderer: Any) -> Optional[str]:
        """Contract section 9.5: null when the runtime cannot report it."""
        getter = getattr(renderer, "voxel_granularity", None)
        if not callable(getter):
            return None
        try:
            return str(getter())
        except Exception:
            return None

    def _renderer_notes(self, renderer: Any) -> Optional[Dict[str, Any]]:
        """The disclosure lists the render layer keeps, gathered for the reply.

        ``ViewerRenderer`` records a material fallback, a voxel range the compute pass
        declined, a texture it downscaled or a overlay it truncated as a *note* rather
        than an error, because each of them still leaves a frame on screen.  That is only
        honest while somebody reads the note, and nothing outside the render tests did.
        Keyed by the lane that wrote it so a reader can attribute the sentence; ``None``
        when the active renderer exposes no statistics at all (contract 9.5 - an absent
        reporter is not an empty one).

        A lane is ``None`` for the same reason and keeps it: contract 10.71 says a lane
        that does not exist must not be reported as a lane that answered and found nothing,
        and coercing the miss to ``[]`` here is what made ``voxel_compute: []`` on a session
        that never selected the compute backend read as a clean lane.
        """
        getter = getattr(renderer, "fidelity_notes", None)
        if callable(getter):
            try:
                data = getter()
            except Exception:
                return None
        else:
            # A renderer without the dedicated reader still keeps the same lists inside
            # its statistics. ``stats()`` builds more than this reply needs, so it is the
            # fallback and not the path.
            reporter = getattr(renderer, "stats", None)
            if not callable(reporter):
                return None
            try:
                data = reporter()
            except Exception:
                return None
        if not isinstance(data, dict):
            return None

        def texts(*paths: str) -> Optional[List[str]]:
            """First list found under any of the dotted paths, as strings.

            Both shapes the render layer answers with are accepted: ``fidelity_notes``
            keys the lists short ("runtime"), ``stats`` carries them with their historical
            suffix ("runtime_notes") and nests the two sub-reporters. ``None`` is the
            answer when no path carries a list, which covers both a renderer that omits
            the key and one that reports the lane as having no reporter.
            """
            for name in paths:
                node: Any = data
                for key in name.split("."):
                    if not isinstance(node, dict):
                        node = None
                        break
                    node = node.get(key)
                if isinstance(node, (list, tuple)):
                    return [str(note) for note in node]
            return None

        return {
            "frame": texts("frame", "notes"),
            "runtime": texts("runtime", "runtime_notes"),
            "material": texts("material", "material_notes"),
            "voxel_compute": texts("voxel_compute", "voxel_compute.notes"),
            "overlay": texts("overlay", "overlay.notes"),
            # The side pipeline's own lane (SPEC.md 7.1): a channel pick, a debug overlay or a
            # selection tint that ARP leaves inert is a substitution, and 10.3 forbids carrying
            # one silently.  A renderer that has never been asked to run ARP answers ``None``
            # here, which is this reply's existing spelling for "the lane does not exist".
            "arp": texts("arp", "arp.notes"),
        }

    def _reported_voxel_backend(self, renderer: Any) -> Optional[str]:
        """Contract section 9.5: null when the runtime cannot report it."""
        getter = getattr(renderer, "voxel_backend", None)
        if not callable(getter):
            return None
        try:
            return str(getter())
        except Exception:
            return None

    def _reported_debug_layers(self, renderer: Any) -> Optional[Dict[str, bool]]:
        getter = getattr(renderer, "debug_layers", None)
        if not callable(getter):
            return None
        try:
            value = getter()
        except Exception:
            return None
        if isinstance(value, dict):
            return {str(key): bool(flag) for key, flag in value.items()}
        if isinstance(value, (list, tuple)):
            return {str(name): True for name in value}
        return None

    def _ensure_renderer(self, width: int, height: int) -> Any:
        """Return a renderer able to draw at ``(width, height)``, building it once.

        The lock is what makes :meth:`start_renderer_warmup` safe: whoever arrives
        second looks again instead of asking a driver for a second device, and
        :meth:`dispose` holds the same lock when it drops the renderer, so a
        creation cannot land behind the teardown.  An uncontended acquire is
        nanoseconds against a frame, so the whole body runs under it rather than
        only the creation branch.
        """
        with self._render_lock:
            if self.renderer is None:
                self.renderer = self._create_renderer(width, height)
                self._renderer_owned = True
                self._renderer_size = (int(width), int(height))
                return self.renderer
            if self._renderer_size != (int(width), int(height)):
                resize = getattr(self.renderer, "resize", None)
                if resize is None:
                    raise CommandError("the injected renderer cannot be resized to %dx%d" % (width, height))
                try:
                    resize(width, height)
                except Exception as exc:
                    raise CommandError("renderer refused size %dx%d: %s" % (width, height, self._one_line(exc)))
                self._renderer_size = (int(width), int(height))
            return self.renderer

    def _create_renderer(self, width: int, height: int) -> Any:
        if self.stub_renderer:
            from atreeviewer.cli import _stub_renderer

            return _stub_renderer.StubRenderer(None, "rgba8unorm", width, height)
        device_module = _collaborator("device")
        renderer_module = _collaborator("renderer")
        try:
            adapter, device, queue = device_module.get_device()
        except Exception as exc:
            raise CommandError(
                "no wgpu device (a missing driver or adapter is a failure, not a skip): %s: %s"
                % (type(exc).__name__, self._one_line(exc))
            )
        try:
            self._device_report = dict(device_module.describe())
        except Exception:
            self._device_report = {}
        # The offscreen door owns no canvas, so the target format is the renderer's
        # own offscreen constant; the window path hands its canvas format to
        # ``attach_target`` separately. The read here used to ask ``describe()`` for a
        # ``preferred_canvas_format`` key it never produced (the key set is fixed in
        # device.py), so it was a permanent fall-through to the literal. The srgb guard
        # below it died with the read: ``OFFSCREEN_FORMAT`` is non-srgb by definition.
        fmt = str(renderer_module.OFFSCREEN_FORMAT)
        self._pixel_format = fmt
        renderer = renderer_module.ViewerRenderer(device, fmt, width, height)
        # This door is the measurement surface: every reply it writes is read later as an
        # answer about the device, so a frame this session measures is waited on and the honest
        # ``gpu_wait_ms`` exists. ``ATREEVIEWER_GPU_WAIT=0`` opts out, which is the knob a
        # caller uses when it wants the old non blocking pacing back; an injected renderer
        # without the door is left exactly as it is. ``render()`` returns the CPU number, and
        # the rename in that method is what keeps that number from being labelled as the GPU's.
        # Enabling here is the session's *capability*; the frames that must not pay for it --
        # the pump's unmeasured paints -- are switched off per call by
        # :meth:`_set_frame_gpu_wait`.
        self._set_frame_gpu_wait(renderer, True)
        return renderer

    def _set_frame_gpu_wait(self, renderer: Any, enabled: bool) -> None:
        """Ask one renderer to wait for the frame it is about to submit, or not to.

        The wait is the only way this build can name a GPU millisecond, and it is a block: a
        measured frame (pixel evidence, or a PNG to write) already ends in a download the CPU
        waits for, so the sentinel costs it little, while an interactive paint that only has to
        reach the screen would trade its async submit for a stall.  So the request follows the
        frame's own ``pixel_evidence``, and a renderer without the door -- an injected stub --
        is simply not asked.  A refusal is a missing number, never a failed frame.
        """
        setter = getattr(renderer, "set_gpu_wait_measurement", None)
        if not callable(setter):
            return
        try:
            setter(bool(enabled) and self._gpu_wait_requested())
        except Exception:
            pass

    @staticmethod
    def _gpu_wait_requested() -> bool:
        """Whether this process may wait on the device at all.

        ``ATREEVIEWER_GPU_WAIT`` unset means yes: an unwaited frame has no GPU number at all,
        and the point of the field is that the owner can read one.  This is the master switch
        only -- a frame nobody asked to measure stays unwaited whatever it reads.
        """
        return str(os.environ.get("ATREEVIEWER_GPU_WAIT", "1")).strip().lower() not in (
            "0", "off", "no", "false", "")

    # -- renderer warm-up -------------------------------------------------------

    def start_renderer_warmup(self, width: Optional[int] = None,
                              height: Optional[int] = None,
                              armed: bool = False) -> Dict[str, Any]:
        """Build the renderer on a worker thread, and report that it started.

        A session pays for the GPU backend once per process: ``wgpu`` parses its
        native header lazily and then asks the driver for an adapter and a device.
        Measured on this machine that is a couple of seconds of pure Python CPU in
        one unbroken block, and nothing in this repository shortens it -- which
        means the only thing the session can still decide is *who waits for it*.
        Asked from the UI thread, it is a window that appears and then refuses to
        answer for two seconds.  Asked here, it is background work a responsive
        window waits on, and the caller reads :meth:`renderer_warmup_state` until
        the answer is ``ready``.

        Nothing is drawn on the worker thread and no GPU object crosses to it
        before the UI asks for a frame, so there is one thread using the device at
        a time; :meth:`_ensure_renderer` holds the lock that guarantees it.

        ``armed`` starts the thread but does not let it build yet: the build waits
        for :meth:`release_renderer_warmup`, or for :data:`WARMUP_ARM_TIMEOUT_S`,
        while still reporting ``running`` so the viewport parks either way.  See
        :meth:`arm_renderer_warmup` for why the wait matters.

        Idempotent: while a warm-up is running a second call reports the same one
        instead of starting another thread, and a session that already has a
        renderer (an injected one, or one the first frame built) reports ``ready``
        without touching the driver.
        """
        size = (int(WARMUP_WIDTH if width is None else width),
                int(WARMUP_HEIGHT if height is None else height))
        with self._warmup_lock:
            record = self._warmup
            if record is not None and record["state"] == "running" \
                    and record["thread"].is_alive():
                return self._warmup_report(record)
            if self.renderer is not None:
                # Nothing to build: an injected renderer, or one the first frame
                # already made.  Reported as ready with no thread behind it.
                record = {
                    "state": "ready",
                    "error": "",
                    "started": time.perf_counter(),
                    "elapsed_ms": 0.0,
                    "size": tuple(self._renderer_size),
                    "thread": None,
                    "go": None,
                }
                self._warmup = record
                return self._warmup_report(record)
            go = threading.Event() if armed else None
            record = {
                "state": "running",
                "error": "",
                "started": time.perf_counter(),
                "elapsed_ms": None,
                "size": size,
                "go": go,
                "thread": None,
            }
            # Built after the record exists, because the worker is handed the record it
            # has to write its outcome into.
            record["thread"] = threading.Thread(
                target=self._warmup_worker,
                args=(size[0], size[1], record, go),
                name="atreeviewer-warmup",
                daemon=True,
            )
            self._warmup = record
            thread = record["thread"]
        thread.start()
        return self._warmup_report(record)

    def arm_renderer_warmup(self, width: Optional[int] = None,
                            height: Optional[int] = None) -> Dict[str, Any]:
        """Warm up, but hold the build until the window asks for it.

        The GPU backend's one-time cost is mostly an *import*: ``wgpu`` pulls its cffi
        bindings and pycparser with it, and the widget side of a window does the same
        kind of work (``rendercanvas`` arrives lazily from inside the viewport).  Run
        both at once and they serialise on the interpreter, so a warm-up started in the
        middle of window construction delivers a window that appears later than the
        freeze it was meant to avoid -- measured here as the same two seconds, moved
        from after ``show()`` into ``show()``.

        So the launch arms the warm-up before the window exists, which is what lets the
        viewport park its pump from the very first tick, and releases it once the window
        is on screen and the UI thread is only waiting for events.  That is CONTRACT.md
        section 5's rule for the decode -- work off the UI thread, a state reported
        instead of a blocked window -- applied to the GPU backend, together with the
        section 10.20 obligation that the first frame is still requested and presented
        once the renderer exists.
        """
        return self.start_renderer_warmup(width, height, armed=True)

    def release_renderer_warmup(self) -> Dict[str, Any]:
        """Let an armed warm-up start building, and report what it is doing.

        Cheap, idempotent and safe to call when nothing is armed: the answer is always
        the same report :meth:`renderer_warmup_state` gives, so a caller that releases
        can immediately look at the same record it just started.
        """
        with self._warmup_lock:
            record = self._warmup
            go = record.get("go") if isinstance(record, dict) else None
        if go is not None:
            go.set()
        return self.renderer_warmup_state()

    def _warmup_worker(self, width: int, height: int, record: Dict[str, Any],
                       go: Optional[Any] = None) -> None:
        """Build the renderer off the UI thread, or record why it could not be built.

        A failure is a report and never an exception escaping into a thread the UI
        does not supervise: the frame door stays available, and the next draw simply
        goes down the synchronous path this session used before.
        """
        if go is not None:
            # Parked, not working: waiting on an Event costs no interpreter time, which
            # is the entire point of arming.  The timeout is what keeps a warm-up that
            # nobody released from also being a first frame that never arrives.
            go.wait(WARMUP_ARM_TIMEOUT_S)
        if self._renderer_closed:
            record["state"] = "skipped"
            return
        try:
            self._ensure_renderer(width, height)
        except Exception as exc:
            record["error"] = "%s: %s" % (type(exc).__name__, self._one_line(exc))
            record["state"] = "failed"
            return
        record["state"] = "ready"

    def renderer_warmup_state(self) -> Dict[str, Any]:
        """``{state, running, armed, ready, error, elapsed_ms, size, thread}`` for the warm-up.

        ``state`` is ``""`` when no warm-up was ever asked for, then ``running``,
        ``ready``, ``failed`` or ``skipped``.  The call is cheap and takes no lock the
        worker holds, because the viewport pump reads it on every tick to decide
        whether asking for a frame would block the UI thread.
        """
        with self._warmup_lock:
            record = self._warmup
            if record is None:
                return {
                    "state": "",
                    "running": False,
                    "armed": False,
                    "ready": self.renderer is not None,
                    "error": "",
                    "elapsed_ms": None,
                    "size": [int(self._renderer_size[0]), int(self._renderer_size[1])],
                    "thread": "",
                }
            if record["state"] == "running" and not record["thread"].is_alive():
                # A thread that went away without saying so (a driver that killed it,
                # an interpreter shutting down under it) is a warm-up that produced
                # nothing, and reporting it as still running would hold the viewport
                # parked forever.
                record["state"] = "ready" if self.renderer is not None else "failed"
                if record["state"] == "failed":
                    record["error"] = record["error"] or "the warm-up thread ended without a renderer"
            if record["elapsed_ms"] is None and record["state"] != "running":
                record["elapsed_ms"] = round((time.perf_counter() - record["started"]) * 1000.0, 3)
            return self._warmup_report(record)

    @staticmethod
    def _warmup_report(record: Dict[str, Any]) -> Dict[str, Any]:
        """One JSON-safe, ASCII view of a warm-up record (``renderer_warmup_state``)."""
        thread = record.get("thread")
        go = record.get("go")
        size = record.get("size") or (0, 0)
        state = str(record.get("state") or "")
        running = bool(state == "running" and thread is not None and thread.is_alive())
        return {
            "state": state,
            "running": running,
            # Parked before it started: the UI thread is the one that has to say go.
            "armed": bool(running and go is not None and not go.is_set()),
            "ready": state == "ready",
            "error": str(record.get("error") or ""),
            "elapsed_ms": record.get("elapsed_ms"),
            "size": [int(size[0]), int(size[1])],
            "thread": str(getattr(thread, "name", "") or ""),
        }

    def _push_to_renderer(self, renderer: Any, items: List[Dict[str, Any]], width: int, height: int) -> None:
        """Hand one frame's draw set, camera and material table to the renderer.

        Contract 10.32 puts this on every presented frame, so the row preparation is
        memoed as well as :meth:`render_items`.  The measured cost was 1.09 ms of the
        5.81 ms this method takes at 1280x720 on tier D: 146 ``cache.upload`` calls, each
        rebuilding a 4x4 float32 key and walking the LRU, plus the byte accounting beside
        them.  The key states every input the loop reads -- the voxel granularity the
        buffers are built for, and per row the geometry object, the node, the
        representation and the transform bytes that ``GeometryCache.upload`` actually keys
        on.  A hit therefore cannot serve a buffer built for another transform.  The
        renderer is matched by identity rather than by ``id``, and the rows it was built
        from are pinned in the entry, so neither a recycled device address nor a recycled
        ``id(geometry)`` can be mistaken for the live one -- the same hazard
        ``ViewerRenderer._draw_signature`` documents.

        The renderer-facing setters below the memo always run: they are the cheap half,
        and ``set_items`` reaching an unchanged draw list is what the renderer's own
        ``draw_rebuild_skips`` gate counts.
        """
        signature = (
            str(self._voxel_granularity),
            tuple(
                (id(item["geometry"]), int(item["node"]),
                 int(item["representation_index"]),
                 np.ascontiguousarray(item["transform"], np.float32).tobytes())
                for item in items
            ),
        )
        cached = self._draw_push_cache
        if cached is not None and cached[0] is renderer and cached[1] == signature:
            self._draw_push_hits += 1
            prepared, uploaded = cached[2], cached[3]
            self._uploaded = dict(uploaded)
        else:
            prepared, uploaded = self._prepare_draw_items(renderer, items)
            self._draw_push_cache = (renderer, signature, tuple(prepared),
                                     dict(uploaded), tuple(items))
            self._draw_push_builds += 1
            self._uploaded = dict(uploaded)
        self._finish_renderer_push(renderer, prepared, width, height)

    def _prepare_draw_items(self, renderer: Any,
                            items: List[Dict[str, Any]]) -> Tuple[List[Any], Dict[str, Any]]:
        """Upload every row's geometry and return ``(prepared, uploaded)``."""
        geometry_module = _optional("geometry")
        prepared: List[Any] = []
        cache = getattr(renderer, "geometry_cache", None)
        vertex_bytes = 0
        index_bytes = 0
        device_bytes = 0
        record_bytes = 0
        # Rows whose entry draws through an already uploaded buffer set. The device holds
        # one set per distinct payload, so the byte account is kept per set while the row
        # account stays per row: 146 leaves of tier D are 146 rows and 3 buffer sets, and a
        # reply that called that 2 990 795 520 device bytes was describing the copy, not
        # the memory.
        counted_sets = set()
        buffer_sets = 0
        # The vertex pitch belongs to dev2's layout and is read from ``atreeviewer.render.geometry``,
        # so a widened vertex cannot turn the uploaded byte count into a number that quietly stops
        # matching the device.  The literal is the pre-layout answer, kept for a session with no
        # render layer at all -- which cannot upload anything, so it only reaches the reply shape.
        vertex_stride = int(getattr(geometry_module, "VERTEX_STRIDE", 0) or 128)
        # dev2 publishes no byte-width symbol for an index element, so this one follows the dtype
        # its own upload path builds (contract section 4: "indexed triangles with uint32
        # indices").  Asking ``getattr(geometry_module, "INDEX_ELEMENT_BYTES", 0) or 4`` read as a
        # number taken from the render layer while it was a literal that no layout change could
        # move (10.73).
        index_stride = INDEX_ELEMENT_BYTES
        vertices = 0
        indices = 0
        notes: List[str] = []
        for item in items:
            geometry = item["geometry"]
            gpu = geometry
            if cache is not None and hasattr(cache, "upload"):
                try:
                    gpu = cache.upload(geometry, item["transform"],
                                       self._voxel_granularity)
                except Exception as exc:
                    raise CommandError(
                        "geometry upload failed for representation %d: %s: %s"
                        % (int(item["representation_index"]), type(exc).__name__, self._one_line(exc))
                    )
                vertex_bytes += int(getattr(gpu, "vertex_count", 0)) * vertex_stride
                index_bytes += int(getattr(gpu, "index_count", 0)) * index_stride
                vertices += int(getattr(gpu, "vertex_count", 0))
                indices += int(getattr(gpu, "index_count", 0))
                # ``byte_size`` is dev2's own tally of the buffers this entry draws with, which
                # includes the compute backend's voxel record buffer -- the same payload the
                # box expansion repeats over eight corners. Vertex times stride cannot see it,
                # so the difference is reported as its own number rather than dropped: a voxel
                # representation measured 154176 bytes this way against the 166848 the device held.
                #
                # It is counted once per shared set. An entry that joined a payload another
                # row already uploaded has ``buffers`` set to that payload's set, so the two
                # rows answer to one allocation and one device bill.
                entry_bytes = int(getattr(gpu, "byte_size", 0) or 0)
                shared = getattr(gpu, "buffers", None)
                set_key = id(shared) if shared is not None else ("sole", id(gpu))
                if set_key not in counted_sets:
                    counted_sets.add(set_key)
                    buffer_sets += 1
                    device_bytes += entry_bytes
                    record_bytes += max(
                        0, entry_bytes
                        - int(getattr(gpu, "vertex_count", 0)) * vertex_stride
                        - int(getattr(gpu, "index_count", 0)) * index_stride)
                notes.extend(str(note) for note in _as_list(getattr(gpu, "notes", [])))
            if geometry_module is not None and hasattr(geometry_module, "RenderItem"):
                # Positional on purpose: NAMING 3.5 freezes the field order of dev7's RenderItem as
                # (geo, node, representation_index), so the call states the contract it relies on
                # without claiming a field spelling dev7 renames in its own layer.  Reordering that
                # dataclass is a contract change, not a private edit.
                prepared.append(geometry_module.RenderItem(gpu, int(item["node"]), int(item["representation_index"])))
            else:
                prepared.append(gpu)
        uploaded = {
            "vertex_bytes": vertex_bytes,
            "index_bytes": index_bytes,
            "voxel_record_bytes": record_bytes,
            "device_bytes": device_bytes,
            "buffer_sets": buffer_sets,
            "items": len(prepared),
            "vertices": vertices,
            "indices": indices,
        }
        # Contract 9.5: a reader has to be able to tell "these are all the notes" from
        # "the reply was cut short here", so the trim says how much it dropped instead of
        # quietly handing back four of them.  It belongs to the upload tally, so it is
        # memoed with it: the same rows carry the same notes.
        if len(notes) > GEOMETRY_NOTES_IN_REPLY:
            uploaded["notes"] = notes[:GEOMETRY_NOTES_IN_REPLY] + [
                "%d further geometry note(s) not shown in this reply"
                % (len(notes) - GEOMETRY_NOTES_IN_REPLY)
            ]
        else:
            uploaded["notes"] = list(notes)
        return prepared, uploaded

    def _finish_renderer_push(self, renderer: Any, prepared: List[Any],
                              width: int, height: int) -> None:
        """Push the prepared rows plus camera, channel, materials, overlay and tint.

        Always runs, memo or no memo: these setters are the cheap half of the frame, and
        each of them is gated where it lands -- ``set_items`` on the renderer's draw
        signature, ``set_materials`` on the material revision -- so an unchanged frame
        costs the calls and not the work they would have done.
        """
        set_camera = getattr(renderer, "set_camera", None)
        if set_camera is None:
            raise CommandError("the active renderer has no set_camera (contract section 4)")
        view, proj, eye = self.camera_matrices(width, height)
        set_camera(view, proj, eye)
        set_channel = getattr(renderer, "set_channel", None)
        if set_channel is not None:
            set_channel(self._channel)
        set_mode = getattr(renderer, "set_vertex_color_mode", None)
        if set_mode is not None:
            set_mode(self._vertex_color_mode)
        backend = getattr(renderer, "set_voxel_backend", None)
        if callable(backend):
            try:
                backend(self._voxel_backend)
            except Exception as exc:
                raise CommandError(
                    "the renderer refused voxel backend '%s': %s" % (self._voxel_backend, self._one_line(exc))
                )
        # The buffers above were already built for this granularity; the renderer only
        # needs the name so its own report and any overlay text can agree with them.
        # A renderer without the setter is refused in ``set_voxel_granularity``, so a
        # frame can never carry a granularity the draw path does not know about.
        granularity = getattr(renderer, "set_voxel_granularity", None)
        if callable(granularity):
            try:
                granularity(self._voxel_granularity)
            except Exception as exc:
                raise CommandError(
                    "the renderer refused voxel granularity '%s': %s"
                    % (self._voxel_granularity, self._one_line(exc))
                )
        # The ARP request, replayed before the draw list is built: the seam is getattr
        # guarded on both members, so a renderer that has never heard of ARP (the stub, an
        # older build) stays a legal frame target and simply answers the switch as refused
        # in ``arp_availability``.  Params first, switch last, so a renderer is never left
        # holding the branch armed on a table it has not been given.
        arp_params = getattr(renderer, "set_arp_params", None)
        if callable(arp_params) and (
                self._arp_enabled or self._arp_state != self._arp_defaults()):
            try:
                arp_params(dict(self._arp_state))
            except Exception as exc:
                raise CommandError(
                    "the renderer refused the arp state: %s" % self._one_line(exc))
        arp_switch = getattr(renderer, "set_arp_enabled", None)
        if callable(arp_switch):
            try:
                arp_switch(bool(self._arp_enabled))
            except Exception as exc:
                raise CommandError(
                    "the renderer refused arp enable: %s" % self._one_line(exc))
        # Materials first, draw list last: _rebuild_draws skips an item whose
        # material bind group is missing, so handing it the item list before the
        # table would silently draw an empty frame.
        set_materials = getattr(renderer, "set_materials", None)
        if set_materials is not None and self._materials is not None:
            try:
                rows = self.renderer_materials()
            except Exception as exc:
                raise CommandError(
                    "the material table cannot be read for the renderer (%s: %s)"
                    % (type(exc).__name__, self._one_line(exc))
                )
            try:
                set_materials(rows)
            except Exception as exc:
                raise CommandError(
                    "the renderer refused the material table (%s: %s); every representation would draw with "
                    "material_index -1, so this frame is not reported"
                    % (type(exc).__name__, self._one_line(exc))
                )
        set_items = getattr(renderer, "set_items", None)
        if set_items is None:
            raise CommandError("the active renderer has no set_items (contract section 4)")
        set_items(prepared)
        # The overlay needs its source and selection on every frame, not only when
        # the flag moved: the selection can change between two renders (10.3).
        self._apply_debug_overlay()
        # Same rule for the tint: a switch set before the first frame is ``pending``
        # here, and a request that outlived a rebind needs its flag back on the
        # renderer that answered the frame.
        self._apply_selection_highlight()

    def renderer_materials(self) -> Any:
        """The material table in the shape the render layer can read.

        ``atreeviewer.core.materials.MaterialTable`` exposes its rows only
        through ``names`` and ``params(index)``, while the render side looks for
        a ``materials``/``params``/``entries`` list or an iterable (see
        ``render/materials_gpu._iter_materials``). Handing over the object as is
        yields an empty entry list and, because a missing material bind group
        skips the item, an empty frame. The normalized rows keep the same values
        and stay a faithful view of the table, and the table itself is passed
        through unchanged as soon as it exposes a readable list.
        """
        table = self._materials
        if table is None:
            return None
        for name in ("materials", "params", "entries"):
            if isinstance(getattr(table, name, None), (list, tuple)):
                return table
        if hasattr(table, "__iter__"):
            try:
                if list(iter(table)):
                    return table
            except TypeError:
                pass
        return self.materials()

    def _read_frame(self, renderer: Any) -> Optional[np.ndarray]:
        """Pixel download: the real renderer path first, the stub's alias second."""
        for name in ("read_pixels", "read_rgba"):
            reader = getattr(renderer, name, None)
            if callable(reader):
                try:
                    return np.asarray(reader(), np.uint8)
                except Exception as exc:
                    raise CommandError("pixel readback failed: %s: %s" % (type(exc).__name__, self._one_line(exc)))
        return None

    def _validated_frame(self, array: Optional[np.ndarray], width: int, height: int) -> np.ndarray:
        if array is None:
            raise CommandError("the active renderer cannot return pixels (contract section 4, offscreen)")
        if array.ndim == 2:
            array = array[:, :, None]
        if array.ndim != 3 or array.shape[2] not in (1, 3, 4):
            raise CommandError("the renderer returned shape %s, expected (H,W,3) or (H,W,4)" % (array.shape,))
        if (int(array.shape[0]), int(array.shape[1])) != (int(height), int(width)):
            if array.size != int(height) * int(width) * int(array.shape[2]):
                raise CommandError(
                    "the renderer returned %dx%d pixels, expected %dx%d"
                    % (array.shape[1], array.shape[0], width, height)
                )
            array = array.reshape(height, width, array.shape[2])
        if array.shape[2] == 1:
            array = np.repeat(array, 3, axis=2)
        return array

    def _frame_pixels(self, array: Optional[np.ndarray], width: int, height: int) -> Dict[str, Any]:
        """Measure the frame that was just drawn. The renderer is the only source."""
        frame = self._validated_frame(array, width, height)
        try:
            camera_view, camera_proj, _eye = self.camera_matrices(width, height)
        except Exception:
            camera_view = camera_proj = None
        stats = self._frame_stats(frame, camera_view, camera_proj)
        stats["format"] = "%dx%dx%d" % (frame.shape[1], frame.shape[0], frame.shape[2])
        stats["source"] = "renderer"
        return stats

    @staticmethod
    def _frame_stats(array: np.ndarray, view: Optional[np.ndarray] = None,
                     proj: Optional[np.ndarray] = None) -> Dict[str, Any]:
        """Everything a pixel assertion needs, measured from the downloaded frame.

        The background gradient of contract section 4 is analytic and anchored to the
        camera, so the expected ramp is taken from the shared CPU model
        (``atreeviewer.render.background``) for this frame's view/projection, not
        from a screen locked constant. The model is the per pixel elevation of the view
        ray, which dips toward the corners, so the expectation is a whole frame rather
        than one value per row. It carries the shader's dither too (contract 10.40), which
        is one byte peak to peak and well inside the tolerance either way; modelling it
        keeps ``max_background_deviation`` a statement about the picture rather than about
        the noise. A pixel that leaves it by more than
        BACKGROUND_TOLERANCE is geometry. The hashes make two frames comparable without
        shipping the buffer in the reply.
        """
        height, width = int(array.shape[0]), int(array.shape[1])
        rgb = array[:, :, :3].astype(np.int32)
        try:
            from atreeviewer.render import background as _bgmodel
            expected = _bgmodel.expected_bytes(height, width, view, proj)
        except Exception:
            expected = None
        if expected is None:
            rows = np.arange(height, dtype=np.float64)
            ramp = np.repeat((1.0 - rows / max(height - 1, 1))[:, None], width, axis=1)
            expected = np.empty((height, width, 3), np.float64)
            for channel in range(3):
                top = float(BACKGROUND_TOP[channel])
                bottom = float(BACKGROUND_BOTTOM[channel])
                expected[:, :, channel] = bottom + (top - bottom) * ramp
        deviation = np.abs(rgb - expected)
        mask = deviation.max(axis=2) > BACKGROUND_TOLERANCE
        covered = mask.reshape(height, -1)
        coverage = float(mask.mean())
        top_row = rgb[0]
        bottom_row = rgb[height - 1]
        foreground = rgb[mask]
        quantized = (foreground >> 4).astype(np.int64) if foreground.size else np.zeros((0, 3), np.int64)
        histogram: Dict[str, int] = {}
        levels = 0
        if quantized.size:
            keys, counts = _unique_row_counts(quantized)
            levels = int(keys.shape[0])
            order = np.argsort(-counts, kind="stable")[:8]
            histogram = {"%d_%d_%d" % (int(keys[i][0]), int(keys[i][1]), int(keys[i][2])): int(counts[i]) for i in order}
        return {
            "width": width,
            "height": height,
            "coverage": round(coverage, 5),
            "covered_pixels": int(mask.sum()),
            "signature": _digest(rgb.tobytes()),
            "foreground_signature": _digest(foreground.tobytes()),
            "foreground_histogram": histogram,
            # The histogram is the eight commonest 4-bit levels, so its total is short of
            # the truth on any frame with anti-aliased edges. Without the real count a
            # reader sums eight buckets and reports the frame's colour variety as 8.
            "foreground_levels": levels,
            "foreground_histogram_cap": 8,
            "top_row_rgb": [int(v) for v in np.median(top_row, axis=0)],
            "bottom_row_rgb": [int(v) for v in np.median(bottom_row, axis=0)],
            # The camera-anchored model of the ramp, so a downstream assertion can
            # reconstruct the expected band without re-deriving the camera. Summarised
            # the way the measured rows beside it are: the elevation ramp dips toward the
            # corners, so a row has a profile across its width, and the median is what
            # both sides of the comparison report.
            "background_top": [int(round(float(v))) for v in np.median(expected[0], axis=0)],
            "background_bottom": [int(round(float(v))) for v in np.median(expected[height - 1], axis=0)],
            "view": [float(v) for v in np.asarray(view, np.float64).reshape(-1)] if view is not None else None,
            "proj": [float(v) for v in np.asarray(proj, np.float64).reshape(-1)] if proj is not None else None,
            "max_background_deviation": int(deviation.max()),
            "background_rows": int((~covered).all(axis=1).sum()),
            "mean_rgb": [int(round(float(v))) for v in rgb.reshape(-1, 3).mean(axis=0)],
        }

    def _write_png(self, array: Optional[np.ndarray], png_path: str, width: int, height: int) -> str:
        frame = self._validated_frame(array, width, height)
        target = os.path.abspath(png_path)
        directory = os.path.dirname(target)
        if directory:
            os.makedirs(directory, exist_ok=True)
        module = _optional("offscreen")
        if module is not None:
            module.save_png(frame, target.replace("\\", "/"))
        else:
            from PIL import Image

            Image.fromarray(frame, mode="RGBA" if frame.shape[-1] == 4 else "RGB").save(target)
        return target.replace("\\", "/")

    # -- frame facade surface (contract section 10.2) --------------------------------

    def render_to_target(
        self,
        width: int,
        height: int,
        view: Optional[Any] = None,
        pixel_format: str = "",
        pixel_evidence: bool = True,
    ) -> Dict[str, Any]:
        """Draw one frame and return the measured reply (``ms``, ``width``,
        ``height``, ``pixels.coverage``).

        With no ``view`` the frame goes into the renderer's own offscreen target,
        which is what ``read_pixels`` can download, so the numbers describe the frame
        that was actually drawn.  A canvas view handed in by the GUI is attached
        through dev2's ``attach_target`` and detached again on every exit path: a
        swapchain the caller destroys afterwards can then never be submitted to a
        second time.  Because only the internal target is readable, an attached
        request that wants its pixels measured draws the canvas frame and then the
        same scene offscreen, so the pixel evidence in the reply is never a stale
        backbuffer.

        ``pixel_evidence`` (ruling 10.32, interface 3) decides whether that second,
        measurement-only draw happens at all: an unmeasured attached request draws the
        canvas frame and nothing else, and the reply carries ``"pixel_evidence": false``
        with one draw counted.  Every readback submit this door makes belongs to the one
        frame whose pixels the caller asked for, which is what dev2's renderer memo counts
        as one download per presented frame.

        This is the door the UI paints through: ``ui/viewport_tab.py`` asks the facade for
        ``render_to_target`` on resize and on the frame debt, so the startup gradient the
        user sees is produced by this method, with no asset in hand, through the same code
        the ``render`` verb uses (requirement 1 plus 4.3).  The pump side of that pair is
        dev3's call to pass ``pixel_evidence=False``; the default keeps every existing
        caller, including contract 10.2's ``pixels.coverage``, answering exactly as before.
        """
        self.require_frame_session()
        width = int(width)
        height = int(height)
        renderer = self._ensure_renderer(width, height)
        attached = False
        if view is not None:
            attach = getattr(renderer, "attach_target", None)
            if callable(attach):
                try:
                    attach(view, width, height, str(pixel_format or ""))
                    attached = True
                except Exception as exc:
                    raise CommandError("attach_target refused the view: %s: %s" % (type(exc).__name__, self._one_line(exc)))
            else:
                self.last_error = "attach_target is missing on %s, drawing offscreen" % self._bound_renderer_name()
        draws = 0
        try:
            if attached and pixel_evidence:
                # The canvas frame is what the user sees; its numbers are overwritten by the
                # offscreen reply, so measuring it would buy a download nobody reads.
                self.render(width, height, pixel_evidence=False)
                draws += 1
            payload = self.render(width, height, pixel_evidence=bool(pixel_evidence))
            draws += 1
        finally:
            if attached:
                detach = getattr(renderer, "detach_target", None)
                if callable(detach):
                    try:
                        detach()
                    except Exception as exc:
                        self.last_error = "detach_target: %s" % self._one_line(exc)
        payload["attached"] = attached
        payload["draws"] = draws
        return payload

    def last_frame_ms(self) -> Optional[float]:
        """CPU wall clock ms of the last frame this session really drew.

        Ruling 10.32: the number is the whole frame, not the submit bracket.  It covers the
        draw list, the geometry and material push, the camera set, ``renderer.render()`` and -
        for a frame that asked for pixel evidence - the pixel download and the frame
        statistics.  What it cannot cover is the work of putting the picture on the screen:
        the Qt paint event and the bitmap blit belong to ``atreeviewer/ui`` (the bitmap route
        ruling 10.32 keeps), and the command transport and JSON write belong to the caller.
        """
        return None if self._last_frame_ms is None else float(self._last_frame_ms)

    def last_gpu_wait_ms(self) -> Optional[float]:
        """Device ms of the last frame that was waited on, or ``None`` when none was.

        The device-side sibling of :meth:`last_frame_ms`, and it keeps that method's shape
        rather than its floor: ``last_frame_ms`` answers ``0.0`` for a session that never
        painted because the process genuinely spent nothing, whereas a frame nobody blocked on
        has no GPU number at all, and contract 9.5 forbids dressing that up as a zero.  The
        renderer only fills the lane when a caller armed the completion sentinel, which the
        frame door does and the paint path deliberately does not.
        """
        renderer = self.renderer
        getter = getattr(renderer, "last_gpu_wait_ms", None)
        if not callable(getter):
            return None
        try:
            value = getter()
        except Exception:
            return None
        return float(value) if isinstance(value, (int, float)) else None

    # -- describe -----------------------------------------------------------------------

    def node_summary(self, node: int) -> Dict[str, Any]:
        """dev1's per node summary, forwarded (contract 10.2).

        ``AtreeResource.node_summary`` owns the key set; ``_node_summary`` only
        composes the same answer while that member is missing, so the CLI, the
        ``describe`` reply and the UI inspector all read one derived row.
        """
        resource = self.require_resource()
        return self._node_summary(self._check_node(resource, node))

    def representation_summary(self, index: int) -> Dict[str, Any]:
        """dev1's per representation summary for the row a node draws (10.2, NAMING A73)."""
        resource = self.require_resource()
        rep = int(index)
        try:
            total = int(resource.representation_count())
        except Exception:
            total = 0
        if rep < 0 or (total and rep >= total):
            raise CommandError(
                "no representation %d in this asset (%d representations)" % (rep, total)
            )
        return self._representation_summary(rep)

    def describe(self, node: Optional[int] = None, ref: Any = None) -> Dict[str, Any]:
        """Asset detail for the UI inspector and the CLI, JSON safe and ASCII.

        A report, so it publishes nothing (ruling 10.77, the rule 10.69 set for the status
        line applied to this verb): ``describe <node> <representation>`` answers for the
        representation it was handed without recording it as the node's pick, without adding
        the node to the selection and without a notification.  The reply keeps both answers in
        view -- ``representation`` is what this call describes, ``published_representation`` is
        what the session will draw -- and ``requested`` says which of the two the caller asked
        for, so a read that named another level cannot be mistaken for a pick that made it
        current.  Both carry a row number of the representation table, the same value
        ``representations`` calls ``representation_index`` in its rows (NAMING B16/Q7: the short
        key here matches the sibling ``node`` key, which is a bare index too).
        """
        resource = self.require_resource()
        if node is None:
            summary = self.summary()
            return {
                "target": "session",
                "backend": self.resource_backend,
                "path": summary.get("path"),
                "summary": summary,
                "selection": self.selected_nodes(),
                "channel": self._channel,
                "camera": self.camera_state(),
                "state": self.state(),
                "metrics": self.metrics(),
            }
        index = self._check_node(resource, node)
        row = self.node_row(index)
        published = self.chosen_representation(index)
        requested = None
        if ref is not None:
            requested = int(self._match_representation(index, ref)["representation_index"])
        representation = published if requested is None else requested
        data: Dict[str, Any] = {
            "target": "node",
            "node": index,
            "node_summary": self._node_summary(index, row),
            "representation": representation,
            "published_representation": published,
            "requested": requested,
            "representation_summary": (
                None if representation is None else self._representation_summary(representation)
            ),
            "state": self.state(),
            "metrics": self.metrics(),
        }
        return data

    def _node_summary(self, node: int, row: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        resource = self.require_resource()
        own = getattr(resource, "node_summary", None)
        if callable(own):
            try:
                value = own(int(node))
                if isinstance(value, dict):
                    return {str(key): _json_safe(item) for key, item in value.items()}
            except Exception as exc:
                self.last_error = "node_summary: %s" % self._one_line(exc)
        row = row if row is not None else self.node_row(int(node))
        out = {key: _json_safe(value) for key, value in row.items()}
        out["transform"] = [
            [float(v) for v in np.asarray(resource.node_transform(int(node)), np.float32).reshape(4, 4)[r]]
            for r in range(4)
        ]
        return out

    def _representation_summary(self, index: int) -> Dict[str, Any]:
        """One representation row, rebuilt from the names dev1 publishes (NAMING A74, B17).

        The row's own record answers the counts; the two ``owner_`` keys come from the node
        table, because that is the only place the format states who references a representation.
        The instance table carries no ownership column, so nothing here consults one: the
        version gate admits this format's rows and nothing else.
        """
        resource = self.require_resource()
        own = getattr(resource, "representation_summary", None)
        if callable(own):
            try:
                value = own(int(index))
                if isinstance(value, dict):
                    return {str(key): _json_safe(item) for key, item in value.items()}
            except Exception as exc:
                self.last_error = "representation_summary: %s" % self._one_line(exc)
        index = int(index)
        try:
            rec = resource.representation(index)
        except Exception as exc:
            raise CommandError(
                "no representation %d in this asset: %s" % (index, self._one_line(exc))
            )
        out: Dict[str, Any] = {
            "representation": index,
            "kind": "voxel" if resource.is_voxel_representation(index) else "mesh",
            "space": self._representation_space(index),
            "lod_error": float(rec["lod_error"]),
            "num_verts": int(rec["num_verts"]),
            "num_tris": int(rec["num_tris"]),
            "num_voxels": int(rec["num_voxels"]),
            "num_bricks": int(rec["num_bricks"]),
            "num_material_ranges": int(rec["num_material_ranges"]),
            "attribute_stride": int(rec["attribute_stride"]),
            "attribute_offset": int(rec["attribute_offset"]),
            "decode_info_index": int(rec["decode_info_index"]),
            "materials": [],
            "decoded": index in getattr(resource, "_geometry_cache", {}),
        }
        for key, getter in (
            ("owner_node", lambda: resource.representation_owner_node(index)),
            ("owner_instance", lambda: resource.representation_owner_instance(index)),
        ):
            try:
                value = getter()
            except Exception:
                continue
            out[key] = None if value is None else int(value)
        try:
            ids = resource.material_ids_of_representation(index)
            out["materials"] = sorted({int(value) for value in np.asarray(ids).reshape(-1).tolist()})
        except Exception as exc:
            self.last_error = "material_ids_of_representation: %s" % self._one_line(exc)
        try:
            info = resource.decode_info(index)
            out["uv_scale"] = [float(v) for v in np.asarray(info["uv_scale"]).reshape(-1)[:2]]
            out["uv_bias"] = [float(v) for v in np.asarray(info["uv_bias"]).reshape(-1)[:2]]
        except Exception:
            pass
        return out

    def state(self) -> Dict[str, Any]:
        """Viewer state that is not part of the asset."""
        return {
            "channel": self._channel,
            "vertex_color_mode": self._vertex_color_mode,
            "requested_voxel_backend": self._voxel_backend,
            "requested_voxel_granularity": self._voxel_granularity,
            "debug_layers": {name: bool(self._debug_layers.get(name, False)) for name in protocol.DEBUG_LAYERS},
            "selection_highlight": bool(self._selection_highlight),
            "layout": self.layout,
            "tabs": len(self.tabs),
            "selected": self.selected_nodes(),
            "drawn": self.drawn_nodes(),
            "drawn_count": len(self._drawn),
            "materials": self.material_names(),
        }

    def _arp_metric_fields(self, section: Any) -> Dict[str, Any]:
        """The ARP half of ``metrics``, in the MSAA lanes' asked/actual/why shape.

        ``section`` is ``renderer.stats()["arp"]``.  Absent is a renderer that has no seam at
        all -- an injected stand-in, a build before ARP -- and it answers with nulls, not with
        zeros, because a zero reads as a measurement of "off" that nobody took (10.71).  The
        session's own switch is the exception: the controller knows what it asked for whatever
        the renderer reports, and that is the whole point of publishing the pair.
        """
        block = section if isinstance(section, dict) else {}
        asked = bool(block.get("asked")) if block else bool(self._arp_enabled)
        return {
            "arp_enabled": bool(block.get("enabled", self._arp_enabled)) if block
            else bool(self._arp_enabled),
            "arp_asked": asked,
            "arp_active": bool(block.get("active")) if block else None,
            "arp_reason": str(block.get("reason") or "") if block else None,
            "arp_frames": block.get("frames") if block else None,
            "arp_convergence": block.get("convergence_frames") if block else None,
            "arp_samples": block.get("samples") if block else None,
        }

    def _renderer_stats(self) -> Dict[str, Any]:
        """One fetch of the renderer's own report, ``{}`` when nobody answers it.

        A session with no renderer, one injected as a stand-in, and a ``stats()`` that raises
        all answer the same way: an empty dict, which every reader below turns into nulls or
        into the ``{"reported": False}`` shape 10.71 asks for. Never a zeroed report.
        """
        getter = getattr(self.renderer, "stats", None) if self.renderer is not None else None
        if not callable(getter):
            return {}
        try:
            return dict(getter())
        except Exception:
            return {}

    def _arp_stats_block(self, stats: Dict[str, Any]) -> Dict[str, Any]:
        """The ``stats`` reply's ``arp`` lane: the renderer's ARP block, carried through.

        The forwarding is the geometry block's method -- read the renderer's own report and
        hand the caller its fields, with the session adding nothing it did not measure -- and
        it exists because a caller of ``stats`` could not read a stage at all before it. The
        block answers ``{"reported": False}`` for both ``stages`` and a renderer with no ARP
        seam: the lane not having been asked is not a lane that measured nothing.

        One key is left behind on purpose. ``pipeline.stages`` is each stage object's live
        report, and a live report names textures, buffers and bind groups (``shadow`` keeps the
        identity of what it last painted for), which have no form in a reply whose transport
        is strict JSON. The curated, wire-safe per stage lane the renderer builds as
        ``stats()["arp"]["stages"]`` is the one the reply carries, and it is right beside it.
        """
        block = stats.get("arp")
        block = dict(block) if isinstance(block, dict) else {}
        pipeline = block.get("pipeline")
        if isinstance(pipeline, dict):
            pipeline = dict(pipeline)
            pipeline.pop("stages", None)
            block["pipeline"] = pipeline
        block.setdefault("stages", {"reported": False})
        block.setdefault("notes", None)
        return block

    def metrics(self, renderer_stats: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Contract section 9.5: unmeasured values are None, never a zero.

        ``renderer_stats`` is the report a caller has already fetched, taken once by the
        ``stats`` reply so that the ``metrics`` block and the ``arp`` block describe one frame
        instead of two reads of a renderer that keeps drawing between them.
        """
        renderer = self.renderer
        stats = (dict(renderer_stats) if isinstance(renderer_stats, dict)
                 else self._renderer_stats())
        geometry_stats = stats.get("geometry") if isinstance(stats.get("geometry"), dict) else {}
        material_stats = stats.get("materials") if isinstance(stats.get("materials"), dict) else {}
        return {
            "frames": stats.get("frames"),
            "last_frame_ms": stats.get("last_frame_ms"),
            "last_submit_ms": stats.get("last_submit_ms"),
            # The device lane beside the two CPU lanes above.  ``last_frame_ms`` and
            # ``last_submit_ms`` are wall clocks this process spent; ``last_gpu_wait_ms`` is
            # how long the submitted frame took the GPU to retire, and it is ``None`` whenever
            # no frame was waited on -- which includes a renderer that never drew, so the key
            # shape matches the three MSAA lanes below and contract 9.5's rule that nobody
            # looks is not the same statement as the device was instant.
            "last_gpu_wait_ms": stats.get("last_gpu_wait_ms"),
            "gpu_wait_measured": stats.get("gpu_wait_measured"),
            "gpu_wait_probe": stats.get("gpu_wait_probe"),
            "sample_format": stats.get("sample_format"),
            "srgb_target": stats.get("srgb_target"),
            # MSAA is a fixed request (``render/device.MSAA_SAMPLES``), not a setting, so
            # the reply has to state the outcome, and it states it from two lanes a reader
            # can attribute. The first three keys are the renderer's own measurements, read
            # from the same report as ``sample_format`` above. The last two come from the
            # device report, and both lanes share one precondition: ``_device_report`` is
            # filled only inside ``_create_renderer``, so an injected or stub renderer -- or
            # no renderer at all -- leaves all five keys null (measured on a fresh
            # stub session, every one reads None). Null therefore means "nobody looked",
            # which is why ``msaa_note`` cannot be merged with ``msaa_fallback``: the
            # empty note is the probe's own grant of 4x, a null note is no probe.
            "msaa_requested": stats.get("msaa_requested"),
            "msaa_samples": stats.get("msaa_samples"),
            "msaa_fallback": stats.get("msaa_fallback"),
            # The ARP lane in the same asked/actual/why shape (SPEC 7.1).  The block comes
            # from the renderer, so a renderer that has no ARP seam at all -- an injected
            # stand-in, an older build -- leaves every key null rather than zero: null is
            # "nobody answered", which is the reading 10.71 requires for an unmeasured value.
            **self._arp_metric_fields(stats.get("arp")),
            "device_msaa_samples": self._device_report.get("msaa_samples"),
            "msaa_note": self._device_report.get("msaa_note"),
            "renderer_alpha_clip": stats.get("alpha_clip"),
            "adapter": self._device_report.get("summary"),
            "gpu_backend": self._device_report.get("backend"),
            # How the adapter was reached, not only which one answered: a fallback or
            # catalog-order pick reads differently from a discrete GPU the runtime chose.
            "adapter_selection": self._device_report.get("selection") or None,
            "vertex_bytes_uploaded": self._uploaded.get("vertex_bytes"),
            "index_bytes_uploaded": self._uploaded.get("index_bytes"),
            "voxel_record_bytes_uploaded": self._uploaded.get("voxel_record_bytes"),
            "device_bytes_uploaded": self._uploaded.get("device_bytes"),
            # How many distinct device buffer sets the frame's rows read. Equal to
            # ``items`` when nothing is shared and to the payload count when it is, which is
            # the difference a viewer can see: the rows are the draws, the sets are the memory.
            "buffer_sets_uploaded": self._uploaded.get("buffer_sets"),
            "geometry_uploads": geometry_stats.get("uploads"),
            "geometry_cache_hits": geometry_stats.get("hits"),
            "geometry_cache_stale": geometry_stats.get("stale"),
            "geometry_evictions": geometry_stats.get("evicted"),
            "geometry_evicted_bytes": geometry_stats.get("evicted_bytes"),
            "geometry_cache_entries": geometry_stats.get("entries"),
            "geometry_live_bytes": geometry_stats.get("live_bytes"),
            # The device buffers the cache uploaded and the entries that joined one instead of
            # uploading another. ``geometry_uploads`` minus these two is a hit; ``shares`` is a
            # placement drawn from bytes a neighbour already put on the device, which is what
            # stopped tier D's leaf frame paying 146 copies of 3 payloads.
            "geometry_buffer_sets": geometry_stats.get("sets"),
            "geometry_buffer_shares": geometry_stats.get("shares"),
            "geometry_max_bytes": geometry_stats.get("max_bytes"),
            # The host side packed-stream memo. A wall time on a GPU shared with other
            # agents cannot show that a cache engaged, so the rebuild the memo skipped is
            # counted: ``geometry_payload_packs`` says how many times the box expansion
            # really ran, and a frame whose draw set did not change new geometry must not
            # raise it.
            "geometry_payload_packs": geometry_stats.get("payload_packs"),
            "geometry_payload_reuses": geometry_stats.get("payload_reuses"),
            "geometry_payload_stale": geometry_stats.get("payload_stale"),
            "geometry_payload_evictions": geometry_stats.get("payload_evictions"),
            "geometry_payload_entries": geometry_stats.get("payload_entries"),
            "geometry_payload_bytes": geometry_stats.get("payload_bytes"),
            "geometry_payload_max_bytes": geometry_stats.get("payload_max_bytes"),
            #: Contract 10.32, controller side: the draw-row memo is judged by these two,
            #: not by a frame time.  A still scene must build once and then only hit.
            "render_item_builds": int(self._render_item_builds),
            "render_item_hits": int(self._render_item_hits),
            "draw_push_builds": int(self._draw_push_builds),
            "draw_push_hits": int(self._draw_push_hits),
            "material_decodes": material_stats.get("decodes"),
            "material_texture_bytes": material_stats.get("texture_bytes"),
            # Contract 9.5 with 10.73: these three are measurements, so they read the
            # renderer's own report and nothing else -- the same reporters the frame reply
            # uses, which is what makes the two answerable against each other.  A session
            # with no renderer, or one that cannot say, answers null; the request the
            # session holds lives in ``state()`` under ``requested_*``.
            "voxel_backend": self._reported_voxel_backend(renderer),
            "voxel_granularity": self._reported_voxel_granularity(renderer),
            "debug_layers": self._reported_debug_layers(renderer),
            "last_render_ms": self._stats.get("last_render_ms"),
            "last_load_ms": self._stats.get("last_load_ms"),
        }

    # -- stats ---------------------------------------------------------------------------

    def stats(self) -> Dict[str, Any]:
        with self._async_lock:
            record = self._async
        renderer_stats = self._renderer_stats()
        pending = None
        if record is not None:
            pending = {
                "path": str(record["path"]).replace("\\", "/"),
                "state": record.get("state", "running"),
                "error": record.get("error", ""),
                "running": bool(record["thread"].is_alive()),
            }
        return {
            "backends": self.backends(),
            "loaded": self.path.replace("\\", "/") if self.path else "",
            "channel": self._channel,
            "layout": self.layout,
            "tabs": len(self.tabs),
            "selected": self.selection.nodes(),
            "materials": len(self.material_names()),
            "loads": self._loads,
            "renders": self._renders,
            "errors": self._errors,
            "commands": dict(self._counters),
            "command_ms": {key: round(value, 3) for key, value in self._timings.items()},
            "command_peak_ms": {key: round(value, 3) for key, value in self._peaks.items()},
            "session_s": round(time.time() - self._session_start, 3),
            "camera": self.camera_state() if self._camera is not None else {},
            "state": self.state(),
            "metrics": self.metrics(renderer_stats),
            # The ARP block, forwarded: the asked/active/why trio, the per stage measurements
            # (the DFAO box census, the shadow bias sizes) and the note sentences that explain
            # an inert switch, all reachable from the reply a caller already asks for. The
            # geometry block above is the same kind of forwarding, one lane of the renderer's
            # own report reaching a caller that has no handle on the renderer.
            "arp": self._arp_stats_block(renderer_stats),
            "pending_load": pending,
            "last_error": self.last_error,
            "counters_total": sum(self._counters.values()),
        }

    def dispose(self) -> None:
        with self._async_lock:
            record = self._async
        if record is not None and record["thread"].is_alive():
            record["thread"].join(timeout=1.0)
        with self._async_lock:
            self._async = None
        # The warm-up thread is joined before the renderer it may be building is dropped,
        # and the session is marked closed before any of that waiting starts: CONTRACT.md
        # section 9.2 orders the canvas teardown for the same reason -- a thread still
        # inside wgpu while the interpreter unwinds is how a clean exit turns into 139.
        # The flag is set without the builder's lock on purpose, so that a worker which
        # has not reached the driver yet can read a closed session and leave.
        self._renderer_closed = True
        with self._warmup_lock:
            warm = self._warmup
            self._warmup = None
        warm_thread = warm["thread"] if isinstance(warm, dict) else None
        warm_go = warm.get("go") if isinstance(warm, dict) else None
        if warm_go is not None and not warm_go.is_set():
            # An armed worker is parked on the event, not on the driver: waking it lets
            # it read the closed session and leave, instead of spending the join on a
            # wait that is already over.
            warm_go.set()
        if warm_thread is not None and warm_thread.is_alive():
            warm_thread.join(timeout=WARMUP_JOIN_TIMEOUT_S)
        # Then the renderer is dropped under the builder's own lock, so a creation cannot
        # land behind the teardown.  The bounded acquire covers the case the join above
        # timed out on: a hung driver is not worth an exit that never finishes, so the
        # renderer goes anyway and a leaked device becomes the smaller failure.
        handed = self._render_lock.acquire(timeout=WARMUP_JOIN_TIMEOUT_S)
        try:
            renderer = self.renderer
            self.renderer = None
        finally:
            if handed:
                self._render_lock.release()
        if renderer is not None:
            closer = getattr(renderer, "dispose", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
        self._last_frame_ms = None
        self._materials = None
        self._material_sources = {}
        self._drawn = set()
        self._picks = {}
        self._render_items_cache = None
        self._draw_push_cache = None
        self._uploaded = {}
        self._depth_sphere = None
        self.resource = None
        self._listeners = []
        self._selection_listeners = []

    # -- dispatch --------------------------------------------------------------------------

    def execute(self, command: protocol.Command) -> Dict[str, Any]:
        """Run one parsed command. This is the single place a failed command is counted.

        Every refusal -- the asset gate, a grammar complaint, a converted internal error --
        raises ``CommandError`` from here, so ``stats.errors`` is exactly one per rejected
        command. It used to be one or two: ``load`` and ``wait`` bumped the counter and then
        raised, ``run_line`` bumped it again for the same reply, and a command refused by the
        asset gate was counted only by ``run_line``. A session that failed to read a file
        reported two errors while a bad node index reported one, so the number could not be
        read as "commands this session refused".
        """
        name = command.name
        self._counters[name] = self._counters.get(name, 0) + 1
        started = time.perf_counter()
        try:
            if name in self.REQUIRES_ASSET:
                self.require_resource()
            result = self._dispatch(name, command)
        except CommandError:
            self._errors += 1
            raise
        except Exception as exc:
            self._errors += 1
            raise CommandError("%s: %s" % (type(exc).__name__, self._one_line(exc)))
        finally:
            elapsed = (time.perf_counter() - started) * 1000.0
            self._timings[name] = round(self._timings.get(name, 0.0) + elapsed, 3)
            self._peaks[name] = round(max(self._peaks.get(name, 0.0), elapsed), 3)
        if name not in ("ping", "help"):
            self._stats["last_%s_ms" % name] = round(elapsed, 3)
        return result

    def _dispatch(self, name: str, command: protocol.Command) -> Dict[str, Any]:
        args = command.args
        if name == "ping":
            return {
                "pong": True,
                "clock": round(time.time(), 3),
                "backend": self.reader_backend(),
                "reader_backend": self.reader_backend(),
                "resource_backend": self.resource_backend,
                "renderer": self.renderer_backend,
            }
        if name == "load":
            if not args:
                raise CommandError("load needs a path, use 'load <file.atree>'")
            return self.load(command.rest(0))
        if name == "load_async":
            if not args:
                raise CommandError("load_async needs a path, use 'load_async <file.atree>'")
            return self.load_async(command.rest(0))
        if name == "wait":
            return self.wait(command.float_at(0, "timeout") if args else None)
        if name == "info":
            return self.summary()
        if name == "describe":
            if not args:
                return self.describe()
            first = command.int_at(0, "node")
            ref = " ".join(args[1:]) if len(args) > 1 else None
            return self.describe(first, ref)
        if name == "nodes":
            return self.nodes(command.int_at(0, "limit") if args else 20)
        if name == "node":
            return self._dispatch_node(command)
        if name == "representations":
            command.require(1)
            node = command.int_at(0, "node")
            items = self.representations(node)
            return {"node": node, "items": items, "count": len(items)}
        if name == "select":
            return self.select_nodes([command.int_at(i, "node") for i in range(len(args))])
        if name == "unselect":
            command.require(1)
            return self.unselect([command.int_at(i, "node") for i in range(len(args))])
        if name == "pick":
            self.require_resource()
            # Section 6 spells the verb ``pick <representation-label-or-index>``, so a lone
            # argument is the representation and the node comes from the selection; the second,
            # node first reading is the extension ``representations <node>`` needs. Both replies
            # name the node they acted on, so the narrower reading is never invisible.  With no
            # argument at all the verb does what section 6 and ``protocol`` say: it restores that
            # node's default, which is the only way back from a level the user has since named.
            selected = self.selected_nodes()
            if len(args) >= 2:
                node = command.int_at(0, "node")
                return self.choose(node, " ".join(args[1:]))
            if len(args) == 1:
                if not selected:
                    raise CommandError("pick needs a node: pass '<node> <representation>' or select a node first")
                return self.choose(selected[-1], args[0])
            if not selected:
                raise CommandError("pick without arguments needs a selected node, run 'select <node>' first")
            return self.choose(selected[-1], None)
        if name == "channel":
            self.require_resource()
            if not args:
                return {
                    "channel": self._channel,
                    "available": self.available_channels(),
                    "all": list(protocol.CHANNELS),
                    "catalog": self.channel_catalog(),
                    "exclusive": True,
                    "vertex_color_modes": list(protocol.COLOR_MODES),
                    "voxel_backends": self.voxel_backends(),
                    "voxel_granularities": self.voxel_granularities(),
                    "debug_layers": self.debug_layers_offered(),
                }
            return self.set_channel(args[0])
        if name == "vertex_color":
            self.require_resource()
            command.require(1)
            return self.set_vertex_color_mode(args[0])
        if name == "voxel_backend":
            self.require_resource()
            command.require(1)
            return self.set_voxel_backend(args[0])
        if name == "voxel_granularity":
            self.require_resource()
            command.require(1)
            return self.set_voxel_granularity(args[0])
        if name == "debug":
            self.require_resource()
            command.require(1)
            # a bare 'debug none' clears the overlay, every other bare target turns it on
            enabled = args[0] != "none"
            if len(args) >= 2:
                if args[1] not in ("on", "off"):
                    raise CommandError("debug state must be on or off, got '%s'" % args[1])
                enabled = args[1] == "on"
            return self.apply_debug_layers(args[0], enabled)
        if name == "highlight":
            # A bare ``highlight`` reads the switch, which is what a bare ``channel``
            # does; only ``on`` and ``off`` land it.  It is not in REQUIRES_ASSET: the
            # switch is a session request with an empty selection as its harmless
            # before-load reading, and that frozen list is the test's pin (10.20).
            if not args:
                return {
                    "enabled": self.selection_highlight(),
                    "renderer": self._bound_renderer_name(),
                    "state": self.selection_highlight_state(),
                }
            if args[0] not in ("on", "off"):
                raise CommandError("highlight state must be on or off, got '%s'" % args[0])
            return self.set_selection_highlight(args[0] == "on")
        if name == "arp":
            # Three shapes off the same verb, and none of them needs an asset: the table is
            # session state the renderer replays into whatever frame comes next, which is
            # the same reading ``highlight`` gets (SPEC 7.3).  ``arp reset <key|all>`` is the
            # one word that is not a key, so it is taken before the grammar is consulted.
            if args and args[0].strip().lower() == "reset":
                return self.reset_arp(args[1] if len(args) > 1 else "all")
            if not args:
                return self.arp()
            if len(args) == 1:
                return self.arp(args[0])
            return self.arp(args[0], command.rest(1))
        if name == "camera":
            command.require(1)
            # ``float`` spells nan, inf and -inf out of the text a user typed, and the orbit
            # camera adds them to itself: one accepted value leaves every later camera reply
            # -- stats included -- carrying a number the protocol has no form for, and only a
            # reload rebuilt the object, because ``fit`` reframes target and distance and
            # leaves ``yaw`` alone (CONTRACT.md 10.76).
            return self.drive_camera(args[0], command.tail_floats(1))
        if name == "render":
            command.require(2)
            png = command.rest(2) if len(args) > 2 else None
            return self.render(command.int_at(0, "width"), command.int_at(1, "height"), png)
        if name == "material":
            return self._dispatch_material(command)
        if name == "tab":
            return self._dispatch_tab(command)
        if name == "layout":
            command.require(1)
            return self.set_layout(args[0])
        if name == "stats":
            return self.stats()
        if name == "help":
            return {"text": protocol.help_text(args[0] if args else None)}
        if name == "quit":
            return {"bye": True}
        raise CommandError("command '%s' is not implemented" % name)

    def _dispatch_node(self, command: protocol.Command) -> Dict[str, Any]:
        """The draw set, which ruling 10.42 made explicit state rather than a by-product.

        ``node`` on its own answers the state, so a session can be audited without an
        argument; ``subtree`` as the last word widens the action to the whole branch, which
        is the explicit bulk form of the row toggle.  There is no cascade to reason about:
        what is drawn is exactly the list ``node drawn`` prints.
        """
        self.require_resource()
        args = command.args
        if not args or args[0] in ("drawn", "list", "state"):
            return self.draw_state()
        sub = args[0]
        if sub not in ("draw", "undraw", "toggle"):
            raise CommandError(
                "unknown node subcommand '%s', expected draw|undraw|toggle|drawn" % sub
            )
        rest = args[1:]
        subtree = bool(rest) and rest[-1] == "subtree"
        if subtree:
            rest = rest[:-1]
        if sub == "draw" and rest and rest[0] == "all":
            return self.draw_all()
        if sub == "draw" and rest and rest[0] == "none":
            return self.undraw_nodes([], everything=True)
        if not rest:
            raise CommandError(
                "node %s needs a node index, use 'node %s <node...> [subtree]'" % (sub, sub)
            )
        nodes = [command.int_at(i, "node") for i in range(1, 1 + len(rest))]
        if sub == "draw":
            return self.draw_nodes(nodes, subtree=subtree)
        if sub == "undraw":
            return self.undraw_nodes(nodes, subtree=subtree)
        return self.toggle_drawn(nodes, subtree=subtree)

    def _dispatch_material(self, command: protocol.Command) -> Dict[str, Any]:
        self.require_resource()
        args = command.args
        if not args or args[0] == "list":
            return self.material_list()
        if args[0] == "show":
            return {"material": self._material_row(command.int_at(1, "material index"))}
        if args[0] == "models":
            return {"models": self.material_models()}
        if args[0] == "autoload":
            return self.autoload_materials(command.rest(1) if len(args) > 1 else "")
        index = command.int_at(0, "material index")
        command.require(2)
        sub = args[1]
        if sub == "map":
            command.require(4)
            return self.set_material_map(index, args[2], command.rest(3))
        if sub == "clear_map":
            command.require(3)
            return self.clear_material_map(index, args[2])
        if sub == "alpha_clip":
            command.require(3)
            return self.set_alpha_clip(index, command.float_at(2, "alpha_clip"))
        if sub == "double_sided":
            command.require(3)
            if args[2] not in ("on", "off"):
                raise CommandError("double_sided state must be on or off, got '%s'" % args[2])
            return self.set_double_sided(index, args[2] == "on")
        if sub == "load":
            command.require(3)
            return self.load_material(index, command.rest(2))
        if sub == "model":
            command.require(3)
            return self.set_material_model(index, command.rest(2))
        if sub == "param":
            command.require(3)
            return self.set_material_param(index, args[2], args[3:])
        if sub == "reset":
            return self.reset_material(index)
        if sub == "show":
            return {"index": index, "material": self._material_row(index)}
        raise CommandError(
            "unknown material subcommand '%s', expected load|model|param|reset|map|clear_map"
            "|alpha_clip|double_sided|show" % sub
        )

    def _dispatch_tab(self, command: protocol.Command) -> Dict[str, Any]:
        args = command.args
        if not args or args[0] == "list":
            return {"tabs": self.tab_list()}
        sub = args[0]
        if sub == "new":
            command.require(2)
            return self.new_tab(args[1], args[2] if len(args) > 2 else None)
        if sub in ("hide", "show"):
            command.require(2)
            return self.set_tab_visible(command.int_at(1, "tab index"), sub == "show")
        raise CommandError("unknown tab subcommand '%s'" % sub)

    def note_error(self) -> None:
        """Count one failed command that reached the session without going through execute.

        That is only :func:`atreeviewer.cli.repl.preload`, which calls :meth:`load` straight
        so ``--load`` costs no extra parse. The counter has one owner, so the door that
        bypasses it asks for the tally instead of writing ``_errors`` from another module.
        """
        self._errors += 1

    def run_line(self, line: str) -> List[Tuple[bool, str, Dict[str, Any], float, str]]:
        """Execute every command of one input line, returning raw reply tuples."""
        replies: List[Tuple[bool, str, Dict[str, Any], float, str]] = []
        try:
            commands = protocol.parse(line)
        except CommandError as exc:
            self._errors += 1
            words = line.strip().split()
            guess = words[0] if words else ""
            return [(False, guess, {}, 0.0, str(exc))]
        if not commands:
            return []
        for command in commands:
            timer = protocol.Timer()
            try:
                data = self.execute(command)
                replies.append((True, command.name, data, timer.ms(), ""))
            except CommandError as exc:
                # :meth:`execute` counted the refusal; counting it here too charged a failed
                # command twice. Only a line that never became a command is counted here.
                replies.append((False, command.name, {}, timer.ms(), str(exc)))
            if command.name == "quit":
                break
        return replies


def _unique_row_counts(quantized: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Count the distinct rows of an (n, 3) integer array.

    ``np.unique(array, axis=0, return_counts=True)`` is the single most expensive step of
    a frame measurement: profiled at 152.51 ms in the command that was measured live, and
    35.6 ms best of repeats on an isolated 1024 x 1024 readback, where this packed form
    takes 0.60 ms and the whole measurement drops from 150.91 ms to 78.00 ms. With an axis
    numpy cannot use its 1-D sort path, so it compares and moves whole rows. A quantized
    colour triple holds at most 16 bits per channel, so packing the row into one int64
    gives the same keys and the same counts from a 1-D unique. The keys come back in
    ascending packed order, which is the same order the lexicographic row sort produces.
    Anything outside the assumed range falls back to the axis version instead of guessing.
    """
    if quantized.ndim != 2 or quantized.shape[1] != 3 or not np.issubdtype(quantized.dtype, np.integer):
        return np.unique(quantized, axis=0, return_counts=True)
    if not quantized.size:
        return np.zeros((0, 3), np.int64), np.zeros((0,), np.int64)
    low = int(quantized.min())
    high = int(quantized.max())
    if low < 0 or high >= 65536:
        return np.unique(quantized, axis=0, return_counts=True)
    widened = quantized.astype(np.int64)
    packed = (widened[:, 0] << 32) | (widened[:, 1] << 16) | widened[:, 2]
    values, counts = np.unique(packed, return_counts=True)
    keys = np.stack(
        ((values >> 32) & 65535, (values >> 16) & 65535, values & 65535), axis=1
    ).astype(np.int64)
    return keys, counts


def _digest(raw: bytes) -> str:
    """Short stable fingerprint of a pixel buffer."""
    return hashlib.sha1(raw).hexdigest()[:16]


def _row_int(row: Any, key: str) -> Optional[int]:
    try:
        value = int(row[key])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if value == 0xFFFFFFFF:
        return None
    return value


def _json_safe(value: Any) -> Any:
    """Pin a value to what one ASCII JSON reply line can carry (ruling 10.32, wave A).

    The shape is the sanitizing pattern ``atreeviewer/cli/_fallback.py`` uses for the
    degraded reader's own text: rebuild the containers, flatten the array, turn the numpy
    scalar wrappers into Python scalars, decode bytes without ever raising, and only then
    fall back to ``str``.  Branch *order* is part of that rule rather than an implementation
    detail: a numpy integer, float or bool wrapper is not a Python ``int``/``float``/``bool``,
    so the same three branches moved below the passthrough would print ``np.int64(3)`` on the
    wire, and ``bytes`` moved below it would print ``b'..'`` instead of the text.  ``replace``
    on the decode is the choice the fallback header fields make too - one bad byte costs a
    U+FFFD, it never costs the reply - and it stays safe because ``protocol.dumps`` writes the
    envelope with ``ensure_ascii``, which escapes that U+FFFD back into ASCII.

    No byte source in this wave reaches the ``bytes`` branch: asset text that could carry one
    is refused or normalized by dev1's reader before the controller sees it (see
    ``_fallback._material_name`` and ``core.container.split_material_names``, the two doors that
    turn stored bytes into the material name list).  The wave therefore pins the shape
    and the order in ``tests/test_static_rules.py`` and changes no behaviour here.
    """
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        return [_json_safe(item) for item in value.tolist()]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, bytes):
        return value.decode("ascii", "replace")
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)
