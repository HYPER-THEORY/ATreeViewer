"""Sidecar discovery: scanning a bake's ``Material/`` folder and matching it to rows.

Owner: dev4 (CLI surface) over dev1's ``core`` rules. Run directly::

    ATREEVIEWER_FULL=1 py -3.11 -m unittest tests.test_material_autoload

What this suite exists to hold down is one sentence of the brief: an ``.atree`` stores
material *names and nothing else* (``atreeviewer.core.materials.MaterialTable.from_resource``
copies ``res.material_names``), so a tier D asset with a complete ``Material/`` folder
beside it still reports empty ``base_color_map`` and ``normal_map`` and renders flat.
That is a caller that has not asked, not a format gap, and the distinction is what every
case below protects:

* :class:`SidecarScanTest` -- ``core.t3d`` finds the dumps, in an order that repeats, and
  one unreadable file does not cancel the folder.
* :class:`SurfaceFamilyTest` -- which words count as evidence about a plant surface, and
  which slot words are explicitly *not*.
* :class:`MatchRuleTest` -- the scoring, the floor, the tie-breaks and the four disclosure
  lists. Runs on a bare ``MaterialTable`` and a fake instance, so the rule is testable
  without a GPU, an asset or a Qt object.
* :class:`AutoloadVerbTest` -- ``material autoload <dir>`` end to end on the synthetic
  asset, whose rows really are named ``MAT_BARK_A`` / ``MAT_LEAF_CA`` / ``MAT_BRANCH_N``.
* :class:`TierDSidecarTest` -- the shipped tier D asset with its shipped ``Material/``
  folder. Skipped when ``assets/`` is not on the machine: the asset is gitignored, and the
  behaviour being proved is the code's, not a checkout's.

The two claims the delivery turns on are
:meth:`TierDSidecarTest.test_a_load_never_binds_the_sidecar_beside_it` (default behaviour:
an empty map on a row whose texture file is sitting one directory away) and
:meth:`TierDSidecarTest.test_autoload_binds_the_foliage_to_the_leaves_and_the_bark_to_the_twigs`
(the matching is not alphabetical, which on this asset would put bark on the canopy).
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import harness  # noqa: E402

from atreeviewer.core import t3d as T3D  # noqa: E402
from atreeviewer.core.errors import AtreeFormatError  # noqa: E402
from atreeviewer.core import materials as MATERIALS  # noqa: E402
from atreeviewer.core.materials import (  # noqa: E402
    AUTOLOAD_MIN_SCORE,
    MODEL_STANDARD,
    SIDED_AGREEMENT,
    SIDED_CONFLICT,
    SURFACE_AGREEMENT,
    SURFACE_CONFLICT,
    SURFACE_FOLIAGE,
    TEXTURE_EVIDENCE,
    MaterialTable,
    score_material_pair,
    surface_family,
    surface_words,
)

#: One ``.T3D`` body shaped like the shipped Megaplant dumps: the instance name on the
#: ``Begin Object`` line, one texture per slot, and the ``BasePropertyOverrides`` tuple
#: that carries ``TwoSided`` and the opacity clip.
T3D_TEMPLATE = """Begin Object Class=/Script/Engine.MaterialInstanceConstant Name="{name}" ExportPath="/Script/Engine.MaterialInstanceConstant'/Game/Tree/Materials/{name}.{name}'"
   Parent="/Script/Engine.Material'/Game/Megaplant_Library/MA_Foliage_Trees.MA_Foliage_Trees'"
   ScalarParameterValues(0)=(ParameterInfo=(Name="{marker}"),ParameterValue=0.500000,ExpressionGUID=0)
   TextureParameterValues(0)=(ParameterInfo=(Name="Base Color"),ParameterValue="/Script/Engine.Texture2D'/Game/Tree/Materials/{base}.{base}'",ExpressionGUID=0)
   TextureParameterValues(1)=(ParameterInfo=(Name="Normal"),ParameterValue="/Script/Engine.Texture2D'/Game/Tree/Materials/{normal}.{normal}'",ExpressionGUID=0)
   BasePropertyOverrides=(BlendMode=Masked,bOverride_TwoSided=True,TwoSided={two_sided},OpacityMaskClipValue=0.333300)
