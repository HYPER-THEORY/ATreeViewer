# Round 6 / S6-H2 (dev2) - the gate's teeth: four dead rows retired, and what the freeze and A42 actually do when violated

Owner: dev2 (full stack). Tool: `tools/_rename.py`. Baseline: `main` @ `e11385d`, branch
`dev/2-w7` in `worktrees/dev2`. Interpreter: `py` (the `python` on PATH is a broken WindowsApps
stub).

Constraints honoured: nothing outside `tools/_rename.py`, `tools/outward_freeze.json` and this
document was committed. Product code and `tests/**` were **not** modified in any surviving state;
the two files that appear in section 4 are plants that exist only during the run and are deleted
before it ends, and the one product file edited in place is restored byte-for-byte (its sha256
prefix is printed on both sides of the edit). `tools/outward_freeze.json` was **not** regenerated:
the fingerprint is `2a5bbe44ca8133ce` at the start of this document and at the end of it, which is
what dev8 needs to hear.

Every number below was produced by the command printed above it, in this tree, at this commit.
Where a claim is reasoning rather than measurement, it says so.

## 0. Verdict

| # | task | result |
|---|---|---|
| A | drop the four rows the gate named as tolerating nothing | **done, and each death is attributed to an occurrence, not to a decision.** W-POLICY-A42 flipped *with* its rule (`violation 0` over 28 judged `rank` occurrences); W-NAMING-PRODUCT, W-HISTORY-CORE and W-HISTORY-UI lost their 28 occurrences to `W-REFUSAL-CORE`, which is permanent and rests on the keys themselves. **No row was deleted to announce that dev3's claim is verified** - that claim is still open, and section 7 says who owes it. |
| B | teeth: prove the gate bites | **done, four states, exit codes pasted in section 4.** A planted retired camelCase name in a scanned product file gives `residue 8`, `--gate` exit 1 while the copy axis stays green. A one-word rewording of a shipped refusal sentence gives `residue 0` and exit 1 **on the copy axis alone**. A planted `rank` in ladder context gives `violation 3`, `residue 3`, exit 1 on the policy axis. Removing the plants returns exit 0 everywhere. |
| C | is the LOD sentence's three-way producer inside the freeze scope? | **all three are frozen** - `model.py` entry 44, `_fallback.py` entry 62, `facade.py` entry 49. They are three *separate* pinned texts, so the freeze pins each copy against its own history; it does **not** assert the three still render identically. Section 5 states the difference and who covers it. |
| - | fingerprint movement | **none.** `2a5bbe44ca8133ce`, 1343 strings in 35 files, 60555 characters, before and after this round's edits. |

## 1. Why the four rows are dead, occurrence by occurrence

`--gate` on the merged baseline said:

```
gate: 4 allowlist rows tolerate nothing: W-POLICY-A42, W-NAMING-PRODUCT, W-HISTORY-CORE, W-HISTORY-UI
      delete them: py tools/_rename.py --drop W-POLICY-A42,W-NAMING-PRODUCT,W-HISTORY-CORE,W-HISTORY-UI --apply
```

A row with no sites is not a tolerance, so all four went. That is only safe if nothing they used
to excuse became unexplained, and that is a measurement, not an assumption: the tree as of
`2611f32` (the commit that introduced these rows) was read out of the object store into a scratch
directory, scanned, and every site the four rows owned was listed by `path:line run kind`.

| row | sites it owned at `2611f32` | where those occurrences are now |
|---|---|---|
| `W-POLICY-A42` | 6 x `keep:policy-pending`: `atreeviewer/ui/facade.py:2523 2524 2535 2536`, `tests/test_core_format.py:2341 2344` | renamed, not re-filed: `facade.py` now reads `for lod_index in range(levels):` and publishes `"lod_index": lod_index`; `tests/test_core_format.py` has no `rank` left. `--policy` counts `violation 0 / exempt 15 / ambiguous 0 / none 13`. |
| `W-NAMING-PRODUCT` | 26 x `keep:naming-table` at `protocol.py:163 168 169 182 191 192 264`, `facade.py:653 654 655 660 661` | dev/3-w6 folded that prose into the refusal tables' own docstrings, so the same occurrences are now `keep:refusal-table` - e.g. `protocol.py:167 cluster_bounds`, `protocol.py:168 cluster_count`, `protocol.py:172 voxel_cluster`, `facade.py:663 mesh_clusters`. `W-REFUSAL-CORE` carries them: **36 -> 64** while these rows went **26 -> 0**. |
| `W-HISTORY-CORE` | 1 x `keep:history-mention`: `protocol.py:189 'node_mesh_cluster'` | same move; the tree-wide `keep:history-mention` count is now 1 and it lives in `docs/` under `W-HISTORY-DOCS`. |
| `W-HISTORY-UI` | 1 x `keep:history-mention`: `facade.py:659 'voxel_cluster'` | `facade.py:663 'voxel_cluster'` is `keep:refusal-table` now, owned by `W-REFUSAL-CORE`. |

