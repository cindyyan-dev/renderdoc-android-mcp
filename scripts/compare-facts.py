#!/usr/bin/env python3
import json
import sys
from collections import Counter


def load(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def profile(d):
    ps = d.get("pipeline_samples", [])
    gfx = [e for e in ps if e.get("render_targets")]

    def rp(e):
        return (e.get("vulkan") or {}).get("render_pass") or {}

    def ms(e):
        return (e.get("vulkan") or {}).get("multisample") or {}

    rt_msaa, rt_fmt, depth_msaa = Counter(), Counter(), Counter()
    for e in gfx:
        for rt in e.get("render_targets") or []:
            rt_msaa[rt.get("msaa_samples")] += 1
            rt_fmt[rt.get("format")] += 1
        dt = e.get("depth_target")
        if dt:
            depth_msaa[dt.get("msaa_samples")] += 1

    s = d.get("summary") or {}
    astats = s.get("action_stats") or {}
    return {
        "export_status": d.get("export_status"),
        "risks": list(d.get("risks") or []),
        "api": s.get("api"),
        "total_actions": astats.get("total_actions"),
        "action_flags": dict(astats.get("flags") or {}),
        "texture_count": s.get("texture_count"),
        "buffer_count": s.get("buffer_count"),
        "gfx_event_count": len(gfx),
        "raster_samples_dist": Counter(ms(e).get("raster_samples") for e in gfx),
        "rt_msaa_dist": rt_msaa,
        "depth_msaa_dist": depth_msaa,
        "rt_format_dist": rt_fmt,
        "fb_attachment_dist": Counter(rp(e).get("framebuffer_attachment_count") for e in gfx),
        "renderpass_ids": sorted({rp(e).get("renderpass_id") for e in gfx if rp(e).get("renderpass_id")}),
    }


def _sortkey(k):
    return (k is None, str(type(k)), k if k is not None else "")


def fmt(v):
    if isinstance(v, Counter):
        return "{" + ", ".join("%s: %s" % (k, v[k]) for k in sorted(v, key=_sortkey)) + "}"
    if isinstance(v, dict):
        return "{" + ", ".join("%s: %s" % (k, v[k]) for k in sorted(v, key=_sortkey)) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(str(x) for x in v) + "]"
    return str(v)


def same(a, b):
    if isinstance(a, Counter) or isinstance(b, Counter):
        return dict(a or {}) == dict(b or {})
    return a == b


def norm(v):
    if isinstance(v, Counter):
        return {str(k): v[k] for k in sorted(v, key=_sortkey)}
    return v


ROWS = [
    ("export_status", "export_status"),
    ("api", "api"),
    ("total_actions", "total_actions"),
    ("gfx_event_count", "gfx events (draws w/ RTs)"),
    ("raster_samples_dist", "raster_samples (gfx)"),
    ("rt_msaa_dist", "RT msaa_samples"),
    ("depth_msaa_dist", "depth msaa_samples"),
    ("rt_format_dist", "RT formats"),
    ("fb_attachment_dist", "framebuffer attachment count"),
    ("texture_count", "texture_count"),
    ("buffer_count", "buffer_count"),
]


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    as_json = "--json" in argv
    if len(args) != 2:
        print("usage: python compare-facts.py <base.json> <variant.json> [--json]")
        return 2

    base_path, var_path = args
    pb, pv = profile(load(base_path)), profile(load(var_path))

    if as_json:
        diffs = {k: {"base": norm(pb[k]), "variant": norm(pv[k]), "same": same(pb[k], pv[k])}
                 for k, _ in ROWS}
        flags = sorted(set(pb["action_flags"]) | set(pv["action_flags"]))
        diffs["action_flags"] = {fl: {"base": pb["action_flags"].get(fl, 0),
                                      "variant": pv["action_flags"].get(fl, 0)} for fl in flags}
        print(json.dumps({
            "base_file": base_path, "variant_file": var_path,
            "diffs": diffs,
            "renderpass_ids": {"base": pb["renderpass_ids"], "variant": pv["renderpass_ids"]},
            "risks": {"base": pb["risks"], "variant": pv["risks"]},
        }, indent=2, ensure_ascii=False))
        return 0

    print("=" * 78)
    print("BASE    :", base_path)
    print("VARIANT :", var_path)
    print("=" * 78)
    print("(neutral structural diff -- no verdict; interpret against the experiment goal)")
    print()

    for key, label in ROWS:
        mark = "SAME" if same(pb[key], pv[key]) else "DIFF"
        print("[%s] %s" % (mark, label))
        print("        base    : %s" % fmt(pb[key]))
        print("        variant : %s" % fmt(pv[key]))

    flags = sorted(set(pb["action_flags"]) | set(pv["action_flags"]))
    changed = [(fl, pb["action_flags"].get(fl, 0), pv["action_flags"].get(fl, 0))
               for fl in flags if pb["action_flags"].get(fl, 0) != pv["action_flags"].get(fl, 0)]
    mark = "SAME" if not changed else "DIFF"
    print("[%s] action_stats.flags (changed only)" % mark)
    if changed:
        for fl, b, v in changed:
            print("        %-22s base=%s  variant=%s  (%+d)" % (fl, b, v, v - b))
    else:
        print("        (all flag counts identical)")

    print()
    print("[INFO] renderpass_ids (per-capture; NOT a diff signal)")
    print("        base    : %s" % fmt(pb["renderpass_ids"]))
    print("        variant : %s" % fmt(pv["renderpass_ids"]))
    print()
    print("CAVEATS (facts, not verdicts):")
    print("  export_status : base=%s  variant=%s" % (pb["export_status"], pv["export_status"]))
    print("  risks base    : %s" % fmt(pb["risks"]))
    print("  risks variant : %s" % fmt(pv["risks"]))
    print("  note          : facts exported before batch #1 lack render_pass_descriptions /")
    print("                  attachment load-store ops; for those, confirm resolve/subpass")
    print("                  behaviour via live MCP get_pipeline_state if needed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