End Object
"""

#: A parameter name the master material exposes on the leaves side only
#: (``atreeviewer.core.t3d.LEAVES_MARKERS``), so ``_infer_model`` reads the model from
#: parameter evidence rather than from the file name.
FOLIAGE_MARKER = "Specular Leaves"
#: And one from ``TRUNK_MARKERS`` for the bark side.
BARK_MARKER = "Specular AO"


def write_instance(directory, name, base, normal, two_sided, marker=FOLIAGE_MARKER,
                   write_maps=True):
    """One ``.T3D`` in ``directory``, plus (by default) the two map files it names.

    The maps are empty files carrying the real suffix: the scan resolves a texture by
    *finding* a file of that name and never decodes one here, so a test that needed a
    decodable ``.TGA`` would be testing the image loader instead of the discovery.
    ``write_maps=False`` is the other half of the contract's line: an instance whose bake
    never wrote its textures, which must read as *missing*, not as *not looked for*.
    """
    text = T3D_TEMPLATE.format(
        name=name, base=base, normal=normal, marker=marker,
        two_sided="True" if two_sided else "False")
    path = os.path.join(directory, name + ".T3D")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    for stem in (base, normal):
        if not write_maps:
            continue
        with open(os.path.join(directory, stem + ".TGA"), "wb") as handle:
            handle.write(b"")
    return path


class SidecarScanTest(unittest.TestCase):
    """``core.t3d`` answers which instances are sitting beside an asset."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="atree_sidecar_")
        cls.root = cls.tmp.name
        cls.folder = os.path.join(cls.root, "Material")
        os.makedirs(cls.folder)
        write_instance(cls.folder, "MI_Tree_Foliage", "T_Tree_Foliage_C",
                       "T_Tree_Foliage_N", True)
        write_instance(cls.folder, "MI_Tree_Bark", "T_Tree_Bark_C",
                       "T_Tree_Bark_N", False, marker=BARK_MARKER)
        cls.asset = os.path.join(cls.root, "Tree.atree")
        with open(cls.asset, "wb") as handle:
            handle.write(b"")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_the_sidecar_folder_is_offered_before_the_flat_layout(self):
        dirs = T3D.sidecar_dirs(self.asset)
        self.assertEqual(
            [os.path.normcase(item) for item in dirs][:1],
            [os.path.normcase(self.folder)],
            "the shipped layout is <asset>/Material and it has to be scanned first")
        self.assertIn(os.path.normcase(self.root),
                      [os.path.normcase(item) for item in dirs],
                      "a bake that drops the dumps flat beside the asset is the second case")

    def test_a_directory_that_is_not_there_is_not_offered(self):
        lonely = os.path.join(self.root, "nowhere", "Tree.atree")
        self.assertEqual(T3D.sidecar_dirs(lonely), [],
                         "offering a folder that does not exist would make 'nothing matched' "
                         "and 'there is nothing here' the same answer")

    def test_a_directory_anchor_is_scanned_itself(self):
        self.assertEqual([os.path.normcase(item) for item in T3D.sidecar_dirs(self.folder)],
                         [os.path.normcase(self.folder)],
                         "a caller who names the folder gets that folder, not a guess about "
                         "a Material subfolder inside it")

    def test_the_scan_sorts_and_takes_only_material_suffixes(self):
        extra = os.path.join(self.root, "mixed")
        os.makedirs(extra)
        for name in ("b_last.T3D", "A_first.t3d", "notes.txt", "image.TGA"):
            with open(os.path.join(extra, name), "wb") as handle:
                handle.write(b"")
        os.makedirs(os.path.join(extra, "Sub.T3D"))
        found = [os.path.basename(item) for item in T3D.find_material_files(extra)]
        self.assertEqual([item.lower() for item in found], ["a_first.t3d", "b_last.t3d"],
                         "the scan takes .T3D with either spelling, in folded name order, "
                         "and refuses a directory that wears the suffix")

    def test_the_order_a_folder_is_scanned_in_is_not_listdir_order(self):
        names = [os.path.basename(item) for item in T3D.find_material_files(self.folder)]
        self.assertEqual(names, ["MI_Tree_Bark.T3D", "MI_Tree_Foliage.T3D"],
                         "the tie-break is 'the earlier file of the sorted scan', so the "
                         "scan itself has to be repeatable")

    def test_one_unreadable_dump_does_not_cancel_the_folder(self):
        broken = os.path.join(self.root, "broken")
        os.makedirs(broken)
        write_instance(broken, "MI_Good_Foliage", "T_Good_C", "T_Good_N", True)
        with open(os.path.join(broken, "MI_Truncated.T3D"), "w", encoding="utf-8") as handle:
            handle.write("Begin Object Class=/Script/Engine.MaterialInterface\nEnd\n")
        loaded, failures = T3D.load_material_dir(broken)
        self.assertEqual([item.name for item in loaded], ["MI_Good_Foliage"],
                         "a folder with one good and one truncated dump still binds the good one")
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("MI_Truncated.T3D", failures[0]["file"].replace("\\", "/"))
        self.assertTrue(failures[0]["error"], failures[0])
        self.assertTrue(failures[0]["error"].isascii(), failures[0]["error"])
        self.assertIn("AtreeFormatError", failures[0]["error"],
                      "the sentence names the error type, since 'it failed' explains nothing")

    def test_a_file_that_is_not_an_instance_export_raises(self):
        with self.assertRaises(AtreeFormatError):
            T3D.parse_t3d("Begin Object Class=/Script/Engine.MaterialInterface\nEnd\n",
                          source_path="not_a_material.T3D")

    def test_a_named_map_with_no_file_is_reported_as_a_gap(self):
        """``texture_gap``: present but not looked for is not the same as never written."""
        dry = os.path.join(self.root, "dry")
        os.makedirs(dry)
        write_instance(dry, "MI_Dry_Foliage", "T_Dry_C", "T_Dry_N", True, write_maps=False)
        material = T3D.load_material_file(os.path.join(dry, "MI_Dry_Foliage.T3D"))
        self.assertIsNone(material.params.get("base_color_map"),
                          "resolve_textures drops a name with no file rather than guessing one")
        gap = T3D.texture_gap(material)
        self.assertEqual(sorted(gap), ["base_color_map", "normal_map"], gap)
        self.assertEqual(gap["base_color_map"], "T_Dry_C",
                         "the gap says which engine texture the instance asked for, so a "
                         "reader can tell an absent bake from an unread one")
        self.assertEqual(T3D.texture_slot_of("Base Color"), "base_color_map")
        self.assertEqual(T3D.texture_slot_of("Roughness Health Mask"), "",
                         "a texture this viewer has no equation for is not a missing map")
        # The wet folder beside it is the same scan with the same names and files present.
        wet = T3D.load_material_file(os.path.join(self.folder, "MI_Tree_Foliage.T3D"))
        self.assertEqual(T3D.texture_gap(wet), {},
                         "an instance whose maps are all on disk reports no gap at all")


