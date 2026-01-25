#!/usr/bin/env python
import argparse
import json
import sys

FMT_BPP = {
    9: ("R8_UNORM", 1),
    23: ("R8G8B8_UNORM", 3),
    37: ("R8G8B8A8_UNORM", 4),
    43: ("R8G8B8A8_SRGB", 4),
    44: ("B8G8R8A8_UNORM", 4),
    50: ("B8G8R8A8_SRGB", 4),
    70: ("R16_UNORM", 2),
    76: ("R16_SFLOAT", 2),
    97: ("R16G16B16A16_SFLOAT", 8),
    100: ("R32_SFLOAT", 4),
    122: ("B10G11R11_UFLOAT", 4),
    124: ("D16_UNORM", 2),
    126: ("D32_SFLOAT", 4),
    129: ("D24_UNORM_S8_UINT", 4),
    130: ("D32_SFLOAT_S8_UINT", 5),
}
DEPTH_FORMATS = {124, 126, 129, 130}

VK_LOAD_OP = {0: "load", 1: "clear", 2: "dont_care"}
VK_STORE_OP = {0: "store", 1: "dont_care", 2: "none"}


def child(node, name):
    for c in node.get("c", []):
        if c.get("name") == name:
            return c
    return None


def find_path(node, *names):
    cur = node
    for n in names:
        if cur is None:
            return None
        cur = child(cur, n)
    return cur


def val(node):
    return None if node is None else node.get("v")


def created_id(chunk_p, prefer=("pImage", "pView", "pImageView", "pFramebuffer",
                                "pRenderPass", "pSetLayout")):
    for name in prefer:
        c = child(chunk_p, name)
        if c is not None and c.get("t", "").endswith("Resource"):
            return c.get("v")
    last = None
    for c in chunk_p.get("c", []):
        if c.get("t", "").endswith("Resource") and c.get("name") != "device":
            last = c.get("v")
    return last


def parse(dump):
    images = {}
    views = {}
    view_fmt = {}
    framebuffers = {}
    renderpasses = {}
    passes = []

    for ch in dump["chunks"]:
        n, p = ch.get("n", ""), ch.get("p")
        if p is None:
            continue
        if n.startswith("vkCreateImage") and not n.startswith("vkCreateImageView"):
            info = child(p, "CreateInfo")
            if info is None:
                continue
            images[created_id(p)] = {
                "w": val(find_path(info, "extent", "width")),
                "h": val(find_path(info, "extent", "height")),
                "samples": val(child(info, "samples")) or 1,
                "format": val(child(info, "format")),
                "usage": val(child(info, "usage")),
            }
        elif n.startswith("vkCreateImageView"):
            info = child(p, "CreateInfo")
            if info is None:
                continue
            vid = created_id(p)
            views[vid] = val(child(info, "image"))
            view_fmt[vid] = val(child(info, "format"))
        elif n.startswith("vkCreateFramebuffer"):
            info = child(p, "CreateInfo")
            if info is None:
                continue
            atts = child(info, "pAttachments")
            framebuffers[created_id(p)] = {
                "views": [c.get("v") for c in (atts.get("c", []) if atts else [])
                          if "truncated" not in c],
                "w": val(child(info, "width")),
                "h": val(child(info, "height")),
            }
        elif n.startswith("vkCreateRenderPass"):
            info = child(p, "CreateInfo")
            if info is None:
                continue
            atts = child(info, "pAttachments")
            lst = []
            for el in (atts.get("c", []) if atts else []):
                if "truncated" in el:
                    continue
                lst.append({
                    "format": val(child(el, "format")),
                    "samples": val(child(el, "samples")) or 1,
                    "loadOp": VK_LOAD_OP.get(val(child(el, "loadOp")),
                                             val(child(el, "loadOp"))),
                    "storeOp": VK_STORE_OP.get(val(child(el, "storeOp")),
                                               val(child(el, "storeOp"))),
                })
            renderpasses[created_id(p)] = lst
        elif n.startswith("vkCmdBeginRenderPass"):
            begin = child(p, "RenderPassBegin") or p
            passes.append({
                "chunk": ch.get("i"),
                "rp": val(child(begin, "renderPass")),
                "fb": val(child(begin, "framebuffer")),
                "x": val(find_path(begin, "renderArea", "offset", "x")),
                "y": val(find_path(begin, "renderArea", "offset", "y")),
                "w": val(find_path(begin, "renderArea", "extent", "width")),
                "h": val(find_path(begin, "renderArea", "extent", "height")),
            })

    rows = []
    for ps in passes:
        rp_atts = renderpasses.get(ps["rp"], [])
        fb = framebuffers.get(ps["fb"], {})
        att_rows, bpp_color, bpp_ds = [], 0, 0
        for i, att in enumerate(rp_atts):
            fmt = att["format"]
            name, bpp = FMT_BPP.get(fmt, (f"UNKNOWN_{fmt}", None))
            if bpp is None:
                raise SystemExit(f"unknown VkFormat {fmt} in pass at chunk {ps['chunk']}"
                                 " — extend FMT_BPP")
            samples = att["samples"]
            eff = bpp * samples
            if fmt in DEPTH_FORMATS:
                bpp_ds += eff
            else:
                bpp_color += eff
            img = images.get(views.get((fb.get("views") or [None] * (i + 1))[i]
                                       if i < len(fb.get("views", [])) else None), {})
            att_rows.append({
                "format": name, "samples": samples,
                "loadOp": att["loadOp"], "storeOp": att["storeOp"],
                "image_extent": (img.get("w"), img.get("h")) if img else None,
                "image_usage": img.get("usage") if img else None,
            })
        rows.append({
            "chunk": ps["chunk"],
            "renderArea": f"{ps['w']}x{ps['h']}+{ps['x']}+{ps['y']}",
            "area_px": (ps["w"] or 0) * (ps["h"] or 0),
            "fb_extent": f"{fb.get('w')}x{fb.get('h')}" if fb else "?",
            "n_att": len(rp_atts),
            "bpp_color": bpp_color,
            "bpp_total": bpp_color + bpp_ds,
            "attachments": att_rows,
        })
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("--csv")
    ap.add_argument("--json-out")
    args = ap.parse_args()
    dump = json.load(open(args.dump, encoding="utf-8"))
    rows = parse(dump)

    hdr = f"{'chunk':>6} {'renderArea':>18} {'fb':>10} {'natt':>4} " \
          f"{'B/px col':>8} {'B/px tot':>8}  attachments"
    print(hdr)
    for r in rows:
        atts = ",".join(f"{a['format']}x{a['samples']}({a['loadOp']}->{a['storeOp']})"
                        for a in r["attachments"])
        print(f"{r['chunk']:>6} {r['renderArea']:>18} {r['fb_extent']:>10} "
              f"{r['n_att']:>4} {r['bpp_color']:>8} {r['bpp_total']:>8}  {atts}")

    if args.csv:
        import csv
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["chunk", "renderArea", "area_px", "fb_extent", "n_att",
                        "bpp_color", "bpp_total", "attachments"])
            for r in rows:
                w.writerow([r["chunk"], r["renderArea"], r["area_px"], r["fb_extent"],
                            r["n_att"], r["bpp_color"], r["bpp_total"],
                            ";".join(f"{a['format']}x{a['samples']}"
                                     for a in r["attachments"])])
    if args.json_out:
        json.dump(rows, open(args.json_out, "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    main()