Tree-wide kind census on the committed tree (`py tools/_rename.py --gate`, `by disposition` block),
which is the arithmetic behind the table:

```
keep:annotated 129   keep:byte-authority 49   keep:english 162   keep:executor-map 103
keep:forensic-probe 59   keep:forensic-report 105   keep:history-mention 1
keep:naming-table 729   keep:refusal-table 93   keep:review-record 1073
keep:upstream-name 228   keep:upstream-word 4
```

`keep:naming-table` is 729 and **none of it is in `atreeviewer/`**: `docs/NAMING.md` (450),
`tools/_rename.py` (272), `README.md` (3), `docs/CONTRACT.md` (3), `tests/fixtures/synth_assets.py`
(1). The tool's own share fell from 280 to 272 when the rows were deleted, because the dead rows
*were* the dead text: the sentences inside those four bracketed blocks were the occurrences they
claimed. The product side of that class is empty because the only product text that quotes retired
spellings is refusal data, which is a stronger and permanent reason than "prose about a table" --
`keep:refusal-table` is 93, of which 64 are under `atreeviewer/` (`protocol.py` 35, `facade.py` 25,
`dock_manager.py` 4). `keep:policy-pending` does not appear at all, because the rule is no longer
pending.

**What was deliberately not concluded here.** `W-HISTORY-CORE` and `W-HISTORY-UI` existed to excuse
the claim *that these keys were live on the wire in earlier builds*. Deleting the rows does not
verify that claim; it removes a tolerance nobody is using any more. If dev3's verification comes
back saying the prose must name `voxel_cluster` and friends again, the gate will report those
occurrences as unexplained and a row will have to be written with the evidence - which is the
correct order of operations, and the reason a pending row is not a notebook. Section 7 carries the
open item.

## 2. A42 is now `enforced`, and the row went with it

The row's own text from wave 5 named the closure: *"Flipping A42 to enforced makes the identical
sites residue and this row stale in the same run, which is what stops pending from becoming a
bin."* The condition was met by merges, not by this document:

```
$ py tools/_rename.py --policy | grep counts:
counts: violation 0, exempt 15, ambiguous 0, unjudged prose 13, total 28
```

`policy_selfcheck` refuses a half-applied switch in both directions - pending without a row, and
enforced with one - so the status change and the row deletion had to land together. `POLICY_CASES`
now demands `KIND_POLICY` (the action class) for its five positive cases instead of
`KIND_POLICY_PENDING`, and `allowlist_selfcheck` only requires a row for
`KIND_POLICY_PENDING` while some rule is actually pending, so the kind stays registered for a
future policy rule without leaving a dead tolerance behind.

Two consequences worth stating out loud:

* **A new ladder-context `rank` is residue.** Section 4 state 1d is that experiment: three hits,
  exit 1, with the fix printed on the hit (`means the LOD index, name it lod_index [A42, owner
  dev1]`). This also arms the prose path: a *quoted* `` ``rank`` `` in a comment or docstring whose
  line carries the ladder anchors is judged by the same basis, so writing about the retired name
  near `lod_error`/`LOD` in product code now costs a rename. That behaviour is pre-existing (it is
  how wave 4 handled `facade.py:1853`); enforcement is what made it expensive.
* **`--policy` no longer hides its dispatch.** `policy_lines` used to build the violation list and
  the one-commit-per-file dispatch only while the status was pending, so enforcing A42 would have
  printed `sites (0 judged as the rule's own violation class)` above three real violations - which
  is what the first run of this experiment caught. The block is now status-independent and the
  header says which verdict applies, including the third case neither wording had: an enforced rule
  with an empty violation list says the class is empty and that a new occurrence is residue the
  moment it appears, instead of printing a rename instruction over nothing.