class SurfaceFamilyTest(unittest.TestCase):
    """Which words the matcher is allowed to read a plant surface out of."""

    def test_generic_unreal_slot_words_say_nothing_about_the_surface(self):
        # This is the trap the brief names: a tier D asset's rows are the first two names
        # here, so an alphabetical or "first file wins" rule puts bark on the canopy.
        for slot in ("TwoSided_Material", "Tileable_Material", "Default_Material",
                     "MI_Instance_0", "MaterialInterface_1"):
            self.assertEqual(surface_family(slot), "",
                             "%s is a shader slot, not a part of a plant" % slot)

    def test_the_two_families_are_read_from_either_side_of_the_pair(self):
        self.assertEqual(surface_family("MI_Yoshino_Cherry_01_Foliage"), SURFACE_FOLIAGE)
        self.assertEqual(surface_family("T_Yoshino_Cherry_01_Bark_C"), "bark")
        self.assertEqual(surface_family("Leaves"), SURFACE_FOLIAGE)
        self.assertEqual(surface_family(MATERIALS.MODEL_TRUNK), "bark")

    def test_words_split_on_separators_and_on_camel_case_alike(self):
        self.assertEqual(surface_words("TwoSided_Material"), ["two", "sided", "material"])
        self.assertEqual(surface_words("Bark_And.Leaves"), ["bark", "and", "leaves"])

    def test_a_name_naming_both_families_names_neither(self):
        self.assertEqual(surface_family("MI_Bark_And_Leaves"), "",
                         "a whole-plant name is not evidence about one row")

    def test_a_substring_is_not_a_word(self):
        # The vocabulary is matched on whole words, so a name that merely contains the
        # letters of a marker says nothing: "leafy" is not "leaf", "unroll" is not "roll".
        self.assertEqual(surface_family("Leafy_Greens"), "")
        self.assertEqual(surface_family("Unrolled_Treacle_Map"), "")


class _FakeInstance(object):
    """The members the matcher reads off a parsed instance, with no file behind it."""

    def __init__(self, name, model="", two_sided=None, maps=None, source_path=""):
        self.name = name
        self.parent = ""
        self.model = model
        self.params = dict(maps or {})
        self.scalars = {}
        self.vectors = {}
        self.switches = {}
        self.textures = {}
        self.two_sided = two_sided
        self.alpha_clip = None
        self.ignored = []
        self.source_path = source_path


def tier_d_rows():
    """The two rows of the shipped tier D bake, in the order the container names them."""
    return MaterialTable([
        "/Tree_Yoshino_Cherry_01_D/Materials/TwoSided_Material",
        "/Tree_Yoshino_Cherry_01_D/Materials/Tileable_Material",
    ])


