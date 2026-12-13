"""Round-4 independent byte probe (reviewer1). Writes JSON; imports NOTHING from
atreeviewer/, docs/review/gen_v4_truth.py or cache/w3_numbers/w3_probe.py.

Layout constants come from the builder header (AssemblyTreeDefinitions.h) as read in
round 1 and re-typed here by hand, so a rename in the product cannot move this probe.
Usage: py -X utf8 docs/review/w3_numbers_probe.py <assets_dir> <out.json>
"""

from __future__ import annotations
import hashlib
import json
import lz4.frame
import pathlib
import struct
import sys
import time

EL = (1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)
NAMES = ("material_names", "instances", "nodes", "voxel_representation_indices",
         "representations", "material_ranges", "decode_infos", "mesh_positions",
         "mesh_indices", "mesh_attributes", "bricks", "voxel_attributes")
INVALID = 0xFFFFFFFF
FLAG_VOXEL = 1
NODE_STRIDE, REP_STRIDE, INST_STRIDE = 76, 64, 52
# PackedNode
N_BMIN, N_BMAX, N_SPHERE, N_LOD, N_PLOD, N_MIP, N_CH0, N_CH1 = 0, 12, 24, 40, 44, 48, 52, 56
N_INST, N_MESH, N_VOFF, N_VCNT = 60, 64, 68, 72
# PackedCluster / representation row
C_FLAGS, C_LOD, C_DINFO, C_FMR, C_NMR = 0, 4, 8, 12, 16
C_NV, C_PO, C_NT, C_IO, C_AO, C_AS = 20, 24, 28, 32, 36, 40
C_NVOX, C_BO, C_NB, C_VAO, C_VAS = 44, 48, 52, 56, 60
HEADER_COUNTS_AT = 120
LZ4_MAGIC = b"\x04\x22\x4d\x18"


def u32(buf, off):
    return struct.unpack_from("<I", buf, off)[0]


def f32(buf, off):
    return struct.unpack_from("<f", buf, off)[0]


def load(path):
    raw = path.read_bytes()
    st = path.stat()
    magic = raw[:4].decode("ascii", "replace")
    container, fmt, flags = struct.unpack_from("<3I", raw, 4)
    payload_size = struct.unpack_from("<Q", raw, 16)[0]
    counts = list(struct.unpack_from("<12I", raw, HEADER_COUNTS_AT))
    body = raw[168:]
    frame = body[:4] == LZ4_MAGIC
    pl = lz4.frame.decompress(body) if frame else body
    off, o = [], 0
    for c, e in zip(counts, EL):
        off.append(o)
        o += c * e
    return dict(path=path, raw=raw, sha=hashlib.sha256(raw).hexdigest(), size=len(raw),
                mtime=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                magic=magic, container=container, fmt=fmt, flags=flags,
                payload_size=payload_size, lz4=frame, payload=pl, payload_actual=len(pl),
                payload_sum=o, counts=counts, offsets=off)


def reps_of(a):
    base, n = a["offsets"][4], a["counts"][4]
    out = []
    for i in range(n):
        b = base + i * REP_STRIDE
        out.append(dict(i=i, flags=u32(a["payload"], b + C_FLAGS),
                        lod=f32(a["payload"], b + C_LOD),
                        dinfo=u32(a["payload"], b + C_DINFO),
                        fmr=u32(a["payload"], b + C_FMR), nmr=u32(a["payload"], b + C_NMR),
                        nv=u32(a["payload"], b + C_NV), po=u32(a["payload"], b + C_PO),
                        nt=u32(a["payload"], b + C_NT), io=u32(a["payload"], b + C_IO),
                        ao=u32(a["payload"], b + C_AO), asz=u32(a["payload"], b + C_AS),
                        nvox=u32(a["payload"], b + C_NVOX), bo=u32(a["payload"], b + C_BO),
                        nb=u32(a["payload"], b + C_NB), vao=u32(a["payload"], b + C_VAO),
                        vas=u32(a["payload"], b + C_VAS)))
    return out


