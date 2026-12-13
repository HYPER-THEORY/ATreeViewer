"""The shell's status wording, in one place (owner: dev3).

Requirement 6 puts the state of the session in the status bar, and until now every line the
shell could show without an asset behind it was written inline -- in ``_build_status``, in
``_update_status``, and in the viewport tab's frame error formatting.  The one a person reads
first was the worst of them: an untouched window reported
``render failed: RuntimeError: controller offers no render path``, which is a statement about
a broken renderer rather than about a session that has nothing loaded yet.  The very first
thing the mandated empty startup window said was that the program had failed.

So the strings and the one classifier that separates "nothing to draw yet" from "a frame
really failed" live here, and the window, the viewport tab and the tests all spell them the
same way.  :func:`one_line` only keeps a line printable; it deliberately does not decide what a
message *means*, which is the whole point of :func:`is_not_loaded`.

No Qt: these helpers have to stay usable from a headless test, and none of them needs a
widget.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

#: The short form, for a summary line that has to stay on one row.
NO_ASSET = "no asset loaded"

#: The empty session, with what it offers instead.
NO_ASSET_HINT = "no asset loaded - use File > Load atree, or drop an .atree file here"

#: A decode the controller has not finished.  Same "nothing to draw" consequence, different
#: state to report: telling a waiting user to load a file they are already loading is as
#: wrong as telling them the renderer failed.
ASSET_LOADING = "asset load in progress - the viewport draws as soon as the asset is ready"

#: A GPU backend the controller has not finished building.  ``atreeviewer.app`` hands the
#: one-time wgpu setup to a worker thread and the viewport waits on it instead of freezing,
#: so the wait has to read as a wait: not a failed renderer, and not an empty session.
RENDERER_WARMING = "renderer starting - the first frame lands as soon as it is ready"

#: The same wait, worded for the gate field of ``ViewportTab.base_frame_state``.  There it
#: answers "why was the frame never asked for", so it names the blocker rather than offering
#: the user anything to do.
RENDERER_WARM_GATE = "the renderer is still being built"

#: The frame source exists but cannot produce a frame from it.  With an asset loaded that is
#: a defect and stays a failure; alone in an empty session it means the same as ``NO_ASSET``.
NO_RENDER_PATH = "controller offers no render path"

#: Prefix of a genuine frame failure.  Tests and the CLI grep for this word; it must never
#: appear for a session that simply has nothing loaded.
RENDER_FAILED = "render failed"

#: Prefix of a real *load* failure, kept distinct from a frame failure so one line cannot be
#: mistaken for the other.
LOAD_FAILED = "load failed"

#: Prefix of a load the window would not even start, because one is already running.
LOAD_REFUSED = "load refused"

#: Prefix of an export that had pixels and could not write them.  Deliberately not
#: :data:`RENDER_FAILED`: an export that cannot encode a file says nothing about whether
#: the renderer is healthy, and a report must not be able to read one as the other.
IMAGE_FAILED = "image save failed"

#: Nothing was drawn, so there is nothing to export.  Same "no frame" state :func:`NO_ASSET`
#: describes, phrased around the action the user took.
NO_IMAGE = "no rendered frame to save yet"

#: The success line's word. A person needs to see where the file went, so the builders below
#: append the path and the size rather than saying only "saved".
IMAGE_SAVED = "saved render image"

#: Our own wording for an empty session, plus the controller's documented refusals.  The list is
#: of phrases the *frame sources raise on purpose*, not of words that sound like an empty session:
#: ``no resource`` used to be here, and it also opens the one line that reports a broken install
#: (``no resource reader: atreeviewer.core.resource.AtreeResource is missing``), which turned a
#: missing module into a window telling the user to load a file.  A defect has to stay a defect.
_NOT_LOADED_MARKERS = (
    "no asset loaded",
    "nothing loaded",
    "no asset has been loaded",
    "no scene loaded",
    "run 'load",
    # A decode the controller has not finished yet is the same state as far as a frame is
    # concerned: there is nothing to draw, and saying so beats reporting a failed render for
    # the loading window every user passes through.
    "still running",
    "still loading",
    "run 'wait",
)

#: The subset of the markers above that means "wait a moment" rather than "load something".
_LOADING_MARKERS = ("still running", "still loading", "run 'wait")


class NothingLoaded(Exception):
    """A frame source refused because there is no asset yet, not because drawing failed.

    The viewport tab raises this for the refusals it can name, so the distinction survives
    :func:`atreeviewer.ui.facade.facade_attempt` turning an exception into a refusal line.
    """


class FrameRefused(Exception):
    """A frame source had an asset, offered a frame door, and that door refused.

    The refusal line already names the class the controller raised, so this wrapper exists to
    carry it across the tab boundary without adding a second, meaningless prefix to a status
    bar that a person -- and a report -- has to read.
    """


#: Our own carrier classes: their name is internal vocabulary, their message is the report.
#: Both are unwrapped by :func:`detail_text` so a status line reads what the controller said.
_CARRIERS = (NothingLoaded, FrameRefused)


def one_line(text: Any) -> str:
    """One printable ASCII line out of whatever a frame source or a driver reported.

    Three jobs, in this order: control characters are blanked, non ASCII characters take their
    escape form, and runs of whitespace collapse -- so a message that arrives with newlines, a
    box drawing frame around a shader source location, or an accented file name still fits the bar
    and still satisfies CONTRACT.md section 7.  Blanking the non ASCII instead of escaping it
    would silently drop the one part of a load refusal a person needs, which is the path.  The
    render layer applies the same rule to its own refusal text; ``ui`` may not import ``render``,
    so the spelling is repeated here rather than trusted across a boundary the contract closes.
    """
    body = "".join(" " if (ord(char) < 32 or ord(char) == 127 or 0x80 <= ord(char) < 0xa0)
                   else char for char in str(text or ""))
    return " ".join(body.encode("ascii", "backslashreplace").decode("ascii").split())


def detail_text(detail: Any) -> str:
    """The message behind ``detail``, whether it is an exception, an args tuple or text.

    An exception's ``args`` are joined rather than printed as a tuple, so the line a user
    reads is ``CommandError: no asset loaded`` and not ``('CommandError: no asset loaded',)``.
    :data:`_CARRIERS` are unwrapped to their message: their class names belong to this module,
    not to a status bar.
    """
    if isinstance(detail, BaseException):
        body = " ".join(one_line(piece) for piece in detail.args if str(piece))
        if isinstance(detail, _CARRIERS):
            return one_line(body)
        name = type(detail).__name__
        return one_line("{0}: {1}".format(name, body) if body else name)
    return one_line(detail)


def is_not_loaded(detail: Any) -> bool:
    """True when ``detail`` says "there is nothing to draw yet", not "drawing broke".

    Accepts the exception object, its message, or a formatted line.  The markers are the
    documented refusal texts of the frame sources; anything else -- a driver error, a
    representation that arrived as a tuple -- is a failure and keeps its own line.
    """
    if isinstance(detail, NothingLoaded):
        return True
    text = detail_text(detail).lower()
    return any(marker in text for marker in _NOT_LOADED_MARKERS)


def not_loaded_note(detail: Any = None) -> str:
    """One neutral line naming why nothing is on screen, never claiming a failure.

    A refusal that only repeats the hint ("no asset loaded") is dropped instead of printed
    twice; a decode that is still running gets :data:`ASSET_LOADING`, because telling a
    waiting user to open the file they are already waiting for is its own wrong statement.
    Anything else that still counts as "nothing to draw" keeps the reason in parentheses.
    """
    reason = detail_text(detail)
    lowered = reason.lower()
    if reason and any(marker in lowered for marker in _LOADING_MARKERS):
        return ASSET_LOADING
    if not reason or is_not_loaded(reason):
        return NO_ASSET_HINT
    return "{0} ({1})".format(NO_ASSET_HINT, reason)


def render_failure(detail: Any) -> str:
    """The user facing line for a frame that really failed to be produced.

    Distinct from :func:`not_loaded_note`: this is the only spelling that carries the
    ``render failed`` prefix, so a report, a test or a screenshot that says the renderer
    broke cannot be describing a window that was simply never given an asset.
    """
    if detail is None:
        return ""
    body = detail_text(detail)
    if not body:
        return ""
    return one_line("{0}: {1}".format(RENDER_FAILED, body))


def load_failure(detail: Any) -> str:
    """The user facing line for an asset that could not be opened."""
    body = detail_text(detail)
    return one_line("{0}: {1}".format(LOAD_FAILED, body)) if body else ""


def load_refused(detail: Any) -> str:
    """The user facing line for a load the window would not start.

    Kept apart from :func:`load_failure` because the two need different things from the user:
    one is "this file cannot be opened", the other is "wait for the one already running".
    """
    body = detail_text(detail)
    return one_line("{0}: {1}".format(LOAD_REFUSED, body)) if body else LOAD_REFUSED


def image_saved(path: Any, width: Any = 0, height: Any = 0,
                bytes_written: Any = 0) -> str:
    """The success line for an export: which file, what size, how much data.

    The size is the image's own, not the widget's: an export that quietly wrote a 1x1
    file is exactly the failure this line makes visible, so it is reported and not
    assumed.  ``bytes_written`` is the file on disk, which is what proves the write
    finished rather than that a buffer was handed to Qt.
    """
    fields: List[str] = [IMAGE_SAVED]
    place = one_line(path)
    if place:
        fields.append(place)
    if int(width or 0) > 0 and int(height or 0) > 0:
        fields.append("{0}x{1} px".format(int(width), int(height)))
    if int(bytes_written or 0) > 0:
        # Bytes below one KiB, one decimal above. Flooring at ``max(1, n // 1024)`` printed a
        # 300 byte stub and a 1500 byte image alike as "1 KB", which is the wrong direction
        # for a number this line exists to be trusted by.
        total = int(bytes_written)
        fields.append("{0} B".format(total) if total < 1024
                     else "{0:.1f} KB".format(total / 1024.0))
    return " | ".join(fields)


def image_refused(detail: Any = None) -> str:
    """One line saying no file was written, worded to match why.

    An empty session is not a broken exporter, so :data:`NO_IMAGE` carries it and the
    line never reads as a render failure.  A source that had pixels and could not write
    them gets :data:`IMAGE_FAILED` with its own reason, because that is a real defect and
    has to be findable in a log.
    """
    reason = detail_text(detail)
    if not reason:
        return NO_IMAGE
    if is_not_loaded(reason):
        return "{0} ({1})".format(NO_IMAGE, reason)
    return one_line("{0}: {1}".format(IMAGE_FAILED, reason))


def fidelity_summary(count: Any) -> str:
    """The status bar tail naming how many render substitutions are in force.

    ``0`` answers with the empty string: a frame drawn from no fallback needs no badge, and
    an honest ``fidelity 0`` would read as a claim the renderer never made -- the notes are
    a capped list, so the absence of a note is "nothing was recorded", not "nothing fell
    back".  Any other number is printed, because a picture assembled from a placeholder is
    the one thing this window must not display silently.
    """
    try:
        total = int(count)
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        return ""
    return "fidelity notes {0} - see log".format(total)


def session_line(name: Optional[str] = "", nodes: Any = 0, tabs: Any = 0,
                layout: Optional[str] = "", note: str = "") -> str:
    """The window's summary line: which asset, how much of it, how the docks are arranged.

    ``note`` is an extra neutral state (the viewport's own "nothing to draw yet" reason, for
    instance); a real failure never arrives through it, because the tab reports those through
    :func:`render_failure` and the window logs them separately.  A note that only repeats the
    empty-state word the name field already carries keeps its guidance and loses the
    duplication: ``no asset loaded | ... | use File > Load atree`` reads as one statement,
    the same line twice reads as a bug.
    """
    fields = [one_line(name) or NO_ASSET,
             # ``None`` and ``0`` are different facts: an asset with no nodes is empty, a
             # session that never answered the question is unknown. Printed as one number
             # the line claims the viewer counted something.
             "nodes {0}".format("not reported" if nodes is None else int(nodes or 0)),
             "tabs {0}".format(int(tabs or 0)),
             "layout {0}".format(layout or "tabs")]
    extra = one_line(note)
    if extra.lower().startswith(NO_ASSET):
        extra = extra[len(NO_ASSET):].lstrip(" -:|")
    if extra:
        fields.append(extra)
    return " | ".join(fields)


def fallback_strings() -> Dict[str, str]:
    """Every line this module owns, so a test can assert the set instead of grepping.

    ASCII and one line each are guarantees the status bar depends on: a wrapped or non ASCII
    message truncates in the log the CLI and the acceptance report both read.
    """
    return {
        "no_asset": NO_ASSET,
        "no_asset_hint": NO_ASSET_HINT,
        "asset_loading": ASSET_LOADING,
        "renderer_warming": RENDERER_WARMING,
        "renderer_warm_gate": RENDERER_WARM_GATE,
        "no_render_path": NO_RENDER_PATH,
        "render_failed": RENDER_FAILED,
        "load_failed": LOAD_FAILED,
        "load_refused": LOAD_REFUSED,
        "image_failed": IMAGE_FAILED,
        "no_image": NO_IMAGE,
        "image_saved": IMAGE_SAVED,
        # A produced line, not a template: the count varies per frame, and the pin is on
        # the spelling a user reads.
        "fidelity_notes": fidelity_summary(1),
    }
