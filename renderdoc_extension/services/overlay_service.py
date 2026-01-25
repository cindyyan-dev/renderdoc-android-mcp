import bisect
import json
import math
import os
import struct
import time
import zlib

import renderdoc as rd

try:
    from . import action_walk as _walk
    from . import params as _p
except ImportError:
    import action_walk as _walk
    import params as _p


SCHEMA = "renderdoc.render_overlay.v1"
OVERLAYS = ("highlight", "depth_test", "triangle_size", "quad_overdraw")
SCOPES = ("draw", "pass")

FIXED_LO = 0.25
FIXED_HI = 256.0
ANCHORS_PX2 = (4.0, 64.0)
AUTO_PERCENTILES = (2, 98)
RAMP_STEPS = 256

TRIANGLE_SIZE_RAMP = ((255, 0, 0), (255, 255, 0), (0, 200, 0), (0, 255, 255), (0, 0, 255))
UNCOVERED_RGB = (40, 40, 40)
QUAD_RGB = {0: (40, 40, 40), 1: (0, 160, 0), 2: (200, 200, 0), 3: (255, 128, 0), 4: (255, 0, 0)}
QUAD_OVERFLOW_RGB = (160, 0, 160)
HIGHLIGHT_RGB = (200, 30, 200)
DEPTH_PASS_RGB = (0, 170, 0)
DEPTH_FAIL_RGB = (220, 0, 0)
DEPTH_BG_RGB = (255, 255, 255)
LEGEND_ROWS = 18

TRIANGLE_SIZE_BUCKETS = ("<0.5", "0.5-1", "1-2", "2-4", "4-8", "8-16", "16-64", "64-256", ">=256")
_BUCKET_EDGES = (0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 64.0, 256.0)

NOTE_TRIANGLE_SIZE_PASS = "Pass-scoped Triangle Size excludes the selected draw itself"
NOTE_QUAD_OVERDRAW_PASS = (
    "Pass-scoped Quad Overdraw leaves zeros on partially covered 2x2 quads (silhouettes, "
    "thin leaves, dithered materials), so its sum is below the hardware fragment count"
)
NOTE_PIXEL_WEIGHTED = "Histogram is pixel-weighted: a triangle that covers no pixel centre never appears"
NOTE_OWN_SHADER = (
    "Overlays run RenderDoc's own pixel shader, so alpha-tested (masked) materials count "
    "their whole card"
)


def render_overlay_readback(controller, output, target_id, overlay, pixel_count):
    disp = rd.TextureDisplay()
    disp.resourceId = target_id
    disp.overlay = overlay
    output.SetTextureDisplay(disp)
    output.Display()
    overlay_id = output.GetDebugOverlayTexID()
    if overlay_id == rd.ResourceId.Null():
        raise ValueError("RenderDoc produced no overlay texture")
    data = controller.GetTextureData(overlay_id, rd.Subresource(0, 0, 0))
    bpp = len(data) // pixel_count if pixel_count else 0
    return data, bpp


def channel_count(data, bpp, channel, pixel_count):
    if bpp == 8:
        return data[2 * channel + 1:pixel_count * 8:8].count(0x3C)
    if bpp == 16:
        count = 0
        for px in struct.iter_unpack("<4f", bytes(data[:pixel_count * 16])):
            if px[channel] == 1.0:
                count += 1
        return count
    raise ValueError("Unsupported overlay pixel size: %d bytes" % bpp)


def render_overlay_counts(controller, output, target_id, overlay, width, height, channels):
    pixel_count = width * height
    data, bpp = render_overlay_readback(controller, output, target_id, overlay, pixel_count)
    return [channel_count(data, bpp, ch, pixel_count) for ch in channels]


def decode_rgba(data, bpp, pixel_count):
    if bpp == 8:
        return struct.iter_unpack("<4e", bytes(data[:pixel_count * 8]))
    if bpp == 16:
        return struct.iter_unpack("<4f", bytes(data[:pixel_count * 16]))
    raise ValueError(
        "Unsupported overlay pixel size: %d bytes per pixel (expected RGBA16F = 8 or RGBA32F = 16)"
        % bpp
    )


def resolve_overlay(overlay, scope):
    if overlay not in OVERLAYS:
        raise ValueError("overlay must be one of %s" % ", ".join(OVERLAYS))
    scope = scope or "draw"
    if scope not in SCOPES:
        raise ValueError("scope must be one of %s" % ", ".join(SCOPES))
    if overlay == "highlight":
        return rd.DebugOverlay.Drawcall, "draw"
    if overlay == "depth_test":
        return rd.DebugOverlay.Depth, "draw"
    if overlay == "triangle_size":
        if scope == "pass":
            return rd.DebugOverlay.TriangleSizePass, scope
        return rd.DebugOverlay.TriangleSizeDraw, scope
    if scope == "pass":
        return rd.DebugOverlay.QuadOverdrawPass, scope
    return rd.DebugOverlay.QuadOverdrawDraw, scope


