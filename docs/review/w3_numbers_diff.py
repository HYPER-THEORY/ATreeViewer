"""Round-4 corrected field-by-field comparison: my byte probe vs dev5 constants.json.

Usage: py -X utf8 docs/review/w3_numbers_diff.py <mine.json> <dev5.json> [asset ...]
"""

from __future__ import annotations
import json, sys

me = json.load(open(sys.argv[1], encoding="utf-8"))
d5 = json.load(open(sys.argv[2], encoding="utf-8"))

TOP = ["file", "file_bytes", "sha256", "payload_actual", "nodes", "leaves", "internal",
       "instances", "representations", "mesh_rows", "voxel_rows", "vci_entries",
       "decode_infos", "material_names", "material_ranges", "bricks", "rows_with_bricks",
       "mesh_vertices", "mesh_indices", "mesh_triangles", "mesh_attributes_bytes",
       "voxel_attribute_bytes", "mip_max"]
ALIAS = {"mesh_triangles": "mesh_triangles_from_rows", "sha256": "sha256"}
ORDER = {"max_span": "max_span", "span_census": "leaf_vc_census",
         "internal_census": "internal_vc_census", "ties_coarse_end": "coarse_ties",
         "ties_fine_end": "fine_ties", "ties_interior": "interior_duplicates",
         "decreasing_spans": "decreasing_spans", "first_tied_nodes": "first_tied_nodes",
         "strictly_increasing_spans": None, "multi_level_spans": None,
         "repeat_error_in_span": None}
HEAD = {"container_version": "container_version", "format_version": "format_version",
        "flags": "flags", "payload_size": "payload_size_header", "counts": None,
        "num_materials": None}
GUARDS = {
 "bricks_identity": "guard_bricks_identity",
 "decode_info_index_is_identity": "dinfo_index_is_identity",
 "dfs_preorder_children_after_parent": "guard_dfs_preorder",
 "rows_referenced": "rows_referenced_by_leaves",
 "sum_counts_equals_vci_len": "guard_counts_eq_sum",
 "vci_slot_count": "sum_voxel_index_count",
 "distinct_leaf_mesh_rows": "distinct_leaf_mesh_rows",
 "ids_ascending_inside_span": None,
}

def norm(v):
    if isinstance(v, dict):
        return {str(a): norm(b) for a, b in sorted(v.items())}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v

tot_a = tot_d = tot_only = 0
for asset in (sys.argv[3:] or list("ABCD")):
    m, d = me[asset], d5[asset]
    agree = differ = only = 0
    lines = []
    for k in TOP:
        mk = ALIAS.get(k, k)
        dv, mv = d.get(k, "<absent>"), m.get(mk, "<absent>")
        if mv == "<absent>" and k == "vci_entries":
            mv = m.get("vci_entries")
        if isinstance(dv, list) or isinstance(mv, list):
            dv, mv = norm(dv), norm(mv)
        if dv == mv:
            agree += 1
        elif "<absent" in (str(dv), str(mv)):
            only += 1; lines.append("  only   top.%s mine=%s dev5=%s" % (k, str(mv)[:40], str(dv)[:40]))
        else:
            differ += 1; lines.append("  DIFFER top.%s mine=%s dev5=%s" % (k, str(mv)[:60], str(dv)[:60]))
    for k, mk in ORDER.items():
        dv = d["order"].get(k, "<absent>")
        mv = m.get(mk, "<absent>") if mk else "<not derived>"
        dv, mv = norm(dv), norm(mv)
        if dv == mv:
            agree += 1
        elif mk is None:
            only += 1; lines.append("  scope  order.%s dev5=%s (mine not emitted under this name)" % (k, str(dv)[:40]))
        elif "<absent" in (str(dv), str(mv)):
            only += 1; lines.append("  only   order.%s dev5=%s mine=%s" % (k, str(dv)[:40], str(mv)[:40]))
        else:
            differ += 1; lines.append("  DIFFER order.%s mine=%s dev5=%s" % (k, str(mv)[:60], str(dv)[:60]))
    for k, mk in HEAD.items():
        dv = norm(d["header"].get(k, "<absent>"))
        mv = norm(m.get(mk, "<absent>")) if mk else "<not derived>"
        if dv == mv:
            agree += 1
        else:
            only += 1; lines.append("  scope  header.%s dev5=%s mine=%s" % (k, str(dv)[:50], str(mv)[:50]))
    for gk in sorted(d["guards"]):
        dv = norm(d["guards"][gk])
        name = GUARDS.get(gk, "<no counterpart>")
        mv = norm(m.get(name, "<absent>")) if name and name != "<no counterpart>" else "<not derived>"
        if dv == mv:
            agree += 1
        elif isinstance(dv, bool) and isinstance(mv, str):
            only += 1; lines.append("  scope  guards.%s dev5=%s" % (gk, dv))
        else:
            differ += 1; lines.append("  DIFFER guards.%s mine=%s dev5=%s" % (gk, str(mv)[:50], str(dv)[:50]))
    for k in ("mesh_row_ids", "mip_by_class", "mip_distinct", "voxels_from_rows", "triangles_from_rows"):
        mk = {"triangles_from_rows": "mesh_triangles_from_rows"}.get(k, k)
        dv, mv = norm(d.get(k, "<absent>")), norm(m.get(mk, "<absent>"))
        if dv == mv: agree += 1
        else: differ += 1; lines.append("  DIFFER %s mine=%s dev5=%s" % (k, str(mv)[:60], str(dv)[:60]))
    sc = d.get("stream_checks", {})
    for k, mk in (("mesh_attribute_stride_values", "mesh_attribute_strides"),
                  ("voxel_attribute_stride_values", "voxel_attribute_strides")):
        if k in sc:
            dv, mv = norm(sc[k]), norm(m.get(mk))
            if dv == mv: agree += 1
            else: differ += 1; lines.append("  DIFFER stream_checks.%s mine=%s dev5=%s" % (k, str(mv)[:40], str(dv)[:40]))
    print("=" * 72)
    print("asset %s   agree=%d  differ=%d  scope/only=%d" % (asset, agree, differ, only))
    for ln in lines:
        print(ln)
    tot_a += agree; tot_d += differ; tot_only += only
print("=" * 72)
print("TOTAL agree=%d differ=%d scope/only=%d" % (tot_a, tot_d, tot_only))