def nodes_of(a):
    base, n = a["offsets"][2], a["counts"][2]
    vci = a["offsets"][3]
    pl = a["payload"]
    out = []
    for i in range(n):
        b = base + i * NODE_STRIDE
        vo, vc = u32(pl, b + N_VOFF), u32(pl, b + N_VCNT)
        span = tuple(u32(pl, vci + 4 * (vo + k)) for k in range(vc))
        out.append(dict(node=i, ch=(u32(pl, b + N_CH0), u32(pl, b + N_CH1)),
                        inst=u32(pl, b + N_INST), mesh=u32(pl, b + N_MESH),
                        mip=u32(pl, b + N_MIP), lod=f32(pl, b + N_LOD),
                        plod=f32(pl, b + N_PLOD),
                        sph=struct.unpack_from("<4f", pl, b + N_SPHERE),
                        vo=vo, vc=vc, span=span))
    return out


def derive(a, rl, nl):
    """All statistics for one asset, from the decoded payload only."""
    pl = a["payload"]
    r = {}
    r["file"] = a["path"].name
    r["file_bytes"] = a["size"]
    r["sha256"] = a["sha"]
    r["mtime"] = a["mtime"]
    r["magic"] = a["magic"]
    r["container_version"] = a["container"]
    r["format_version"] = a["fmt"]
    r["flags"] = a["flags"]
    r["lz4_frame"] = a["lz4"]
    r["payload_size_header"] = a["payload_size"]
    r["payload_actual"] = a["payload_actual"]
    r["payload_eq_sum_counts_x_size"] = a["payload_sum"]
    r["counts"] = dict(zip(NAMES, a["counts"]))
    r["offsets"] = dict(zip(NAMES, a["offsets"]))

    # ---- representation table -------------------------------------------
    vox = [x for x in rl if x["flags"] & FLAG_VOXEL]
    mesh = [x for x in rl if not x["flags"] & FLAG_VOXEL]
    r["representations"] = len(rl)
    r["mesh_rows"] = len(mesh)
    r["voxel_rows"] = len(vox)
    r["mesh_row_ids"] = [x["i"] for x in mesh]
    # claim (a): "per part: the mesh record, then its voxel ladder" -> the flag
    # sequence must be M V+ M V+ ... with no two meshes adjacent and no mesh in
    # the tail.  Record the run structure instead of trusting that phrasing.
    seq = "".join("M" if not (x["flags"] & FLAG_VOXEL) else "V" for x in rl)
    runs, cur = [], None
    for ch, x in zip(seq, rl):
        if cur and cur[0] == ch:
            cur[2] = x["i"]
        else:
            if cur:
                runs.append(tuple(cur))
            cur = [ch, x["i"], x["i"]]
    if cur:
        runs.append(tuple(cur))
    r["flag_run_count"] = len(runs)
    r["flag_runs_first16"] = ["%s %d..%d" % (c, s, e) for c, s, e in runs[:16]]
    r["mesh_runs"] = [(s, e) for c, s, e in runs if c == "M"]
    r["adjacent_mesh_rows"] = sum(1 for c, s, e in runs if c == "M" and s != e)
    r["alternating_prefix"] = all(c == "M" for c, s, e in runs[:2 * len(mesh) - 1:2])
    # per-part ladder = the voxel run right after that part's mesh record
    mesh_ids = r["mesh_row_ids"]
    ladders = {}
    for k, m in enumerate(mesh_ids):
        nxt = mesh_ids[k + 1] if k + 1 < len(mesh_ids) else len(rl)
        cut = []
        for i in range(m + 1, nxt):
            if not rl[i]["flags"] & FLAG_VOXEL:
                break
            cut.append(i)
        ladders[m] = cut
    r["part_ladder_lengths"] = {str(m): len(v) for m, v in ladders.items()}
    r["ladder_errors_first3_parts"] = {
        str(m): [round(rl[i]["lod"], 9) for i in ladders[m]][:3] for m in list(ladders)[:3]}
    # the voxel-only tail: rows after the last part ladder
    last_part_end = mesh_ids[-1] + 1 + len(ladders[mesh_ids[-1]]) if mesh_ids else 0
    r["last_mesh_row"] = mesh_ids[-1] if mesh_ids else None
    r["rows_after_last_ladder"] = len(rl) - last_part_end
    r["tail_first_row"] = last_part_end
    r["tail_is_all_voxel"] = all(rl[i]["flags"] & FLAG_VOXEL for i in range(last_part_end, len(rl)))
    # error monotonicity inside every part ladder
    bad_ladder_order = []
    for m, ids in ladders.items():
        errs = [rl[i]["lod"] for i in ids]
        if any(errs[k + 1] < errs[k] - 1e-12 for k in range(len(errs) - 1)):
            bad_ladder_order.append(m)
    r["ladders_not_monotone"] = bad_ladder_order

    # ---- nodes ----------------------------------------------------------
    leaves = [x for x in nl if x["ch"][0] == INVALID]
    internal = [x for x in nl if x["ch"][0] != INVALID]
    r["nodes"] = len(nl)
    r["leaves"] = len(leaves)
    r["internal"] = len(internal)
    r["instances"] = a["counts"][1]
    r["vci_entries"] = a["counts"][3]
    r["sum_voxel_index_count"] = sum(x["vc"] for x in nl)
    r["guard_counts_eq_sum"] = r["sum_voxel_index_count"] == r["vci_entries"]
    cov = {}
    for x in nl:
        for k in range(x["vc"]):
            cov[x["vo"] + k] = cov.get(x["vo"] + k, 0) + 1
    r["guard_vci_exactly_once"] = (len(cov) == r["vci_entries"]
                                   and all(v == 1 for v in cov.values()))
    r["vci_entries_covered"] = len(cov)
    r["vci_entries_double"] = sum(1 for v in cov.values() if v > 1)
    r["vci_holes"] = r["vci_entries"] - len(cov)
    r["spans_out_of_range"] = sum(
        1 for x in nl if x["vo"] + x["vc"] > r["vci_entries"]
        or any(s >= len(rl) for s in x["span"]))
    seen, stack, order = set(), [0], []
    while stack:
        i = stack.pop()
        if i in seen:
            continue
        seen.add(i)
        order.append(i)
        for c in (nl[i]["ch"][1], nl[i]["ch"][0]):
            if c != INVALID:
                stack.append(c)
    r["guard_dfs_preorder"] = order == list(range(len(nl)))
    r["unreachable_nodes"] = len(nl) - len(seen)
    r["children_before_parent"] = sum(1 for x in nl for c in x["ch"] if c != INVALID and c < x["node"])
    r["leaf_census_all"] = {}
    for x in nl:
        r["leaf_census_all"][str(x["vc"])] = r["leaf_census_all"].get(str(x["vc"]), 0) + 1
    r["internal_vc_census"] = {}
    for x in internal:
        r["internal_vc_census"][str(x["vc"])] = r["internal_vc_census"].get(str(x["vc"]), 0) + 1
    r["leaf_vc_census"] = {}
    for x in leaves:
        r["leaf_vc_census"][str(x["vc"])] = r["leaf_vc_census"].get(str(x["vc"]), 0) + 1
    r["max_span"] = max(x["vc"] for x in nl) if nl else 0
    # mesh_index == span[0] - 1 (node's mesh is the record right before its ladder)
    r["mesh_eq_span_first_minus_one_violations"] = sum(
        1 for x in nl if x["vc"] >= 1 and x["span"][0] != x["mesh"] + 1)
    r["mesh_invalid_nodes"] = sum(1 for x in nl if x["mesh"] == INVALID)
    r["distinct_leaf_mesh_rows"] = len({x["mesh"] for x in leaves})
    r["leaves_without_mesh"] = sum(1 for x in leaves if x["mesh"] == INVALID)
    # span contiguity
    r["non_contiguous_spans"] = sum(
        1 for x in nl if x["vc"] > 1 and list(x["span"])
        != list(range(x["span"][0], x["span"][0] + x["vc"])))
    r["spans_equal_own_ladder"] = sum(
        1 for x in nl if x["vc"] >= 1 and x["mesh"] != INVALID
        and list(x["span"]) == ladders.get(x["mesh"], [])[: x["vc"]])

    # ---- ties ----------------------------------------------------------
    coarse = fine = interior = decreasing = rule = 0
    tied_rows = {}
    first_nodes = []
    for x in nl:
        errs = [rl[s]["lod"] for s in x["span"]]
        if len(errs) < 2:
            continue
        mx, mn = max(errs), min(errs)
        if errs.count(mx) > 1:
            coarse += 1
            if len(first_nodes) < 20:
                first_nodes.append(x["node"])
            ids = [s for s, e in zip(x["span"], errs) if abs(e - mx) <= 1e-12]
            key = tuple(ids)
            tied_rows[key] = tied_rows.get(key, 0) + 1
        if errs.count(mn) > 1:
            fine += 1
        interior += sum(1 for e in errs if e != mx and e != mn and errs.count(e) > 1)
        if any(errs[k + 1] < errs[k] - 1e-12 for k in range(len(errs) - 1)):
            decreasing += 1
        if errs.index(mx) != len(errs) - 1 or errs.index(mn) != 0:
            rule += 1
    r["coarse_ties"] = coarse
    r["fine_ties"] = fine
    r["interior_duplicates"] = interior
    r["decreasing_spans"] = decreasing
    r["rule_disagreement_nodes"] = rule
    r["first_tied_nodes"] = first_nodes
    r["distinct_tied_row_groups"] = {str(k): v for k, v in sorted(tied_rows.items())}
    r["tied_row_group_count"] = len(tied_rows)
    # claim (b): describe the tied rows by content, not by index
    detail = []
    for ids in tied_rows:
        detail.append(dict(rows=list(ids),
                           errors=[round(rl[i]["lod"], 12) for i in ids],
                           error_bits=[struct.pack("<f", rl[i]["lod"]).hex() for i in ids],
                           num_voxels=[rl[i]["nvox"] for i in ids],
                           num_bricks=[rl[i]["nb"] for i in ids],
                           distinct_errors=len({struct.pack("<f", rl[i]["lod"]) for i in ids}),
                           owned_by_parts=sorted({x["mesh"] for x in nl
                                                  if set(ids) <= set(x["span"])})))
    r["tied_row_detail"] = detail
    tied_leaf_parts = sorted({x["mesh"] for x in leaves if len(x["span"]) > 1
                              and [rl[s]["lod"] for s in x["span"]].count(
                                  max(rl[s]["lod"] for s in x["span"])) > 1})
    r["tied_leaf_part_rows"] = tied_leaf_parts
    r["tied_internal_nodes"] = sum(1 for x in internal if len(x["span"]) > 1
                                   and [rl[s]["lod"] for s in x["span"]].count(
                                       max(rl[s]["lod"] for s in x["span"])) > 1)
    # duplicate lod_error anywhere in the whole voxel row set
    by_err = {}
    for x in vox:
        by_err.setdefault(struct.pack("<f", x["lod"]).hex(), []).append(x["i"])
    r["duplicated_voxel_error_values"] = {k: v for k, v in sorted(by_err.items()) if len(v) > 1}

    # ---- mip -----------------------------------------------------------
    dist = {}
    for x in nl:
        dist[x["mip"]] = dist.get(x["mip"], 0) + 1
    r["mip_max"] = max(dist) if dist else None
    r["mip_distinct"] = sorted(dist)
    r["mip_hist"] = {str(k): v for k, v in sorted(dist.items())}
    r["mip_by_class"] = {
        "leaf": sorted({x["mip"] for x in leaves}),
        "internal": sorted({x["mip"] for x in internal})}
    # stored mip vs height derived from the child links
    height = {}

    def hgt(i):
        if i in height:
            return height[i]
        c0, c1 = nl[i]["ch"]
        if c0 == INVALID and c1 == INVALID:
            height[i] = 0
        else:
            kids = [c for c in (c0, c1) if c != INVALID]
            height[i] = 1 + max(hgt(c) for c in kids)
        return height[i]

    sys.setrecursionlimit(100000)
    mism = [x["node"] for x in nl if x["mip"] != hgt(x["node"])]
    r["mip_equals_derived_height"] = len(mism) == 0
    r["mip_height_mismatch_nodes"] = mism[:10]
    r["derived_height_max"] = max(hgt(i) for i in range(len(nl))) if nl else None

    # ---- default representation / label -------------------------------
    def worst(x):
        return max(range(x["vc"]), key=lambda k: rl[x["span"][k]]["lod"])

    leaf_diff = int_diff = leaf_last_is_worst = int_last_is_worst = 0
    for x in nl:
        if x["vc"] < 2:
            continue
        differs = x["span"][x["vc"] - 1] != x["span"][worst(x)]
        is_leaf = x["ch"][0] == INVALID
        if is_leaf:
            leaf_diff += differs
            leaf_last_is_worst += not differs
        else:
            int_diff += differs
            int_last_is_worst += not differs
    r["positional_vs_value_pick_differs"] = {"leaf": leaf_diff, "internal": int_diff}
    r["positional_pick_is_value_pick"] = {"leaf": leaf_last_is_worst, "internal": int_last_is_worst}
    r["nodes_with_zero_span"] = sum(1 for x in nl if x["vc"] == 0)

    # ---- streams / attribute bookkeeping ------------------------------
    r["mesh_vertices"] = a["counts"][7]
    r["mesh_indices"] = a["counts"][8]
    r["mesh_triangles_from_rows"] = sum(x["nt"] for x in rl)
    r["voxels_from_rows"] = sum(x["nvox"] for x in rl)
    r["bricks_from_rows"] = sum(x["nb"] for x in rl)
    r["bricks_count"] = a["counts"][10]
    r["guard_bricks_identity"] = r["bricks_from_rows"] == r["bricks_count"]
    r["rows_with_bricks"] = sum(1 for x in rl if x["nb"])
    r["rows_with_voxels"] = sum(1 for x in rl if x["nvox"])
    r["mesh_row_verts_sum"] = sum(x["nv"] for x in mesh)
    r["guard_positions_identity"] = r["mesh_row_verts_sum"] == a["counts"][7]
    r["mesh_position_ranges_tile"] = None
    pos = sorted((x["po"], x["po"] + x["nv"]) for x in mesh)
    cursor = 0
    tiled = True
    for lo, hi in pos:
        if lo != cursor:
            tiled = False
            break
        cursor = hi
    r["mesh_position_ranges_tile"] = tiled and cursor == a["counts"][7]
    r["mesh_position_range_union"] = cursor
    r["mesh_attributes_bytes"] = a["counts"][9]
    r["voxel_attribute_bytes"] = a["counts"][11]
    r["mesh_attribute_strides"] = sorted({x["asz"] for x in rl if x["nv"]})
    r["voxel_attribute_strides"] = sorted({x["vas"] for x in vox})
    r["decode_infos"] = a["counts"][6]
    r["dinfo_index_is_identity"] = all(x["dinfo"] == x["i"] for x in rl)
    r["material_ranges"] = a["counts"][5]
    blob = pl[a["offsets"][0]: a["offsets"][0] + a["counts"][0]]
    r["material_names"] = a["counts"][0]
    r["name_blob_nul_split"] = len([s for s in blob.split(b"\0") if s])
    r["node_lod_error_minmax"] = [round(min(x["lod"] for x in nl), 9), round(max(x["lod"] for x in nl), 9)]
    r["row_lod_error_minmax"] = [round(min(x["lod"] for x in rl), 9), round(max(x["lod"] for x in rl), 9)]
    # label / instance ownership
    r["leaf_instance_ownership_bijective"] = None
    owned = [x["inst"] for x in leaves if x["inst"] != INVALID]
    r["leaves_with_instance"] = len(owned)
    r["distinct_owned_instances"] = len(set(owned))
    r["duplicate_instance_owners"] = len(owned) - len(set(owned))
    r["instances_unreferenced"] = a["counts"][1] - len(set(owned))
    r["internal_with_instance"] = sum(1 for x in internal if x["inst"] != INVALID)
    # which rows do leaves vs internal nodes actually reference?
    ref_leaf, ref_int = {}, {}
    for x in nl:
        tgt = ref_leaf if x["ch"][0] == INVALID else ref_int
        for s in x["span"]:
            tgt[s] = tgt.get(s, 0) + 1
    r["rows_referenced_by_leaves"] = len(ref_leaf)
    r["rows_referenced_by_internal"] = len(ref_int)
    r["rows_referenced_by_both"] = len(set(ref_leaf) & set(ref_int))
    r["rows_referenced_by_nobody"] = len(rl) - len(set(ref_leaf) | set(ref_int))
    r["internal_reference_min_row"] = min(ref_int) if ref_int else None
    r["internal_reference_max_row"] = max(ref_int) if ref_int else None
    r["leaf_reference_max_row"] = max(ref_leaf) if ref_leaf else None
    r["internal_refs_per_row_hist"] = {}
    for v in ref_int.values():
        r["internal_refs_per_row_hist"][str(v)] = r["internal_refs_per_row_hist"].get(str(v), 0) + 1
    r["leaf_refs_per_row_hist"] = {}
    for v in ref_leaf.values():
        r["leaf_refs_per_row_hist"][str(v)] = r["leaf_refs_per_row_hist"].get(str(v), 0) + 1
    r["internal_rows_inside_a_part_ladder"] = sum(
        1 for i in ref_int if any(i in v for v in ladders.values()))
    r["voxel_rows_no_node_references"] = sorted(
        i for i in range(len(rl)) if i not in ref_leaf and i not in ref_int)[:12]
    r["mesh_rows_referenced_by_a_node_span"] = sum(1 for m in mesh_ids if m in ref_leaf or m in ref_int)
    return r