class MatchRuleTest(unittest.TestCase):
    """The scoring, the floor and the disclosures, on a table with no asset behind it."""

    def test_the_tier_d_shape_starts_where_a_load_leaves_it(self):
        table = tier_d_rows()
        self.assertIs(table.double_sided(0), True,
                      "row 0 is double sided because its slot says TwoSided")
        self.assertIs(table.double_sided(1), False)
        self.assertIsNone(table.base_color_map_path(0),
                          "and it owns no texture until somebody asks")

    def test_sidedness_decides_generic_slots_and_not_alphabetical_order(self):
        table = tier_d_rows()
        bark = _FakeInstance(
            "MI_Yoshino_Cherry_01_Bark", model=MATERIALS.MODEL_TRUNK, two_sided=False,
            maps={"base_color_map": "bark_C.TGA"},
            source_path="Material/MI_Yoshino_Cherry_01_Bark.T3D")
        foliage = _FakeInstance(
            "MI_Yoshino_Cherry_01_Foliage", model=MATERIALS.MODEL_LEAVES, two_sided=True,
            maps={"base_color_map": "foliage_C.TGA"},
            source_path="Material/MI_Yoshino_Cherry_01_Foliage.T3D")
        # Given in name order, which is what a naive scan would produce. If the rule were
        # positional, row 0 -- the canopy -- would be wearing bark.
        plan = table.match_materials([bark, foliage])
        won = {int(row["row"]): os.path.basename(str(row["file"]))
               for row in plan["bindings"]}
        self.assertEqual(won, {0: "MI_Yoshino_Cherry_01_Foliage.T3D",
                              1: "MI_Yoshino_Cherry_01_Bark.T3D"},
                         "row 0 is TwoSided_Material and its partner is the foliage dump")
        self.assertEqual(plan["unbound_rows"], [])
        self.assertEqual(plan["unused_candidates"], [])
        self.assertEqual(plan["collisions"], [])
        self.assertEqual(plan["contested"], [])

    def test_the_binding_states_which_signal_carried_it(self):
        table = tier_d_rows()
        foliage = _FakeInstance("MI_Plant", model=MATERIALS.MODEL_LEAVES, two_sided=True,
                               source_path="Material/MI_Plant.T3D")
        plan = table.match_materials([foliage])
        joined = " | ".join(str(item) for item in plan["bindings"][0]["reasons"])
        self.assertIn("sidedness", joined)
        self.assertIn("double_sided=True", joined)
        self.assertIn("from name", joined,
                      "the row is double sided because its slot says TwoSided, and a report "
                      "that quotes the bool without that reads as if the asset set a switch")
        self.assertIn("no surface family", joined,
                      "the silent signal has to be named too, or a reader cannot tell "
                      "nothing matched from nothing was looked at")
        self.assertIn("no map file that exists", joined)
        self.assertIn("each (row, .T3D) pair is scored", plan["rule"])

    def test_a_name_family_outranks_sidedness(self):
        # Both rows single sided, so sidedness alone would hand the bark dump to either.
        # The names are what separates them, and they are worth more.
        table = MaterialTable(["/Tree/Materials/MAT_BARK_A", "/Tree/Materials/MAT_LEAF_CA"])
        bark = _FakeInstance("MI_Tree_Bark", model=MATERIALS.MODEL_TRUNK, two_sided=False)
        foliage = _FakeInstance("MI_Tree_Foliage", model=MATERIALS.MODEL_LEAVES,
                              two_sided=False)
        plan = table.match_materials([bark, foliage])
        won = {int(row["row"]): str(row["material"]) for row in plan["bindings"]}
        self.assertEqual(won, {0: "MI_Tree_Bark", 1: "MI_Tree_Foliage"})
        score, reasons = score_material_pair(plan["rows"][0], plan["candidates"][0])
        self.assertIn("the row and the instance both say bark", " | ".join(reasons))
        self.assertEqual(score, SURFACE_AGREEMENT + SIDED_AGREEMENT, reasons)
        self.assertGreater(abs(SURFACE_AGREEMENT), abs(SIDED_AGREEMENT))
        self.assertLess(abs(SIDED_CONFLICT), abs(SURFACE_AGREEMENT))

    def test_a_pair_the_names_contradict_is_not_bound(self):
        table = MaterialTable(["/Tree/Materials/MAT_LEAF_CA"])
        bark = _FakeInstance("MI_Tree_Bark", model=MATERIALS.MODEL_TRUNK, two_sided=False,
                            source_path="Material/bark.T3D")
        plan = table.match_materials([bark])
        score, reasons = score_material_pair(plan["rows"][0], plan["candidates"][0])
        self.assertLess(score, AUTOLOAD_MIN_SCORE, reasons)
        self.assertIn("the row says foliage and the instance says bark", " | ".join(reasons))
        self.assertEqual(plan["bindings"], [],
                         "an instance a row's own name contradicts must not be pushed onto it")
        self.assertEqual(len(plan["unbound_rows"]), 1)
        self.assertIn("no instance agrees", str(plan["unbound_rows"][0]["reason"]))
        self.assertEqual(plan["unbound_rows"][0]["best_score"], score,
                         "the row says the closest it ever got, so 'nothing matched' can be "
                         "checked against the arithmetic instead of taken on faith")
        # One contradicted signal is not enough to bind either: a name conflict cancels an
        # agreeing sidedness rather than being outweighed by it.
        self.assertEqual(score, SURFACE_CONFLICT + SIDED_AGREEMENT)

    def test_two_rows_that_want_one_instance_are_both_reported(self):
        # Two double sided slots, one foliage instance and one instance that says nothing.
        table = MaterialTable(["/Tree/Materials/TwoSided_Material_A",
                              "/Tree/Materials/TwoSided_Material_B"])
        foliage = _FakeInstance("MI_Plant_Foliage", model=MATERIALS.MODEL_LEAVES,
                               two_sided=True, source_path="Material/foliage.T3D")
        quiet = _FakeInstance("MI_Plant_Unknown", model="", two_sided=None,
                             source_path="Material/quiet.T3D")
        plan = table.match_materials([foliage, quiet])
        self.assertEqual(len(plan["bindings"]), 1)
        self.assertEqual(list(plan["collisions"][0]["rows"]), [0, 1],
                         "two rows tied for this instance and the reply has to say so")
        self.assertEqual(plan["collisions"][0]["chosen"], 0)
        self.assertIn("lower row index", str(plan["collisions"][0]["basis"]))
        left = plan["unbound_rows"]
        self.assertEqual([int(row["row"]) for row in left], [1])
        self.assertIn("went to row 0", str(left[0]["reason"]))
        self.assertEqual([str(row["material"]) for row in plan["unused_candidates"]],
                         ["MI_Plant_Unknown"],
                         "an instance that stated nothing is left over, and named")
        self.assertIn("no row agrees", str(plan["unused_candidates"][0]["reason"]))

    def test_a_row_two_instances_tie_on_is_contested(self):
        table = MaterialTable(["/Tree/Materials/TwoSided_Material"])
        first = _FakeInstance("MI_A_Foliage", model=MATERIALS.MODEL_LEAVES, two_sided=True,
                             source_path="Material/AA_First.T3D")
        second = _FakeInstance("MI_B_Foliage", model=MATERIALS.MODEL_LEAVES, two_sided=True,
                              source_path="Material/BB_Second.T3D")
        plan = table.match_materials([first, second])
        self.assertEqual(len(plan["bindings"]), 1)
        self.assertEqual(len(plan["contested"]), 1)
        entry = plan["contested"][0]
        self.assertEqual([os.path.basename(item) for item in entry["files"]],
                         ["AA_First.T3D", "BB_Second.T3D"])
        self.assertEqual(os.path.basename(str(entry["chosen"])), "AA_First.T3D",
                         "the tie goes to the earlier file of the sorted scan, and that is a "
                         "stated rule with a printed name, not a coincidence of list order")
        self.assertIn("earlier file", str(entry["basis"]))
        self.assertTrue(plan["bindings"][0]["tied"],
                        "the winning row knows it had a rival")

    def test_texture_files_on_disk_break_a_tie_that_names_cannot(self):
        tmp = tempfile.TemporaryDirectory(prefix="atree_tie_")
        self.addCleanup(tmp.cleanup)
        folder = tmp.name
        table = MaterialTable(["/Tree/Materials/TwoSided_Material"])
        # Same instance name, same sidedness, so the two leading signals tie exactly. The
        # only difference is that one of them brought a map file that exists.
        dry = _FakeInstance("MI_Plant_Foliage", model=MATERIALS.MODEL_LEAVES, two_sided=True,
                           maps={"base_color_map": "nowhere.TGA"},
                           source_path="Material/MI_Plant_Foliage.T3D")
        dry_score = score_material_pair(
            table.match_materials([dry])["rows"][0],
            table.match_materials([dry])["candidates"][0])
        wet_path = write_instance(folder, "MI_Plant_Foliage", "T_Wet_C", "T_Wet_N", True)
        wet = T3D.load_material_file(wet_path)
        plan = table.match_materials([dry, wet])
        binding = plan["bindings"][0]
        self.assertEqual(str(binding["file"]).replace("\\", "/"),
                         os.path.abspath(wet_path).replace("\\", "/"))
        self.assertEqual(binding["score"], dry_score[0] + TEXTURE_EVIDENCE, binding["reasons"])
        self.assertIn("map file(s) of this instance are on disk", " | ".join(binding["reasons"]))

    def test_matching_writes_nothing_to_the_table(self):
        table = tier_d_rows()
        foliage = _FakeInstance("MI_Plant_Foliage", model=MATERIALS.MODEL_LEAVES,
                               two_sided=True, maps={"base_color_map": "f.TGA"},
                               source_path="Material/f.T3D")
        plan = table.match_materials([foliage])
        self.assertTrue(plan["bindings"])
        self.assertIsNone(table.base_color_map_path(0),
                          "match_materials is a plan; only autoload_materials applies it")
        self.assertEqual(table.params(0).model, MODEL_STANDARD)
        self.assertEqual(table.normal_map_path(0), None)

    def test_autoload_applies_through_the_same_door_as_an_explicit_load(self):
        table = tier_d_rows()
        foliage = _FakeInstance("MI_Plant_Foliage", model=MATERIALS.MODEL_LEAVES,
                               two_sided=True, maps={"base_color_map": "f.TGA"},
                               source_path="Material/f.T3D")
        report = table.autoload_materials([foliage])
        self.assertEqual(report["bound"], 1)
        self.assertEqual(table.base_color_map_path(0), "f.TGA")
        self.assertEqual(table.params(0).model, MATERIALS.MODEL_LEAVES)
        self.assertIs(table.double_sided(0), True)
        # The row is what an explicit load of the same file builds, reply included: the
        # scan chooses, it does not invent a second write path with its own shape.
        reference = tier_d_rows().load_material(0, foliage)
        applied = report["bindings"][0]["applied"]
        self.assertEqual(applied, reference)
        self.assertIn("not_applied", applied,
                      "apply_material always answers with the dropped-parameter list, so an "
                      "autoloaded row is explainable in the editor like any other")
        self.assertEqual(table.params(1).model, MODEL_STANDARD,
                         "the row the plan left alone stays exactly as the asset named it")

    def test_a_plan_is_complete_before_the_first_row_is_written(self):
        # Binding row 0 makes its sidedness explicit. Scoring row 1 afterwards would be
        # scoring a table the scan had already edited.
        table = tier_d_rows()
        foliage = _FakeInstance("MI_Plant_Foliage", model=MATERIALS.MODEL_LEAVES,
                               two_sided=True, source_path="Material/foliage.T3D")
        bark = _FakeInstance("MI_Plant_Bark", model=MATERIALS.MODEL_TRUNK, two_sided=False,
                            source_path="Material/bark.T3D")
        planned = table.match_materials([bark, foliage])
        applied = table.autoload_materials([bark, foliage])
        self.assertEqual([(int(r["row"]), str(r["file"])) for r in planned["bindings"]],
                         [(int(r["row"]), str(r["file"])) for r in applied["bindings"]])
        self.assertEqual([int(r["row"]) for r in applied["unbound_rows"]],
                         [int(r["row"]) for r in planned["unbound_rows"]])


