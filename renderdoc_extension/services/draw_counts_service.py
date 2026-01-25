import time

import renderdoc as rd

try:
    from . import action_walk as _walk
    from . import params as _p
except ImportError:
    import action_walk as _walk
    import params as _p


SORT_KEYS = ("primitives", "vertices", "event_id")
NO_MARKER = _walk.NO_MARKER

COUNTER_FIELDS = (
    ("ps_invocations", "PSInvocations"),
    ("samples_passed", "SamplesPassed"),
    ("ia_primitives", "IAPrimitives"),
)


def primitives_for(num_indices, num_instances, topology):
    triangles = _walk.triangles_for(num_indices, num_instances, topology)
    if triangles is not None:
        return triangles
    instances = max(0, int(num_instances))
    n = int(num_indices)
    topo = str(topology)
    if topo.endswith("LineList"):
        per_instance = n // 2
    elif topo.endswith("LineStrip"):
        per_instance = max(0, n - 1)
    elif topo.endswith("LineList_Adj"):
        per_instance = n // 4
    elif topo.endswith("LineStrip_Adj"):
        per_instance = max(0, n - 3)
    elif topo.endswith("PointList"):
        per_instance = n
    else:
        return None
    return per_instance * instances


ASSUMED_TOPOLOGY = rd.Topology.TriangleList


def collect_rows(controller, event_id_min=None, event_id_max=None, progress=None, exact_topology=False):
    draws, _names = _walk.walk(controller, event_id_min, event_id_max)
    rows = []
    for index, draw in enumerate(draws):
        if progress is not None and index % 25 == 0:
            progress(index, len(draws))
        action = draw["action"]
        eid = draw["event_id"]
        if exact_topology:
            controller.SetFrameEvent(eid, False)
            topology = controller.GetPipelineState().GetPrimitiveTopology()
        else:
            topology = ASSUMED_TOPOLOGY
        instances = max(0, int(action.numInstances))
        rows.append({
            "event_id": eid,
            "pass": draw["pass"],
            "pass_name": draw["pass_name"],
            "vk_pass": draw["vk_pass"],
            "label": draw["ue_label"],
            "material": draw["material"],
            "mesh": draw["mesh"],
            "api_call": draw["api_name"],
            "indirect": bool(action.flags & rd.ActionFlags.Indirect),
            "instances": instances,
            "indices": int(action.numIndices),
            "vertices": int(action.numIndices) * instances,
            "primitives": primitives_for(action.numIndices, action.numInstances, topology),
            "topology": str(topology).split(".")[-1],
            "_vk": draw["vk"],
        })
    if progress is not None:
        progress(len(draws), len(draws))
    return rows


def _counter_reader(desc):
    rtype = str(desc.resultType).split(".")[-1]
    width = int(desc.resultByteWidth)
    if rtype == "Float":
        if width == 8:
            return lambda v: float(v.d)
        return lambda v: float(v.f)
    if width == 8:
        return lambda v: int(v.u64)
    return lambda v: int(v.u32)


def fetch_counters(controller):
    available = list(controller.EnumerateCounters())
    available_ints = set(int(c) for c in available)
    wanted = []
    field_of = {}
    for field, attr in COUNTER_FIELDS:
        counter = getattr(rd.GPUCounter, attr, None)
        if counter is None or int(counter) not in available_ints:
            continue
        wanted.append(counter)
        field_of[int(counter)] = field
    info = {
        "requested": [f for f, _ in COUNTER_FIELDS],
        "available": [f for f, _ in COUNTER_FIELDS if f in field_of.values()],
        "unavailable": [f for f, _ in COUNTER_FIELDS if f not in field_of.values()],
        "fetch_seconds": None,
    }
    values = {}
    if not wanted:
        return values, info
    readers = {}
    for counter in wanted:
        readers[int(counter)] = _counter_reader(controller.DescribeCounter(counter))
    t0 = time.time()
    for r in controller.FetchCounters(wanted):
        key = int(r.counter)
        field = field_of.get(key)
        if field is None:
            continue
        values.setdefault(int(r.eventId), {})[field] = readers[key](r.value)
    info["fetch_seconds"] = round(time.time() - t0, 2)
    return values, info


