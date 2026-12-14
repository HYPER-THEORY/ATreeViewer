# Wave 7 / round 6: what the delivered default tier costs, and what this round removed

Owner: dev5. Question from PM: make `py tests/selftest.py` exit 0 on the delivered default
tier by removing real wall clock, not by moving the goalposts. Base `724b55f`, branch
`dev/5-w7`, this worktree, `py` = 3.13.11, Windows 10, RTX 4060. Every second below is a line
this branch printed on this box; nothing is modelled.

## 1. The commands

```
py tests/selftest.py                      # the delivered number, guard 50 s (contract 10.8)
py tests/selftest.py --quiet              # same run, no per item table (used for the pairs)
py tests/selftest.py --quick --quiet      # the shipped-asset-free tier
py tests/selftest.py --suite <name>       # one suite; never recorded as a tier
py tools/check_ascii.py . ; py tools/check_py310.py
py tools/_rename.py --gate ; py tools/_ladder_scan.py --gate
```

Logs are in `cache/w7/` (`base1.log`, `base2.log`, `after1.log`, `after2.log`, `runB.log`,
`runC.log`, `runD.log`, `after_quick.log`). `cache/` is gitignored, so this file is the record;
the logs are the raw evidence behind it while the worktree lives.

## 2. Baseline on this box, before any edit

```
base1  TOTAL 1170 pass, 0 fail, 0 error, 10 skip (0 blocked) in 48.11s of the 50s budget   exit 0
       witness start 1.45x, end 1.20x  (both inside the 1.60 quiet band, cpu ratio 1.21x/1.18x)
base2  BUDGET EXCEEDED: selftest budget 50.0s exceeded while running suite test_ui_docks
       TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 50.25s of the 50s budget        exit 3
       witness start 1.50x, end 1.14x
```

So the failure PM measured on merged main (64.78 s and 57.73 s, exit 3) reproduced here as a
run that finishes at 48.11 s and a run that trips the guard inside the first suite. Both
shapes are the same defect: the tier no longer fits the guard with any margin, so the load
band decides whether the delivered command is green. A tripped run also loses its evidence --
`run_suites` raises, `results` is never assigned, and the report prints only the four step rows
("TOTAL 4 pass"), which is why the number is 50.25 s and the case count is meaningless.

## 3. Where the seconds are, measured

`46.56 s` of the 47.00 s `after1` run is suite time; the runner itself (witness pair 0.19 s,
synthetic assets 0.004 s, the demo join, discovery of 16 modules in one process, the report) is
`0.44 s`. The per item table costs 6 ms of that (measured in `cache/w7/report_cost.py`: 0.006 s
for one write per row against 0.002 s for one write per table, 1180 rows, against a file).
Reporting is therefore not a lever, and this round says so with a number instead of a hunch.

Within the suites, the cold static scan was split apart (`cache/w7/parse_cost.py`, 94 tracked
`.py` files, 5.74 MiB):

```
  listing (git ls-files child)     18.4 ms
  reading + decoding                7.6 ms
  ast.parse                       900.9 ms
  ast.walk of every tree         463.2 ms
```

Three causes were found and fixed; they are in sections 4.1 to 4.3. Everything else in the
tier is product work under a real GPU, a real Qt widget tree or a real child interpreter, and
section 6 names its owners.

## 4. What this round changed

Four commits, each one a verified sub-step, each made before moving on:

```
2f86908 tests(w7): decode shipped tier A in the full tier, where the tier is defined
a553ada tests(w7): write each report table as one block, not one flush per row
af37432 tests(w7): let the rule suites answer one parse per file
c08c112 wip tests(w7): stop the tier from paying for its own accumulated scratch
```

### 4.1 `c08c112` -- scratch artifact names, and the directory that never stopped growing

`harness.unique_path(name, sub)` probes `stem.png`, `stem_1.png`, ... until it finds a free
slot. Its cost is therefore the number of artifacts an earlier run left under that stem.
`cache/selftest/png` held 4461 files (2325 of them `measure_*` frames), `maps` 1047 and
`broken` 712, and one call measured **41.92 ms**. `test_cli_end_to_end` asked for a scratch
name about 31 times per run: **1.3 s of the tier was spent re-discovering the cache of the
previous runs**, and it grew every run forever.

Two changes, both mine to make (the naming is inside the suite, the directory policy is the
tier wiring in `tests/selftest.py`):