class AutoloadVerbTest(unittest.TestCase):
    """``material autoload`` on the synthetic asset, whose rows name their surfaces."""

    @classmethod
    def setUpClass(cls):
        harness.require_gpu("the autoload verb session")
        from atreeviewer.cli import controller as controller_module

        cls.controller = controller_module.HeadlessController()
        cls.path = harness.synthetic_assets()["default_lz4"].replace("\\", "/")
        ok, _name, _data, _ms, err = cls.controller.run_line("load %s" % cls.path)[0]
        assert ok, err
        cls.tmp = tempfile.TemporaryDirectory(prefix="atree_verb_")
        cls.folder = os.path.join(cls.tmp.name, "Material")
        os.makedirs(cls.folder)
        write_instance(cls.folder, "MI_Scan_Bark", "T_Scan_Bark_C", "T_Scan_Bark_N", False,
                       marker=BARK_MARKER)
        write_instance(cls.folder, "MI_Scan_Foliage", "T_Scan_Foliage_C",
                       "T_Scan_Foliage_N", True)
        cls.dry = os.path.join(cls.tmp.name, "no_textures")
        os.makedirs(cls.dry)
        write_instance(cls.dry, "MI_Dry_Bark", "T_Dry_Bark_C", "T_Dry_Bark_N", False,
                       marker=BARK_MARKER, write_maps=False)

    @classmethod
    def tearDownClass(cls):
        controller = getattr(cls, "controller", None)
        if controller is not None:
            controller.dispose()
        cls.tmp.cleanup()

    def setUp(self):
        # Every case starts from the asset's own rows: a previous autoload would leave
        # maps bound and turn "the default shows nothing" into a stale assertion.
        ok, _name, _data, _ms, err = self.controller.run_line(
            "load %s" % self.path)[0]
        self.assertTrue(ok, err)

    def send(self, line):
        rows = self.controller.run_line(line)
        self.assertTrue(rows, "no reply for %s" % line)
        return rows[-1]

    def material_rows(self):
        ok, _name, data, _ms, err = self.send("material list")
        self.assertTrue(ok, err)
        return list(data.get("items") or [])

    def test_the_grammar_offers_the_verb_and_the_default_is_the_sidecar_folder(self):
        from atreeviewer.cli import protocol

        row = dict(
            (name, (usage, description))
            for name, usage, description in protocol.COMMANDS)
        usage, description = row["material"]
        self.assertIn("autoload [dir]", usage, usage)
        self.assertIn("autoload", description, description)

    def test_an_unknown_directory_is_refused_by_name(self):
        ok, _name, _data, _ms, err = self.send(
            "material autoload %s" % os.path.join(self.tmp.name, "not_here").replace("\\", "/"))
        self.assertFalse(ok)
        self.assertIn("no such material directory", err)

    def test_a_folder_of_the_wrong_file_type_binds_nothing_and_says_so(self):
        empty = os.path.join(self.tmp.name, "no_instances")
        os.makedirs(empty)
        ok, _name, data, _ms, err = self.send(
            "material autoload %s" % empty.replace("\\", "/"))
        self.assertTrue(ok, err)
        self.assertEqual(data["bound"], [])
        self.assertIn("holds no .T3D file", data["reason"])
        self.assertEqual(data["found"], [])

    def test_no_directory_and_no_sidecar_folder_says_which_case_it_is(self):
        ok, _name, data, _ms, err = self.send("material autoload")
        self.assertTrue(ok, err)
        self.assertEqual(data["bound"], [])
        # The synthetic asset is generated in the cache with no Material folder beside it,
        # so the honest answer names the folder it fell back to. That is a different fact
        # from "the Material folder was there and empty", which is the case above.
        self.assertIn("no Material folder beside the loaded asset", data["reason"],
                      data["reason"])
        self.assertIn("holds no .T3D file either", data["reason"], data["reason"])
        self.assertEqual(data["explicit"], False)
        self.assertEqual([os.path.normcase(item) for item in data["searched"]],
                         [os.path.normcase(os.path.dirname(self.path))], data["searched"])
        self.assertEqual(data["found"], [])
        self.assertEqual(data["unreadable"], [])

    def test_a_folder_whose_dumps_all_fail_to_parse_says_that_and_not_that_it_was_empty(self):
        junk = os.path.join(self.tmp.name, "junk")
        os.makedirs(junk)
        for name in ("MI_Truncated_A", "MI_Truncated_B"):
            with open(os.path.join(junk, name + ".T3D"), "w", encoding="utf-8") as handle:
                handle.write("Begin Object Class=/Script/Engine.MaterialInterface\nEnd\n")
        ok, _name, data, _ms, err = self.send("material autoload %s" % junk.replace("\\", "/"))
        self.assertTrue(ok, err)
        self.assertEqual(data["bound"], [])
        self.assertEqual(len(data["found"]), 2, data["found"])
        self.assertEqual(data["read"], 0)
        self.assertIn("none of them parsed", data["reason"], data["reason"])
        self.assertEqual(len(data["unreadable"]), 2, data["unreadable"])
        self.assertIn("junk", data["unreadable"][0]["file"].replace("\\", "/"))

    def test_the_verb_binds_the_named_surfaces_and_reports_the_rule(self):
        ok, _name, data, _ms, err = self.send(
            "material autoload %s" % self.folder.replace("\\", "/"))
        self.assertTrue(ok, err)
        won = {int(row["row"]): os.path.basename(str(row["file"])) for row in data["bound"]}
        self.assertEqual(won.get(0), "MI_Scan_Bark.T3D",
                         "row 0 is MAT_BARK_A and the bark dump is its partner")
        self.assertEqual(won.get(1), "MI_Scan_Foliage.T3D", "row 1 is MAT_LEAF_CA")
        self.assertIn("each (row, .T3D) pair is scored", data["rule"])
        self.assertTrue(all(row["reasons"] for row in data["bound"]),
                        "every binding carries the sentences that decided it")
        # Row 2 shares the bark family with row 0 and there is exactly one bark dump, so
        # one of them must be told it lost, and told what it lost to.
        left = {int(row["row"]): str(row["reason"]) for row in data["unbound_rows"]}
        self.assertIn(2, left, "MAT_BRANCH_N is bark too")
        self.assertIn("went to row 0", left[2])
        self.assertTrue(data["collisions"],
                        "two rows wanted MI_Scan_Bark and the reply must not pick quietly")
        self.assertEqual(data["maps_missing"], [],
                         "both instances have their maps on disk here")
        self.assertEqual(data["read"], 2, data["found"])
        self.assertIn("2 of", data["reason"], data["reason"])

    def test_the_rows_carry_map_files_that_exist_after_a_scan(self):
        self.send("material autoload %s" % self.folder.replace("\\", "/"))
        listed = {int(row["index"]): row for row in self.material_rows()}
        self.assertTrue(str(listed[0]["base_color_map"]).endswith("T_Scan_Bark_C.TGA"),
                        listed[0])
        self.assertTrue(str(listed[0]["normal_map"]).endswith("T_Scan_Bark_N.TGA"), listed[0])
        self.assertTrue(str(listed[1]["base_color_map"]).endswith("T_Scan_Foliage_C.TGA"),
                        listed[1])
        for index in (0, 1):
            for slot in ("base_color_map", "normal_map"):
                self.assertTrue(os.path.isfile(str(listed[index][slot])),
                                "the reply names a file that is not on disk: %s" % listed[index])
            self.assertEqual(os.path.basename(str(listed[index]["source_material"])),
                             "MI_Scan_Bark.T3D" if index == 0 else "MI_Scan_Foliage.T3D")
        self.assertEqual(listed[2]["base_color_map"], "",
                         "the row the plan left over keeps the asset's own answer")
        self.assertEqual(listed[0]["model"], MATERIALS.MODEL_TRUNK)
        self.assertEqual(listed[1]["model"], MATERIALS.MODEL_LEAVES)

    def test_an_instance_whose_bake_wrote_nothing_binds_and_reports_the_gap(self):
        """The other side of the same line: missing, not merely unlooked-for."""
        ok, _name, data, _ms, err = self.send(
            "material autoload %s" % self.dry.replace("\\", "/"))
        self.assertTrue(ok, err)
        self.assertEqual(len(data["bound"]), 1, data["reason"])
        listed = {int(row["index"]): row for row in self.material_rows()}
        self.assertEqual(listed[0]["base_color_map"], "",
                         "no file, no map -- contract section 5 keeps this a degradation "
                         "to a constant colour rather than a failure")
        self.assertEqual(listed[0]["model"], MATERIALS.MODEL_TRUNK,
                         "the row still takes the instance's parameters")
        missing = {(int(row["row"]), str(row["slot"])) for row in data["maps_missing"]}
        self.assertEqual(missing, {(0, "base_color_map"), (0, "normal_map")}, data["maps_missing"])
        self.assertTrue(all(str(row["texture"]) for row in data["maps_missing"]),
                        "the reply names the texture it looked for, since an ineffective "
                        "switch has to say what it asked for and did not find")

    def test_an_explicit_load_still_overrides_what_the_scan_chose(self):
        self.send("material autoload %s" % self.folder.replace("\\", "/"))
        other = os.path.join(self.folder, "MI_Scan_Foliage.T3D").replace("\\", "/")
        ok, _name, data, _ms, err = self.send("material 2 load %s" % other)
        self.assertTrue(ok, err)
        self.assertTrue(str(data["maps"]["base_color"]).endswith("T_Scan_Foliage_C.TGA"),
                        data["maps"])
        listed = {int(row["index"]): row for row in self.material_rows()}
        self.assertEqual(os.path.basename(str(listed[2]["source_material"])),
                         "MI_Scan_Foliage.T3D",
                         "MAT_BRANCH_N took the foliage dump by hand over the scan's answer")


