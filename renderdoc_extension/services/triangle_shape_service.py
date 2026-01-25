import json
import math
import os
import re
import struct
import time

import renderdoc as rd

try:
    from . import action_walk as _walk
    from . import overlay_service as _ovl
    from . import params as _p
    from . import spotlight_service as _spot
except ImportError:
    import action_walk as _walk
    import overlay_service as _ovl
    import params as _p
    import spotlight_service as _spot


SCHEMA = "renderdoc.triangle_shapes.v1"
DEFAULT_PASS_FILTER = "BasePass"
DEFAULT_MICRO_AREA_PX = 4.0
DEFAULT_THIN_WIDTH_PX = 2.0
DEFAULT_THIN_ASPECT = 10.0
DEFAULT_SIZE_PX = 1200
DEFAULT_LINE_COLOR = "#000000"
VIEWS = ("auto", "+x", "-x", "+y", "-y", "+z", "-z")
CLASSES = ("normal", "micro", "long_thin_mesh", "long_thin_view", "not_drawn")
COLOR_KEYS = CLASSES + ("long_thin", "model_thin")
MARGIN_PX = 24
MAX_DRAWS_PER_OPEN = 100

NOTE_GEOMETRIC = (
    "Classes are per triangle on its own: depth testing, overdraw and the material are not "
    "considered, so a triangle hidden behind other geometry still counts"
)
NOTE_AREA = (
    "area_px sums the unclipped screen area of drawn triangles (a triangle partly outside "
    "the viewport counts whole); it is not visible pixels"
)


class ReplayStateLost(RuntimeError):
    pass


class PostVSEmpty(RuntimeError):
    pass


_FLOAT_CODES = {4: "f", 2: "e", 8: "d"}
_INT_CODES = {
    (1, False): "B", (1, True): "b", (2, False): "H", (2, True): "h",
    (4, False): "I", (4, True): "i",
}


def _component_reader(fmt):
    if fmt.Special():
        raise ValueError("packed vertex format %s is not supported" % fmt.Name())
    width = fmt.compByteWidth
    ctype = fmt.compType
    if ctype == rd.CompType.Float:
        return _FLOAT_CODES[width], lambda v: float(v)
    if ctype in (rd.CompType.UNorm, rd.CompType.UNormSRGB):
        top = float((1 << (8 * width)) - 1)
        return _INT_CODES[(width, False)], lambda v: v / top
    if ctype == rd.CompType.SNorm:
        top = float((1 << (8 * width - 1)) - 1)
        return _INT_CODES[(width, True)], lambda v: max(-1.0, v / top)
    if ctype == rd.CompType.UInt:
        return _INT_CODES[(width, False)], lambda v: float(v)
    if ctype == rd.CompType.SInt:
        return _INT_CODES[(width, True)], lambda v: float(v)
    raise ValueError("vertex component type %s is not supported" % ctype)


class _BufferCache(object):

    def __init__(self, controller):
        self.controller = controller

    def get(self, rid, start, end):
        start = max(0, int(start))
        return self.controller.GetBufferData(rid, start, max(0, int(end) - start)), start


def _read_vectors(buf, offset, stride, fmt, count):
    code, scale = _component_reader(fmt)
    n = fmt.compCount
    unpack = struct.Struct("<" + code * n).unpack_from
    out = []
    for i in range(count):
        out.append(tuple(scale(v) for v in unpack(buf, offset + i * stride)))
    return out


def _read_indices(buf, offset, stride, count):
    code = {1: "B", 2: "H", 4: "I"}.get(stride)
    if code is None:
        raise ValueError("index stride %r is not supported" % stride)
    return list(struct.unpack_from("<%d%s" % (count, code), buf, offset))


def _triangles(indices, topology):
    topo = str(topology)
    if topo.endswith("TriangleList"):
        return [tuple(indices[i:i + 3]) for i in range(0, len(indices) - 2, 3)]
    if topo.endswith("TriangleStrip"):
        out = []
        for i in range(len(indices) - 2):
            a, b, c = indices[i], indices[i + 1], indices[i + 2]
            out.append((a, b, c) if i % 2 == 0 else (b, a, c))
        return out
    raise ValueError("topology %s is not supported (triangle lists and strips only)" % topo)


_POS_NAME = re.compile(r"(ATTRIBUTE0|POSITION0?|POSITION)$", re.IGNORECASE)