find_action = _walk.find_action


def default_out_dir(local_capture_path):
    return os.path.join(os.path.dirname(os.path.abspath(local_capture_path)), "overlays")


def parse_scale(scale):
    text = (scale or "fixed").strip()
    low = text.lower()
    if low == "fixed":
        return "fixed", FIXED_LO, FIXED_HI, None
    if low == "auto":
        return "auto", None, None, None
    if low.endswith(".json"):
        if not os.path.isfile(text):
            raise ValueError("scale JSON not found: %s" % text)
        with open(text, "r", encoding="utf-8") as fh:
            prev = json.load(fh)
        prev_scale = prev.get("scale") or {}
        lo, hi = prev_scale.get("lo"), prev_scale.get("hi")
        if lo is None or hi is None:
            raise ValueError("%s records no triangle_size scale to reuse" % text)
        return "reused", float(lo), float(hi), os.path.abspath(text)
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) == 2:
        try:
            lo, hi = float(parts[0]), float(parts[1])
        except ValueError:
            lo, hi = None, None
        if lo is None or lo <= 0 or hi <= lo:
            raise ValueError("scale lo,hi needs 0 < lo < hi: %r" % scale)
        return "manual", lo, hi, None
    raise ValueError(
        "scale must be fixed, auto, lo,hi or the path of a previous output JSON: %r" % scale
    )


def ramp_rgb(t):
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    segments = len(TRIANGLE_SIZE_RAMP) - 1
    pos = t * segments
    i = min(int(pos), segments - 1)
    f = pos - i
    a = TRIANGLE_SIZE_RAMP[i]
    b = TRIANGLE_SIZE_RAMP[i + 1]
    return tuple(int(round(a[k] + (b[k] - a[k]) * f)) for k in range(3))


def build_lut(steps=RAMP_STEPS):
    return [bytes(ramp_rgb(i / float(steps - 1))) for i in range(steps)]


def area_t(area, log_lo, log_span):
    if area <= 0.0:
        return 0.0
    t = (math.log2(area) - log_lo) / log_span
    return 0.0 if t < 0.0 else 1.0 if t > 1.0 else t


def legend_rows(width, lo, hi, lut):
    black = b"\x00\x00\x00"
    steps = len(lut)
    log_lo = math.log2(lo)
    log_span = math.log2(hi) - log_lo
    ticks = {}
    for anchor in ANCHORS_PX2:
        x = int(round(area_t(anchor, log_lo, log_span) * (width - 1)))
        ticks[x] = anchor
    rows = []
    for y in range(LEGEND_ROWS):
        row = bytearray()
        for x in range(width):
            if y == 0 or y == LEGEND_ROWS - 1 or x == 0 or x == width - 1:
                row += black
            elif x in ticks and y < 7:
                row += black
            else:
                t = x / float(width - 1) if width > 1 else 0.0
                row += lut[int(t * (steps - 1))]
        rows.append(bytes(row))
    return rows, ticks


def write_png(path, width, height, rows):
    raw = b"".join(b"\x00" + row for row in rows)

    def chunk(tag, payload):
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as fh:
        fh.write(png)


def percentile(sorted_values, pct):
    if not sorted_values:
        return None
    idx = int(round((len(sorted_values) - 1) * pct / 100.0))
    return sorted_values[idx]


def _share(part, whole):
    return round(float(part) / whole, 4) if whole else None


def _decode_triangle_size(pixels, pixel_count, mode, lo, hi):
    values = [r if a > 0.5 else None for (r, g, b, a) in pixels]
    covered = sorted(v for v in values if v is not None)
    n = len(covered)
    if mode == "auto":
        lo = percentile(covered, AUTO_PERCENTILES[0])
        hi = percentile(covered, AUTO_PERCENTILES[1])
        if lo is None or lo <= 0.0:
            lo = FIXED_LO
        if hi is None or hi <= lo:
            hi = lo * 2.0
    lut = build_lut()
    log_lo = math.log2(lo)
    log_span = math.log2(hi) - log_lo
    unc = bytes(UNCOVERED_RGB)
    img = bytearray(pixel_count * 3)
    last = RAMP_STEPS - 1
    for i, v in enumerate(values):
        j = 3 * i
        if v is None:
            img[j:j + 3] = unc
        else:
            img[j:j + 3] = lut[int(area_t(v, log_lo, log_span) * last)]

    counts = [0] * len(TRIANGLE_SIZE_BUCKETS)
    for v in covered:
        counts[bisect.bisect_right(_BUCKET_EDGES, v)] += 1
    histogram = {
        "unit": "px^2 per triangle, pixel-weighted",
        "lit_px": n,
        "unlit_px": pixel_count - n,
        "buckets": [
            {"bucket": label, "pixels": counts[k], "share": _share(counts[k], n)}
            for k, label in enumerate(TRIANGLE_SIZE_BUCKETS)
        ],
        "median_px2": percentile(covered, 50),
        "p10_px2": percentile(covered, 10),
        "p90_px2": percentile(covered, 90),
        "min_px2": covered[0] if covered else None,
        "max_px2": covered[-1] if covered else None,
        "share_below_4_px2": _share(bisect.bisect_left(covered, 4.0), n),
        "share_below_16_px2": _share(bisect.bisect_left(covered, 16.0), n),
    }
    scale = {"mode": mode, "lo": lo, "hi": hi, "anchors_px2": list(ANCHORS_PX2), "ramp": "log2"}
    return img, histogram, scale, lut