class TierDSidecarTest(unittest.TestCase):
    """The shipped tier D asset with its shipped ``Material/`` folder beside it."""

    @classmethod
    def setUpClass(cls):
        if not harness.has_asset("D"):
            raise unittest.SkipTest("asset D is not on this machine")
        cls.asset = harness.asset_file("D")
        cls.folder = os.path.join(os.path.dirname(cls.asset), "Material")
        if not T3D.find_material_files(cls.folder):
            raise unittest.SkipTest("no .T3D sidecar folder beside asset D")
        from atreeviewer.cli import controller as controller_module

        cls.controller = controller_module.HeadlessController()
        ok, _name, _data, _ms, err = cls.controller.run_line(
            "load %s" % cls.asset.replace("\\", "/"))[0]
        assert ok, err
        # Read before any test can autoload: this is the state every default path ships in.
        ok, _name, data, _ms, err = cls.controller.run_line("material list")[0]
        assert ok, err
        cls.default_rows = list(data.get("items") or [])

    @classmethod
    def tearDownClass(cls):
        controller = getattr(cls, "controller", None)
        if controller is not None:
            controller.dispose()

    def send(self, line):
        rows = self.controller.run_line(line)
        self.assertTrue(rows, "no reply for %s" % line)
        return rows[-1]

    def material_rows(self):
        ok, _name, data, _ms, err = self.send("material list")
        self.assertTrue(ok, err)
        return list(data.get("items") or [])

    def test_the_sidecars_are_there_before_any_of_this_is_claimed(self):
        names = sorted(os.path.basename(item)
                       for item in T3D.find_material_files(self.folder))
        self.assertIn("MI_Yoshino_Cherry_01_Foliage.T3D", names, names)
        self.assertIn("MI_Yoshino_Cherry_01_Bark.T3D", names, names)

    def test_a_load_never_binds_the_sidecar_beside_it(self):
        """The byte-for-byte half: present, complete, and still not looked for."""
        self.assertEqual([str(row["short_name"]) for row in self.default_rows],
                         ["TwoSided_Material", "Tileable_Material"])
        for row in self.default_rows:
            self.assertEqual(row["base_color_map"], "",
                             "autoload is opt-in; a load that bound this row changed the "
                             "default picture and the shipped pixel archive with it")
            self.assertEqual(row["normal_map"], "")
            self.assertEqual(row["source_material"], "")
            self.assertEqual(row["model"], MODEL_STANDARD)
        # And the files it declined to bind really are sitting there, so this is not a
        # test that passes because nothing was available.
        self.assertTrue(any(item.lower().endswith(".tga")
                            for item in os.listdir(self.folder)),
                        "the sidecar textures have to exist for the refusal to mean anything")

    def test_autoload_binds_the_foliage_to_the_leaves_and_the_bark_to_the_twigs(self):
        ok, _name, data, _ms, err = self.send("material autoload")
        self.assertTrue(ok, err)
        self.assertEqual(len(data["bound"]), 2, data["reason"])
        self.assertEqual(data["explicit"], False,
                         "no directory was named, so this found the folder beside the asset")
        listed = {int(row["index"]): row for row in self.material_rows()}
        leaves, twigs = listed[0], listed[1]
        for row in (leaves, twigs):
            self.assertTrue(str(row["base_color_map"]).upper().endswith(".TGA"), row)
            self.assertTrue(os.path.isfile(str(row["base_color_map"])), row)
            self.assertTrue(os.path.isfile(str(row["normal_map"])), row)
        joined = " | ".join(str(item) for row in data["bound"]
                           for item in row["reasons"])
        self.assertIn("double_sided=True", joined,
                      "what decided this asset is the sidedness of two generic slot names")
        self.assertIn("Foliage", str(leaves["base_color_map"]).replace("\\", "/"),
                      "row 0 is the double sided slot and its partner is the foliage dump; "
                      "bark here means the rows went backwards")
        self.assertIn("Bark", str(twigs["base_color_map"]).replace("\\", "/"))
        self.assertNotEqual(leaves["base_color_map"], twigs["base_color_map"])
        self.assertEqual(leaves["model"], MATERIALS.MODEL_LEAVES)
        self.assertEqual(twigs["model"], MATERIALS.MODEL_TRUNK)
        self.assertIs(leaves["double_sided"], True)
        self.assertIs(twigs["double_sided"], False)
        self.assertEqual(data["unreadable"], [], data["unreadable"])
        self.assertEqual(data["unbound_rows"], [])
        self.assertEqual(data["unused_candidates"], [])
        self.assertEqual(data["collisions"], [])
        self.assertEqual(data["contested"], [])
        self.assertEqual(data["maps_missing"], [],
                         "every map these two instances name is a file on disk")

    def test_a_bound_row_is_the_same_row_an_explicit_load_would_have_built(self):
        """``autoload`` is a convenience for ``material <i> load``, never a second path."""
        ok, _name, _data, _ms, err = self.send("material autoload")
        self.assertTrue(ok, err)
        rows = {int(row["index"]): row for row in self.material_rows()}
        self.assertEqual(len(rows), 2, rows)
        for index, row in sorted(rows.items()):
            source = str(row["source_material"])
            self.assertTrue(source, row)
            ok, _name, _data, _ms, err = self.send("material %d load %s"
                                                  % (index, source.replace("\\", "/")))
            self.assertTrue(ok, err)
        again = {int(row["index"]): row for row in self.material_rows()}
        for index in again:
            self.assertEqual(again[index]["base_color_map"], rows[index]["base_color_map"],
                             "re-loading the file the scan chose moves the map path")
            self.assertEqual(again[index]["model"], rows[index]["model"])
            self.assertEqual(again[index]["alpha_clip"], rows[index]["alpha_clip"])
            self.assertEqual(again[index]["double_sided"], rows[index]["double_sided"])


