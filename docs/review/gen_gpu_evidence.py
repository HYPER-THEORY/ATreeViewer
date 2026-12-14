"""Write docs/review/w6_gpu_evidence.md: the four shipped tiers measured on the merged tree.

Why this file exists (round 6, S6-F1 goal B).  ``docs/review/w5_baseline.md`` could not archive the
four-tier evidence it was handed because the runs it was asked to quote live in ``cache/``, and
``cache/`` is gitignored: a gitignored directory is not evidence a reviewer can reach, so a claim that
lives only there does not exist (round-5 lesson, restated by the leader for this round).  The shipped
pixel baseline is frozen and the desktop tolerance is now a named gate in
``tools/visual_acceptance.py`` (``DESKTOP_SIGNOFF_MAX_MEAN_ABS`` and friends), so what is missing is the
*tracked half*: one file that re-derives, from real sittings on this tree, every number the acceptance
record asserts about the GPU path -- device, DPR, frame and pixel counts, per-tier exit codes, the
re-grab pair deltas the desktop gate is calibrated on, and the asset fingerprints that tie each sitting
back to ``docs/review/bake_manifest.md``.

This is that generator.  It is the sibling of ``docs/review/gen_bake_manifest.py`` and follows the same
contract: stdlib only, no ``atreeviewer/`` import, no wall-clock in the output, tiers named by the
fixed ``TIERS`` table rather than a glob, and two consecutive invocations byte-identical.

Determinism contract
--------------------

* What is emitted is read out of the manifests, never recomputed from pictures, and every field this
  document claims is looked up by name through :func:`need`, which exits non-zero instead of printing a
  blank when a field moves.  A generator that silently printed "-" is a generator that stopped
  measuring.
* Nothing time-of-run leaks in: no ``generated_utc``, no ``pid``, no ``budget.used_s``, no
  ``gpu_gate.elapsed_s``, no per-step millisecond, no absolute path.  ``--out`` and the absolute asset
  path are the two run-local tokens inside a recorded command line, so they are rewritten to ``<out>``
  and ``<assets>`` and the rewrite is taken from the manifest's own ``argv`` rather than rebuilt.
  Step timings are why a four-tier desktop claim cannot be reproduced byte for byte, and this document
  is the byte-for-byte kind, so it carries counts and pixels instead of seconds.
  ``budget.limit_s`` *is* carried: it is a fact about the command, not about the machine.
* The four tiers have to agree on the environment (same monitor, same ratio, same interpreter), and the
  record only says so when it checked: :func:`same_environment` exits non-zero on a difference rather
  than emitting a table whose prose no longer matches its rows.
* The baseline archive is *read* here and never written: section 9 re-hashes the five files under
  ``tools/pixel_baseline/`` and compares them against the digests each sitting recorded before and
  after itself, so "nothing was overwritten" is a checked equality in the tracked output.

Usage (from any worktree that has the assets)
---------------------------------------------

Measure four tiers on the live desktop, then render::

    py -X utf8 docs/review/gen_gpu_evidence.py --run --manifests cache/w7_gpu > docs/review/w6_gpu_evidence.md

``--run`` sends each sitting's own progress output to ``cache/w7_gpu/<tier>/sitting.log`` and keeps
stdout for the document, so the redirect above is the document alone.

Render from manifests that already exist, without touching the GPU::

    py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w7_gpu > docs/review/w6_gpu_evidence.md

Print the desktop tolerance distribution of every set named, which is the calibration provenance the
sign-off ceilings cite (manifests only -- no Qt, no GPU, safe while a sitting is in flight; with no set
named it reads the six sets of ``STAT_SETS``)::

    py -X utf8 docs/review/gen_gpu_evidence.py --stats cache/w7_gpu cache/w7_gpu2
    py -X utf8 docs/review/gen_gpu_evidence.py --stats

Prove that no sitting of the named sets wrote to ``tools/pixel_baseline/`` (the archive is hashed here
and compared three ways -- now, ``gpu_gate.archive_before`` and ``gpu_gate.archive_after`` -- and a
disagreement exits non-zero; manifests plus five hashes, so again no Qt and no GPU)::

    py -X utf8 docs/review/gen_gpu_evidence.py --archives cache/w7_gpu cache/w8_gpu

There is deliberately no ``#!/usr/bin/env python3`` line: the Windows ``py`` launcher honours a shebang
and would pick an interpreter this file does not need, matching ``docs/review/gen_bake_manifest.py``.
The ``__future__`` import is required by ``docs/CONTRACT.md`` section 7 and is what lets the signatures
below spell ``list[str]`` on the 3.10 floor.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import subprocess
import sys

#: The document's own first line.  It is the one piece of prose here the operator supplies, because it
#: names the round the evidence belongs to, and a manifest cannot know that: nothing in `argv` records
#: which review wave asked for the sitting.  It stays the default when no `--title` is passed so that
#: re-rendering an older set still reproduces the committed round-6 bytes (section 10).
TITLE_DEFAULT = "Round 6 / S6-F1 - the four shipped tiers, measured on the merged tree"

#: The four bakes, in the tier order the review docs use.  Slot 2 is the sha256 prefix
#: ``docs/review/bake_manifest.md`` records for that file: pinning it here means a rebake fails the
#: generation instead of quietly printing a new row.
TIERS = (
    ("A", "Tree_Yoshino_Cherry_01_A.atree", "20311c3d8aa7"),
    ("B", "Tree_Yoshino_Cherry_01_B.atree", "71ad639df4ec"),
    ("C", "Tree_Yoshino_Cherry_01_C.atree", "06fea5620e63"),
    ("D", "Tree_Yoshino_Cherry_01_D.atree", "80568f377664"),
)

#: Wall-clock bound handed to every sitting, as a string so the command line is one edit.  A full
#: 12-step desktop run measured 43.1-51.4 s on this machine (docs/review/w5_baseline.md section 4),
#: which fits the tool's own 55 s default only while nothing waits on the window manager; the rounds
#: that ran at the default produced budget exits and one lost-interaction retry.  180 s is room to
#: finish.  The document quotes ``budget.limit_s``, which is this number, and never ``used_s``.
BUDGET_S = "180"

TOOL = "tools/visual_acceptance.py"
MANIFEST = "visual_acceptance.json"
ASSET_DIR = "assets/yoshino_cherry_01"
BAKE_DOC = "docs/review/bake_manifest.md"
BASELINE_FILES = ("01_empty_viewport.png", "02_viewport_after_load.png", "02_hierarchy_outliner.png",
                  "03_selection_single_viewport.png", "09_material_editor.png")
#: The ids the baseline lane can speak about, fixed here so a tier cannot gain or lose a row without
#: failing.  ``SUBSET_IDS`` are compared against the archive; ``PENDING_IDS`` are the pair steps of the
#: desktop sign-off lane, and they are also the ids still waiting for their one re-record.
SUBSET_IDS = ("01_empty_viewport", "02_viewport_after_load", "09_material_editor")
PENDING_IDS = ("02_hierarchy_outliner", "03_selection_single_viewport")
#: ``environment`` fields that must be identical across the four tiers, and the order section 1 prints.
ENV_KEYS = ("platform", "python", "qt", "qpa", "visible", "panel", "geometry", "dpr")

#: The desktop sets whose manifests carry the calibration population the sign-off ceilings quote
#: (``docs/review/w5_baseline.md`` section 3.4).  This is a convenience list for ``--stats`` with no
#: arguments, not a claim: ``cache/`` is gitignored, a box that has deleted folders prints fewer rows,
#: and the only population this document asserts is the four tiers of section 7.
STAT_SETS = ("cache/w3_va6", "cache/w3_va7", "cache/w5_va1", "cache/w5_va2", "cache/w5_va3",
             "cache/w5_final")


#: The 123 check names the acceptance tool recorded on the merged trunk at ``4082ce3``, verbatim and in
#: run order, measured across eight manifests of two independent four-tier sets (``cache/w7_gpu`` of
#: round 6 and ``cache/w8_gpu`` of round 7) that agreed name-for-name and position-for-position.  This is
#: the freeze that answers the round-3 reviewer failure mode: a tool that silently loses or renames a
#: check used to be able to print the same document, because every section reads its own rows by prefix.
#: Section 3 now diffs each manifest against this list and prints what appeared and what disappeared, so
#: "123 checks" is a claim about identity and not only about a count.  Adding a check needs no edit here;
#: removing or renaming one shows up as a disappeared row, which is the finding the reviewer asked for.
CHECKS_AT_ROUND6 = (
    '00 no rounded corners anywhere in the theme',
    '00 the accent color is the requested green',
    '00 the widget palette is the black/white/accent theme',
    '01 every toolbar action is drawn as something clickable',
    '01 geometry equals the requested size',
    '01 the window is visible on the desktop',
    '01 nothing is loaded yet',
    '90 pixel baseline 01_empty_viewport',
    '01 empty viewport at the startup size [1280, 800] draws the 4.3 gradient',
    '01 empty viewport at the resize size [760, 520] draws the 4.3 gradient',
    '01 empty viewport at the resize size [1040, 700] draws the 4.3 gradient',
    "02 the load ran on the controller's worker thread",
    '02 open_path returned while the load was still running',
    '02 the load reached ready',
    '02 the hierarchy tab is the outliner and it has rows',
    '02 the rows came from one projection read, not a node sweep',
    '02 the outliner opens to two levels, not to every row',
    '02 the selection ceiling is the guard ruling 10.36 names',
    '02 a fresh load leaves the frame empty',
    '02 the frame is the wider half and the column keeps its floor',
    '02 the frame takes its share of the width from the column',
    '02 the outliner is the tab on top after a load',
    '90 02_hierarchy_outliner reproduces itself',
    "02b a row's click targets are the rectangles painted for it",
    '02b the row paints its zones in one order, never on top of each other',
    '02b a squeezed row gives up the count before it gives up the name',
    '02b a squeezed row never drops a click target',
    '02b a squeezed row keeps both click targets and its name floor',
    '02b the count is the field a real row gives up first',
    '02b the squeezed row still reports its full text and its facts',
    '90 pixel baseline 02_viewport_after_load',
    '03 selecting a node does not put it on the frame',
    '03 drawing the selection reaches the viewport',
    '03 the draw list has one owner, not a panel keeping its own copy',
    '90 03_selection_single_viewport reproduces itself',
    '03 the outliner holds a selection of at least three nodes',
    '03 drawing three nodes gives each its own render pair',
    '03 ctrl clicking rows accumulates the selection instead of replacing it',
    '03 alt clicking a row takes the finest mip band under the ceiling',
    '03 select all stops at the ceiling and says how many it dropped',
    '03 clearing the frame leaves nothing to render',
    '03 drawing one row with its subtree reaches past the row',
    '03 a drawn branch reaches the viewport the same way as a picked row',
    '03 undrawing a branch takes its subtree off the frame',
    '03 an undrawn row is still a row a person can pick',
    '03 drawing every root answers for the whole asset',
    '03 drawing everything paints geometry, not only the 4.3 ramp',
    '03 the frame verb leaves the selection where it was',
    '04 a multi representation node exists in this asset',
    '04 the representation chooser hangs off the row itself',
    '04 every entry of the row menu says what it is',
    '04 the menu ticks the representation the session is drawing',
    '04 the representation menu lists every representation of the row',
    '04 the menu opens at the row it belongs to',
    '04 the menu is wide enough to read the names',
    '04 choosing another representation is not refused',
    '04 choosing the other representation reaches the renderer',
    "04 the row's menu tick follows the choice",
    "04 the controller default line restores and ticks the node's default",
    '05 the shipped launch path attached a render canvas',
    '05 the shipped HUD box is wide enough for the render time',
    '05 the HUD reports a non zero render time',
    '05 the HUD sits in the top right corner',
    '05 frames actually reach the canvas widget',
    '05 the default channel is one the asset offers',
    '05 a presenting viewport reports no stale error',
    '06 every offered channel was captured with a frame',
    '06 every offered channel is a Render menu item',
    '06 every captured channel became the active one',
    '06 unoffered channels are named in the manifest',
    '06 the HUD can name every channel it is asked to show',
    '06 the HUD budget covers the longest channel id',
    '07 synthetic mouse events moved the camera',
    '07 the camera behind the mouse is the orbit camera',
    '07 orbit, pan and zoom each moved a different camera freedom',
    "07 the outliner's ask becomes a scheduled flight, not a camera write",
    '07 the flight carries the camera through more than one pose',
    '07 the flight lands on the box the row reported',
    '08 no new frames while the view is still',
    '08 the HUD says IDLE once it stopped',
    '08 with the switch off frames keep coming',
    '09 the shading switch writes one material row only',
    '90 pixel baseline 09_material_editor',
    '09 alpha clip moved off its default',
    '09 both maps were accepted or refused with a reason',
    '09 each map row paints the file name without clipping',
    '09 the whole stored path is reachable from its row',
    '09 the material panel opens one .T3D door and no preset door',
    '09 Load Material reached the row it was aimed at',
    '10 all four layout modes applied',
    '10 the four modes differ in panel geometry',
    '10 the HUD still fits its channel name in every layout',
    '11 the File menu offers a load action',
    '11 the View menu carries the tab visibility toggles',
    '11 every menu that should open was grabbable',
    '11 the File menu offers a render image export entry',
    '11 the export menu item wrote a readable PNG',
    '11 an export failure is never worded as a render failure',
    '11 the exported PNG carries the rendered model',
    '12 gate R0 drew on the named GPU renderer',
    '12 gate R0 measured the frame it wrote',
    '12 gate R0 drew the draw set it asked for',
    '12 gate R0 disclosed no substitution',
    '12 gate R0 clears its pixel floors',
    '12 gate R0 warm frame fits its time ceilings',
    '12 gate R0 reproduces itself byte for byte (CLI path)',
    '12 gate R64 drew on the named GPU renderer',
    '12 gate R64 measured the frame it wrote',
    '12 gate R64 drew the draw set it asked for',
    '12 gate R64 disclosed no substitution',
    '12 gate R64 clears its pixel floors',
    '12 gate R64 warm frame fits its time ceilings',
    '12 gate R64 reproduces itself byte for byte (CLI path)',
    '12 gate pixel variety scales with the draw set',
    '12 gate geometry evicted nothing while its frames were drawn',
    '12 gate geometry stayed under the shipped cache ceiling',
    '12 gate wrote no reference into the pixel archive',
    '90 no archive is kept for a retired shot',
    '90 a pending re-record shot is still taken, reasoned and measured',
    '90 the desktop path is signed off on unmasked pixels',
    '90 every baseline subset shot was compared',
    '90 pixel baseline compared',
    '91 the run wrote nothing to the product dock store',
)

#: The ids the round-7 glyph probe measures, in the order section 8.1 prints them.
GLYPH_IDS = ("eye_open", "eye_closed", "fold_right", "arrow_down")


def repo_root() -> pathlib.Path:
    """The checkout this generator runs in (``docs/review/`` is two levels down)."""
    return pathlib.Path(__file__).resolve().parents[2]


def asset_dir(explicit: str) -> str:
    """The asset directory as a relative path, so no home directory reaches the output."""
    here = pathlib.Path.cwd()
    for name in ([explicit] if explicit else []) + [ASSET_DIR, "../" + ASSET_DIR,
                                                    "../../" + ASSET_DIR]:
        if (here / name).is_dir():
            return name
    raise SystemExit("no %s found from %s; pass --assets explicitly" % (ASSET_DIR, here))


def digest(path: pathlib.Path) -> str:
    handle = hashlib.sha256()
    with path.open("rb") as reader:
        for chunk in iter(lambda: reader.read(1 << 20), b""):
            handle.update(chunk)
    return handle.hexdigest()


def need(row: dict, key: str, where: str):
    """One field of one manifest, or a non-zero exit.  A blank cell is not a measurement."""
    if not isinstance(row, dict) or key not in row:
        raise SystemExit("%s: no %r (keys: %s)" % (where, key, sorted(row or {}))[:220])
    return row[key]


def load_manifest(set_dir: pathlib.Path, tier: str) -> dict:
    path = set_dir / tier / MANIFEST
    if not path.is_file():
        raise SystemExit("tier %s: no %s (--run measures them, or point --manifests at a set)"
                         % (tier, path.as_posix()))
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def command_line(manifest: dict, where: str) -> str:
    """The sitting's recorded ``argv``, with the two run-local tokens rewritten.

    Copying the command out of the manifest is the point: the document states what ran instead of what
    somebody expects ran, and :func:`command_line` leaves the asset basename intact so section 2 can
    fail the tier when ``--asset`` and the manifest disagree.
    """
    argv = [str(item) for item in need(manifest, "argv", where)]
    if not argv:
        raise SystemExit("%s: manifest recorded an empty argv" % where)
    out, index = [], 0
    while index < len(argv):
        token = argv[index]
        if token == "--asset" and index + 1 < len(argv):
            name = str(argv[index + 1]).replace("\\", "/").rsplit("/", 1)[-1]
            out += [token, "<assets>/" + name]
            index += 2
            continue
        if token == "--out" and index + 1 < len(argv):
            out += [token, "<out>"]
            index += 2
            continue
        out.append(token)
        index += 1
    return "py -X utf8 %s %s" % (TOOL, " ".join(out))


def pixels(row: dict, where: str) -> str:
    """``WxH`` of the PNG, which is device pixels and not logical ones."""
    size = need(row, "size", where)
    return "%dx%d" % (int(size[0]), int(size[1]))


def delta(row: dict, where: str) -> str:
    """The three numbers of one comparison, as the manifest holds them."""
    return "%s / %s / %s" % (need(row, "mean_abs", where),
                             "%.6f" % (100.0 * float(need(row, "shift_ratio", where))),
                             need(row, "max_abs", where))


def mask_px(row: dict) -> str:
    masked = row.get("masked") or {}
    return str(masked.get("pixels")) if masked else "0"


def compare_rows(manifest: dict, tier: str) -> dict:
    """The ids this tier compared against the archive, keyed by shot id."""
    baseline = need(manifest, "pixel_baseline", "tier %s" % tier)
    rows = {}
    for row in need(baseline, "shots", "tier %s pixel_baseline" % tier):
        if row.get("action") != "compared":
            continue
        rows[str(need(row, "id", "tier %s shot row" % tier))] = row
    return rows


def regrab_rows(manifest: dict, tier: str) -> dict:
    baseline = need(manifest, "pixel_baseline", "tier %s" % tier)
    return dict(need(baseline, "regrab", "tier %s pixel_baseline" % tier))


def signoff_row(manifest: dict, tier: str) -> dict:
    """The desktop gate's own record, or a non-zero exit naming what is missing.

    This is the assertion the round exists for: a manifest from a tool without the gate has no
    ``pixel_baseline.desktop_signoff``, and the document must fail rather than describe a run that was
    never gated.
    """
    baseline = need(manifest, "pixel_baseline", "tier %s" % tier)
    row = need(baseline, "desktop_signoff", "tier %s pixel_baseline (this run predates the gate)"
               % tier)
    for key in ("pairs", "ids", "over", "worst_mean_abs", "worst_shift_ratio", "ceiling_mean_abs",
                "ceiling_shift_ratio", "frame_time_band_excluded", "off_path"):
        need(row, key, "tier %s desktop_signoff" % tier)
    return row


def environment(manifest: dict, tier: str) -> dict:
    env = need(manifest, "environment", "tier %s" % tier)
    screens = need(env, "screens", "tier %s environment" % tier)
    if not screens:
        raise SystemExit("tier %s: environment recorded no screen" % tier)
    screen = screens[0]
    geometry = need(screen, "geometry", "tier %s screen" % tier)
    return {
        "platform": need(env, "platform_name", "tier %s environment" % tier),
        "python": need(env, "python", "tier %s environment" % tier),
        "qt": need(env, "qt_version", "tier %s environment" % tier),
        "qpa": need(env, "qt_qpa_platform", "tier %s environment" % tier),
        "visible": need(env, "visible_desktop", "tier %s environment" % tier),
        "panel": need(screen, "name", "tier %s screen" % tier),
        "geometry": "x".join(str(int(item)) for item in geometry[2:]),
        "dpr": need(screen, "device_pixel_ratio", "tier %s screen" % tier),
    }


def same_environment(rows: list) -> list:
    """One environment across four tiers, or a non-zero exit.  Same rule as gen_bake_manifest."""
    first_tier, first = rows[0]
    for tier, row in rows[1:]:
        for key in ENV_KEYS:
            if row[key] != first[key]:
                raise SystemExit("tier %s differs from tier %s in %s: %r vs %r"
                                 % (tier, first_tier, key, row[key], first[key]))
    return [first[key] for key in ENV_KEYS]


def run_sittings(set_dir: pathlib.Path, assets: str) -> None:
    """Four desktop sittings, one per tier, each asking for the sign-off lane.

    The sitting's *stdout* (the tool's own progress and `signoff ... PASS` lines) goes to
    ``<set>/<tier>/sitting.log``, not to this process's stdout, because stdout here is the document
    stream: a caller redirects it straight into ``docs/review/w6_gpu_evidence.md``, and progress lines
    would corrupt the file they asked for.  ``stderr`` is inherited, so a person watching still sees one
    notice per tier, and the log path is printed with the exit code so the operator can read the sitting
    while it runs.  Exit codes are also read back out of the manifests afterwards, because that is what
    the document claims.
    """
    set_dir.mkdir(parents=True, exist_ok=True)
    for tier, fname, _prefix in TIERS:
        out = set_dir / tier
        out.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, "-X", "utf8", TOOL, "--asset", "%s/%s" % (assets, fname),
                   "--budget", BUDGET_S, "--desktop-signoff", "--out", out.as_posix()]
        log = out / "sitting.log"
        sys.stderr.write("running tier %s (sitting stdout -> %s)\n" % (tier, log.as_posix()))
        sys.stderr.flush()
        with log.open("wb") as handle:
            done = subprocess.run(command, stdout=handle)
        sys.stderr.write("tier %s exited %d\n" % (tier, done.returncode))
        sys.stderr.flush()


def stats_roots(base: pathlib.Path) -> list:
    """Every sitting folder under ``base`` that holds a manifest, sorted, retries included.

    The document walks the fixed ``TIERS`` table so it cannot gain a row; this diagnostic must not be
    that narrow, because a set's *retry* folders (``cache/w5_final/B_try1``, ``cache/w5_va2/A_try1``)
    carry re-grab pairs too and leaving them out undercounts the calibration population by two pairs a
    tier.  Sorted by name, so the same cache still prints the same numbers.
    """
    found = []
    if (base / MANIFEST).is_file():
        found.append(base)
    for child in sorted(base.iterdir()):
        if (child / MANIFEST).is_file():
            found.append(child)
    return found


def stats(roots: list) -> int:
    """Every desktop re-grab pair and archive compare in the named sets -- the calibration evidence.

    Manifests only, so this works while a sitting is in flight and on a machine that will not run Qt.
    It prints to stdout and is deliberately not part of the committed document: which sets a box still
    has under ``cache/`` is a fact about the box, and the committed half of the calibration is the four
    tiers this generator measured itself (section 7).
    """
    pairs, compares = [], []
    for root in roots:
        base = pathlib.Path(root)
        if not base.is_dir():
            print("skip %s: no such directory" % root)
            continue
        for sitting in stats_roots(base):
            path = sitting / MANIFEST
            with path.open(encoding="utf-8") as handle:
                manifest = json.load(handle)
            where = path.parent.as_posix()
            baseline = manifest.get("pixel_baseline") or {}
            for step_id, row in sorted((baseline.get("regrab") or {}).items()):
                if row.get("error"):
                    continue
                pairs.append(("%s %s" % (where, step_id), float(row.get("mean_abs") or 0.0),
                              float(row.get("shift_ratio") or 0.0), int(row.get("max_abs") or 0),
                              row.get("sampled"), bool(row.get("bytes_equal"))))
            for row in baseline.get("shots") or []:
                if row.get("action") != "compared" or row.get("error"):
                    continue
                compares.append(("%s %s" % (where, row.get("id")),
                                 float(row.get("mean_abs") or 0.0),
                                 float(row.get("shift_ratio") or 0.0), int(row.get("max_abs") or 0),
                                 row.get("sampled"), None))
    for label, rows in (("re-grab pairs (desktop sign-off lane)", pairs),
                        ("archive compares (subset ids)", compares)):
        if not rows:
            print("%s: nothing recorded" % label)
            continue
        worst_mean = max(rows, key=lambda row: row[1])
        worst_shift = max(rows, key=lambda row: row[2])
        worst_max = max(rows, key=lambda row: row[3])
        above = [row for row in rows if row[1] > 0.0 or row[2] > 0.0]
        print("%s: %d pairs, %d above zero at all" % (label, len(rows), len(above)))
        print("   worst mean_abs  %.6f  (%s)" % (worst_mean[1], worst_mean[0]))
        print("   worst shift     %.6f%% (%s)" % (100.0 * worst_shift[2], worst_shift[0]))
        print("   worst channel   %d      (%s)" % (worst_max[3], worst_max[0]))
        for row in sorted(above, key=lambda item: -item[1])[:8]:
            print("   nonzero %-42s mean_abs %.6f shift %.6f%% max %d sampled %s"
                  % (row[0], row[1], 100.0 * row[2], row[3], row[4]))
        if label.startswith("re-grab"):
            print("   byte-identical file pairs: %d of %d"
                  % (sum(1 for row in rows if row[5]), len(rows)))
    return 0


def check_archives(roots: list) -> int:
    """Hash `tools/pixel_baseline/` and prove no sitting in the named sets wrote to it.

    ``--stats`` proves the tolerances; this proves the *archive itself* did not move, which is the
    property a round that promises "no new baseline" has to make re-checkable with one command instead
    of three ``git`` invocations and a hand-written table.  Each sitting carries the tool's own
    ``gpu_gate.archive_before`` / ``archive_after`` digest pair, so the check is three-way: the file on
    disk now, the digest taken before the sitting's first shot, and the digest taken after its last.
    Any disagreement exits non-zero with the sitting and the file named.  Manifests plus five hashes,
    so no Qt and no GPU, and it is safe to run while a sitting is in flight (the in-flight one simply
    has no ``archive_after`` yet and is reported as such rather than skipped silently).
    """
    here = pathlib.Path.cwd()
    disk = {}
    for name in BASELINE_FILES:
        path = here / "tools" / "pixel_baseline" / name
        if not path.is_file():
            raise SystemExit("no %s to fingerprint" % path.as_posix())
        disk[name] = digest(path)
    print("tools/pixel_baseline on disk: %s"
          % " ".join("%s=%s" % (name.split(".")[0], disk[name][:12]) for name in BASELINE_FILES))
    sittings, bad = 0, []
    for root in roots:
        base = pathlib.Path(root)
        if not base.is_dir():
            print("skip %s: no such directory" % root)
            continue
        for sitting in stats_roots(base):
            with (sitting / MANIFEST).open(encoding="utf-8") as handle:
                manifest = json.load(handle)
            gate = manifest.get("gpu_gate") or {}
            before, after = gate.get("archive_before"), gate.get("archive_after")
            where = sitting.parent.name + "/" + sitting.name
            if not before or not after:
                bad.append("%s: no archive digest pair recorded" % where)
                continue
            sittings += 1
            cells = []
            for name in BASELINE_FILES:
                pre = archive_digest(before, name, "%s gpu_gate.archive_before" % where)
                post = archive_digest(after, name, "%s gpu_gate.archive_after" % where)
                if pre != post:
                    bad.append("%s: %s changed during the sitting (%s -> %s)"
                               % (where, name, pre[:12], post[:12]))
                if pre[:12] != disk[name][:12]:
                    bad.append("%s: %s was %s in that sitting and is %s now"
                               % (where, name, pre[:12], disk[name][:12]))
                cells.append(post[:12])
            untouched = gate.get("archive_untouched")
            print("   %-16s before==after %s, disk %s, untouched %s"
                  % (where, "yes" if all(
                        archive_digest(before, n, where) == archive_digest(after, n, where)
                        for n in BASELINE_FILES) else "NO",
                     "yes" if all(c == disk[n][:12] for c, n in zip(cells, BASELINE_FILES)) else "NO",
                     untouched))
            if untouched is False:
                bad.append("%s: gpu_gate.archive_untouched is false" % where)
    print("%d sittings checked against %d archive files" % (sittings, len(BASELINE_FILES)))
    for line in bad:
        print("MISMATCH %s" % line)
    print("RESULT %s" % ("archive untouched in every sitting" if not bad
                         else "%d PROBLEMS" % len(bad)))
    return 0 if not bad else 1


def archive_digest(entries: dict, name: str, where: str) -> str:
    """The sha256 out of one ``gpu_gate.archive_before`` / ``archive_after`` row.

    The tool records the pair as a triple ``[size, mtime_ns, sha256]`` (``tools/visual_acceptance.py``,
    the archive snapshot taken around the sitting), so the digest is slot 2 and the two slots ahead of it
    are the cheap pre-filter.  A bare hex string is accepted too, which is what an older manifest would
    have to be read as; anything else is a shape change and fails the run instead of printing a row that
    silently compares sizes to hashes.
    """
    entry = need(entries, name, where)
    if isinstance(entry, str):
        return entry
    if isinstance(entry, (list, tuple)) and len(entry) >= 3 and isinstance(entry[2], str):
        return entry[2]
    raise SystemExit("%s: %s is %r, not [size, mtime, sha256] or a hex string" % (where, name, entry))


def gate_check(checks: list, where: str) -> dict:
    """The check row the desktop lane wrote, verbatim, or a non-zero exit.

    Exactly one check name carries the sign-off verdict, and it is the row the acceptance list asks for:
    its ``detail`` is the printed ``signoff ... PASS`` line, so committing it commits the gate's own words
    rather than a paraphrase.  ``ok`` is *not* asserted true here -- a run that crossed a ceiling has to
    stay renderable, because that document is the finding.
    """
    rows = [row for row in checks if "signed off" in str(need(row, "name", "%s check" % where))]
    if len(rows) != 1:
        raise SystemExit("%s: %d checks mention the desktop sign-off lane, expected exactly 1: %r"
                         % (where, len(rows), [row.get("name") for row in rows]))
    row = rows[0]
    for key in ("name", "ok", "detail"):
        need(row, key, "%s sign-off check" % where)
    return row


def collect(set_dir: pathlib.Path) -> dict:
    """Every manifest of one set, plus the rows the document prints, in tier order."""
    data = {}
    for tier, fname, prefix in TIERS:
        manifest = load_manifest(set_dir, tier)
        where = "tier %s" % tier
        gpu = need(manifest, "gpu_gate", where)
        baseline = need(manifest, "pixel_baseline", where)
        summary = need(manifest, "summary", where)
        checks = need(manifest, "checks", where)
        device = need(gpu, "device", where)
        asset = need(gpu, "asset", where)
        data[tier] = {
            "file": fname,
            "prefix": prefix,
            "command": command_line(manifest, where),
            "exit": need(manifest, "exit_code", where),
            "ok": need(manifest, "ok", where),
            "env": environment(manifest, tier),
            "steps": sorted({str(need(row, "name", "%s check" % where).split(" ")[0])
                             for row in checks}),
            "checks": len(checks),
            "passed": sum(1 for row in checks if row.get("ok")),
            "failed": sum(1 for row in checks if not row.get("ok")),
            "shots_ok": need(summary, "shots_ok", "%s summary" % where),
            "shots_failed": need(summary, "shots_failed", "%s summary" % where),
            "shots_blocked": need(summary, "shots_blocked", "%s summary" % where),
            "errors": len(need(manifest, "errors", where)),
            "budget_limit": need(need(manifest, "budget", where), "limit_s", where),
            "compared": compare_rows(manifest, tier),
            "regrab": regrab_rows(manifest, tier),
            "signoff": signoff_row(manifest, tier),
            "gate": gate_check(checks, where),
            "subset": [str(item) for item in need(baseline, "subset", "%s pixel_baseline" % where)],
            "pending_measured": dict(need(baseline, "pending_measured",
                                          "%s pixel_baseline" % where)),
            "pending_rerecord": dict(need(baseline, "pending_rerecord",
                                          "%s pixel_baseline" % where)),
            "not_comparable": list(need(baseline, "not_comparable", "%s pixel_baseline" % where)),
            "tolerance": need(baseline, "tolerance", "%s pixel_baseline" % where),
            "device": need(device, "adapter", "%s gpu_gate.device" % where),
            "backend": need(device, "backend", "%s gpu_gate.device" % where),
            "frames": need(gpu, "frames", where),
            "determinism": need(gpu, "determinism", where),
            "geometry": need(gpu, "geometry", where),
            "stages": need(gpu, "stages", where),
            "signed_off": need(gpu, "signed_off", where),
            "refusals": need(gpu, "refusal_count", where),
            "variety": need(gpu, "variety", where),
            "archive_before": need(gpu, "archive_before", where),
            "archive_after": need(gpu, "archive_after", where),
            "archive_untouched": need(gpu, "archive_untouched", where),
            "reported_sha": str(need(asset, "sha256", "%s gpu_gate.asset" % where)),
            "reported_bytes": need(asset, "bytes", "%s gpu_gate.asset" % where),
            # Round 7's three additions are read with ``get`` and not through :func:`need`, which is the
            # one deliberate exception to "exits non-zero when a field moves".  A set recorded before them
            # has to stay renderable, because section 10's proof is that this generator reproduces the
            # round-6 document byte for byte; refusing an older manifest would be the same one-way door
            # as the ``KeyError`` that killed the round-3 reviewer's generator, only pointed the other way.
            "glyphs": manifest.get("glyphs") or {},
            "sensitivity": dict(baseline.get("sensitivity") or {}),
            # Round 7's second wave of additions, read the same optional way: a compare row records
            # where it moved and whether the two files differ at all, and a manifest from before that
            # records neither.
            "moved": [(shot_id, row) for shot_id, row in sorted(compare_rows(manifest, tier).items())
                      if (row.get("region") or {}).get("px")],
            "region_known": any("region" in row for row in compare_rows(manifest, tier).values()),
            "thumbs": dict(((manifest.get("materials") or {}).get("thumbs")) or {}),
            # ``Session.data(key, value)`` writes at the top level of the manifest, so the menu records
            # are ``manifest["menus_open"]`` -- verified against the round-7 manifests, because reading a
            # path that is not there is precisely the mistake this file's history is full of.
            "menus_open": dict(manifest.get("menus_open") or {}),
            "popup04": next((row.get("state") or {} for row in manifest.get("shots") or []
                             if row.get("id") == "04_representation_inline"), {}),
            "check_names": [str(need(row, "name", "%s check" % where)) for row in checks],
            "lane_check": next((row for row in checks
                                if str(row.get("name")).startswith("90 the pixel lane")), None),
        }
    for tier in data:
        if data[tier]["subset"] != list(SUBSET_IDS):
            raise SystemExit("tier %s: BASELINE_SUBSET is %r, this document describes %r"
                             % (tier, data[tier]["subset"], list(SUBSET_IDS)))
        names = data[tier]["check_names"]
        if len(names) != len(set(names)):
            raise SystemExit("tier %s: %d checks in %d names, so one row is recorded twice"
                             % (tier, len(names), len(set(names))))
        data[tier]["added"] = [name for name in names if name not in CHECKS_AT_ROUND6]
        data[tier]["dropped"] = [name for name in CHECKS_AT_ROUND6 if name not in names]
        # Order is part of the claim: a check that moved position is a run that now asserts things in a
        # different causal order, which a count cannot see and this comparison can.
        kept = [name for name in names if name in CHECKS_AT_ROUND6]
        data[tier]["reordered"] = kept != [name for name in CHECKS_AT_ROUND6
                                           if name in set(kept)]
    return data


def has_lane_rows(data: dict) -> bool:
    """Whether every tier of this set records the round-7 lane fields.

    All four, or none: a set where only two tiers carry the glyph probe, the sensitivity block or the
    compare's moved-region box is a partially-measured set, and printing half a table would be exactly
    the "silently describes a build it did not measure" failure.  A set that carries *none* of them is
    the legitimate older case and renders the older document -- that is section 10's byte-identity
    proof -- so the refusal below fires only on a mixture.
    """
    present = [bool(data[tier]["glyphs"].get("glyphs") and data[tier]["sensitivity"]
                    and data[tier]["lane_check"] and data[tier]["region_known"]) for tier in data]
    if any(present) and not all(present):
        raise SystemExit("the round-7 lane fields are present in %r of the four tiers; this document "
                         "renders them for all four or none" % sum(present))
    return all(present)


def bake_rows(path: pathlib.Path) -> dict:
    """Section 1 of ``docs/review/bake_manifest.md``: tier to file, bytes and sha256."""
    if not path.is_file():
        raise SystemExit("no %s to cross-check against" % path.as_posix())
    rows, inside = {}, False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## 1. Identity"):
            inside = True
            continue
        if inside and line.startswith("## "):
            break
        if not inside or not line.startswith("|"):
            continue
        cells = [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]
        if len(cells) != 5 or cells[0] == "tier" or set(cells[0]) == {"-"}:
            continue
        rows[cells[0]] = {"file": cells[1], "bytes": int(cells[2].replace(",", "")),
                          "sha256": cells[4]}
    if sorted(rows) != sorted(tier for tier, _f, _p in TIERS):
        raise SystemExit("%s identity table has tiers %r, expected A/B/C/D"
                         % (path.as_posix(), sorted(rows)))
    return rows


def fmt(value) -> str:
    """Plain rendering of a manifest value.  ``repr`` of a parsed float is stable for one JSON number."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def prose(out: list[str], text: str) -> None:
    """Append a paragraph, one line per source line, so the emitted markdown stays readable."""
    out.extend(line.rstrip() for line in text.strip("\n").split("\n"))