## 3. The plants

Three files, all in the **scanned** scope. `cache/` is gitignored and `_scan.iter_source_files`
walks tracked-plus-untracked-but-not-ignored files, which is why the leader's `cache/bypasstest`
plant produced no signal; these produce one immediately.

`atreeviewer/core/_plant_teeth.py`, vocabulary axis:

```plant:vocab atreeviewer/core/_plant_teeth.py
"""Wave-6 teeth plant. Untracked, deleted by the driver, never committed.

Two names a viewer would write and the builder does not have, spelled the way round 4 closed:
camelCase with no underscore, which used to walk out of the gate as ``keep:upstream-name``.
"""


def row_probe(part_index, meshPartId):
    # type: (int, int) -> int
    return meshPartId + part_index


def name_probe(cluster_count, voxelClusterName):
    # type: (int, str) -> str
    return "%d|%s" % (cluster_count, voxelClusterName)
```

The same file with the copy axis added (appended after the vocabulary plant, so the two axes are
separated by construction rather than by argument):

```plant:copy atreeviewer/core/_plant_teeth.py

# a sentence a user could be shown, which is the freeze axis and not the vocabulary axis
REFUSED_TEXT = "this build refuses the retired name and never guesses a replacement for it"
```

`atreeviewer/core/_plant_policy.py`, policy axis. It contains no user-visible string, so only the
policy rule can react to it:

```plant:policy atreeviewer/core/_plant_policy.py
"""Wave-6 policy plant. Untracked, deleted by the driver, never committed.

``rank`` here is a position in the node's LOD ladder -- ``lod_error`` is the anchor -- which is
the meaning NAMING A42 retired. The file has no user-visible string, so only the policy axis can
react to it.
"""


def _ladder_step(node, rank, lod_error):
    # type: (int, int, float) -> float
    return lod_error * (rank + 1)
```

The copy axis is also exercised **in place**, on a real shipped sentence rather than a new file:
`atreeviewer/cli/controller.py:176`, entry 1 of that file in the frozen corpus,

```
"%s is not available: %s has no %s (owner %s)"   ->   "%s is not available: %s has not %s (owner %s)"
```

which is a refusal sentence a user reads when a role is missing a member. `no` -> `not` is one
character plus one, and the whole point of the freeze is that it does not matter how small it is.

The three fenced blocks above are not illustrations. Their info strings (`plant:<axis> <path>`) are
the driver's input: `docs/review/w6_gate_teeth_probe.py` parses them out of this document, writes
them to the paths named, runs the tool between the states and deletes them. A report and its
demonstration therefore cannot drift apart, because the demonstration reads the report. The one
in-place edit is a constant in the driver, `OLD_COPY`/`NEW_COPY`, and the driver refuses to run state
1c unless the literal it names occurs exactly once in `controller.py` -- if dev6 moves that sentence,
the driver prints *the refusal literal moved* and fails, instead of silently printing a green run.

## 4. Transcript

Verbatim stdout of `py docs/review/w6_gate_teeth_probe.py`, run against this tree. The driver reads
the plant blocks out of section 3 -- so what ran is literally what is
printed below -- writes them into
`atreeviewer/core/`, which is inside the scope `_scan.iter_source_files` actually returns, runs the
tool between every state, and deletes them in a `finally`. Each `$` line is a real subprocess and the
`(want N)` after its exit code is an assertion in the driver, so a gate that stopped biting turns
this transcript red without anyone having to read it. The only filtering is the driver's own: it
prints the lines that carry a verdict. Line endings are normalised to LF on the way in, as
everywhere in this repository; no other byte is altered.

One line in the block is unavoidably about the report itself. `hits tolerated by ... explained rows`
counts occurrences inside `docs/**`, and this document is in that scope, so pasting a transcript can
change the number the transcript prints. That is why the block below was regenerated *after* the
prose of this document settled: the two figures it prints -- `retained technical names 2731` and
`2735 hits tolerated by 23 explained rows` -- are what `py tools/_rename.py --gate` says about the
committed tree, so the transcript and section 8 agree rather than each being true of its own moment.
If this file is edited later, those two numbers move and nothing else in the block does; every
quantity that is a claim about the product (`domain residue`, `unexplained`, the copy string count,
the fingerprint and all exit codes) is independent of this directory, because none of it is counted
here.