def _position_input(attrs):
    usable = [a for a in attrs if not a.perInstance and a.format.compCount >= 3
              and getattr(a, "used", True) and not a.genericEnabled]
    for a in usable:
        if _POS_NAME.search(a.name or ""):
            return a, "name"
    floats = [a for a in usable if a.format.compType == rd.CompType.Float]
    if floats:
        return floats[0], "first float3+ input"
    if usable:
        return usable[0], "first 3+ component input"
    seen = ["%s %s%s%s%s" % (a.name, a.format.Name(), " perInstance" if a.perInstance else "",
                             "" if getattr(a, "used", True) else " unused",
                             " generic" if a.genericEnabled else "") for a in attrs]
    raise ValueError("no per-vertex input with 3+ components (positions fetched from a buffer?); "
                     "inputs: %s" % ("; ".join(seen) or "none"))


def _vs_in(controller, cache, action, pipe):
    attrs = pipe.GetVertexInputs()
    vbs = pipe.GetVBuffers()
    attr, why = _position_input(attrs)
    vb = vbs[attr.vertexBuffer]
    topology = pipe.GetPrimitiveTopology()
    indexed = bool(action.flags & rd.ActionFlags.Indexed)
    if indexed:
        ib = pipe.GetIBuffer()
        stride = ib.byteStride
        first = ib.byteOffset + action.indexOffset * stride
        buf, at = cache.get(ib.resourceId, first, first + action.numIndices * stride)
        idx = _read_indices(buf, first - at, stride, action.numIndices)
        idx = [i + action.baseVertex for i in idx]
    else:
        idx = list(range(action.vertexOffset, action.vertexOffset + action.numIndices))
    tris = _triangles(idx, topology)
    used = sorted({i for t in tris for i in t})
    remap = {v: k for k, v in enumerate(used)}
    base = vb.byteOffset + attr.byteOffset
    elem = attr.format.compByteWidth * attr.format.compCount
    buf, at = cache.get(vb.resourceId, base + used[0] * vb.byteStride, base + used[-1] * vb.byteStride + elem)
    positions = []
    for v in used:
        positions.append(_read_vectors(buf, base + v * vb.byteStride - at, 0, attr.format, 1)[0][:3])
    info = {
        "position_input": attr.name,
        "position_input_picked_by": why,
        "position_format": attr.format.Name(),
        "topology": str(topology).split(".")[-1],
        "indexed": indexed,
        "vertices": len(used),
        "geometry_key": "%s:%s:%d:%d:%d" % (
            pipe.GetIBuffer().resourceId if indexed else "-", vb.resourceId,
            action.indexOffset if indexed else action.vertexOffset, action.numIndices,
            action.baseVertex if indexed else 0),
    }
    return positions, [tuple(remap[i] for i in t) for t in tris], info


def _vs_out(controller, cache, instance, expect_tris):
    mf = controller.GetPostVSData(instance, 0, rd.MeshDataStage.VSOut)
    if mf.vertexResourceId == rd.ResourceId.Null():
        raise ValueError("no post-VS data for instance %d" % instance)
    if mf.indexResourceId != rd.ResourceId.Null():
        buf, at = cache.get(mf.indexResourceId, mf.indexByteOffset,
                            mf.indexByteOffset + mf.numIndices * mf.indexByteStride)
        idx = _read_indices(buf, mf.indexByteOffset - at, mf.indexByteStride, mf.numIndices)
        idx = [i + mf.baseVertex for i in idx]
    else:
        idx = list(range(mf.numIndices))
    tris = _triangles(idx, mf.topology)
    if len(tris) != expect_tris:
        raise ValueError("post-VS has %d triangles for instance %d, VS In has %d"
                         % (len(tris), instance, expect_tris))
    code, scale = _component_reader(mf.format)
    n = mf.format.compCount
    if n < 4:
        raise ValueError("post-VS position has %d components, expected 4" % n)
    unpack = struct.Struct("<" + code * 4)
    lo, hi = min(idx), max(idx)
    buf, at = cache.get(mf.vertexResourceId, mf.vertexByteOffset + lo * mf.vertexByteStride,
                        mf.vertexByteOffset + hi * mf.vertexByteStride + unpack.size)
    unpack = unpack.unpack_from
    memo = {}

    def pos(i):
        p = memo.get(i)
        if p is None:
            p = tuple(scale(v) for v in unpack(buf, mf.vertexByteOffset + i * mf.vertexByteStride - at))
            memo[i] = p
        return p

    clips = [(pos(a), pos(b), pos(c)) for a, b, c in tris]
    if len(memo) > 2 and len(set(memo.values())) == 1:
        raise PostVSEmpty("RenderDoc returned empty post-VS data for instance %d (all %d vertices "
                          "at %s); its mesh output fetch does not work on this device, try another"
                          % (instance, len(memo), list(memo.values())[0]))
    return clips


