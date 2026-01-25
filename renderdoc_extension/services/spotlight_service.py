import json
import os
import re
import struct
import time

import renderdoc as rd

try:
    from . import action_walk as _walk
    from . import overlay_service as _ovl
    from . import params as _p
except ImportError:
    import action_walk as _walk
    import overlay_service as _ovl
    import params as _p


SCHEMA = "renderdoc.spotlight.v2"
BASES = ("pass", "final")
DEFAULT_PASS_FILTER = "BasePass"
DEFAULT_DIM = 0.25
OUTLINE_PALETTE = (
    (255, 220, 0), (0, 230, 255), (255, 60, 200), (120, 255, 60),
    (255, 140, 0), (160, 120, 255), (255, 255, 255), (0, 160, 255),
)
MAX_ASPECT_MISMATCH = 0.02

NOTE_OWN_SHADER = (
    "The depth-test mask runs RenderDoc's own pixel shader, so alpha-tested (masked) "
    "materials count their whole card"
)
NOTE_TRANSLUCENT = "A translucent draw later in the pass writes no depth: a pixel under glass stays the mesh's"
NOTE_PASS_BASE = (
    "base=pass shows the pass's colour target before tonemapping, clamped to 0..1: "
    "colours are darker / flatter than the final frame"
)
NOTE_FINAL_BASE = (
    "base=final lays a mask from the pass's colour grid over the swapchain image, "
    "upscaled bilinearly; post-processing, translucency and UI drawn after the pass are "
    "in the picture but not in the mask"
)


def _depth_pass_pixels(data, bpp, pixel_count):
    if bpp == 8:
        green = data[3:pixel_count * 8:8]
        red = data[1:pixel_count * 8:8]
        return [i for i, (g, r) in enumerate(zip(green, red)) if g == 0x3C and r != 0x3C]
    pixels = _ovl.decode_rgba(data, bpp, pixel_count)
    return [i for i, (r, g, b, a) in enumerate(pixels) if g >= 0.99 and r < 0.5]


def _texel_view(data, pixel_count, what):
    data = bytes(data)
    if pixel_count <= 0 or len(data) < pixel_count:
        raise ValueError("%s readback has %d bytes for %d pixels" % (what, len(data), pixel_count))
    bpp = len(data) // pixel_count
    code = {1: "B", 2: "H", 4: "I", 8: "Q"}.get(bpp)
    if code and struct.calcsize(code) == bpp:
        return memoryview(data[:pixel_count * bpp]).cast(code), bpp
    return [data[i * bpp:(i + 1) * bpp] for i in range(pixel_count)], bpp


def _read_depth(controller, depth_id, pixel_count):
    raw = bytes(controller.GetTextureData(depth_id, rd.Subresource(0, 0, 0)))
    if len(raw) == pixel_count * 5:
        view, bpp = _texel_view(raw[:pixel_count * 4], pixel_count, "depth")
        return view, bpp, "depth plane (4 B) + stencil plane (1 B); stencil ignored"
    view, bpp = _texel_view(raw, pixel_count, "depth")
    return view, bpp, "%d B per pixel, compared as raw bytes" % bpp


