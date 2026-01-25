import difflib
import json
import re

import renderdoc as rd


NO_MARKER = "(no marker)"

_UE_DRAW_LABEL = re.compile(
    r"^(?P<material>\S+)\s+(?P<mesh>.+?)\s+\((?P<instances>\d+) instances?\)$"
)


class NoMatchingDraws(ValueError):
    pass


def parse_draw_label(label):
    match = _UE_DRAW_LABEL.match(label or "")
    if not match:
        return {"material": None, "mesh": label}
    return {"material": match.group("material"), "mesh": match.group("mesh")}


def triangles_for(num_indices, num_instances, topology):
    instances = max(0, int(num_instances))
    n = int(num_indices)
    topo = str(topology)
    if topo.endswith("TriangleList"):
        per_instance = n // 3
    elif topo.endswith("TriangleStrip") or topo.endswith("TriangleFan"):
        per_instance = max(0, n - 2)
    elif topo.endswith("TriangleList_Adj"):
        per_instance = n // 6
    elif topo.endswith("TriangleStrip_Adj"):
        per_instance = max(0, n // 2 - 2)
    else:
        return None
    return per_instance * instances


def first_output(action):
    for out in action.outputs:
        if out != rd.ResourceId.Null():
            return out
    return rd.ResourceId.Null()


def draw_target(action):
    out = first_output(action)
    return out if out != rd.ResourceId.Null() else action.depthOut


def in_pass(path, needle):
    return not needle or any(needle in m.lower() for m in path)


def _is_marker(flags):
    return bool(flags & (rd.ActionFlags.PushMarker | rd.ActionFlags.SetMarker)) and not (
        flags & rd.ActionFlags.MultiAction
    )


def split_path(path):
    if path and parse_draw_label(path[-1])["material"] is not None:
        pass_path, label = list(path[:-1]), path[-1]
    else:
        pass_path, label = list(path), None
    if pass_path and pass_path[0].startswith("Frame "):
        pass_path = pass_path[1:]
    return pass_path, label


def _draw_info(action, path, api_name, vk):
    pass_path, ue_label = split_path(path)
    display = ue_label or (path[-1] if path else api_name)
    parsed = parse_draw_label(ue_label) if ue_label else {"material": None, "mesh": None}
    return {
        "action": action,
        "event_id": action.eventId,
        "api_name": api_name,
        "path": list(path),
        "marker_path": " / ".join(path),
        "ue_label": ue_label,
        "label": display,
        "material": parsed["material"],
        "mesh": parsed["mesh"],
        "mesh_or_label": parsed["mesh"] if ue_label else display,
        "pass_path": pass_path,
        "pass": " / ".join(pass_path) if pass_path else NO_MARKER,
        "pass_name": pass_path[-1] if pass_path else NO_MARKER,
        "vk": vk,
        "vk_index": vk["index"] if vk else None,
        "vk_pass": "RP%d@%d" % (vk["index"], vk["begin_event_id"]) if vk else None,
    }


def walk(controller, event_id_min=None, event_id_max=None):
    sf = controller.GetStructuredFile()
    draws = []
    names = {}
    state = {"vk": None, "count": -1}

    def visit(actions, markers):
        for action in actions:
            name = action.GetName(sf)
            flags = action.flags
            eid = action.eventId
            names[eid] = name
            if flags & rd.ActionFlags.BeginPass:
                state["count"] += 1
                state["vk"] = {"index": state["count"], "begin_event_id": eid, "name": name}
            path = markers + [name] if _is_marker(flags) else markers
            if flags & rd.ActionFlags.Drawcall and (
                (event_id_min is None or eid >= event_id_min)
                and (event_id_max is None or eid <= event_id_max)
            ):
                draws.append(_draw_info(action, path, name, state["vk"]))
            if action.children:
                visit(action.children, path)
            if flags & rd.ActionFlags.EndPass:
                state["vk"] = None

    visit(controller.GetRootActions(), [])
    return draws, names


def find_action(controller, event_id):
    sf = controller.GetStructuredFile()

    def visit(actions, markers):
        for action in actions:
            name = action.GetName(sf)
            path = markers + [name] if _is_marker(action.flags) else markers
            if action.eventId == event_id:
                return action, path, name
            if action.children:
                found = visit(action.children, path)
                if found is not None:
                    return found
        return None

    return visit(controller.GetRootActions(), [])


def last_event_id(controller):
    last = 0
    stack = list(controller.GetRootActions())
    while stack:
        action = stack.pop()
        if action.eventId > last:
            last = action.eventId
        stack.extend(action.children)
    return last


def match_meshes(draws, meshes):
    result = {}
    for name in meshes:
        low = name.lower()
        exact = [d for d in draws if (d["mesh_or_label"] or "").lower() == low]
        if exact:
            result[name] = ("exact", exact)
            continue
        sub = [d for d in draws if low in (d["mesh_or_label"] or "").lower()]
        result[name] = ("substring", sub) if sub else ("none", [])
    return result


def select_meshes(draws, meshes, pass_filter):
    needle = (pass_filter or "").lower()
    pass_draws = [d for d in draws if in_pass(d["path"], needle)]
    if not pass_draws:
        raise ValueError("No draws under a marker containing %r; check pass_filter" % pass_filter)
    matched = match_meshes(pass_draws, meshes)
    in_pass_eids = {d["event_id"] for d in pass_draws}
    elsewhere = match_meshes([d for d in draws if d["event_id"] not in in_pass_eids], meshes)
    unmatched = [n for n in meshes if matched[n][0] == "none"]
    if len(unmatched) == len(meshes):
        names = sorted({d["mesh_or_label"] for d in pass_draws if d["mesh_or_label"]})
        hints = {n: difflib.get_close_matches(n, names, n=5, cutoff=0.4) for n in unmatched}
        raise NoMatchingDraws(
            "No draw in %r matches %s. Closest mesh names: %s"
            % (pass_filter, ", ".join(meshes), json.dumps(hints, ensure_ascii=False))
        )
    groups = []
    for name in meshes:
        mode, rows = matched[name]
        other = {}
        for d in elsewhere[name][1]:
            other[d["pass_name"]] = other.get(d["pass_name"], 0) + 1
        groups.append({
            "requested": name,
            "rows": rows,
            "info": {
                "match": mode,
                "meshes_matched": sorted({d["mesh_or_label"] for d in rows}),
                "draws_in_other_passes": other,
            },
        })
    return groups, unmatched, pass_draws


def select_event_ids(draws, names, event_ids):
    by_eid = {d["event_id"]: d for d in draws}
    bad = []
    groups = []
    for eid in event_ids:
        d = by_eid.get(eid)
        if d is None:
            what = names.get(eid)
            if what is None:
                why = "no action at this event: a state or binding call, or out of range"
            else:
                why = "not a draw: %s" % what
            bad.append("%d (%s)" % (eid, why))
            continue
        groups.append({
            "requested": eid,
            "rows": [d],
            "info": {"mesh": d["mesh_or_label"], "material": d["material"],
                     "pass_name": d["pass_name"], "vk_pass": d["vk_index"]},
        })
    if bad:
        raise ValueError("These event ids are not draws: %s" % "; ".join(bad))
    return groups