* `tests/test_cli_end_to_end.py` names its scratch by construction: `artifact()` / `png()`
  build `<stem>-<pid>-<counter><ext>` from a process-local `itertools.count` and never touch
  the filesystem. Ten former `harness.unique_path` call sites now go through it. The files
  land in the same directories with the same extensions, so nothing that reads them changed.
  Measured on the directory as it now stands (883 files in `png`): `harness.unique_path`
  0.08 ms per call, `artifact()` 0.063 ms per call, and the first number is the one that was
  41.92 ms.
* `tests/selftest.py` bounds that directory: `prune_artifacts()` groups the files under
  `png`/`maps`/`broken` by their artifact stem (the new `-pid-n` suffix and the old `_n` suffix
  are recognised as the same name) and retires everything older than the newest
  `ARTIFACT_KEEP = 24` per name. It runs after the header and **before** `harness.Budget` is
  built, so the tier is billed for its own work and not for the housekeeping that keeps that
  work from growing. A run prints what it retired:

  ```
  scratch artifacts retired: 87 files, 0.2 MiB (the newest 24 per name are kept)
  ```

### 4.2 `af37432` -- two rule suites, one read and one parse per file

`test_static_rules` re-read and re-parsed the same 94 modules that `test_static_checks` had
already parsed a few hundred milliseconds earlier, in the same process. Every test module lives
under the name `harness.module_name(path)` = `atreeviewer_tests_<stem>`, so the rule suite now
looks up `sys.modules` for `atreeviewer_tests_test_static_checks` and borrows its source text
and its syntax tree at call time, falling back to its own read when the module is not loaded (a
filtered `--suite static_rules` run behaves exactly as before). Two guards keep the borrow
honest: a borrowed string is only accepted when it contains no U+FFFD replacement character,
and a cached entry is only accepted when its tree is not `None`, so a file that fails to parse
is still parsed by the suite that asserts on it.

Isolated suite A/B on this branch: `test_static_rules` **1722 ms to 562 ms**, 58 pass, 0 fail,
0 skip before and after. In the delivered tier: 1722 ms (base1) to 482 ms (runC).

The same commit shares one listing inside `test_static_checks`: `iter_files` asked the scanner
for four or five distinct suffix sets and each ask was its own `git ls-files` child at 18.4 ms.
It now asks once for the unfiltered tracked listing and filters that list per suffix set. The
listing is sorted by the tool before it filters, so each rule sees the same paths in the same
order -- checked against the four real suffix sets.

### 4.3 `2f86908` -- shipped tier A decodes in the tier that is defined to decode it

`tests/selftest.py` documents the delivered run as "synthetic assets, asset D, every CLI
command" and gives "--full ... also decode assets A, B and C". `test_cli_end_to_end.py` already
writes that boundary twice: "only asset D is loaded by default, pass --full for A/B/C" and, for
its tier sweep, "the tier sweep is the --full tier, the default run answers on tier D".
`test_material_columns.py` did not follow it: its `ElementRangesColumnTest.test_asset_A_columns_agree`
decoded the 75 MB container inside the delivered run.

Measured cost of that one case, from the delivered tier itself: **1204.3 ms** of a 1365 ms
suite (`after1.log`), against **156.1 ms** for the tier D pass of the identical `cross_check`.
CONTRACT.md 10.8 bills `test_material_columns` to core (slice 4 s) and states the rule for a
group that grows past its figure: "the group that grows past its figure trims setup and child
process cost, not assertions, and says so in the report". Core measured 3.85 s at base1 against
the 4 s slice only because nothing else moved; the asset-A decode was 1.11 s of it.

The case now reads the same flag the two cited cases read (`ATREEVIEWER_FULL`), skips with the
reason `10.8: decoding asset A costs 1.20 s and the default run answers on tier D`, and keeps
its full assertion set wherever it runs. Two consequences were handled rather than left:

* `test_the_index_count_is_the_one_the_renderer_uploads` looped over `("A", "D")`; it loops
  over the containers the tier decodes, otherwise it would have paid the A decode itself and
  the tier move would have bought nothing.
* `resources_ready()` checked both files on disk, which would have skipped the whole class --
  including the tier D pass -- on a checkout that holds D but not A. It now checks the set this
  run decodes.

A/B on this branch, same command, same session, same machine:

```
py tests/selftest.py --suite material_columns --quiet                 suite 213 ms  10 pass 1 skip  exit 0
ATREEVIEWER_FULL=1 py tests/selftest.py --suite material_columns --quiet
                                                                      suite 1412 ms 11 pass 0 skip  exit 0
```

`--full` still covers tier A, which is the condition PM set for moving a case. The delivered
count is 1169 pass + 11 skip = 1180 items, against 1170 + 10 = 1180 at base: one case named
above moved tier, no case was deleted and no assertion was narrowed.