def _raster_state(controller, pipe):
    vp = pipe.GetViewport(0)
    cull, front_ccw = "None", True
    try:
        vk = controller.GetVulkanPipelineState()
        cull = str(vk.rasterizer.cullMode).split(".")[-1]
        front_ccw = bool(vk.rasterizer.frontCCW)
    except Exception:
        pass
    return {"viewport": (vp.x, vp.y, vp.width, vp.height), "cull": cull, "front_ccw": front_ccw}


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def model_shape(p0, p1, p2):
    u, v = _sub(p1, p0), _sub(p2, p0)
    cx = u[1] * v[2] - u[2] * v[1]
    cy = u[2] * v[0] - u[0] * v[2]
    cz = u[0] * v[1] - u[1] * v[0]
    area = 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)
    longest = max(math.sqrt(sum(c * c for c in _sub(a, b))) for a, b in ((p0, p1), (p1, p2), (p2, p0)))
    aspect = longest * longest / (2.0 * area) if area > 0 else None
    return area, longest, aspect


def screen_shape(clip, raster):
    if any(c[3] <= 0.0 for c in clip):
        return "near_clipped", 0.0, 0.0, 0.0
    vx, vy, vw, vh = raster["viewport"]
    pts = [(vx + (c[0] / c[3] + 1.0) * 0.5 * vw, vy + (c[1] / c[3] + 1.0) * 0.5 * vh) for c in clip]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    lo_y, hi_y = min(vy, vy + vh), max(vy, vy + vh)
    if max(xs) < vx or min(xs) > vx + vw or max(ys) < lo_y or min(ys) > hi_y:
        return "offscreen", 0.0, 0.0, 0.0
    signed = 0.0
    for i in range(3):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % 3]
        signed += x0 * y1 - x1 * y0
    signed *= -0.5
    area = abs(signed)
    if area == 0.0:
        return "zero_area", 0.0, 0.0, 0.0
    front = (signed > 0) == raster["front_ccw"]
    cull = raster["cull"]
    if cull == "FrontAndBack" or (cull == "Back" and not front) or (cull == "Front" and front):
        return "culled", area, 0.0, 0.0
    length = max(math.hypot(pts[i][0] - pts[(i + 1) % 3][0], pts[i][1] - pts[(i + 1) % 3][1])
                 for i in range(3))
    return None, area, length, 2.0 * area / length


def classify(reason, area_px, width_px, aspect, micro_area_px, thin_width_px, thin_aspect):
    if reason is not None:
        return "not_drawn"
    if area_px < micro_area_px:
        return "micro"
    if width_px < thin_width_px:
        return "long_thin_mesh" if (aspect is None or aspect >= thin_aspect) else "long_thin_view"
    return "normal"


def _pct(sorted_values, q):
    if not sorted_values:
        return None
    k = min(len(sorted_values) - 1, int(round(q * (len(sorted_values) - 1))))
    return sorted_values[k]


def _r(x, digits=2):
    return None if x is None else round(x, digits)


def parse_color(text):
    t = (text or "").strip().lstrip("#")
    if len(t) != 6 or not re.match(r"^[0-9a-fA-F]{6}$", t):
        raise ValueError("colour %r is not #rrggbb" % text)
    return (int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16))


def _eigen_sym3(m):
    a = [row[:] for row in m]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(50):
        p, q = max(((0, 1), (0, 2), (1, 2)), key=lambda pq: abs(a[pq[0]][pq[1]]))
        if abs(a[p][q]) < 1e-12 * (abs(a[0][0]) + abs(a[1][1]) + abs(a[2][2]) + 1e-30):
            break
        theta = 0.5 * math.atan2(2 * a[p][q], a[q][q] - a[p][p])
        c, s = math.cos(theta), math.sin(theta)
        for k in range(3):
            akp, akq = a[k][p], a[k][q]
            a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
        for k in range(3):
            apk, aqk = a[p][k], a[q][k]
            a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
        for k in range(3):
            vkp, vkq = v[k][p], v[k][q]
            v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    vals = [a[i][i] for i in range(3)]
    vecs = [(v[0][i], v[1][i], v[2][i]) for i in range(3)]
    return vals, vecs