def attach_counters(controller, rows):
    values, info = fetch_counters(controller)
    for r in rows:
        per_event = values.get(r["event_id"], {})
        for field, _ in COUNTER_FIELDS:
            r[field] = per_event.get(field)
    return info


def _sort_value(row, sort_by):
    value = row[sort_by]
    return value if value is not None else -1


def _sum_or_none(rows, field):
    present = [r[field] for r in rows if r.get(field) is not None]
    return sum(present) if present else None


def summarize(rows, sort_by="primitives", pass_filter=None, top_per_pass=0, counters=False):
    if sort_by not in SORT_KEYS:
        raise ValueError("sort_by must be one of %s" % ", ".join(SORT_KEYS))
    needle = (pass_filter or "").lower()
    kept = [r for r in rows if not needle or needle in r["pass"].lower()]
    counter_fields = [f for f, _ in COUNTER_FIELDS] if counters else []

    groups = {}
    order = []
    vk_groups = {}
    for r in kept:
        g = groups.get(r["pass"])
        if g is None:
            g = {
                "pass": r["pass"],
                "pass_name": r["pass_name"],
                "first_event_id": r["event_id"],
                "last_event_id": r["event_id"],
                "draws": 0,
                "indirect_draws": 0,
                "empty_draws": 0,
                "instances": 0,
                "primitives": 0,
                "vertices": 0,
                "no_primitive_count": 0,
                "vk_passes": [],
                "rows": [],
            }
            groups[r["pass"]] = g
            order.append(r["pass"])
        g["last_event_id"] = r["event_id"]
        g["draws"] += 1
        g["indirect_draws"] += 1 if r["indirect"] else 0
        g["empty_draws"] += 1 if r["instances"] == 0 else 0
        g["instances"] += r["instances"]
        g["vertices"] += r["vertices"]
        if r["primitives"] is None:
            g["no_primitive_count"] += 1
        else:
            g["primitives"] += r["primitives"]
        if r["vk_pass"] and r["vk_pass"] not in g["vk_passes"]:
            g["vk_passes"].append(r["vk_pass"])
        g["rows"].append({k: v for k, v in r.items() if k != "_vk"})

        key = r["vk_pass"] or "(outside render pass)"
        vg = vk_groups.get(key)
        if vg is None:
            vk = r["_vk"]
            vg = {
                "vk_pass": key,
                "begin_event_id": vk["begin_event_id"] if vk else None,
                "api_call": vk["name"] if vk else None,
                "ue_passes": [],
                "draws": 0,
                "primitives": 0,
                "vertices": 0,
            }
            vk_groups[key] = vg
        vg["draws"] += 1
        vg["primitives"] += r["primitives"] or 0
        vg["vertices"] += r["vertices"]
        if r["pass_name"] not in vg["ue_passes"]:
            vg["ue_passes"].append(r["pass_name"])

    passes = [groups[k] for k in order]
    if sort_by != "event_id":
        passes.sort(key=lambda g: -g[sort_by])
        for g in passes:
            g["rows"].sort(key=lambda r: (-_sort_value(r, sort_by), r["event_id"]))
    for g in passes:
        for field in counter_fields:
            g[field] = _sum_or_none(g["rows"], field)
        g["rows_shown"] = len(g["rows"][:top_per_pass]) if top_per_pass else len(g["rows"])
        if top_per_pass:
            g["rows"] = g["rows"][:top_per_pass]

    method = {
        "pass": "UE/RDG marker path above the draw (per-draw '<material> <mesh> (N instances)' "
                "marker and the 'Frame N' root removed); grouping key, one group per draw",
        "vk_pass": "Vulkan render pass the draw is recorded in: RP<k>@<eid of its Begin action>",
        "instances": "numInstances as RenderDoc reports it (indirect draws: the count read back on "
                     "replay); a draw with 0 instances counts 0 primitives and 0 vertices, so pass "
                     "totals exclude empty indirect draws",
        "vertices": "numIndices x instances (vertices submitted to input assembly, not unique vertices)",
        "primitives": "per topology from numIndices x instances (triangle list /3) - from the draw "
                      "arguments, never from a hardware counter; null for patch lists",
        "order": "passes by pass total of sort_by desc, draws within a pass by their own value desc",
    }
    if counters:
        method["counters"] = (
            "one FetchCounters for the frame: ps_invocations = fragment-shader invocations, helper "
            "lanes included; samples_passed = samples that passed depth/stencil, equal to the Depth "
            "Test overlay's green count; ia_primitives = input-assembler primitives, inflated by the "
            "binning pass on tiling GPUs such as Adreno (about 1.38x), a cross-check, not a triangle "
            "count; null where the device exposes no such counter"
        )

    totals = {
        "passes": len(passes),
        "draws": len(kept),
        "indirect_draws": sum(1 for r in kept if r["indirect"]),
        "empty_draws": sum(1 for r in kept if r["instances"] == 0),
        "instances": sum(r["instances"] for r in kept),
        "primitives": sum(r["primitives"] or 0 for r in kept),
        "vertices": sum(r["vertices"] for r in kept),
        "draws_without_primitive_count": sum(1 for r in kept if r["primitives"] is None),
    }
    for field in counter_fields:
        totals[field] = _sum_or_none(kept, field)

    return {
        "sort_by": sort_by,
        "pass_filter": pass_filter or None,
        "top_per_pass": top_per_pass or None,
        "method": method,
        "totals": totals,
        "passes": passes,
        "by_vk_pass": sorted(vk_groups.values(), key=lambda v: v["begin_event_id"] or 0),
    }