## 5. Before and after

Same box, same delivered command, per contract 10.31 the witness pair of every run is printed.
`base1` is the branch with no edit; `runC` and `runD` are consecutive runs of the final tree.

```
suite                    base1   runC   delta    what the delta is
test_cli_end_to_end     13930  11933  -1997     4.1 (measured 1.3 s of it) + run spread
test_static_rules        1722    482  -1240     4.2, isolated A/B says -1160
test_material_columns    1231    124  -1107     4.3, isolated A/B says -1199
test_ui_docks            9223   8373   -850     not attributed (no edit here)
test_render_channels     3903   3550   -353     not attributed (no edit here)
test_ui_app              6800   6457   -343     not attributed (no edit here)
test_core_format         2407   2159   -248     not attributed (no edit here)
test_cli_vram_pressure   2163   1923   -240     not attributed (no edit here)
test_static_checks       3059   2886   -173     4.2 listing sharing, part of it
test_gates_wired          990    853   -137     not attributed
test_render_debug        1063    915   -148     not attributed
test_channels_synthetic   129    108    -21     not attributed
test_ui_warmup            375    369     -6     not attributed
test_render_voxel         547    520    -27     not attributed
test_format_synthetic      82     70    -12     not attributed
test_cli_empty_session     24     51    +27     not attributed
------------------------ ------  ------  ------
suite sum               47648  40773  -6875 ms
TOTAL                  48.11s  41.13s          exit 0 both, guard 50 s both
```

The two consecutive runs PM asked for, final tree, both inside the quiet band:

```
runC  TOTAL 1169 pass, 0 fail, 0 error, 11 skip (0 blocked) in 41.13s of the 50s budget   exit 0
      load witness pair: start (1.48x stall, 40 bursts, median 2.010 ms, cpu ratio 1.06x),
      end (1.34x stall, 40 bursts, median 1.783 ms, cpu ratio 1.16x) -- both inside the 1.60 quiet band
runD  TOTAL 1169 pass, 0 fail, 0 error, 11 skip (0 blocked) in 45.09s of the 50s budget   exit 0
      load witness pair: start (1.33x stall, 40 bursts, median 1.803 ms, cpu ratio 0.95x),
      end (1.35x stall, 40 bursts, median 2.042 ms, cpu ratio 1.07x) -- both inside the 1.60 quiet band
```

Two further runs of the same tree, for the honest spread rather than the best pair: `runB`
43.55 s exit 0 with the start sample 1.36x and the end sample 1.77x (outside the band, so the
ledger prints it as a contended run), and `after2` 52.03 s **exit 3** with 1.56x and 1.73x,
tripped inside `test_ui_docks`. On this box the delivered tier moves +-4 s between runs at
nearly identical witness readings; that is the number PM should plan around, not the 41.13 s.

The `-6875 ms` is real but only `-3.6 s` of it is attributable to an edit with its own A/B
(1.16 + 1.11 + 1.30 measured at the call site). The remaining ~3.2 s fell across suites this
round did not touch. The most likely mechanism is 4.1: every suite that stats a scratch file
was paying into the same 4461 file directory that this round bounded, and `base1` was the first
run after that directory had grown. It cannot be proven from these two logs, so it is reported
as unattributed rather than claimed.

## 6. What is left, and who owns it

CONTRACT.md 10.8 has not been re-cut since `d1c86f9` (754 delivered items). The tree now
delivers 1180 items. Grouped against the operative slices, from `runC`:

```
group    slices   runC     over   who owns the cost
core        4 s   2.46 s     -     dev1/dev5, fits after 4.3
render      4 s   4.99 s   1.0 s   dev6: test_render_channels 3.55 s
ui         11 s  15.20 s   4.2 s   dev3/dev6: docks 8.37 s (275 cases), app 6.46 s, warmup 0.37 s
cli        20 s  13.91 s     -     dev4, fits
static      3 s   4.22 s   1.2 s   dev2/dev5: checks 2.89 s, rules 0.48 s, gates 0.85 s
steps       3 s   0.36 s     -     dev4, fits (the demo row is child lifetime, not wait)
           -----  ------
           45 s   40.77 s          plus 0.36 s of runner, 41.13 s printed
```

Read that as: the guard is not the problem, the slices are. 45 s of slice and 50 s of guard now
sit ~4 s above a quiet-machine run and ~8 s above a contended one, and the overrun is
concentrated in two groups this round may not touch:

* **ui +4.2 s.** `test_ui_docks` is 275 cases at 33.5 ms and `test_ui_app` 104 cases at 65.7 ms.
  The profiles put the time in the product: `main_window.add_tab` / `_poll_load` /
  `_finish_load`, `dock_manager.add_tab`, 44 542 `processEvents` calls and 2271 `time.sleep`
  calls inside `atreeviewer/ui`. Measured ceilings on three candidate fixes, all rejected:
  `_app()` re-applies the theme on every case -- 0.196 ms per call, 55 ms across the suite;
  `QT_QPA_PLATFORM=offscreen` changes nothing (docks 7769 ms unset against 7970 ms offscreen,
  ui_app 7168 against 7566), so the tier is not paying for a real desktop; and the per case
  floor is widget construction, which is the thing the cases assert on. dev3 owns that fixture.
* **static +1.2 s.** `test_gates_wired.TestSideNamingLedgerTest` is 0.85 s of it. The cost is
  inside `tools/_rename.py:scan_python(path, text)`, which parses each file itself, so the
  shared tree this round built in `test_static_checks` cannot be handed to it. The fix is a
  tree-taking entry point in dev2's file, not a change in the suite.
* **render +1.0 s** is `test_the_adapter_selection_says_how_it_was_made` 1.45 s plus
  `test_material_maps_load_and_downscale` 0.48 s: real adapter selection and real map decode.
  dev6 owns whether an adapter may be built once per class.

Proposals for PM, in the order I would take them, none of which is mine to execute:

1. Re-cut the 10.8 slices against an 1180 item tree (dev8's file). The slices are currently
   falsified by measurement, which is worse for the next member than a slightly larger number.
2. A parallel tier in `tests/selftest.py` (my file, contract language first). The arithmetic:
   `core` 2.46 s + `static` 1.22 s of non-GPU suites + `cli_empty_session` + report work could
   overlap the 15.2 s of ui and 13.9 s of cli. Two worker processes and one GPU stream is
   plausibly a 30 to 35 per cent wall cut, but it changes the isolation model, the witness
   placement and the ledger, and it would break the cross suite borrow of 4.2 unless the
   static suites stay in one process. It needs a ruling, not a hack.
3. Child process pooling for the cli GUI cases (`GuiLinkageTest` 2.76 s, four children; the
   contract already names them in 10.8 as the first things to trim). dev4's file, dev3's boot
   cost: a PySide child is 3.0 to 4.5 s standalone on this box per the measurement written in
   `test_ui_app.py`.

## 7. Checks run on this branch

```
py tools/check_ascii.py .        ASCII check ok: 124 file(s) clean                     exit 0
py tools/check_py310.py          Python 3.10 check ok: 94 file(s) clean                exit 0
py tools/_ladder_scan.py --gate  10.79 check: 5476 nodes, 5476 ladders, 0 findings     exit 0
py tests/selftest.py --quick --quiet
               TOTAL 1152 pass, 0 fail, 0 error, 18 skip (0 blocked) in 40.14s         exit 0
               witness start 1.18x, end 1.17x -- both inside the 1.60 quiet band
py tools/_rename.py --gate       gate: no actionable hits remain / residue 0 /
               unexplained 0 / cross-references resolve / outward copy matches frozen  exit 1
```

The `--gate` failure is **not** from this branch and this round does not own the fix. The gate
returns 1 because four allowlist rows "tolerate nothing": `W-POLICY-A42`, `W-NAMING-PRODUCT`,
`W-HISTORY-CORE`, `W-HISTORY-UI`. Their scopes are `atreeviewer/cli/protocol.py`,
`atreeviewer/ui/facade.py` and the `rank` policy sites in `tests/test_core_format.py` -- all
four files are byte identical to `724b55f` (`git diff --stat 724b55f..HEAD --` those paths
prints nothing), and `dev/5-w7` touches only five files under `tests/`. The tool states the
remedy itself: `py tools/_rename.py --drop W-POLICY-A42,W-NAMING-PRODUCT,W-HISTORY-CORE,W-HISTORY-UI --apply`,
which is a dev2 edit against dev3's product comments and needs their ruling, not mine.

## 8. Reproducing this

```
py tests/selftest.py --quiet                 # the delivered number; run it twice, read the witness pair
py tests/selftest.py --suite material_columns --quiet
ATREEVIEWER_FULL=1 py tests/selftest.py --suite material_columns --quiet
py cache/w7/parse_cost.py                    # static scan decomposition (scratch, gitignored)
py cache/w7/case_cost.py cache/w7/runC.log   # per case ranking of any tier log
py cache/w7/report_cost.py                   # per row against per table write cost
```