_FIXED_VIEWS = {
    "+x": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (-1.0, 0.0, 0.0)),
    "-x": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    "+y": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0)),
    "-y": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
    "+z": ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, -1.0)),
    "-z": ((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
}


def view_basis(view, meshes):
    if view != "auto":
        return _FIXED_VIEWS[view]
    total = 0.0
    mean = [0.0, 0.0, 0.0]
    samples = []
    for positions, tris in meshes:
        for t in tris:
            p = [positions[i] for i in t]
            area = model_shape(*p)[0]
            if area <= 0:
                continue
            centre = tuple(sum(q[k] for q in p) / 3.0 for k in range(3))
            samples.append((area, p, centre))
            total += area
            for k in range(3):
                mean[k] += area * centre[k]
    if total <= 0:
        return _FIXED_VIEWS["-y"]
    mean = [m / total for m in mean]
    cov = [[0.0] * 3 for _ in range(3)]
    for area, p, _centre in samples:
        for q in p:
            d = [q[k] - mean[k] for k in range(3)]
            for i in range(3):
                for j in range(3):
                    cov[i][j] += area * d[i] * d[j] / 3.0
    vals, vecs = _eigen_sym3(cov)
    order = sorted(range(3), key=lambda i: -vals[i])
    right, up, look = vecs[order[0]], vecs[order[1]], vecs[order[2]]
    def canon(v):
        k = max(range(3), key=lambda i: abs(v[i]))
        return v if v[k] >= 0 else tuple(-c for c in v)
    right, up = canon(right), canon(up)
    look = (right[1] * up[2] - right[2] * up[1], right[2] * up[0] - right[0] * up[2],
            right[0] * up[1] - right[1] * up[0])
    return right, up, look


def _project(p, right, up):
    return (p[0] * right[0] + p[1] * right[1] + p[2] * right[2],
            p[0] * up[0] + p[1] * up[1] + p[2] * up[2])


class _Canvas(object):
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.px = bytearray(b"\xff" * (w * h * 3))

    def blend(self, x, y, col, a):
        if a <= 0.0 or x < 0 or y < 0 or x >= self.w or y >= self.h:
            return
        if a > 1.0:
            a = 1.0
        i = (y * self.w + x) * 3
        px = self.px
        for k in range(3):
            px[i + k] = int(px[i + k] + (col[k] - px[i + k]) * a + 0.5)

    def line(self, x0, y0, x1, y1, col):
        steep = abs(y1 - y0) > abs(x1 - x0)
        if steep:
            x0, y0, x1, y1 = y0, x0, y1, x1
        if x0 > x1:
            x0, x1, y0, y1 = x1, x0, y1, y0
        dx, dy = x1 - x0, y1 - y0
        grad = dy / dx if dx else 1.0
        plot = (lambda x, y, a: self.blend(y, x, col, a)) if steep else (lambda x, y, a: self.blend(x, y, col, a))
        x = int(math.floor(x0 + 0.5))
        x_end = int(math.floor(x1 + 0.5))
        y = y0 + grad * (x - x0)
        while x <= x_end:
            fy = math.floor(y)
            frac = y - fy
            plot(x, int(fy), 1.0 - frac)
            plot(x, int(fy) + 1, frac)
            y += grad
            x += 1

    def rows(self):
        stride = self.w * 3
        return [bytes(self.px[y * stride:(y + 1) * stride]) for y in range(self.h)]


def draw_lines(path, positions, tris, tri_colors, right, up, frame, size_px, canvas=None):
    min_u, min_v, span = frame
    s = (size_px - 2 * MARGIN_PX) / span if span > 0 else 1.0
    proj = [_project(p, right, up) for p in positions]
    us = [q[0] for q in proj]
    vs = [q[1] for q in proj]
    w = int(math.ceil((max(us) - min_u) * s)) + 2 * MARGIN_PX if proj else size_px
    h = int(math.ceil((max(vs) - min_v) * s)) + 2 * MARGIN_PX if proj else size_px
    w, h = max(w, 2 * MARGIN_PX + 1), max(h, 2 * MARGIN_PX + 1)
    if canvas:
        w, h = canvas
    q = span * 1e-5 if span > 0 else 1e-6
    key = [(round(p[0] / q), round(p[1] / q), round(p[2] / q)) for p in positions]
    edges = {}
    for t, (rgb, prio) in zip(tris, tri_colors):
        for a, b in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
            ka, kb = key[a], key[b]
            if ka == kb:
                continue
            e = (ka, kb) if ka < kb else (kb, ka)
            cur = edges.get(e)
            if cur is None or prio < cur[2]:
                edges[e] = (a, b, prio, rgb)
    canvas = _Canvas(w, h)
    ordered = sorted(edges.values(), key=lambda e: -e[2])
    for a, b, _prio, col in ordered:
        pa, pb = proj[a], proj[b]
        x0 = MARGIN_PX + (pa[0] - min_u) * s
        y0 = h - 1 - MARGIN_PX - (pa[1] - min_v) * s
        x1 = MARGIN_PX + (pb[0] - min_u) * s
        y1 = h - 1 - MARGIN_PX - (pb[1] - min_v) * s
        canvas.line(x0, y0, x1, y1, col)
    _ovl.write_png(path, w, h, canvas.rows())
    return {"png": path, "width": w, "height": h, "edges": len(edges)}


def _summary(per_tri, aspects, thin_aspect):
    counts = {c: 0 for c in CLASSES}
    area = {c: 0.0 for c in CLASSES}
    reasons = {}
    widths = []
    for rows in per_tri:
        for cls, a, w, reason in rows:
            counts[cls] += 1
            if cls != "not_drawn":
                area[cls] += a
                widths.append(w)
            elif reason:
                reasons[reason] = reasons.get(reason, 0) + 1
    drawn = sum(counts[c] for c in CLASSES if c != "not_drawn")
    drawn_area = sum(area[c] for c in CLASSES if c != "not_drawn")
    thin = counts["long_thin_mesh"] + counts["long_thin_view"]
    thin_area = area["long_thin_mesh"] + area["long_thin_view"]
    finite = sorted(a for a in aspects if a is not None)
    widths.sort()
    return {
        "counts": counts,
        "not_drawn_reasons": reasons,
        "drawn": drawn,
        "share_of_drawn": {
            "micro": _r(counts["micro"] / drawn, 3) if drawn else None,
            "long_thin": _r(thin / drawn, 3) if drawn else None,
            "long_thin_mesh": _r(counts["long_thin_mesh"] / drawn, 3) if drawn else None,
            "long_thin_view": _r(counts["long_thin_view"] / drawn, 3) if drawn else None,
        },
        "area_px": {c: _r(area[c], 1) for c in CLASSES if c != "not_drawn"},
        "area_share": {
            "micro": _r(area["micro"] / drawn_area, 3) if drawn_area else None,
            "long_thin": _r(thin_area / drawn_area, 3) if drawn_area else None,
        },
        "width_px_p50": _r(_pct(widths, 0.5)),
        "width_px_p10": _r(_pct(widths, 0.1)),
        "model_aspect": {
            "p50": _r(_pct(finite, 0.5)), "p90": _r(_pct(finite, 0.9)),
            "share_ge_thin_aspect": _r(sum(1 for a in finite if a >= thin_aspect) / len(finite), 3) if finite else None,
            "share_gt_20": _r(sum(1 for a in finite if a > 20) / len(finite), 3) if finite else None,
            "degenerate": sum(1 for a in aspects if a is None),
        },
    }


def _merge_counts(items):
    out = {"counts": {c: 0 for c in CLASSES}, "area_px": {c: 0.0 for c in CLASSES if c != "not_drawn"}}
    for s in items:
        for c in CLASSES:
            out["counts"][c] += s["counts"][c]
            if c != "not_drawn":
                out["area_px"][c] += s["area_px"][c] or 0.0
    drawn = sum(out["counts"][c] for c in CLASSES if c != "not_drawn")
    drawn_area = sum(out["area_px"].values())
    thin = out["counts"]["long_thin_mesh"] + out["counts"]["long_thin_view"]
    out["drawn"] = drawn
    out["share_of_drawn"] = {
        "micro": _r(out["counts"]["micro"] / drawn, 3) if drawn else None,
        "long_thin": _r(thin / drawn, 3) if drawn else None,
        "long_thin_mesh": _r(out["counts"]["long_thin_mesh"] / drawn, 3) if drawn else None,
        "long_thin_view": _r(out["counts"]["long_thin_view"] / drawn, 3) if drawn else None,
    }
    out["area_share"] = {
        "micro": _r(out["area_px"]["micro"] / drawn_area, 3) if drawn_area else None,
        "long_thin": _r((out["area_px"]["long_thin_mesh"] + out["area_px"]["long_thin_view"]) / drawn_area, 3)
        if drawn_area else None,
    }
    out["area_px"] = {c: _r(v, 1) for c, v in out["area_px"].items()}
    return out


def _tri_color_class(rows, aspect, thin_aspect, wanted):
    drawn = [r[0] for r in rows if r[0] != "not_drawn"]
    if drawn:
        majority = max(set(drawn), key=drawn.count)
    else:
        majority = "not_drawn"
    tags = {majority}
    if majority.startswith("long_thin"):
        tags.add("long_thin")
    if aspect is None or aspect >= thin_aspect:
        tags.add("model_thin")
    for prio, k in enumerate(wanted):
        if k in tags:
            return k, prio
    return None


def triangle_shapes(controller, meshes=None, event_ids=None, pass_filter=DEFAULT_PASS_FILTER,
                    micro_area_px=DEFAULT_MICRO_AREA_PX, thin_width_px=DEFAULT_THIN_WIDTH_PX,
                    thin_aspect=DEFAULT_THIN_ASPECT, draw_wireframe=False, view="auto",
                    size_px=DEFAULT_SIZE_PX, line_color=DEFAULT_LINE_COLOR, class_colors=None,
                    out_dir=None, tag=None, capture_info=None, progress=None, write_json=True):
    t_start = time.time()
    meshes, event_ids = _p.selection(meshes, event_ids)
    if view not in VIEWS:
        raise ValueError("view must be one of %s" % ", ".join(VIEWS))
    if not out_dir:
        raise ValueError("out_dir is required")
    line_rgb = parse_color(line_color)
    class_colors = class_colors or {}
    if isinstance(class_colors, str):
        class_colors = json.loads(class_colors)
    bad = [k for k in class_colors if k not in COLOR_KEYS]
    if bad:
        raise ValueError("class_colors keys must be among %s; got %s" % (", ".join(COLOR_KEYS), ", ".join(bad)))
    wanted = list(class_colors.keys())
    wanted_rgb = {k: parse_color(v) for k, v in class_colors.items()}
    os.makedirs(out_dir, exist_ok=True)

    all_rows, names = _walk.walk(controller)
    if meshes:
        groups, unmatched, _pass_rows = _walk.select_meshes(all_rows, meshes, pass_filter)
    else:
        groups, unmatched = _walk.select_event_ids(all_rows, names, event_ids), []

    prefix = (re.sub(r"[^A-Za-z0-9_.-]+", "_", tag) + "_") if tag else ""
    total = sum(len(g["rows"]) for g in groups)
    done = 0
    out_groups = []
    skipped = []
    for g in groups:
        draws = []
        geoms = {}
        for row in g["rows"]:
            if progress:
                progress(done, total)
            done += 1
            eid = row["event_id"]
            action = row["action"]
            try:
                controller.SetFrameEvent(eid, True)
                pipe = controller.GetPipelineState()
                if pipe.GetShader(rd.ShaderStage.Vertex) == rd.ResourceId.Null():
                    raise ReplayStateLost("no vertex shader at draw %d: the replay lost its state" % eid)
                cache = _BufferCache(controller)
                positions, tris, info = _vs_in(controller, cache, action, pipe)
                raster = _raster_state(controller, pipe)
                aspects = [model_shape(*(positions[i] for i in t))[2] for t in tris]
                n_inst = max(1, int(action.numInstances))
                per_tri = [[] for _ in tris]
                for inst in range(n_inst):
                    clips = _vs_out(controller, cache, inst, len(tris))
                    for k, clip in enumerate(clips):
                        reason, area, _length, width = screen_shape(clip, raster)
                        cls = classify(reason, area, width, aspects[k], micro_area_px, thin_width_px, thin_aspect)
                        per_tri[k].append((cls, area, width, reason))
            except (ReplayStateLost, PostVSEmpty):
                raise
            except Exception as exc:
                skipped.append({"event_id": eid, "label": row["label"], "reason": "%s: %s" % (type(exc).__name__, exc)})
                continue
            summary = _summary(per_tri, aspects, thin_aspect)
            key = info["geometry_key"]
            entry = geoms.setdefault(key, {"positions": positions, "tris": tris, "aspects": aspects,
                                           "per_tri": [[] for _ in tris], "event_ids": []})
            for k, rows in enumerate(per_tri):
                entry["per_tri"][k].extend(rows)
            entry["event_ids"].append(eid)
            draws.append({
                "event_id": eid,
                "label": row["label"],
                "mesh": row["mesh_or_label"],
                "material": row["material"],
                "pass_name": row["pass_name"],
                "triangles": len(tris),
                "instances": n_inst,
                "cull": raster["cull"],
                "viewport": [round(v, 1) for v in raster["viewport"]],
                "vs_in": {k: v for k, v in info.items() if k != "geometry_key"},
                "geometry": key,
                "summary": summary,
            })

        pictures = []
        geometry_files = []
        if geoms:
            slug = _spot._slug([str(g["requested"])]) if meshes else "eid%d" % g["requested"]
            for gi, (key, e) in enumerate(geoms.items()):
                eids = e["event_ids"]
                gpath = os.path.abspath(os.path.join(out_dir, "%sshapes_%s_eid%d.geom.json" % (prefix, slug, eids[0])))
                with open(gpath, "w", encoding="utf-8") as fh:
                    json.dump({
                        "schema": SCHEMA + ".geometry",
                        "event_ids": eids,
                        "positions": [[_r(c, 5) for c in p] for p in e["positions"]],
                        "triangles": e["tris"],
                        "model_aspect": [_r(a, 2) for a in e["aspects"]],
                        "classes": CLASSES,
                        "screen_class": [[CLASSES.index(r[0]) for r in rows] for rows in e["per_tri"]],
                        "screen_width_px": [[_r(r[2], 2) for r in rows] for rows in e["per_tri"]],
                        "screen_area_px": [[_r(r[1], 1) for r in rows] for rows in e["per_tri"]],
                    }, fh, separators=(",", ":"))
                geometry_files.append(gpath)
            if draw_wireframe:
                meshes_for_view = [(e["positions"], e["tris"]) for e in geoms.values()]
                right, up, look = view_basis(view, meshes_for_view)
                us, vs = [], []
                for positions, _tris in meshes_for_view:
                    for p in positions:
                        u, v = _project(p, right, up)
                        us.append(u)
                        vs.append(v)
                frame = (min(us), min(vs), max(max(us) - min(us), max(vs) - min(vs)))
                for key, e in geoms.items():
                    colors = []
                    for rows, aspect in zip(e["per_tri"], e["aspects"]):
                        hit = _tri_color_class(rows, aspect, thin_aspect, wanted) if wanted else None
                        colors.append((wanted_rgb[hit[0]], hit[1]) if hit else None)
                    eids = e["event_ids"]
                    ppath = os.path.abspath(os.path.join(out_dir, "%swire_%s_eid%d.png" % (prefix, slug, eids[0])))
                    tri_colors = [c if c is not None else (line_rgb, 1 << 30) for c in colors]
                    pic = draw_lines(ppath, e["positions"], e["tris"], tri_colors, right, up, frame, size_px)
                    pic["event_ids"] = eids
                    pic["triangles"] = len(e["tris"])
                    pictures.append(pic)
                pictures_view = {"view": view, "right": [_r(c, 3) for c in right], "up": [_r(c, 3) for c in up],
                                 "look": [_r(c, 3) for c in look]}
            else:
                pictures_view = None
        else:
            pictures_view = None
        out_groups.append({
            "requested": g["requested"],
            "info": g["info"],
            "draws": len(draws),
            "summary": _merge_counts([d["summary"] for d in draws]) if draws else None,
            "per_draw": draws,
            "geometry_files": geometry_files,
            "wireframes": pictures,
            "wireframe_view": pictures_view,
        })

    doc = {
        "schema": SCHEMA,
        "capture": capture_info or {},
        "request": {
            "meshes": meshes, "event_ids": event_ids, "pass_filter": pass_filter,
            "micro_area_px": micro_area_px, "thin_width_px": thin_width_px, "thin_aspect": thin_aspect,
            "draw_wireframe": draw_wireframe, "view": view, "size_px": size_px,
            "line_color": line_color, "class_colors": class_colors,
        },
        "definitions": {
            "model_aspect": "longest edge / its altitude in model space (1.15 = equilateral)",
            "width_px": "2 * screen area / longest screen edge: how many pixels wide the triangle is",
            "micro": "drawn, area_px < micro_area_px",
            "long_thin_mesh": "drawn, not micro, width_px < thin_width_px, model_aspect >= thin_aspect",
            "long_thin_view": "drawn, not micro, width_px < thin_width_px, model_aspect < thin_aspect",
            "not_drawn": "near-clipped, off the viewport, culled, or zero area on screen",
            "counts": "triangle x instance",
        },
        "groups": out_groups,
        "unmatched": unmatched,
        "skipped": skipped,
        "notes": [NOTE_GEOMETRIC, NOTE_AREA],
        "seconds": round(time.time() - t_start, 1),
    }
    if write_json:
        _write_doc(doc, out_dir, tag, meshes, event_ids)
    return doc


def _write_doc(doc, out_dir, tag, meshes, event_ids):
    prefix = (re.sub(r"[^A-Za-z0-9_.-]+", "_", tag) + "_") if tag else ""
    slug = _spot._slug([str(x) for x in (meshes or ["eid%d" % e for e in event_ids])])
    jpath = os.path.abspath(os.path.join(out_dir, "%sshapes_%s.json" % (prefix, slug)))
    doc["json"] = jpath
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, ensure_ascii=False)