```
== state 0: nothing planted ==
$ py tools/_rename.py --selfcheck   -> exit 0 (want 0)
    selfcheck ok: 54 classification cases, 14 policy-name cases, 23 allowlist rows, 7 reference forms, 10 freeze forms, 4 injected files
$ py tools/_rename.py --gate   -> exit 0 (want 0)
    gate: no actionable hits remain
    gate: the audit's split -- domain residue 0 in 0 files, retained technical names 2731, deferred 4, unexplained 0
    gate: 4 deferred sites in 2 rows, each owed to a named merge
    gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 13 of 28 occurrences; every basis is in --policy
    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
    gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
    gate: 2735 hits tolerated by 23 explained rows, 0 double claims
$ py tools/_rename.py --freeze   -> exit 0 (want 0)
    outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    what is frozen: non-docstring string literal under atreeviewer/ whose text contains whitespace and at least 6 characters
    verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings

== state 1a: retired vocabulary planted in a scanned product file ==
$ py tools/_rename.py --gate   -> exit 1 (want 1)
    gate: 8 actionable hits remain
    gate: the audit's split -- domain residue 8 in 1 files, retained technical names 2731, deferred 4, unexplained 0
    residue atreeviewer/core/_plant_teeth.py                        8
    gate: 4 deferred sites in 2 rows, each owed to a named merge
    gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 13 of 28 occurrences; every basis is in --policy
    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
    gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
$ py tools/_rename.py --lexicon   -> exit 0 (want 0)
    lexical classes: domain residue versus a retained technical name
    residue        8  retired vocabulary the tree still uses
    residue by file, the dispatch list
$ py tools/_rename.py --only atreeviewer/core/_plant_teeth.py --all   -> exit 0
    atreeviewer/core/_plant_teeth.py:8:delete-symbol -- P1 source-mesh identity has no v4 source
    atreeviewer/core/_plant_teeth.py:8:rename-identifier
    atreeviewer/core/_plant_teeth.py:10:rename-identifier
    atreeviewer/core/_plant_teeth.py:10:delete-symbol -- P1 source-mesh identity has no v4 source
    atreeviewer/core/_plant_teeth.py:13:rename-identifier
    atreeviewer/core/_plant_teeth.py:13:rename-identifier
    atreeviewer/core/_plant_teeth.py:15:rename-identifier
    atreeviewer/core/_plant_teeth.py:15:rename-identifier
   copy axis must not move for a vocabulary plant:
$ py tools/_rename.py --freeze   -> exit 0 (want 0)
    outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    what is frozen: non-docstring string literal under atreeviewer/ whose text contains whitespace and at least 6 characters
    verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings

== state 1b: same plant plus one user-visible sentence ==
$ py tools/_rename.py --gate   -> exit 1 (want 1)
    gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 13 of 28 occurrences; every basis is in --policy
    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
    gate: outward copy: 1344 strings in 36 files, 60629 characters, fingerprint 003f4ae0d58c9978
    gate: outward copy is not at its frozen point
    atreeviewer/core/_plant_teeth.py: 1 outward string(s) no file had before
    atreeviewer/core/_plant_teeth.py entry 0 added
    now:    this build refuses the retired name and never guesses a replacement for it
    verdict: outward copy drifted from the frozen point in 1 file(s)
$ py tools/_rename.py --freeze   -> exit 1 (want 1)
    outward copy: 1344 strings in 36 files, 60629 characters, fingerprint 003f4ae0d58c9978
    what is frozen: non-docstring string literal under atreeviewer/ whose text contains whitespace and at least 6 characters
    atreeviewer/core/_plant_teeth.py: 1 outward string(s) no file had before
    atreeviewer/core/_plant_teeth.py entry 0 added
    now:    this build refuses the retired name and never guesses a replacement for it
    verdict: outward copy drifted from the frozen point in 1 file(s)

== state 1c: one word of an existing refusal sentence, in place ==
   edited atreeviewer/cli/controller.py:176
$ py tools/_rename.py --freeze   -> exit 1 (want 1)
    outward copy: 1343 strings in 35 files, 60556 characters, fingerprint 08f4bccbd36bee08
    what is frozen: non-docstring string literal under atreeviewer/ whose text contains whitespace and at least 6 characters
    atreeviewer/cli/controller.py entry 1 changed
    frozen: %s is not available: %s has no %s (owner %s)
    now:    %s is not available: %s has not %s (owner %s)
    verdict: outward copy drifted from the frozen point in 1 file(s)
$ py tools/_rename.py --gate   -> exit 1 (want 1)
    gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 13 of 28 occurrences; every basis is in --policy
    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
    gate: outward copy: 1343 strings in 35 files, 60556 characters, fingerprint 08f4bccbd36bee08
    gate: outward copy is not at its frozen point
    atreeviewer/cli/controller.py entry 1 changed
    frozen: %s is not available: %s has no %s (owner %s)
    now:    %s is not available: %s has not %s (owner %s)
    verdict: outward copy drifted from the frozen point in 1 file(s)
   restored: digest c115b89ee6c8546e -> c115b89ee6c8546e, identical: True

== state 1d: rank planted in ladder context, A42 enforced ==
$ py tools/_rename.py --gate   -> exit 1 (want 1)
    gate: 3 actionable hits remain
    gate: the audit's split -- domain residue 3 in 1 files, retained technical names 2731, deferred 4, unexplained 0
    residue atreeviewer/core/_plant_policy.py                       3
    gate: 4 deferred sites in 2 rows, each owed to a named merge
    gate: policy names judged by scope -- violation 3 / exempt 15 / ambiguous 0 / none 13 of 31 occurrences; every basis is in --policy
    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
    gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
$ py tools/_rename.py --policy   -> exit 0 (want 0)
    sites (3 judged as the rule's own violation class -- residue: rename them, one commit per file)
    dispatch, one commit per file
$ py tools/_rename.py --only atreeviewer/core/_plant_policy.py --all   -> exit 0
    atreeviewer/core/_plant_policy.py:3:rename-policy-name -- quoted name in prose the same basis governs: means the LOD index, name it lod_index [A42, owner dev1, expires enforced: rename it to lod_index (NAMING A42/D02), or add a keep:policy-pending row and say which merge owes the rename]
    atreeviewer/core/_plant_policy.py:9:rename-policy-name -- A function name: means the LOD index, name it lod_index [A42, owner dev1, expires enforced: rename it to lod_index (NAMING A42/D02), or add a keep:policy-pending row and say which merge owes the rename]
    atreeviewer/core/_plant_policy.py:11:rename-policy-name -- A function name: means the LOD index, name it lod_index [A42, owner dev1, expires enforced: rename it to lod_index (NAMING A42/D02), or add a keep:policy-pending row and say which merge owes the rename]

== state 2: plants removed ==
$ py tools/_rename.py --selfcheck   -> exit 0 (want 0)
    selfcheck ok: 54 classification cases, 14 policy-name cases, 23 allowlist rows, 7 reference forms, 10 freeze forms, 4 injected files
$ py tools/_rename.py --gate   -> exit 0 (want 0)
    gate: no actionable hits remain
    gate: the audit's split -- domain residue 0 in 0 files, retained technical names 2731, deferred 4, unexplained 0
    gate: 4 deferred sites in 2 rows, each owed to a named merge
    gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 13 of 28 occurrences; every basis is in --policy
    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
    gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
    gate: 2735 hits tolerated by 23 explained rows, 0 double claims
$ py tools/_rename.py --freeze   -> exit 0 (want 0)
    outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
    what is frozen: non-docstring string literal under atreeviewer/ whose text contains whitespace and at least 6 characters
    verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings

plants left on disk: []
git status --porcelain after the run: [' M tools/_rename.py', '?? docs/review/w6_gate_teeth.md', '?? docs/review/w6_gate_teeth_probe.py']
every state hit its expected exit code: True
```