def _parse_bmp(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    offset = struct.unpack_from("<I", raw, 10)[0]
    width, height = struct.unpack_from("<ii", raw, 18)
    bits = struct.unpack_from("<H", raw, 28)[0]
    if bits not in (24, 32):
        raise ValueError("unsupported BMP bit depth %d" % bits)
    step = bits // 8
    stride = (width * step + 3) & ~3
    bottom_up = height > 0
    height = abs(height)
    out = bytearray(width * height * 3)
    for y in range(height):
        src_y = height - 1 - y if bottom_up else y
        row = raw[offset + src_y * stride: offset + src_y * stride + width * step]
        dst = out[y * width * 3:(y + 1) * width * 3]
        dst[0::3] = row[2::step]
        dst[1::3] = row[1::step]
        dst[2::3] = row[0::step]
        out[y * width * 3:(y + 1) * width * 3] = dst
    return width, height, bytes(out)


def read_rgb(controller, tex, event_id, scratch_dir):
    width, height = int(tex.width), int(tex.height)
    controller.SetFrameEvent(event_id, True)
    errors = []
    output = controller.CreateOutput(
        rd.CreateHeadlessWindowingData(width, height), rd.ReplayOutputType.Texture
    )
    try:
        disp = rd.TextureDisplay()
        disp.resourceId = tex.resourceId
        disp.overlay = rd.DebugOverlay.NoOverlay
        disp.scale = 1.0
        disp.xOffset = 0.0
        disp.yOffset = 0.0
        disp.rangeMin = 0.0
        disp.rangeMax = 1.0
        disp.red = disp.green = disp.blue = True
        disp.alpha = False
        disp.flipY = False
        output.SetTextureDisplay(disp)
        output.Display()
        data = output.ReadbackOutputTexture()
        if data is not None:
            data = bytes(data)
            if len(data) == width * height * 3:
                return data, "display_readback"
            if len(data) == width * height * 4:
                return bytes(b for i, b in enumerate(data) if i % 4 != 3), "display_readback"
            errors.append("display readback returned %d bytes for %dx%d" % (len(data), width, height))
    except Exception as e:
        errors.append("display readback: %s" % e)
    finally:
        try:
            output.Shutdown()
        except Exception:
            pass

    os.makedirs(scratch_dir, exist_ok=True)
    bmp = os.path.join(scratch_dir, "_spotlight_base_%s.bmp" % str(tex.resourceId).split(":")[-1])
    save = rd.TextureSave()
    save.resourceId = tex.resourceId
    save.destType = rd.FileType.BMP
    save.mip = 0
    save.alpha = rd.AlphaMapping.Discard
    res = controller.SaveTexture(save, bmp)
    ok = res.OK() if hasattr(res, "OK") else bool(res)
    if not ok or not os.path.isfile(bmp):
        raise ValueError("could not read the base image: %s; SaveTexture failed" % "; ".join(errors))
    try:
        w, h, rgb = _parse_bmp(bmp)
    finally:
        try:
            os.remove(bmp)
        except OSError:
            pass
    if (w, h) != (width, height):
        raise ValueError("SaveTexture BMP is %dx%d, texture is %dx%d" % (w, h, width, height))
    return rgb, "save_texture_bmp"


def _scale_owner(owner, mw, mh, bw, bh):
    if (mw, mh) == (bw, bh):
        return owner
    out = bytearray(bw * bh)
    xs = [x * mw // bw for x in range(bw)]
    for y in range(bh):
        src = (y * mh // bh) * mw
        base = y * bw
        for x in range(bw):
            out[base + x] = owner[src + xs[x]]
    return out


def _dilate_outline(owner, w, h, radius):
    ring = bytearray(w * h)
    grown = bytearray(owner)
    for _ in range(radius):
        nxt = bytearray(grown)
        for y in range(h):
            row = y * w
            for x in range(w):
                i = row + x
                if grown[i]:
                    continue
                v = 0
                if x > 0 and grown[i - 1]:
                    v = grown[i - 1]
                elif x < w - 1 and grown[i + 1]:
                    v = grown[i + 1]
                elif y > 0 and grown[i - w]:
                    v = grown[i - w]
                elif y < h - 1 and grown[i + w]:
                    v = grown[i + w]
                if v:
                    nxt[i] = v
                    ring[i] = v
        grown = nxt
    return ring


def soft_alpha(owner, mw, mh, bw, bh):
    if (mw, mh) == (bw, bh):
        return bytearray(0 if o == 0 else 1 for o in owner), 1
    alpha = [0] * (bw * bh)
    sx = float(mw) / bw
    sy = float(mh) / bh
    xs = []
    for x in range(bw):
        fx = (x + 0.5) * sx - 0.5
        x0 = int(fx) if fx >= 0 else -1
        tx = fx - x0
        xs.append((max(x0, 0), min(x0 + 1, mw - 1), int(tx * 256)))
    for y in range(bh):
        fy = (y + 0.5) * sy - 0.5
        y0 = int(fy) if fy >= 0 else -1
        ty = int((fy - y0) * 256)
        r0 = max(y0, 0) * mw
        r1 = min(y0 + 1, mh - 1) * mw
        base = y * bw
        for x in range(bw):
            x0, x1, tx = xs[x]
            a00 = 1 if owner[r0 + x0] else 0
            a01 = 1 if owner[r0 + x1] else 0
            a10 = 1 if owner[r1 + x0] else 0
            a11 = 1 if owner[r1 + x1] else 0
            if a00 == a01 == a10 == a11:
                alpha[base + x] = 256 * a00
                continue
            top = a00 * (256 - tx) + a01 * tx
            bot = a10 * (256 - tx) + a11 * tx
            alpha[base + x] = (top * (256 - ty) + bot * ty) >> 8
    return alpha, 256


def compose(base_rgb, alpha, one, owner, w, h, dim, outline_px, palette):
    out = bytearray(base_rgb)
    k = int(round(dim * 256))
    for i in range(w * h):
        a = alpha[i]
        if a >= one:
            continue
        j = 3 * i
        lum = (out[j] * 77 + out[j + 1] * 150 + out[j + 2] * 29) >> 8
        v = (lum * k) >> 8
        if a == 0:
            out[j] = out[j + 1] = out[j + 2] = v
        else:
            out[j] = v + (out[j] - v) * a // one
            out[j + 1] = v + (out[j + 1] - v) * a // one
            out[j + 2] = v + (out[j + 2] - v) * a // one
    if outline_px > 0:
        ring = _dilate_outline(owner, w, h, outline_px)
        colours = [bytes(c) for c in palette]
        for i in range(w * h):
            if ring[i]:
                j = 3 * i
                out[j:j + 3] = colours[(ring[i] - 1) % len(colours)]
    return out


def _lum(rgb, i):
    j = 3 * i
    return (rgb[j] * 77 + rgb[j + 1] * 150 + rgb[j + 2] * 29) >> 8


def _rotated_source(rot, nx, ny, w, h):
    if rot == "cw90":
        return (h - 1 - nx) * w + ny
    if rot == "ccw90":
        return nx * w + (w - 1 - ny)
    return ny * w + nx


def pick_rotation(pass_rgb, mw, mh, swap_rgb, sw, sh, grid=(64, 32)):
    candidates = ("cw90", "ccw90") if (sw, sh) != (mw, mh) and sw < sh and mw > mh else ("none",)
    lw, lh = (sh, sw) if candidates[0] != "none" else (sw, sh)
    gx, gy = grid
    scores = {}
    for rot in candidates:
        total = 0
        for a in range(gy):
            v = (a + 0.5) / gy
            for b in range(gx):
                u = (b + 0.5) / gx
                p = _lum(pass_rgb, int(v * mh) * mw + int(u * mw))
                s = _lum(swap_rgb, _rotated_source(rot, int(u * lw), int(v * lh), sw, sh))
                total += abs(p - s)
        scores[rot] = round(total / float(gx * gy), 2)
    return min(scores, key=scores.get), scores


def rotate_rgb(rgb, w, h, rot):
    if rot == "none":
        return rgb, w, h
    nw, nh = h, w
    out = bytearray(nw * nh * 3)
    for ny in range(nh):
        for nx in range(nw):
            s = 3 * _rotated_source(rot, nx, ny, w, h)
            d = 3 * (ny * nw + nx)
            out[d:d + 3] = rgb[s:s + 3]
    return bytes(out), nw, nh


def _rows(img, w, h):
    stride = w * 3
    return [bytes(img[y * stride:(y + 1) * stride]) for y in range(h)]


def _slug(meshes):
    first = re.sub(r"[^A-Za-z0-9_.-]+", "_", meshes[0])[:48]
    return first + ("+%d" % (len(meshes) - 1) if len(meshes) > 1 else "")


def _scene_targets_by_depth(all_rows):
    counts = {}
    for r in all_rows:
        depth = r["action"].depthOut
        out = _walk.first_output(r["action"])
        if depth == rd.ResourceId.Null() or out == rd.ResourceId.Null():
            continue
        per = counts.setdefault(depth, {})
        per[out] = per.get(out, 0) + 1
    return {d: max(per, key=per.get) for d, per in counts.items()}


def _scene_target(row, by_depth):
    depth = row["action"].depthOut
    if depth != rd.ResourceId.Null():
        return by_depth.get(depth, rd.ResourceId.Null())
    return _walk.first_output(row["action"])


def spotlight(controller, meshes=None, event_ids=None, pass_filter=DEFAULT_PASS_FILTER,
              base="final", dim=DEFAULT_DIM, outline_px=None, out_dir=None, tag=None,
              capture_info=None, progress=None):
    t_start = time.time()
    meshes, event_ids = _p.selection(meshes, event_ids)
    by_mesh = bool(meshes)
    requested = meshes if by_mesh else event_ids
    if len(requested) > 255:
        raise ValueError("at most 255 meshes or event ids per picture")
    if base not in BASES:
        raise ValueError("base must be one of %s" % ", ".join(BASES))
    dim = float(dim)
    if not 0.0 <= dim <= 1.0:
        raise ValueError("dim must be within 0..1")
    if not out_dir:
        raise ValueError("out_dir is required (default: an 'overlays' folder next to the capture file)")

    textures = {t.resourceId: t for t in controller.GetTextures()}
    all_rows, names = _walk.walk(controller)
    unmatched = []
    if by_mesh:
        groups, unmatched, pass_rows = _walk.select_meshes(all_rows, meshes, pass_filter)
    else:
        groups = _walk.select_event_ids(all_rows, names, event_ids)

    by_depth = _scene_targets_by_depth(all_rows)
    first = next(r for g in groups for r in g["rows"])
    target_id = _scene_target(first, by_depth)
    if not by_mesh:
        targets = {}
        for g in groups:
            r = g["rows"][0]
            targets[r["event_id"]] = _scene_target(r, by_depth)
        off_screen = [e for e, t in targets.items() if t == rd.ResourceId.Null()]
        if off_screen:
            raise ValueError(
                "Event(s) %s draw into no screen-space colour target (a shadow map, or depth "
                "no colour pass uses): nothing to lay them over" % ", ".join(map(str, off_screen)))
        if len(set(targets.values())) > 1:
            desc = "; ".join(
                "%d -> %s %dx%d" % (e, t, textures[t].width, textures[t].height) if t in textures
                else "%d -> %s" % (e, t) for e, t in sorted(targets.items()))
            raise ValueError("The event ids draw into different colour targets, so they cannot "
                             "share one picture: %s" % desc)
    tex = textures.get(target_id)
    if tex is None:
        raise ValueError("Draw %d has no colour target" % first["event_id"])
    mw, mh = int(tex.width), int(tex.height)
    pixel_count = mw * mh

    if by_mesh:
        on_target = [r["event_id"] for r in pass_rows if _walk.first_output(r["action"]) == target_id]
        if not on_target:
            raise ValueError("No draw under %r writes colour target %s; use event_ids" % (pass_filter, target_id))
        mesh_end = max(on_target)
    vk_end = {}
    for r in all_rows:
        if r["vk_index"] is not None:
            vk_end[r["vk_index"]] = max(vk_end.get(r["vk_index"], 0), r["event_id"])

    def end_of(row):
        if by_mesh:
            return mesh_end
        return vk_end.get(row["vk_index"], row["event_id"])

    if by_mesh:
        base_pass_eid = mesh_end
    else:
        base_pass_eid = max(r["event_id"] for r in all_rows if _walk.first_output(r["action"]) == target_id)

    depth_cache = {}
    depth_info = {}

    def depth_at(depth_id, eid):
        key = (depth_id, eid)
        if key not in depth_cache:
            controller.SetFrameEvent(eid, True)
            view, bpp, layout = _read_depth(controller, depth_id, pixel_count)
            depth_cache[key] = view
            depth_info[str(depth_id)] = {
                "resource_id": str(depth_id), "format": str(textures[depth_id].format.Name()),
                "bytes_per_pixel": bpp, "readback_layout": layout}
        return depth_cache[key]

    owner = bytearray(pixel_count)
    draw_rows = []
    skipped = []
    work = [(k, r) for k, g in enumerate(groups) for r in g["rows"]]
    work.sort(key=lambda kr: kr[1]["event_id"])
    output = controller.CreateOutput(
        rd.CreateHeadlessWindowingData(mw, mh), rd.ReplayOutputType.Texture
    )
    try:
        for index, (k, r) in enumerate(work):
            if progress is not None:
                progress(index, len(work))
            action = r["action"]
            eid = r["event_id"]
            if _scene_target(r, by_depth) != target_id:
                skipped.append({"event_id": eid, "mesh": r["mesh_or_label"],
                                "reason": "writes a different colour target than event %d" % first["event_id"]})
                continue
            depth_id = action.depthOut
            has_depth = depth_id != rd.ResourceId.Null() and depth_id in textures
            own = _walk.first_output(action)
            overlay_target = own if own != rd.ResourceId.Null() else depth_id
            ot = textures.get(overlay_target)
            if ot is None or (int(ot.width), int(ot.height)) != (mw, mh):
                skipped.append({"event_id": eid, "mesh": r["mesh_or_label"],
                                "reason": "its target is not %dx%d like the scene target" % (mw, mh)})
                continue
            end_eid = end_of(r)
            depth_end = depth_at(depth_id, end_eid) if has_depth else None
            controller.SetFrameEvent(eid, True)
            try:
                data, bpp = _ovl.render_overlay_readback(
                    controller, output, overlay_target, rd.DebugOverlay.Depth, pixel_count)
                passed = _depth_pass_pixels(data, bpp, pixel_count)
            except Exception as e:
                skipped.append({"event_id": eid, "mesh": r["mesh_or_label"], "reason": "depth overlay: %s" % e})
                continue
            if has_depth:
                after, _, _ = _read_depth(controller, depth_id, pixel_count)
                visible = [i for i in passed if after[i] == depth_end[i]]
            else:
                visible = passed
            for i in visible:
                owner[i] = k + 1
            draw_rows.append({
                "event_id": eid,
                "mesh": r["mesh_or_label"],
                "material": r["material"],
                "pass_name": r["pass_name"],
                "requested": groups[k]["requested"],
                "depth_only": own == rd.ResourceId.Null(),
                "pass_end_event_id": end_eid,
                "depth_pass_px": len(passed),
                "visible_px": len(visible),
                "covered_later_px": len(passed) - len(visible),
            })
    finally:
        try:
            output.Shutdown()
        except Exception:
            pass
    t_masks = time.time()

    rotation = None
    rotation_scores = None
    if base == "pass":
        base_tex, base_eid = tex, base_pass_eid
        base_rgb, base_method = read_rgb(controller, base_tex, base_eid, out_dir)
        bw, bh = mw, mh
    else:
        swaps = {t.resourceId for t in textures.values()
                 if t.creationFlags & rd.TextureCategory.SwapBuffer}
        on_swap = [r for r in all_rows if _walk.first_output(r["action"]) in swaps]
        if not on_swap:
            raise ValueError("No draw writes a swapchain image in this capture; use base=pass")
        base_tex = textures[_walk.first_output(on_swap[-1]["action"])]
        base_eid = _walk.last_event_id(controller)
        sw, sh = int(base_tex.width), int(base_tex.height)
        swap_rgb, base_method = read_rgb(controller, base_tex, base_eid, out_dir)
        pass_rgb, _ = read_rgb(controller, tex, base_pass_eid, out_dir)
        rotation, rotation_scores = pick_rotation(pass_rgb, mw, mh, swap_rgb, sw, sh)
        base_rgb, bw, bh = rotate_rgb(swap_rgb, sw, sh, rotation)
        if abs(float(bw) / bh - float(mw) / mh) > MAX_ASPECT_MISMATCH * float(mw) / mh:
            raise ValueError(
                "Swapchain %dx%d (after rotation %s: %dx%d) and colour target %dx%d differ in "
                "aspect ratio; use base=pass" % (sw, sh, rotation, bw, bh, mw, mh))
    t_base = time.time()

    outline_px = int(outline_px or 0)
    show_owner = _scale_owner(owner, mw, mh, bw, bh) if outline_px > 0 else None
    alpha, one = soft_alpha(owner, mw, mh, bw, bh)
    img = compose(base_rgb, alpha, one, show_owner, bw, bh, dim, outline_px, OUTLINE_PALETTE)

    os.makedirs(out_dir, exist_ok=True)
    slug = _slug(meshes) if by_mesh else _slug(["eid%d" % e for e in event_ids])
    stem = "%sspotlight_%s_%s" % ((tag + "_") if tag else "", slug, base)
    png_path = os.path.abspath(os.path.join(out_dir, stem + ".png"))
    try:
        _ovl.write_png(png_path, bw, bh, _rows(img, bw, bh))
    except OSError:
        stem += time.strftime("_%H%M%S")
        png_path = os.path.abspath(os.path.join(out_dir, stem + ".png"))
        _ovl.write_png(png_path, bw, bh, _rows(img, bw, bh))
    base_png = os.path.abspath(os.path.join(out_dir, stem + "_unmasked.png"))
    json_path = os.path.abspath(os.path.join(out_dir, stem + ".json"))
    _ovl.write_png(base_png, bw, bh, _rows(base_rgb, bw, bh))
    t_end = time.time()

    per_group = []
    for k, g in enumerate(groups):
        mine = [d for d in draw_rows if d["requested"] == g["requested"]]
        visible_px = owner.count(k + 1)
        entry = {"requested": g["requested"]}
        entry.update(g["info"])
        entry.update({
            "outline_rgb": list(OUTLINE_PALETTE[k % len(OUTLINE_PALETTE)]),
            "draws": len(mine),
            "depth_pass_px": sum(d["depth_pass_px"] for d in mine),
            "visible_px": visible_px,
            "screen_pct": round(100.0 * visible_px / pixel_count, 3),
        })
        per_group.append(entry)
    union_px = pixel_count - owner.count(0)

    notes = [NOTE_OWN_SHADER, NOTE_TRANSLUCENT, NOTE_PASS_BASE if base == "pass" else NOTE_FINAL_BASE]
    if any(d["depth_only"] for d in draw_rows):
        notes.append("Depth-only draws (a depth prepass) are laid over the colour target drawn "
                     "most often with the same depth buffer (scene colour)")
    if not depth_info:
        notes.append("No selected draw has a depth attachment: mask = depth-test pass only")
    doc = {
        "schema": SCHEMA,
        "selection": "meshes" if by_mesh else "event_ids",
        "requested": requested,
        "unmatched": unmatched,
        "pass_filter": pass_filter if by_mesh else None,
        "base": base,
        "dim": dim,
        "outline_px": outline_px,
        "mask_upscale": "bilinear" if (bw, bh) != (mw, mh) else "none",
        "target": {"resource_id": str(target_id), "width": mw, "height": mh,
                   "format": str(tex.format.Name())},
        "depth": list(depth_info.values()),
        "base_image": {"resource_id": str(base_tex.resourceId), "width": bw, "height": bh,
                       "event_id": base_eid, "format": str(base_tex.format.Name()),
                       "method": base_method, "rotation": rotation,
                       "rotation_scores": rotation_scores},
        "png": png_path,
        "png_unmasked": base_png,
        "json": json_path,
        "visible_px": union_px,
        "screen_pct": round(100.0 * union_px / pixel_count, 3),
        "per_group": per_group,
        "draws": draw_rows,
        "skipped": skipped,
        "seconds": round(t_end - t_start, 2),
        "seconds_breakdown": {
            "masks": round(t_masks - t_start, 2),
            "base_image": round(t_base - t_masks, 2),
            "compose_png": round(t_end - t_base, 2),
        },
        "notes": notes,
    }
    if capture_info:
        doc["capture"] = capture_info
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)
    return doc


class SpotlightService:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def spotlight(self, meshes=None, event_ids=None, pass_filter=DEFAULT_PASS_FILTER,
                  base="final", dim=DEFAULT_DIM, outline_px=None, out_dir=None, tag=None):
        self.ctx.require_capture()
        meshes, event_ids = _p.selection(meshes, event_ids)
        kwargs = {
            "meshes": meshes,
            "event_ids": event_ids,
            "pass_filter": _p.as_str(pass_filter, DEFAULT_PASS_FILTER),
            "base": _p.as_str(base, "final"),
            "dim": _p.as_float("dim", dim, DEFAULT_DIM),
            "outline_px": _p.as_int("outline_px", outline_px),
            "out_dir": _p.as_str(out_dir) or self.ctx.default_out_dir(),
            "tag": _p.as_str(tag),
            "capture_info": {"capture": self.ctx.GetCaptureFilename()},
        }
        result = {"data": None}

        def callback(controller):
            result["data"] = spotlight(controller, **kwargs)

        self.ctx.run_fresh(callback)
        return result["data"]