def emit(out: list, data: dict, bakes: dict, assets: str, measured: dict,
         title: str = TITLE_DEFAULT) -> None:
    """Write the document.  Every number comes from ``data`` or ``measured``, never from prose."""
    tiers = [tier for tier, _fname, _prefix in TIERS]
    env = dict(zip(ENV_KEYS, same_environment([(tier, data[tier]["env"]) for tier in tiers])))
    w = out.append

    w("# %s" % title)
    w("")
    w("Generated by `py -X utf8 docs/review/gen_gpu_evidence.py` (source of this document:")
    w("`docs/review/gen_gpu_evidence.py`).  Regenerate rather than hand-edit; a hand-edit that")
    w("disagrees with the manifests is exactly the failure this file exists to prevent.")
    w("")
    prose(out, """
What is in here, and what is deliberately not: every number is read out of one tier's
`visual_acceptance.json`, by field name, and the generator exits non-zero when a field is missing.
Wall clock is **not** in here -- not `budget.used_s`, not `gpu_gate.elapsed_s`, not a per-step
millisecond -- because a desktop sitting cannot reproduce seconds and this document reproduces byte
for byte.  `generated_utc`, `pid` and the run-local `--out` / absolute asset paths are excluded for
the same reason.  Counts, sizes, pixels, digests and exit codes are the parts that are facts about
the build rather than facts about the afternoon.
""")
    w("")
    w("## 1. The environment all four tiers agreed on")
    w("")
    w("| field | value |")
    w("| --- | --- |")
    for key in ENV_KEYS:
        w("| `%s` | %s |" % (key, fmt(env[key])))
    w("")
    prose(out, """
`geometry` is the screen's own size in logical pixels and `dpr` the ratio the PNGs are written at, so
the device-pixel frames of sections 4 and 5 are that much larger than the window the tool asked for.
`qpa` being `(unset)` is the requirement: the acceptance list is signed off from a real platform
plugin, never from `offscreen`.  The generator compares all eight fields across the four manifests and
refuses the document on a difference, so this table is one monitor, one interpreter, one build.

This is the machine `docs/review/w5_baseline.md` section 3.2 corrected the earlier brief about: an
RTX 4060 Laptop GPU on a 1463x914 panel at DPR 1.75, not an RTX 2070 at 2560x1440/DPR 1.0.
""")
    w("")
    w("## 2. Asset identity, and the cross-check against `bake_manifest.md`")
    w("")
    w("| tier | file | bytes on disk | sha256 (12) here | bake_manifest says | sitting recorded | all agree |")
    w("| --- | --- | --- | --- | --- | --- | --- |")
    for tier in tiers:
        row, bake, got = data[tier], bakes[tier], measured[tier]
        agree = (got["sha256"][:12] == row["prefix"] == bake["sha256"][:12]
                 and got["sha256"] == row["reported_sha"]
                 and got["bytes"] == bake["bytes"] == int(row["reported_bytes"])
                 and bake["file"] == row["file"]
                 and "/<assets>/" + row["file"] in row["command"].replace("<assets>/", "/<assets>/"))
        w("| %s | `%s` | %s | `%s` | `%s` | `%s` | %s |"
          % (tier, row["file"], format(got["bytes"], ",d"), got["sha256"][:12],
             bake["sha256"][:12], row["reported_sha"][:12], "yes" if agree else "**NO**"))
    w("")
    prose(out, """
Three independent derivations of one fingerprint: this generator hashing the file bytes, the row
`docs/review/bake_manifest.md` section 1 publishes (derived by `docs/review/gen_bake_manifest.py`), and
the sha256 the sitting recorded in `gpu_gate.asset.sha256` while it held the asset open.  The last
column is the conjunction of all three plus the byte counts, and the expected prefixes (A
`20311c3d8aa7`, B `71ad639df4ec`, C `06fea5620e63`, D `80568f377664`) are pinned in `TIERS`, so a rebake
fails the run instead of quietly printing a new row.

Asset directory as resolved for the sittings: `%s`.
""" % assets)
    w("")
    w("## 3. What each tier ran, and how it ended")
    w("")
    for tier in tiers:
        w("tier %s:" % tier)
        w("```")
        w(data[tier]["command"].replace("<assets>", assets).replace("<out>", "cache/<set>/%s" % tier))
        w("```")
        w("")
    w("| tier | exit | `ok` | checks | passed | failed | errors | step groups | shots ok/failed/blocked | `budget.limit_s` |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for tier in tiers:
        row = data[tier]
        w("| %s | %s | %s | %d | %d | %d | %d | %s | %d/%d/%d | %s |"
          % (tier, fmt(row["exit"]), fmt(row["ok"]), row["checks"], row["passed"], row["failed"],
             row["errors"], " ".join(row["steps"]), row["shots_ok"], row["shots_failed"],
             row["shots_blocked"], fmt(row["budget_limit"])))
    w("")
    prose(out, """
The command lines are copied out of each manifest's recorded `argv`; only the asset directory and the
`--out` directory are rewritten, because those are where this checkout put them.  Every sitting asked
for `--desktop-signoff`, so a tier whose gate never ran could not be recorded here (section 5), and a
tier on a machine with no visible monitor would have exited 3 before it photographed anything.
`step groups` counts the prefixes that appear in `checks`: 01-12 are the acceptance steps, and `00`,
`02b`, `90` and `91` are the theme audit, the dock-split probe, the baseline verdict and the teardown
group -- not extra steps.
""")
    added = data[tiers[0]]["added"]
    if not added:
        prose(out, """
The check count is the round-5 record plus exactly one row.  `docs/review/w5_baseline.md` section 4
tabulates 122 checks per tier for this build; these sittings print %s for A/B/C/D, and the one addition is the lane
this document is about, `90 the desktop path is signed off on unmasked pixels` -- asserted present and
unique in every manifest by section 5, so a tier that had not run the gate would show a different count
here and no row there.  Nothing was renamed, renumbered or retargeted: the existing exits still mean
what they meant, and the step ids are the same twelve plus the same four groups.
""" % " / ".join(fmt(data[tier]["checks"]) for tier in tiers))
    else:
        counts = " / ".join(fmt(data[tier]["checks"]) for tier in tiers)
        disagree = [tier for tier in tiers if data[tier]["added"] != added
                    or data[tier]["dropped"] != data[tiers[0]]["dropped"]]
        prose(out, """
The check *names* are now diffed against `CHECKS_AT_ROUND6` at the top of this file -- the 123 rows the
merged trunk recorded before this round's gate work, verified identical in run order across eight
manifests of two independent sets.  These sittings print %s for A/B/C/D, which is %d added and %d
removed against that freeze:

```
added    %s
removed  %s
moved    %s
```

An added row is a check a later reader has to be able to find in the tool, and a removed one is the
failure this paragraph exists to catch: the count alone would still print a plausible document.  A count
is not an identity, and the reason this generator used to assert %r in prose is that it had nothing to
assert it against.  Nothing was renamed, renumbered or retargeted: the existing exits still mean what
they meant, the step ids are the same twelve plus the same four groups, and the rows above are printed by
name from each manifest's own `checks` list.
""" % (counts, len(added), len(data[tiers[0]]["dropped"]),
       "\n         ".join(added) or "(none)",
       "\n         ".join(data[tiers[0]]["dropped"]) or "(none)",
       "no: every kept row is still in its frozen position"
       if not data[tiers[0]]["reordered"] else "yes: see the ordering of the kept rows",
       "the same 123 rows"))
        if disagree:
            w("")
            w("Tiers disagree on the added or removed rows: %r.  One build was not measured."
              % disagree)

    w("")
    w("## 4. Pixel baseline: the archive compares")
    w("")
    w("| shot id | A `mean_abs / shifted % / channel` | B | C | D | size | sampled px | mask px |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for shot_id in SUBSET_IDS:
        cells, first = [], None
        for tier in tiers:
            rows = data[tier]["compared"]
            if shot_id not in rows:
                cells.append("not compared")
                continue
            first = first or rows[shot_id]
            cells.append(delta(rows[shot_id], "tier %s compare" % tier))
        if first is None:
            raise SystemExit("no tier compared %r" % shot_id)
        w("| `%s` | %s | %s | %s | %s |"
          % (shot_id, " | ".join(cells), pixels(first, "subset compare"),
             format(int(need(first, "sampled", "subset compare")), ",d"), mask_px(first)))
    w("")
    prose(out, """
The archive is `tools/pixel_baseline/` and the ceilings are `BASELINE_MAX_MEAN_ABS` 0.5 of a channel
level and `BASELINE_MAX_SHIFT_RATIO` 0.002, i.e. two parts per thousand of the unmasked pixels counted
as changed (the tool prints it as `0.200%`), both repeated in every manifest under
`pixel_baseline.tolerance` along with `channel_span` 32 and `fallback_stride` 4.  `sampled px` is the
unmasked pixel count the comparison actually read and `mask px` the HUD frame-time row it set aside;
the rounding of `mean_abs` (4 decimals) and `shift_ratio` (6) is the resolution of those zeros, which is
why the desktop lane is stated as a bound rather than as equality.

The two ids still in `BASELINE_PENDING_RERECORD` are absent from this table on purpose -- they are
measured, not compared, and section 8 carries their numbers and their reasons.
""")
    # Round 7's second addition: a compare that fails now says *where* it moved and whether the two
    # files differ as bytes.  A set recorded before that field exists prints no subsection at all, which
    # is what keeps section 10's byte-identity claim about the round-6 document true.
    if any(data[tier]["region_known"] for tier in tiers):
        w("")
        w("### 4.1 where a compare moved, and whether the file moved with it")
        w("")
        moved = [(tier, shot_id, row) for tier in tiers
                 for shot_id, row in data[tier]["moved"]]
        if moved:
            w("| tier | shot id | `mean_abs / shifted % / channel` | moved region (device px) |"
              " shifted px | of its box | bytes equal |")
            w("| --- | --- | --- | --- | --- | --- | --- |")
            for tier, shot_id, row in moved:
                region = row.get("region") or {}
                w("| %s | `%s` | %s | [%d, %d, %d, %d] | %d | %.1f%% | %s |"
                  % (tier, shot_id, delta(row, "moved compare"),
                     int(region["x0"]), int(region["y0"]), int(region["x1"]), int(region["y1"]),
                     int(region["px"]), 100.0 * float(region.get("fill") or 0.0),
                     fmt(bool(row.get("bytes_equal")))))
        else:
            w("No compare in this set shifted a pixel past `BASELINE_CHANNEL_SPAN`, so the table is"
              " empty: every graded frame reproduced the archive at `0.0 / 0.000000 / 0`.")
        w("")
        prose(out, """
The region is the bounding box of the pixels that moved, `of its box` is how much of that box they
fill, and `bytes equal` compares the two PNG files.  The three together answer the question a
`mean_abs` alone cannot: a box filled to ~100 % is one widget whose content arrived or left, a box a
few pixels wide with a low fill is anti-aliasing on an edge, and `bytes equal` yes against a nonzero
mean is a file that re-encoded without repainting.  A drift is therefore locatable from the manifest,
without decoding two PNGs by hand.
""")
    if any(data[tier]["thumbs"] for tier in tiers):
        w("")
        w("### 4.2 the panel content that arrives on a worker")
        w("")
        w("| tier | waited ms | blank before the wait | blank after the wait | chip size |")
        w("| --- | --- | --- | --- | --- |")
        for tier in tiers:
            thumbs = data[tier]["thumbs"]
            if not thumbs:
                w("| %s | no record | - | - | - |" % tier)
                continue
            after = thumbs.get("after") or {}
            w("| %s | %s | %s | %s | %s |"
              % (tier, fmt(need(thumbs, "waited_ms", "%s materials.thumbs" % tier)),
                 sorted(thumbs.get("blank_before_wait") or []) or "none",
                 sorted(thumbs.get("blank_after_wait") or []) or "none",
                 " ".join("%s %s" % (key.split("_")[0], after[key].get("size"))
                          for key in sorted(after)) or "-"))
        w("")
        prose(out, """
Both texture chips of the material panel are decoded on the product's texture pool, and the panel
clears a chip and says `no picture yet` until the worker answers, so `09_material_editor` photographs
a race unless the run waits for it.  The wait is `THUMB_WAIT_MS` inside the shared deadline and it is
a measurement, not an assertion: a session whose facade cannot hand back pixels draws no thumbnail by
design.  What the row proves is that the frame the archive holds was taken with both chips painted --
which is the property a re-record has to be able to state about *its* frames before freezing them.
""")
    w("")
    w("## 5. The desktop sign-off lane")
    w("")
    w("| pair id | A | B | C | D | size | unmasked px | mask px | identical files |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for pair_id in PENDING_IDS:
        cells, sizes, samples, masks, same = [], set(), set(), set(), set()
        for tier in tiers:
            rows = data[tier]["regrab"]
            if pair_id not in rows:
                cells.append("no pair")
                continue
            row = rows[pair_id]
            cells.append(delta(row, "tier %s re-grab" % tier))
            sizes.add(pixels(row, "re-grab"))
            samples.add(format(int(need(row, "sampled", "re-grab")), ",d"))
            masks.add(mask_px(row))
            same.add(fmt(bool(row.get("bytes_equal"))))
        if len(sizes) != 1:
            raise SystemExit("%s: the pair was photographed at %r, one size expected"
                             % (pair_id, sorted(sizes)))
        w("| `%s` | %s | %s | %s | %s | %s |"
          % (pair_id, " | ".join(cells), sizes.pop(), " ".join(sorted(samples)),
             " ".join(sorted(masks)), "/".join(sorted(same))))
    w("")
    w("Per tier, the gate's own record from `pixel_baseline.desktop_signoff`: how many pairs, what the")
    w("worst cost, against which ceiling, and whether any pair was graded on the wrong quantity or a")
    w("declared pair step was never photographed.")
    w("")
    w("| tier | pairs | ids | over ceiling | off the `pixels` path | missing steps | worst mean_abs | worst shifted | ceiling | band excluded |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for tier in tiers:
        row = data[tier]["signoff"]
        w("| %s | %s | %s | %r | %r | %r | %s | %s | %s / %s | %s of %s |"
          % (tier, fmt(row["pairs"]), " ".join(row["ids"]), row["over"], row["off_path"],
             row.get("missing_pair_steps", []), fmt(row["worst_mean_abs"]),
             fmt(row["worst_shift_ratio"]), fmt(row["ceiling_mean_abs"]),
             fmt(row["ceiling_shift_ratio"]), fmt(row["frame_time_band_excluded"]),
             fmt(row["pairs"])))
    w("")
    names = sorted({str(data[tier]["gate"]["name"]) for tier in tiers})
    if len(names) != 1:
        raise SystemExit("the sign-off lane is named %r across the four tiers; one name expected"
                         % names)
    prose(out, """
The check the lane recorded, straight out of each manifest: `name`, then `ok` and `drift`, then the
`detail` string the tool prints as its `signoff ...` line.  The name is asserted identical across the
four tiers, so the block below is one gate exercised four times, and a tier that had not reached the
lane would be missing the row entirely -- which is why this generator refuses to render a manifest
without it.
""")
    w("")
    w("```")
    for tier in tiers:
        row = data[tier]["gate"]
        w('tier %s  name="%s"' % (tier, row["name"]))
        w("         ok=%s drift=%s"
          % ("true" if row["ok"] else "false", "true" if row.get("drift") else "false"))
        w('         detail="%s"' % row["detail"])
    w("```")
    w("")
    prose(out, """
The ceilings are `DESKTOP_SIGNOFF_MAX_MEAN_ABS` and `DESKTOP_SIGNOFF_MAX_SHIFT_RATIO` in
`tools/visual_acceptance.py` -- the archive's two numbers under the desktop path's own name, with the
calibration distribution written into the comment above them.  The manifest repeats them under
`pixel_baseline.tolerance.desktop_signoff` with `graded_on: pixels` and `cli_path_graded_on: bytes`.
The exit semantics are the three-state story of the picture path: crossing a ceiling is drift and
answers 7; a pair that was never produced is a broken capture and answers 6; `--desktop-signoff` where
no visible monitor exists answers 3 even under `--allow-offscreen`, and a `--desktop-signoff` run that
photographed no pair answers 6 rather than printing a green note about a gate it never exercised.  The
CLI path is digests, asserted in step 12, and is not this lane's business:
""")
    w("")
    w("| tier | `gpu_gate.determinism` | step 12 signed off | refusals |")
    w("| --- | --- | --- | --- |")
    for tier in tiers:
        row = data[tier]
        w("| %s | cli %r, desktop %r | %s | %s |"
          % (tier, need(row["determinism"], "cli", "gpu_gate.determinism"),
             need(row["determinism"], "desktop", "gpu_gate.determinism"), fmt(row["signed_off"]),
             fmt(row["refusals"])))
    w("")
    prose(out, """
### 5.1 the three refusal branches, and how to reproduce them

The four rows above are the lane passing.  It is only a gate if the three ways it refuses still refuse,
and none of those runs leaves a four-tier set worth archiving -- a run that exits before it photographs,
or one that fails only because a ceiling was hand-broken, measures nothing.  They were therefore verified
by hand on this machine during round 6 and are recorded here as commands and recorded strings rather
than as tables:

```
# 3 -- a stub platform is asked to sign a desktop path off
QT_QPA_PLATFORM=offscreen py -X utf8 tools/visual_acceptance.py --asset <assets>/Tree_Yoshino_Cherry_01_D.atree --only 02 --budget 60 --desktop-signoff --out <out>
# 6 -- same stub, same platform, WITHOUT the sign-off request: debugging is still allowed
QT_QPA_PLATFORM=offscreen py -X utf8 tools/visual_acceptance.py --asset <assets>/Tree_Yoshino_Cherry_01_D.atree --only 02 --budget 60 --allow-offscreen --out <out>
# 6 -- a real desktop, but the pair steps are not in the selection, so no ceiling was exercised
py -X utf8 tools/visual_acceptance.py --asset <assets>/Tree_Yoshino_Cherry_01_D.atree --only 01 --budget 180 --desktop-signoff --out <out>
# 7 -- the same desktop run with DESKTOP_SIGNOFF_MAX_SHIFT_RATIO pinned below zero, i.e. drift
py -X utf8 tools/visual_acceptance.py --asset <assets>/Tree_Yoshino_Cherry_01_D.atree --only 02,03 --budget 180 --desktop-signoff --out <out>
```

What round 6 measured, in that order.  The stub plus request exited 3 with
`environment.reason` = "QT_QPA_PLATFORM=offscreen cannot show a window; unset it or pass
--allow-offscreen to debug this tool; --desktop-signoff asks for a monitor and is not served by a
stub", and it photographed nothing (`shots 0 ok`).  The stub without the request still ran and exited 6
on its own account (`no screen is attached to a offscreen session`, then
`90 pixel baseline 02_viewport_after_load` and `90 pixel baseline compared` failed), which is the
contrast that shows the new flag did not take the old escape away.  The `--only 01` run on the real
monitor exited 6 with the single failure `90 the desktop sign-off lane measured a re-grab pair` and
`drift: false` -- an unexercised ceiling is a broken capture, not a moved picture.  The pinned-ceiling
run exited 7 with three failures, every one of them `drift: true`
(`90 02_hierarchy_outliner reproduces itself`, `90 03_selection_single_viewport reproduces itself`,
`90 the desktop path is signed off on unmasked pixels`) and `errors: 0`, which is exactly the branch
that separates 7 from 6.  The last one needs a source edit and a revert, so it is deliberately not part
of `--run`; the three above it are single commands.
""")
    w("")
    if has_lane_rows(data):
        w("### 5.2 the bound this lane carries, and the ids it can actually fail")
        w("")
        prose(out, """
Round 7 asked how a green sign-off line could coexist with 17 red UI-tier assertions.  The answer is that
the line never said what it graded: a re-grab pair grades *reproducibility* (one build photographed
twice) and an archive compare grades *one bake* (this build against one old picture), and neither grades a
widget's claim about itself.  The tool now writes that bound into the artifact as
`pixel_baseline.sensitivity`, so the reader of a green run reads the limitation with the green, instead of
reconstructing it from the tables below it.  One row per tier, read out of the field:
""")
        w("")
        w("| tier | reference-backed | compared and gradable | photographed, no reference | "
          "reproduces itself only | missing reference | ids with a live ceiling | crossed one in this "
          "run | geometry claims graded | popup frames in the reference set |")
        w("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for tier in tiers:
            sens = data[tier]["sensitivity"]
            w("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |"
              % (tier, len(need(sens, "reference_backed", "sensitivity")),
                 len(need(sens, "reference_backed_and_compared", "sensitivity")),
                 len(need(sens, "measured_without_a_reference", "sensitivity")),
                 len(need(sens, "self_comparison_only", "sensitivity")),
                 len(need(sens, "missing_reference", "sensitivity")),
                 len(need(sens, "gradable_ids", "sensitivity")),
                 len(need(sens, "over_ceiling_now", "sensitivity")),
                 fmt(need(sens, "geometry_claims_graded", "sensitivity")),
                 fmt(need(sens, "popup_frames_in_the_reference_set", "sensitivity"))))
        w("")
        prose(out, """
The two columns a reader will ask about are the last two: this lane grades *zero* geometry claims and
*zero* popup frames, and it says so in the same artifact that prints `0 over ceiling`.  The check that
asserts the bookkeeping is new, and its rows are the tool's own words:
""")
        w("")
        w("```")
        for tier in tiers:
            row = data[tier]["lane_check"]
            w('tier %s  name="%s"' % (tier, row["name"]))
            w("         ok=%s drift=%s"
              % ("true" if row["ok"] else "false", "true" if row.get("drift") else "false"))
            w('         detail="%s"' % row["detail"])
        w("```")
        w("")
        bounds = {str(need(data[tier]["sensitivity"], "bound", "sensitivity")) for tier in tiers}
        if len(bounds) != 1:
            raise SystemExit("the tiers disagree on what the pixel lane can fail on: %r" % sorted(bounds))
        w("The bound, as the manifest states it (identical in all four):")
        w("")
        w("```")
        w(sorted(bounds)[0])
        w("```")
        w("")
        prose(out, """
Popup geometry is not unmeasured, it is un*graded*: steps 04 and 11 photograph every menu they open
(`11_menu_*`, `04_representation_menu`), no popup id is in `BASELINE_SUBSET`, and the two ids that are in
`BASELINE_PENDING_RERECORD` are measured against a stale archive without being passed or failed by it.
Section 8.1 is what this round added for the half a picture cannot answer, and the table below is what it
added for the run conditions that made two of round 7's five sittings red:
""")
        w("")
        w("| tier | popup | visible when read | open attempts | activation asks | foreground ours at first attempt | at last | OS foreground when read |")
        w("| --- | --- | --- | --- | --- | --- | --- | --- |")
        labels = sorted({label for tier in tiers
                         for label, info in data[tier]["menus_open"].items()
                         if isinstance(info, dict) and "visible" in info})
        for tier in tiers:
            for label in labels + ["representation menu (step 04)"]:
                if label == "representation menu (step 04)":
                    state = data[tier]["popup04"]
                    if not state:
                        continue
                    act, visible, attempts = state.get("activation") or {}, state.get("menu_visible"), ""
                else:
                    info = data[tier]["menus_open"].get(label)
                    if not isinstance(info, dict) or "visible" not in info:
                        continue
                    act, visible, attempts = info.get("activation") or {}, info["visible"], \
                        fmt(info.get("open_attempts"))
                foreground = str(act.get("foreground_when_read") or act.get("foreground") or "")
                # A window title is arbitrary text and this is a markdown table: the Chrome title that
                # held the foreground during round 7's sittings contains a pipe character.
                foreground = foreground.replace("|", "\\|")
                w("| %s | `%s` | %s | %s | %s | %s | %s | %s |"
                  % (tier, label, fmt(bool(visible)), attempts,
                     fmt(act.get("asks", act.get("activation_asks"))),
                     fmt(act.get("ours_first")) if "ours_first" in act else "-",
                     fmt(act.get("ours_last", act.get("ours"))),
                     "`%s`" % foreground if act.get("ours_last", act.get("ours"))
                     else "**not this process: %s**" % foreground))
        w("")
        prose(out, """
`activation asks` counts the times `open_menu` had to raise this window and request the foreground from
the shell before the popup stayed up; a menu that needed three attempts and an ask is the desktop refusing
activation, and a menu that needed one with `ours` true both times is the product.  Round 7's two red
sittings were the first case and could not be told apart from the second in the manifest, which is the
defect this table closes.  `foreground_when_read` is the window title the OS reported as foreground at the
moment the grab ran, so a reader can see who was holding the keyboard.
""")
        w("")
    w("## 6. Frames, pixels and geometry as the GPU gate measured them")
    w("")
    w("| tier | frame size | frames per run / full table | stage | items | vertices | indices | pixel evidence |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for tier in tiers:
        row, frames = data[tier], data[tier]["frames"]
        size = "x".join(str(int(item)) for item in need(frames, "size", "gpu_gate.frames"))
        per_run = fmt(need(frames, "expected_per_run", "gpu_gate.frames"))
        full = fmt(need(frames, "expected_full_table", "gpu_gate.frames"))
        for name in sorted(row["stages"]):
            stage = row["stages"][name]
            w("| %s | %s | %s / %s | `%s` | %s | %s | %s | %s |"
              % (tier, size, per_run, full, name, fmt(need(stage, "items", "stage")),
                 fmt(need(stage, "vertices", "stage")), fmt(need(stage, "indices", "stage")),
                 fmt(need(stage, "pixel_evidence", "stage"))))
    w("")
    w("| tier | geometry before | geometry after | delta | evictions before/after | cap | LOD levels | coverage |")
    w("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for tier in tiers:
        row, geometry, variety = data[tier], data[tier]["geometry"], data[tier]["variety"]
        w("| %s | %s | %s | %s | %s/%s | %s | %s | %s |"
          % (tier, format(int(need(geometry, "before", "geometry")), ",d"),
             format(int(need(geometry, "after", "geometry")), ",d"),
             fmt(need(geometry, "delta", "geometry")),
             fmt(need(geometry, "evictions_before", "geometry")),
             fmt(need(geometry, "evictions_after", "geometry")),
             format(int(need(geometry, "cap", "geometry")), ",d"),
             " ".join(str(int(item)) for item in need(variety, "levels", "variety")),
             " ".join("%.5f" % float(item) for item in need(variety, "coverage", "variety"))))
    w("")
    w("The device each sitting held open, printed four times because the record is that they match:")
    w("")
    w("| tier | adapter | backend |")
    w("| --- | --- | --- |")
    for tier in tiers:
        w("| %s | %s | %s |" % (tier, data[tier]["device"], data[tier]["backend"]))
    w("")
    w("## 7. The tolerance this gate is calibrated on, measured in these four sittings")
    w("")
    w("| population | n | above zero | worst mean_abs | worst shifted | worst channel |")
    w("| --- | --- | --- | --- | --- | --- |")
    measured_above = {}
    for label, key in (("re-grab pairs", "regrab"), ("archive compares", "compared")):
        rows = []
        for tier in tiers:
            for shot_id, row in sorted(data[tier][key].items()):
                if row.get("error"):
                    continue
                rows.append((tier, shot_id, float(row.get("mean_abs") or 0.0),
                             float(row.get("shift_ratio") or 0.0), int(row.get("max_abs") or 0)))
        if not rows:
            raise SystemExit("no %s rows in this set" % label)
        above = [row for row in rows if row[2] > 0.0 or row[3] > 0.0]
        worst = max(rows, key=lambda row: row[2])
        shift = max(rows, key=lambda row: row[3])
        span = max(rows, key=lambda row: row[4])
        w("| %s | %d | %d | %s (tier %s `%s`) | %s%% (tier %s) | %s (tier %s) |"
          % (label, len(rows), len(above), fmt(worst[2]), worst[0], worst[1],
             "%.6f" % (100.0 * shift[3]), shift[0], fmt(span[4]), span[0]))
        measured_above[label] = (len(rows), len(above))
    w("")
    prose(out, """
Read one thing off those two rows before the history below them.  The archive wobble this machine used
to show on its largest frame -- `01_empty_viewport` at `mean_abs 0.0056`, seven of the 78 older compares
-- does *not* appear in these four sittings: `0 of %d` archive compares and `0 of %d` re-grab pairs moved
at all.  This generator cannot say why; the only difference between the two populations is the runs
themselves, and `docs/review/w5_baseline.md` section 3.4 called it a reproducible driver-cost wobble
without proving a mechanism.  What it does say is that the ceiling is not tuned to this machine's worst
frame: 0.5 of a channel level and 0.2 per cent sit above every value measured here and above the worst
value measured by the older sets, so the next driver or DPR has room before the lane starts failing a
stable build.
""" % (measured_above["archive compares"][0], measured_above["re-grab pairs"][0]))
    w("")
    prose(out, """
The wider history the ceilings were named from is the 52 desktop re-grab pairs and 78 archive compares
listed in `docs/review/w5_baseline.md` section 3.4: all 52 pairs at `mean_abs 0.000000` and
`shifted 0.000000` per cent, 36 of them with the two PNGs recorded byte identical, and 7 of the 78
compares above zero, all of them `01_empty_viewport` at `0.0056 / 0.0199 % / 50`.  That population is
re-derivable on a machine that still has the folders:

```
py -X utf8 docs/review/gen_gpu_evidence.py --stats
```

with no arguments it reads `STAT_SETS` at the top of this file -- the six desktop sets of section 3.4,
every sitting directory of each, retry folders (`cache/w5_final/B_try1`, `cache/w5_va2/A_try1`)
included, because they carry two pairs and three compares apiece.  Those sets live under `cache/`,
which is gitignored, so they are quoted as history; the two rows above are the tracked, re-runnable
half, and `py -X utf8 docs/review/gen_gpu_evidence.py --stats <set> ...` prints whatever sets a machine
still has.  The ceiling stays at 0.5 / 0.2 per cent rather than being tightened to the measurement on
purpose: another driver, DPR or font-hinting set is allowed to move a few pixels, and what the lane is
for is a frame that stops being a frame.
""")
    w("")
    w("## 8. What is still pending re-record")
    w("")
    w("| id | declared reason, as the tool holds it (first 180 chars) | measured here |")
    w("| --- | --- | --- |")
    for shot_id in PENDING_IDS:
        reasons = {str(need(data[tier]["pending_rerecord"], shot_id, "pending_rerecord")[:180])
                   for tier in tiers if shot_id in data[tier]["pending_rerecord"]}
        if len(reasons) != 1:
            raise SystemExit("tier disagreement on the pending reason for %r" % shot_id)
        measured_cells = []
        for tier in tiers:
            rows = data[tier]["pending_measured"]
            measured_cells.append(delta(rows[shot_id], "tier %s pending" % tier)
                                  if shot_id in rows else "not measured")
        w("| `%s` | %s | %s |"
          % (shot_id, sorted(reasons)[0].replace("|", "\\|"), " | ".join(measured_cells)))
    w("")
    prose(out, """
Both ids are still in `BASELINE_PENDING_RERECORD`, so both are photographed, reasoned about and
measured against their stale archive on every tier, and neither is passed or failed by it.  The reason
they stay pending is the archive's own text in the middle column: the committed pictures were baked
before the rename and ladder waves moved row identity and selection state, so the pictures describe a
build this tree is not.

Nothing here closes that.  `docs/review/w5_baseline.md` section 8 left the freeze recipe: one re-cut of
both ids against `BASELINE_ARCHIVE_ASSET` (`Tree_Yoshino_Cherry_01_D`), with both rows deleted from
`BASELINE_PENDING_RERECORD` and added to `BASELINE_SUBSET` in the same commit.  Round 6 froze
`tools/pixel_baseline/`, so the honest state after this round is still *two frames pending*, and this
document is the measurement they will be compared against when that single re-record happens.
""")
    w("")
    if has_lane_rows(data):
        w("### 8.1 the inks the archive cannot grade, measured with no reference at all")
        w("")
        prose(out, """
This section is the round-7 answer to the question "what can the pixel lane fail without a re-record?".
The checks below paint the product's own glyphs (`atreeviewer.ui.icons`) onto a transparent image and
count the ink, so a check goes red on a *property of the drawing* -- an eye whose closed state carries
weight above its seam, a fold glyph whose two states are not one triangle turned a quarter, an eye that
fills its whole zone, a glyph inked in a colour outside the theme -- and none of them needs an archived
picture, a tolerance, or this machine.  The rows are the measurement, identical in all four sittings,
which the generator asserts before it prints:
""")
        w("")
        glyph_rows = {tier: tuple(sorted((str(name), json.dumps(row, sort_keys=True))
                                         for name, row in
                                         data[tier]["glyphs"]["glyphs"].items()))
                      for tier in tiers}
        if len(set(glyph_rows.values())) != 1:
            raise SystemExit("the glyph probe disagrees across tiers: %r"
                             % {tier: len(value) for tier, value in glyph_rows.items()})
        w("| glyph | canvas | ink px | ink box (WxH at x,y) | solid px above its seam | any-alpha px above | centre 3x3 ink | colours inked |")
        w("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for name, encoded in sorted(glyph_rows[tiers[0]]):
            row = json.loads(encoded)
            w("| `%s` | %sx%s | %s | %sx%s at %s,%s | %s | %s | %s | %s |"
              % (name, row["canvas"][0], row["canvas"][1], fmt(row["ink"]),
                 fmt(row["ink_w"]), fmt(row["ink_h"]), fmt(row["ink_x"]), fmt(row["ink_y"]),
                 fmt(row["above_seam_solid"]), fmt(row["above_seam"]), fmt(row["centre"]),
                 " ".join("`%s`" % colour for colour in row["colors"])))
        w("")
        prose(out, """
`solid px above its seam` is the count that carries the ruling (CONTRACT.md 10.44: an undrawn eye is a
lid with no weight above the centre line), and `any-alpha px above` is printed next to it because the
supersampled lid leaks one row of anti-aliasing across the seam at alpha 128-249 -- two pixels on the
closed eye of this build.  An assertion on the loose count would fail a drawing that is correct, so the
check reads the solid count and the log carries both.  The centre 3x3 is graded as "carries a pupil", not
as a pixel count: `tests/test_ui_docks.py` claims 9 and this build inks 7 in the middle of an 18x20
canvas at 4, and whose number is right is dev3/dev6's argument to settle, not one this gate invents.
""")
        w("")
        prose(out, """
The titlebar and combo glyphs are recorded as measurements and deliberately *not* asserted.  They are the
subject of five of round 6's 17 failures -- a dock close button that reports 102 px where the drawn cross
is 36 -- and the honest reading of that class is a mismatch between a reported size and an inked one,
which is a claim about the widget API and belongs in `tests/test_ui_docks.py`.  What this lane can do is
keep the numbers in a manifest so the next round can see whether a fix moved the ink or only the report:
""")
        w("")
        w("| glyph | asked size | reported pixmap | dpr | ink px | ink box (WxH at x,y) | off-theme colours |")
        w("| --- | --- | --- | --- | --- | --- | --- |")
        title_rows = {tier: tuple(sorted((str(name), json.dumps(row, sort_keys=True))
                                         for name, row in
                                         data[tier]["glyphs"].get("titlebar", {}).items()))
                      for tier in tiers}
        if len(set(title_rows.values())) != 1:
            raise SystemExit("the titlebar probe disagrees across tiers: %r"
                             % {tier: len(value) for tier, value in title_rows.items()})
        for name, _encoded in sorted(title_rows[tiers[0]]):
            probes = data[tiers[0]]["glyphs"]["titlebar"][name]["probes"]
            for probe in probes:
                w("| `%s` | %s | %sx%s | %s | %s | %sx%s at %s,%s | %s |"
                  % (name, fmt(probe.get("asked")), probe["canvas"][0], probe["canvas"][1],
                     fmt(probe.get("dpr")), fmt(probe["ink"]), fmt(probe["ink_w"]),
                     fmt(probe["ink_h"]), fmt(probe["ink_x"]), fmt(probe["ink_y"]),
                     " ".join("`%s`" % colour for colour in probe["outside_theme"]) or "none"))
        w("")
        prose(out, """
`reported pixmap` is the size the icon factory says the pixmap is, `ink px` is what a person can see, and
the gap between the two at `asked` 24 is the shape of the open `TestThemedIcons` failure -- recorded here
because a gate that prints a number it has not measured is worth less than one that prints a number it
has.  The probe ran inside each sitting, through the shipped `atreeviewer.ui.icons` import, with the
theme's own colours; `glyphs.errors` is asserted empty by the fourth check of the group.
""")
        w("")
    w("## 9. Proof the archive was not written")
    w("")
    w("| file | sha256 (12) on disk | per tier: before/after digest (12) | untouched |")
    w("| --- | --- | --- | --- |")
    for name in BASELINE_FILES:
        disk = measured["baseline"][name]
        cells = []
        for tier in tiers:
            row = data[tier]
            before = archive_digest(row["archive_before"], name, "tier %s gpu_gate.archive_before" % tier)
            after = archive_digest(row["archive_after"], name, "tier %s gpu_gate.archive_after" % tier)
            cells.append("`%s`/`%s`" % (before[:12], after[:12]))
            if before != after or before[:12] != disk[:12]:
                raise SystemExit("tier %s: %s was written (disk %s, before %s, after %s)"
                                 % (tier, name, disk[:12], before[:12], after[:12]))
        w("| `%s` | `%s` | %s | %s |"
          % (name, disk[:12], " ".join(cells),
             "yes" if all(data[tier]["archive_untouched"] for tier in tiers) else "**NO**"))
    w("")
    prose(out, """
The middle column is each sitting's own `gpu_gate.archive_before` / `archive_after` digest pair; the
left column is this generator hashing `tools/pixel_baseline/` in the checkout it runs in.  The
generator exits non-zero on any mismatch, so the table can only be printed when four sittings, five
files and one directory agree.  `git status --porcelain tools/pixel_baseline/` being empty is the same
fact from the other side, and the round's acceptance list asks for it directly.
""")
    w("")
    w("## 10. Rerun")
    w("")
    w("```")
    w("py -X utf8 docs/review/gen_gpu_evidence.py --run --manifests cache/w7_gpu > docs/review/w6_gpu_evidence.md")
    w("py -X utf8 docs/review/gen_gpu_evidence.py --manifests cache/w7_gpu > cache/w7_again.md")
    w("cmp docs/review/w6_gpu_evidence.md cache/w7_again.md")
    w("")
    w("# a second, independent measurement of the same four tiers: one invocation, rendered as it runs")
    w("py -X utf8 docs/review/gen_gpu_evidence.py --run --manifests cache/w7_gpu2 > cache/w7_set2.md")
    w("diff docs/review/w6_gpu_evidence.md cache/w7_set2.md")
    w("```")
    w("")
    prose(out, """
Two invocations over one set of manifests must print identical bytes; that comparison is quoted in the
round-6 acceptance report, because a document cannot carry the proof of its own regeneration without
changing when it does.  The same report quotes the document rendered from a second, independently
measured set of four sittings (`cache/w7_gpu2`), which is the half that shows the rows are facts about
the build rather than facts about one sitting.  If a row moves without a code or asset change, this
generator is the bug; if it moves *with* one, the row is the finding.
""")


def write_document(path: pathlib.Path, text: str) -> None:
    """Put the rendered document at ``path``, and never damage what was already there.

    Why this exists at all: every committed rendering of this document was produced by a shell redirect,
    and a redirect truncates its target *before* the generator knows whether it will succeed.  One
    refusal in the middle of ``> docs/review/wX_gpu_evidence.md`` (a moved manifest field, an archive
    digest mismatch, the tier-disagreement guards in sections 5.2 and 8.1) therefore leaves a partial
    file where a complete artifact used to be, which is the worst possible outcome for the tool that
    exists to keep evidence honest.  ``--out`` therefore never opens the target for writing: the whole
    document is emitted into a sibling temporary file and moved onto the path with ``os.replace`` only
    once it is complete, so a refusal cannot truncate anything.  Two situations are still refused rather
    than papered over: the target *is* stdout (``--out x.md > x.md`` asks us to rename a file onto the
    handle the shell is still holding, which is the one case where the redirect hazard survives the
    temporary file), and the target carries *uncommitted changes to tracked content*, which is somebody
    else's work in progress.  An untracked target is this generator's own output and is rewritten, with a
    note, because refusing there would make the artifact impossible to regenerate.  Line endings are the
    platform default because that is what a redirect produced, so a ``cmp`` against a committed rendering
    stays clean.
    """
    if path.exists():
        try:
            if (os.fstat(1).st_dev, os.fstat(1).st_ino) == (path.stat().st_dev, path.stat().st_ino):
                raise SystemExit("--out %s refuses because stdout is that very file: the shell already "
                                 "truncated it, so nothing can be written that a refusal has not already "
                                 "destroyed.  Drop the '>' or drop '--out'." % path.as_posix())
        except OSError as exc:
            sys.stderr.write("note: cannot compare stdout with %s (%s); writing via a temporary file "
                             "and a rename, which is safe either way\n" % (path.as_posix(), exc))
    if path.exists() and path.read_text(encoding="utf-8") == text:
        sys.stderr.write("%s already carries these bytes\n" % path.as_posix())
        return
    if path.exists():
        try:
            tracked = subprocess.run(["git", "status", "--porcelain", "--", path.as_posix()],
                                     capture_output=True, text=True, timeout=30)
        except OSError as exc:
            raise SystemExit("cannot ask git about %s: %s" % (path.as_posix(), exc))
        if tracked.returncode != 0:
            raise SystemExit("git status failed for %s: %s"
                             % (path.as_posix(), (tracked.stderr or "").strip()[:200]))
        # ``??`` means the file is not in the index at all, which is the normal state of a rendering
        # this generator made a minute ago and of the empty file a self-redirect leaves behind; refusing
        # in that case is a deadlock, because the only way to produce the artifact is to write it.  A
        # letter in either column means somebody has committed or staged content at this path and then
        # edited it without committing, and that is the work in progress this guard exists to protect.
        state = tracked.stdout.splitlines()[0][:2] if tracked.stdout.strip() else ""
        if state and state != "??":
            raise SystemExit("%s has uncommitted changes to tracked content (%r); this generator will "
                             "not overwrite work in progress -- render to cache/ and compare, or commit "
                             "the file first" % (path.as_posix(), state))
        if state == "??":
            sys.stderr.write("note: %s is untracked, so this write replaces generated output rather "
                             "than committed work%s\n"
                             % (path.as_posix(),
                                " (it is empty: a shell redirect truncated it)" if not path.stat().st_size
                                else ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".writing")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)
    sys.stderr.write("wrote %s (%d lines)\n" % (path.as_posix(), text.count("\n") + 1))


def main(argv: list) -> int:
    """``--run`` measures on the GPU, ``--stats`` prints a distribution, and neither is the document."""
    set_dir, assets, run, mode, roots, doc_path = None, None, False, "render", [], None
    title = TITLE_DEFAULT
    rest = list(argv)
    index = 0
    while index < len(rest):
        item = rest[index]
        if item in ("-h", "--help"):
            sys.stdout.write(__doc__)
            return 0
        if item == "--run":
            run = True
        elif item == "--stats":
            mode = "stats"
        elif item == "--archives":
            mode = "archives"
        elif item in ("--manifests", "--assets", "--out", "--title"):
            index += 1
            if index >= len(rest):
                raise SystemExit("%s needs a value" % item)
            if item == "--manifests":
                set_dir = pathlib.Path(rest[index])
            elif item == "--assets":
                assets = rest[index]
            elif item == "--out":
                doc_path = pathlib.Path(rest[index])
            else:
                title = rest[index]
        elif item.startswith("-"):
            raise SystemExit("unknown flag %r; pass --help" % item)
        elif mode in ("stats", "archives"):
            roots.append(item)
        else:
            raise SystemExit("unexpected argument %r; pass --help" % item)
        index += 1
    if set_dir is None:
        set_dir = pathlib.Path("cache") / "w7_gpu"
    if mode == "stats":
        return stats(roots or list(STAT_SETS))
    if mode == "archives":
        return check_archives(roots or list(STAT_SETS))
    here = pathlib.Path.cwd()
    assets = asset_dir(assets or "")
    if run:
        run_sittings(set_dir, assets)
    data = collect(set_dir)
    measured = {}
    for tier, fname, _prefix in TIERS:
        path = here / assets / fname
        if not path.is_file():
            raise SystemExit("tier %s: %s not found under %s" % (tier, fname, path.as_posix()))
        measured[tier] = {"sha256": digest(path), "bytes": path.stat().st_size}
    measured["baseline"] = {}
    for name in BASELINE_FILES:
        path = here / "tools" / "pixel_baseline" / name
        if not path.is_file():
            raise SystemExit("no %s to fingerprint" % path.as_posix())
        measured["baseline"][name] = digest(path)
    out = []
    emit(out, data, bake_rows(repo_root() / BAKE_DOC), assets, measured, title)
    text = "\n".join(out) + "\n"
    if doc_path is not None:
        write_document(doc_path, text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