def triangle_shapes_batched(with_fresh_controller, meshes=None, event_ids=None, out_dir=None, tag=None,
                            progress=None, max_draws_per_open=MAX_DRAWS_PER_OPEN, **kwargs):
    meshes, event_ids = _p.selection(meshes, event_ids)
    if meshes:
        units = [{"meshes": [m]} for m in meshes]
    else:
        units = [{"event_ids": event_ids[i:i + max_draws_per_open]}
                 for i in range(0, len(event_ids), max_draws_per_open)]
    t_start = time.time()
    pending = list(range(len(units)))
    docs = {}
    lost = {}
    sessions = [0]

    def session(controller):
        sessions[0] += 1
        used = 0
        while pending:
            i = pending[0]
            try:
                doc = triangle_shapes(controller, out_dir=out_dir, tag=tag, progress=progress,
                                      write_json=False, **dict(kwargs, **units[i]))
            except ReplayStateLost as exc:
                lost[i] = lost.get(i, 0) + 1
                if lost[i] > 1 or used == 0:
                    raise ReplayStateLost("%s (in a fresh session too: %s)" % (exc, units[i]))
                return
            except _walk.NoMatchingDraws as exc:
                doc = {"groups": [], "unmatched": units[i].get("meshes", []), "skipped": [],
                       "error": str(exc)}
            docs[i] = doc
            pending.pop(0)
            used += sum(g["draws"] for g in doc["groups"]) + len(doc["skipped"])
            if used >= max_draws_per_open:
                return

    while pending:
        with_fresh_controller(session)

    ordered = [docs[i] for i in range(len(units))]
    first = next((d for d in ordered if "schema" in d), {})
    merged = {
        "schema": SCHEMA,
        "capture": first.get("capture", {}),
        "request": dict(first.get("request", {}), meshes=meshes, event_ids=event_ids),
        "definitions": first.get("definitions", {}),
        "groups": [g for d in ordered for g in d["groups"]],
        "unmatched": [n for d in ordered for n in d["unmatched"]],
        "skipped": [x for d in ordered for x in d["skipped"]],
        "unmatched_hints": [d["error"] for d in ordered if d.get("error")],
        "notes": first.get("notes", [NOTE_GEOMETRIC, NOTE_AREA]),
        "replay_sessions": sessions[0],
        "seconds": round(time.time() - t_start, 1),
    }
    _write_doc(merged, out_dir, tag, meshes, event_ids)
    return merged