def measure(controller, sort_by="primitives", pass_filter=None, top_per_pass=0,
            event_id_min=None, event_id_max=None, progress=None, exact_topology=False,
            counters=False):
    rows = collect_rows(controller, event_id_min, event_id_max, progress=progress,
                        exact_topology=exact_topology)
    counter_info = None
    if counters:
        counter_info = attach_counters(controller, rows)
    result = summarize(rows, sort_by=sort_by, pass_filter=pass_filter, top_per_pass=top_per_pass,
                       counters=counters)
    result["method"]["topology"] = (
        "read per draw by replaying to it (exact_topology=true)" if exact_topology
        else "assumed TriangleList for every draw, no replay (exact_topology=false)")
    if counters:
        result["counters"] = counter_info
    return result


def _fmt(value):
    return "{:,}".format(value) if value is not None else "-"


def markdown_table(result):
    t = result["totals"]
    counters = result.get("counters")
    counter_fields = [f for f, _ in COUNTER_FIELDS] if counters else []
    counter_heads = " ps inv | samples passed | ia prims |" if counter_fields else ""
    counter_align = "---:|---:|---:|" if counter_fields else ""

    def counter_cells(obj):
        if not counter_fields:
            return ""
        return " " + " | ".join(_fmt(obj.get(f)) for f in counter_fields) + " |"

    lines = [
        "frame: %d passes, %s draws (%s indirect, %s empty), %s instances, %s primitives, %s vertices"
        % (t["passes"], _fmt(t["draws"]), _fmt(t["indirect_draws"]), _fmt(t["empty_draws"]),
           _fmt(t["instances"]), _fmt(t["primitives"]), _fmt(t["vertices"])),
        "sorted by %s%s%s" % (
            result["sort_by"],
            "; pass filter `%s`" % result["pass_filter"] if result["pass_filter"] else "",
            "; top %d draws per pass shown" % result["top_per_pass"] if result["top_per_pass"] else "",
        ),
    ]
    if counter_fields:
        lines.append(
            "counters: %s (unavailable: %s); frame ps_invocations %s, samples_passed %s, ia_primitives %s"
            % (", ".join(counters["available"]) or "none", ", ".join(counters["unavailable"]) or "none",
               _fmt(t.get("ps_invocations")), _fmt(t.get("samples_passed")), _fmt(t.get("ia_primitives")))
        )
    lines += [
        "",
        "### Passes",
        "",
        "| pass | draws | indirect | instances | primitives | vertices |%s vk pass(es) | events |" % counter_heads,
        "|---|---:|---:|---:|---:|---:|%s---|---|" % counter_align,
    ]
    for g in result["passes"]:
        lines.append("| %s | %d | %d | %s | %s | %s |%s %s | %d-%d |" % (
            g["pass_name"], g["draws"], g["indirect_draws"], _fmt(g["instances"]),
            _fmt(g["primitives"]), _fmt(g["vertices"]), counter_cells(g),
            ", ".join(g["vk_passes"]) or "-", g["first_event_id"], g["last_event_id"]))
    lines.append("| **total** | %d | %d | %s | %s | %s |%s | |" % (
        t["draws"], t["indirect_draws"], _fmt(t["instances"]), _fmt(t["primitives"]),
        _fmt(t["vertices"]), counter_cells(t)))
    for g in result["passes"]:
        shown = g["rows_shown"]
        lines += [
            "",
            "### %s — %d draws, %s primitives, %s vertices%s" % (
                g["pass_name"], g["draws"], _fmt(g["primitives"]), _fmt(g["vertices"]),
                " (top %d shown)" % shown if shown < g["draws"] else ""),
            "",
            "`%s`" % g["pass"],
            "",
            "| EID | material | mesh | instances | primitives | vertices |%s vk pass |" % counter_heads,
            "|---:|---|---|---:|---:|---:|%s---|" % counter_align,
        ]
        for r in g["rows"]:
            mesh = r["mesh"] if r["mesh"] is not None else r["api_call"]
            lines.append("| %d%s | %s | %s | %d | %s | %s |%s %s |" % (
                r["event_id"], " (ind)" if r["indirect"] else "", r["material"] or "",
                mesh.replace("|", "\\|"), r["instances"], _fmt(r["primitives"]),
                _fmt(r["vertices"]), counter_cells(r), r["vk_pass"] or "-"))
    return "\n".join(lines)