def _decode_quad_overdraw(pixels, pixel_count):
    unc = bytes(UNCOVERED_RGB)
    palette = {k: bytes(v) for k, v in QUAD_RGB.items()}
    overflow = bytes(QUAD_OVERFLOW_RGB)
    img = bytearray(pixel_count * 3)
    counts = {}
    covered = 0
    total = 0
    i = 0
    for r, g, b, a in pixels:
        j = 3 * i
        i += 1
        if a <= 0.5:
            img[j:j + 3] = unc
            continue
        q = int(round(r))
        if q < 0:
            q = 0
        covered += 1
        total += q
        counts[q] = counts.get(q, 0) + 1
        img[j:j + 3] = palette.get(q, overflow)
    per_value = [
        {"quads": q, "pixels": counts[q], "share": _share(counts[q], covered)}
        for q in sorted(counts)
    ]
    histogram = {
        "unit": "2x2 quads shaded per pixel",
        "lit_px": covered,
        "unlit_px": pixel_count - covered,
        "per_value": per_value,
        "sum_quads": total,
        "mean_quads_per_lit_px": round(float(total) / covered, 3) if covered else None,
        "max_quads": max(counts) if counts else None,
        "palette": {str(k): list(v) for k, v in QUAD_RGB.items()},
        "palette_overflow": {"5+": list(QUAD_OVERFLOW_RGB)},
    }
    return img, histogram


def _decode_highlight(pixels, pixel_count):
    on = bytes(HIGHLIGHT_RGB)
    off = bytes(UNCOVERED_RGB)
    img = bytearray(pixel_count * 3)
    covered = 0
    i = 0
    for r, g, b, a in pixels:
        j = 3 * i
        i += 1
        if a >= 0.99:
            covered += 1
            img[j:j + 3] = on
        else:
            img[j:j + 3] = off
    histogram = {
        "unit": "pixels rasterized with depth and stencil testing off",
        "footprint_px": covered,
        "unlit_px": pixel_count - covered,
        "screen_pct": round(100.0 * covered / pixel_count, 3) if pixel_count else None,
    }
    return img, histogram


def _decode_depth_test(pixels, pixel_count):
    ok = bytes(DEPTH_PASS_RGB)
    fail = bytes(DEPTH_FAIL_RGB)
    bg = bytes(DEPTH_BG_RGB)
    img = bytearray(pixel_count * 3)
    passed = 0
    failed = 0
    i = 0
    for r, g, b, a in pixels:
        j = 3 * i
        i += 1
        if g >= 0.99 and r < 0.5:
            passed += 1
            img[j:j + 3] = ok
        elif r >= 0.99 and g < 0.5:
            failed += 1
            img[j:j + 3] = fail
        else:
            img[j:j + 3] = bg
    histogram = {
        "unit": "pixels of the draw that passed / failed the depth test",
        "depth_pass_px": passed,
        "depth_fail_px": failed,
        "neither_px": pixel_count - passed - failed,
        "pass_share": _share(passed, passed + failed),
    }
    return img, histogram