Five things in that transcript are worth naming, because they are the properties the brief asked for:

* **state 1a is a vocabulary signal only.** `domain residue 0 -> 8` in one file, and the eight sites
  are printed as `file:line:disposition`, so the number is an address list, not a count. Meanwhile
  `retained technical names 2731` and the copy fingerprint `2a5bbe44ca8133ce` do not move at all, and
  `--freeze` stays exit 0. Two axes, independently armed.
* **state 1b is a copy signal that the vocabulary axis cannot see.** The added literal is a sentence
  the tree never shipped: `1344 strings ... fingerprint 003f4ae0d58c9978`, `entry 0 added`, exit 1 on
  both `--gate` and `--freeze`. It is reported as *added*, not as a diff, which is the difference
  between "this string is new" and "this string changed".
* **state 1c is the one that matters for review**: an existing shipped sentence, one word, in place.
  `1343 strings` unchanged, `60555 -> 60556` characters, `entry 1 changed`, `frozen:`/`now:` pair
  printed side by side, fingerprint `08f4bccbd36bee08`, exit 1. Size of the edit is not an input to
  the verdict. The host file is restored from the bytes the driver read, and the digest is printed on
  both sides: `c115b89ee6c8546e -> c115b89ee6c8546e, identical: True`.
* **state 1d proves the policy axis is enforced, not advisory**: `violation 0 -> 3`, the three
  `rename-policy-name` dispositions name the basis (`A42, owner dev1`) and the expiry text now says
  *enforced: rename it to lod_index*, and `--policy` exits 0 with
  `residue: rename them, one commit per file` plus a per-file dispatch. A pending rule reports the
  same sites as deferred and exits 0, which is why the flip had to come with the row's death.