class TriangleShapeService:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def get_triangle_shapes(self, meshes=None, event_ids=None, pass_filter=DEFAULT_PASS_FILTER,
                            micro_area_px=DEFAULT_MICRO_AREA_PX, thin_width_px=DEFAULT_THIN_WIDTH_PX,
                            thin_aspect=DEFAULT_THIN_ASPECT, draw_wireframe=False, view="auto",
                            size_px=DEFAULT_SIZE_PX, line_color=DEFAULT_LINE_COLOR, class_colors=None,
                            out_dir=None, tag=None):
        self.ctx.require_capture()
        meshes, event_ids = _p.selection(meshes, event_ids)
        kwargs = {
            "pass_filter": _p.as_str(pass_filter, DEFAULT_PASS_FILTER),
            "micro_area_px": _p.as_float("micro_area_px", micro_area_px, DEFAULT_MICRO_AREA_PX),
            "thin_width_px": _p.as_float("thin_width_px", thin_width_px, DEFAULT_THIN_WIDTH_PX),
            "thin_aspect": _p.as_float("thin_aspect", thin_aspect, DEFAULT_THIN_ASPECT),
            "draw_wireframe": _p.as_bool("draw_wireframe", draw_wireframe),
            "view": _p.as_str(view, "auto"),
            "size_px": _p.as_int("size_px", size_px, DEFAULT_SIZE_PX),
            "line_color": _p.as_str(line_color, DEFAULT_LINE_COLOR),
            "class_colors": class_colors or None,
        }
        return triangle_shapes_batched(
            self.ctx.run_fresh, meshes=meshes, event_ids=event_ids,
            out_dir=_p.as_str(out_dir) or self.ctx.default_out_dir(), tag=_p.as_str(tag),
            capture_info={"capture": self.ctx.GetCaptureFilename()}, **kwargs)