def render_overlay(controller, event_id, overlay, scope="draw", scale="fixed",
                   out_dir=None, tag=None, capture_info=None):
    t_start = time.time()
    event_id = int(event_id)
    overlay_enum, scope = resolve_overlay(overlay, scope)
    if overlay == "triangle_size":
        mode, lo, hi, reused_from = parse_scale(scale)
    else:
        mode, lo, hi, reused_from = None, None, None, None
    if not out_dir:
        raise ValueError("out_dir is required (default: an 'overlays' folder next to the capture file)")

    found = find_action(controller, event_id)
    if found is None:
        raise ValueError("No action at event %d" % event_id)
    action, path, api_name = found
    if not (action.flags & rd.ActionFlags.Drawcall):
        raise ValueError("Event %d (%s) is not a draw; overlays need a draw" % (event_id, api_name))

    target_id = _walk.draw_target(action)
    tex = None
    for t in controller.GetTextures():
        if t.resourceId == target_id:
            tex = t
            break
    if tex is None:
        raise ValueError("Draw %d has no render target to overlay" % event_id)
    width, height = int(tex.width), int(tex.height)
    pixel_count = width * height

    controller.SetFrameEvent(event_id, True)
    output = controller.CreateOutput(
        rd.CreateHeadlessWindowingData(width, height), rd.ReplayOutputType.Texture
    )
    try:
        data, bpp = render_overlay_readback(controller, output, target_id, overlay_enum, pixel_count)
    finally:
        try:
            output.Shutdown()
        except Exception:
            pass
    t_replay = time.time()

    pixels = decode_rgba(data, bpp, pixel_count)
    scale_doc = None
    lut = None
    if overlay == "triangle_size":
        img, histogram, scale_doc, lut = _decode_triangle_size(pixels, pixel_count, mode, lo, hi)
        if reused_from:
            scale_doc["reused_from"] = reused_from
    elif overlay == "quad_overdraw":
        img, histogram = _decode_quad_overdraw(pixels, pixel_count)
    elif overlay == "highlight":
        img, histogram = _decode_highlight(pixels, pixel_count)
    else:
        img, histogram = _decode_depth_test(pixels, pixel_count)
    t_decode = time.time()

    row_bytes = width * 3
    rows = [bytes(img[y * row_bytes:(y + 1) * row_bytes]) for y in range(height)]
    legend = None
    if overlay == "triangle_size":
        strip, ticks = legend_rows(width, scale_doc["lo"], scale_doc["hi"], lut)
        rows.extend(strip)
        legend = {
            "rows": LEGEND_ROWS,
            "y_offset": height,
            "left_value_px2": scale_doc["lo"],
            "right_value_px2": scale_doc["hi"],
            "ticks": [{"x": x, "px2": ticks[x]} for x in sorted(ticks)],
        }

    os.makedirs(out_dir, exist_ok=True)
    stem = "%s%s_%s_eid%d" % ((tag + "_") if tag else "", overlay, scope, event_id)
    png_path = os.path.abspath(os.path.join(out_dir, stem + ".png"))
    json_path = os.path.abspath(os.path.join(out_dir, stem + ".json"))
    write_png(png_path, width, len(rows), rows)
    t_end = time.time()

    notes = []
    if overlay == "triangle_size" and scope == "pass":
        notes.append(NOTE_TRIANGLE_SIZE_PASS)
    if overlay == "quad_overdraw" and scope == "pass":
        notes.append(NOTE_QUAD_OVERDRAW_PASS)
    notes.append(NOTE_PIXEL_WEIGHTED)
    notes.append(NOTE_OWN_SHADER)

    label = path[-1] if path else api_name
    doc = {
        "schema": SCHEMA,
        "event_id": event_id,
        "overlay": overlay,
        "scope": scope,
        "renderdoc_overlay": str(overlay_enum).split(".")[-1],
        "label": label,
        "marker_path": " / ".join(path),
        "target": {
            "resource_id": str(target_id),
            "width": width,
            "height": height,
            "format": str(tex.format.Name()),
        },
        "png": png_path,
        "json": json_path,
        "image": {"width": width, "height": len(rows), "legend": legend},
        "scale": scale_doc,
        "histogram": histogram,
        "seconds": round(t_end - t_start, 2),
        "seconds_breakdown": {
            "replay_and_readback": round(t_replay - t_start, 2),
            "decode": round(t_decode - t_replay, 2),
            "png": round(t_end - t_decode, 2),
        },
        "notes": notes,
    }
    if capture_info:
        doc["capture"] = capture_info
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)
    return doc


class OverlayService:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def render_overlay(self, event_id=None, overlay=None, scope="draw", scale="fixed", out_dir=None,
                       tag=None):
        self.ctx.require_capture()
        event_id = _p.as_int("event_id", event_id)
        if event_id is None:
            raise ValueError("event_id is required")
        overlay = _p.as_str(overlay)
        if overlay is None:
            raise ValueError("overlay is required (one of %s)" % ", ".join(OVERLAYS))
        kwargs = {
            "scope": _p.as_str(scope, "draw"),
            "scale": _p.as_str(scale, "fixed"),
            "out_dir": _p.as_str(out_dir) or self.ctx.default_out_dir(),
            "tag": _p.as_str(tag),
            "capture_info": {"capture": self.ctx.GetCaptureFilename()},
        }
        result = {"data": None}

        def callback(controller):
            result["data"] = render_overlay(controller, event_id, overlay, **kwargs)

        self.ctx.run_fresh(callback)
        return result["data"]