* **state 0 and state 2 are the same numbers**, which is the round trip: `residue 0`,
  `unexplained 0`, `2735 hits tolerated by 23 explained rows, 0 double claims`,
  `fingerprint 2a5bbe44ca8133ce`, exit 0. `plants left on disk: []`, and the only worktree residue is
  this document and its driver, both of which are the deliverable.

## 5. Does the freeze cover the three producers of the identical LOD sentence?

dev1's finding was that one sentence is produced in three places. **All three are inside the frozen
corpus**, keyed by `(path, ordinal)` and readable in `tools/outward_freeze.json`:

| producer | frozen entry | frozen text |
|---|---|---|
| `atreeviewer/core/model.py` `voxel_label` | `atreeviewer/core/model.py` entry 44 | `node %d voxel LOD %d (%.4f)` |
| `atreeviewer/cli/_fallback.py` label build | `atreeviewer/cli/_fallback.py` entry 62 | `node %d voxel LOD %d (%.4f)` |
| `atreeviewer/ui/facade.py` fake-ladder row | `atreeviewer/ui/facade.py` entry 49 | `node {0} voxel LOD {1} ({2:.4f})` |

So the answer to the question as asked is: the freeze is **not** pinning one copy while two can
drift. Every one of the three moves the fingerprint and fails `--gate` on its own.

The honest qualification is different and worth keeping in the record: the facade producer is
spelled with `str.format` placeholders, so it is a **different literal** from the other two. The
freeze detects a rewording of any of them; it does **not** detect the three drifting *into*
different rendered sentences (e.g. one side switching to `LOD %d` -> `level %d` while the other two
are changed to match). That is a cross-producer equality property, and it belongs to dev5's parity
suite, not to a copy freeze - widening the freeze to assert it would mean teaching the gate to
parse format placeholders and compare renderings, which is a different mechanism than the one being
claimed here. Reported, not silently widened.

## 6. What the freeze does not pin

Stated so nobody reads green here as a stronger guarantee than was built:

* docstrings, comments and `docs/**` / `README.md` prose are out of the corpus. That text is the
  naming gate's territory, and two gates owning the same string would fight; it is also why the
  state 1a plant produced no copy drift.
* literals without whitespace, and shorter than 6 characters, are out: wire keys, dtype codes,
  CLI flags, single words. Those are contract tokens, checked by `tests/test_core_format.py`.
* text assembled at runtime from several literals is frozen per literal, not per rendered sentence
  (section 5).
* the baseline records **that** copy moved, not **whether the move was approved**. Approval stays a
  review property; the baseline is what makes it diffable.
* `--freeze` compares live source to `tools/outward_freeze.json`. Editing the baseline to match a
  rewording is still drift against the committed file, and `git diff` on a 72 KB tracked JSON is
  where that argument gets had.