class TierDRenderTest(unittest.TestCase):
    """The frame the whole feature is for: a base_color pass that is not one flat tone."""

    @classmethod
    def setUpClass(cls):
        if not harness.has_asset("D"):
            raise unittest.SkipTest("asset D is not on this machine")
        harness.require_gpu("the autoload frame comparison")

    def measure(self, autoload):
        from atreeviewer.cli import controller as controller_module

        controller = controller_module.HeadlessController()
        try:
            asset = harness.asset_file("D").replace("\\", "/")
            self.assertTrue(controller.run_line("load %s" % asset)[0][0])
            self.assertTrue(controller.run_line("node draw all")[0][0])
            self.assertTrue(controller.run_line("channel base_color")[0][0])
            if autoload:
                ok, _name, data, _ms, err = controller.run_line("material autoload")[0]
                self.assertTrue(ok, err)
                self.assertEqual(len(data["bound"]), 2, data["reason"])
            ok, _name, data, _ms, err = controller.run_line("render 128 128")[0]
            self.assertTrue(ok, err)
            return dict(data["pixels"])
        finally:
            controller.dispose()

    def test_the_scanned_frame_carries_texture_detail_the_default_one_has_not(self):
        # Both arms on their own controller, so no test ordering decides which saw the
        # asset's own state. This is the render half of "present but not looked for":
        # the default frame is the tree painted as one flat colour, and the difference a
        # sidecar makes is measurable without touching the archived channels.
        default = self.measure(autoload=False)
        scanned = self.measure(autoload=True)
        self.assertGreater(default["coverage"], 0.01, default)
        self.assertGreater(scanned["coverage"], 0.01, scanned)
        self.assertNotEqual(default["signature"], scanned["signature"],
                           "binding the sidecars changed nothing in the frame, so the maps "
                           "are not reaching the shader")
        self.assertGreater(scanned["foreground_levels"], default["foreground_levels"],
                           "the textured frame is %d levels and the constant one is %d: a "
                           "base_color pass over real maps has to separate into more tones "
                           "than one flat tint does"
                           % (scanned["foreground_levels"], default["foreground_levels"]))
        self.assertGreaterEqual(scanned["foreground_levels"], 16, scanned)


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