def raw_of(a):
    return a["raw"]


def main():
    root = pathlib.Path(sys.argv[1])
    out = pathlib.Path(sys.argv[2])
    res = {}
    for p in sorted(root.glob("*.atree")):
        a = load(p)
        rl = reps_of(a)
        nl = nodes_of(a)
        res[p.stem[-1] if len(p.stem) > 6 else p.name] = derive(a, rl, nl)
        res[p.name] = res[p.stem[-1] if len(p.stem) > 6 else p.name]
    out.write_text(json.dumps(res, indent=1, sort_keys=True), encoding="ascii")
    for k in sorted(set(x for x in res if len(x) == 1)):
        r = res[k]
        print("=" * 72)
        print(k, r["file"], r["file_bytes"], r["sha256"][:16], "lz4", r["lz4_frame"],
              "fmt", r["format_version"])
        print(" counts", json.dumps(r["counts"]))
        print(" payload header/actual/sum", r["payload_size_header"], r["payload_actual"],
              r["payload_eq_sum_counts_x_size"])
        print(" nodes/leaves/internal/instances/reps/mesh/voxel/vci",
              r["nodes"], r["leaves"], r["internal"], r["instances"], r["representations"],
              r["mesh_rows"], r["voxel_rows"], r["vci_entries"])
        print(" mesh_row_ids", r["mesh_row_ids"], "ladder lengths", r["part_ladder_lengths"])
        print(" flag runs", r["flag_run_count"], r["flag_runs_first16"])
        print(" tail", r["rows_after_last_ladder"], "all voxel", r["tail_is_all_voxel"],
              "alternating prefix", r["alternating_prefix"])
        print(" guards", r["guard_counts_eq_sum"], r["guard_vci_exactly_once"],
              r["spans_out_of_range"], r["guard_dfs_preorder"], r["unreachable_nodes"],
              r["children_before_parent"], r["mesh_eq_span_first_minus_one_violations"])
        print(" leaf census", r["leaf_vc_census"], "internal", r["internal_vc_census"],
              "max span", r["max_span"])
        print(" ties coarse/fine/interior/decreasing/rule", r["coarse_ties"], r["fine_ties"],
              r["interior_duplicates"], r["decreasing_spans"], r["rule_disagreement_nodes"])
        print(" tied groups", r["tied_row_group_count"], r["distinct_tied_row_groups"])
        print(" tied detail", json.dumps(r["tied_row_detail"]))
        print(" tied leaf parts", r["tied_leaf_part_rows"], "tied internals",
              r["tied_internal_nodes"])
        print(" dup voxel errors", json.dumps(r["duplicated_voxel_error_values"]))
        print(" mip", r["mip_max"], r["mip_by_class"], "derived max", r["derived_height_max"],
              "eq", r["mip_equals_derived_height"], r["mip_height_mismatch_nodes"][:6])
        print(" streams verts/idx/tri/vox/brick", r["mesh_vertices"], r["mesh_indices"],
              r["mesh_triangles_from_rows"], r["voxels_from_rows"], r["bricks_from_rows"],
              r["bricks_count"], r["guard_bricks_identity"])
        print(" attr strides", r["mesh_attribute_strides"], r["voxel_attribute_strides"],
              "dinfo identity", r["dinfo_index_is_identity"])
        print(" instance ownership", r["leaves_with_instance"], r["distinct_owned_instances"],
              r["duplicate_instance_owners"], r["instances_unreferenced"],
              r["internal_with_instance"])


if __name__ == "__main__":
    main()