class DrawCountsService:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def get_perdraw_primitive_counts(self, sort_by="primitives", pass_filter=None, top_per_pass=0,
                                     event_id_min=None, event_id_max=None, include_markdown=False,
                                     exact_topology=False, counters=False):
        self.ctx.require_capture()
        sort_by = _p.as_str(sort_by, "primitives")
        if sort_by not in SORT_KEYS:
            raise ValueError("sort_by must be one of %s" % ", ".join(SORT_KEYS))
        exact_topology = _p.as_bool("exact_topology", exact_topology)
        counters = _p.as_bool("counters", counters)
        kwargs = {
            "sort_by": sort_by,
            "pass_filter": _p.as_str(pass_filter),
            "top_per_pass": _p.as_int("top_per_pass", top_per_pass, 0),
            "event_id_min": _p.as_int("event_id_min", event_id_min),
            "event_id_max": _p.as_int("event_id_max", event_id_max),
            "exact_topology": exact_topology,
            "counters": counters,
        }
        result = {"data": None}

        def callback(controller):
            result["data"] = measure(controller, **kwargs)

        if exact_topology or counters:
            self.ctx.run_fresh(callback)
        else:
            self._invoke(callback)
        data = result["data"]
        if _p.as_bool("include_markdown", include_markdown):
            data["markdown"] = markdown_table(data)
        return data