## 7. Open items handed on

1. **dev3, substantive and still owed**: whether the six retired wire keys (`voxel_cluster`,
   `mesh_clusters`, `cluster_bounds`, `builder_version`, `cluster_count`, `cluster_summary`) were
   in fact live reply keys at `4d19774`, and whether the facade provenance paragraph must name them
   again. `W-HISTORY-CORE` / `W-HISTORY-UI` were deleted because **no occurrence needs them**, not
   because that claim was checked. If the paragraph returns, re-add the row with the same evidence
   (`--allow` does not exist; the row is a bracketed block in `tools/_rename.py`, and the gate
   reports the occurrence as unexplained until it is there).
2. **dev8**: `docs/NAMING.md` A42 (row 271) still says *"the six locals still spelled `rank` are
   dev3's `facade.py` and dev5's `test_core_format.py`, deferred as W-POLICY-A42"*. All three
   clauses are now false - renamed, and the row is deleted, and the rule is enforced. `A42` also
   needs its status word changed from `open`/`deferred` to gate-enforced.
3. **leader**: `W-NAMING-TESTS` (1 site) and `W-ANNOT-TESTS` (3 sites) are now the only deferred
   rows, both dev5's. When dev5's old-name pins go, those two rows must go in the same merge or the
   gate turns red on stale rows, which is the behaviour this round exists to prevent.
4. **whoever changes shipped copy**: rerun `py tools/_rename.py --freeze --write` in the same
   commit as the rewording, and expect the JSON diff to be part of the review.
5. **dev4 / leader**: `tests/selftest.py --quick` fails on `test_no_machine_absolute_paths` because
   three recovered round-5 audit files under `docs/review/` hardcode a `C:/Users/...` path. It is a
   baseline condition, present at `e11385d` before this round opened, and it is not in my scope to
   edit dev4's documents. It needs a one-line change in each of the three files (a relative asset
   root, or a `# noqa`-style comment that the checker's `stripped.startswith("#")` rule already
   honours).

## 8. Reproduction

`py docs/review/w6_gate_teeth_probe.py` is the whole of section 4 and returns non-zero itself if any
state misses its expected exit code, so the transcript is re-runnable evidence rather than a quote.

On the committed tree (this document in its final form, no plants):

```
$ py tools/_rename.py --selfcheck                          exit 0
  selfcheck ok: 54 classification cases, 14 policy-name cases, 23 allowlist rows,
                7 reference forms, 10 freeze forms, 4 injected files
$ py tools/_rename.py --gate                               exit 0
  gate: no actionable hits remain
  gate: the audit's split -- domain residue 0 in 0 files, retained technical names 2731,
        deferred 4, unexplained 0
  gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 13
        of 28 occurrences; every basis is in --policy
  gate: 2735 hits tolerated by 23 explained rows, 0 double claims
  gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
$ py tools/_rename.py --freeze                             exit 0
  verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
$ py tools/_rename.py --drop W-HISTORY-CORE                exit 1
  drop: no bracketed row 'W-HISTORY-CORE' in .../tools/_rename.py   # gone from the file, not hidden
$ py -X utf8 tools/check_ascii.py .                        exit 0, "ASCII check ok: 135 file(s) clean"
$ py tools/check_py310.py .                                exit 0, "Python 3.10 check ok: 101 file(s) clean"
$ py -X utf8 tests/selftest.py --quick                     exit 1, see below
$ git status --porcelain                                   no plant path appears
```

`--quick` is **not** green on this branch, and it is not this round's doing: 11 of 12 suites pass and
the only failure is `test_static_checks / StaticCheckTest.test_no_machine_absolute_paths`, whose
three offenders are `docs/review/w5_dev4_range_law.py:24`,
`docs/review/w5_dev4_replica_stability.txt:13` and `docs/review/w5_dev4_shape_gap.py:25` -- files that
arrive from the baseline `e11385d` (dev4's round-5 recovery commit), each carrying a literal
`C:/Users/...` path. Neither file this round delivers appears in the offender list, which is why
section 8 quotes the elided `.../tools/_rename.py` instead of the real path the tool prints. Reported
in section 7 rather than fixed here: those three paths are dev4's, and rewriting another member's
deliverable to make a number look right is the failure mode this whole round is about.
