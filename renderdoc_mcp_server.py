#!/usr/bin/env python3
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server


def _candidate_tool_roots() -> list[Path]:
    candidates: list[Path] = []
    env_root = os.environ.get("RENDERDOC_MCP_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root))
    candidates.append(Path(__file__).resolve().parent)
    return candidates


def _resolve_tool_root() -> Path:
    for candidate in _candidate_tool_roots():
        if (candidate / "mcp_server" / "bridge" / "client.py").exists():
            return candidate

    searched = "\n".join(f"- {path}" for path in _candidate_tool_roots())
    sys.exit(
        "[renderdoc-mcp] Repo root not found. Set RENDERDOC_MCP_ROOT to the "
        f"renderdoc-android-mcp checkout.\nSearched:\n{searched}"
    )


_TOOL_ROOT = _resolve_tool_root()
sys.path.insert(0, str(_TOOL_ROOT))

from mcp_server.bridge.client import RenderDocBridge, RenderDocBridgeError


def _response(payload: dict) -> list[types.TextContent]:
    return [
        types.TextContent(
            type="text",
            text=json.dumps(payload, ensure_ascii=False, indent=2),
        )
    ]


def _tool(name: str, description: str, properties: dict, required: list[str]) -> types.Tool:
    return types.Tool(
        name=name,
        description=description,
        inputSchema={
            "type": "object",
            "properties": properties,
            "required": required,
        },
    )


server = Server("renderdoc-frame", version="1.1.0")


def _tool_defs() -> list[types.Tool]:
    action_filter_props = {
        "include_children": {
            "type": "boolean",
            "default": True,
            "description": "Include child actions in the hierarchy.",
        },
        "marker_filter": {
            "type": "string",
            "description": "Only include actions under markers containing this string.",
        },
        "exclude_markers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Exclude actions under markers containing these strings.",
        },
        "event_id_min": {
            "type": "integer",
            "description": "Only include actions with event_id >= this value.",
        },
        "event_id_max": {
            "type": "integer",
            "description": "Only include actions with event_id <= this value.",
        },
    }
    return [
        _tool(
            "renderdoc_get_capture_status",
            "Check whether RenderDoc currently has a capture loaded and report the API type.",
            {},
            [],
        ),
        _tool(
            "renderdoc_list_captures",
            "List .rdc captures from a directory on disk.",
            {
                "directory": {
                    "type": "string",
                    "description": "Absolute directory path containing .rdc files.",
                }
            },
            ["directory"],
        ),
        _tool(
            "renderdoc_open_capture",
            "Open a specific .rdc capture in RenderDoc (Android remote replay by default).",
            {
                "capture_path": {
                    "type": "string",
                    "description": "Absolute path to a .rdc file.",
                },
                "replay_mode": {
                    "type": "string",
                    "enum": ["android_remote", "local"],
                    "description": "Defaults to android_remote; pass local only for desktop captures.",
                },
                "serial": {
                    "type": "string",
                    "description": "adb serial of the replay device. Pass it whenever more than one phone is connected.",
                },
                "remote_capture_path": {
                    "type": "string",
                    "description": "Device-side .rdc path; inferred from the package-prefixed filename if omitted.",
                },
            },
            ["capture_path"],
        ),
        _tool(
            "renderdoc_get_perdraw_primitive_counts",
            (
                "List every draw of the frame with its primitive and vertex counts, grouped by UE "
                "pass (the geometry columns of UE's GPU profile table), to check whether a change "
                "lowered the draw / triangle count of a pass or mesh. Per draw: EID, UE pass "
                "(marker path), Vulkan render pass, material and mesh parsed from the UE draw "
                "marker, instances (the count RenderDoc read back; indirect draws use its read-back "
                "arguments), primitives and vertices (indices x instances) from the draw arguments. "
                "A draw whose read-back instance count is 0 counts 0 primitives and 0 vertices, so "
                "pass totals exclude empty indirect draws. Passes are ordered by their total, draws "
                "inside a pass by their own value. Reads only the action list (no overlay, no "
                "replay): one remote open, ~30 s per frame. Use it to confirm a change took effect "
                "and for LOD changes (pixels stay, so the per-draw triangle drop is the answer). "
                "Triangle lists are assumed unless "
                "exact_topology is set. With counters=true, one FetchCounters adds per draw "
                "ps_invocations (fragment-shader invocations, helper lanes included), "
                "samples_passed (samples that passed depth/stencil, equal to the Depth Test "
                "overlay's green count) and ia_primitives (input-assembler primitives; on tiling "
                "GPUs such as Adreno this is inflated by the binning pass, about 1.38x, so it is a "
                "cross-check, not a triangle count); about 1.5 s per frame on the phone."
            ),
            {
                "sort_by": {
                    "type": "string",
                    "enum": ["primitives", "vertices", "event_id"],
                    "default": "primitives",
                    "description": "Sort key; event_id keeps frame order.",
                },
                "pass_filter": {
                    "type": "string",
                    "description": "Case-insensitive substring of the UE pass path; omit for the whole frame.",
                },
                "top_per_pass": {
                    "type": "integer",
                    "default": 0,
                    "description": "Draws listed per pass (0 = all); totals count every draw.",
                },
                "event_id_min": {"type": "integer", "description": "Optional lower event bound."},
                "event_id_max": {"type": "integer", "description": "Optional upper event bound."},
                "include_markdown": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also return a markdown table under 'markdown'.",
                },
                "exact_topology": {
                    "type": "boolean",
                    "default": False,
                    "description": "Replay each draw for its real topology (~0.4 s/draw) instead of assuming triangle lists.",
                },
                "counters": {
                    "type": "boolean",
                    "default": False,
                    "description": "Fetch ps_invocations, samples_passed and ia_primitives per draw with one FetchCounters (null where the device has no such counter); ~1.5 s per frame.",
                },
            },
            [],
        ),
        _tool(
            "renderdoc_render_overlay",
            (
                "Render one RenderDoc debug overlay for one draw on the replay device, save it as a "
                "PNG with a numeric legend, and return a pixel histogram, so a before/after pair can "
                "be drawn on the same colour scale. Overlays: highlight (Highlight Drawcall: every "
                "pixel the draw rasterizes with depth and stencil testing OFF, magenta on dark grey); "
                "depth_test (Depth Test: green = passed the depth test against the depth buffer at "
                "that draw, red = failed, on white); triangle_size (per lit pixel the "
                "screen-space area in pixels of the triangle drawn there, on a log2 colour ramp "
                "red -> yellow -> green -> cyan -> blue from lo to hi px^2, unlit pixels dark grey); "
                "quad_overdraw (per lit pixel the number of 2x2 quads shaded there: 0 dark grey, "
                "1 green, 2 yellow, 3 orange, 4 red, 5+ purple). scope=draw|pass applies to "
                "triangle_size and quad_overdraw (TriangleSizeDraw/Pass, QuadOverdrawDraw/Pass). "
                "scale (triangle_size only): fixed (default: lo=0.25, hi=256 px^2, because triangle "
                "area has absolute meaning - Qualcomm asks for at least 4 px per triangle, Arm for "
                "8x8 - so two frames must share one scale to be compared; the anchors 4 and 64 px^2 "
                "fall near yellow-green and cyan), auto (2nd..98th percentile of the lit "
                "pixels), 'lo,hi', or the path of a previous output JSON whose scale is reused. "
                "Histogram buckets are fixed and never move with the scale: <0.5, 0.5-1, 1-2, 2-4, "
                "4-8, 8-16, 16-64, 64-256, >=256 px^2 with pixel counts and shares, plus median, "
                "p10, p90, share below 4 and below 16; quad_overdraw gives pixel counts per quad "
                "value; highlight / depth_test give footprint / passed / failed counts. Output: the "
                "PNG (an 18-row legend strip under triangle_size images) and a JSON next to it with "
                "event_id, overlay, scope, target, png, scale (mode, lo, hi, anchors), histogram, "
                "seconds and notes; out_dir defaults to an 'overlays' folder next to the capture "
                "file. Cost: a single draw under a second, pass-scoped about a minute on the phone. "
                "Known limits (also in the JSON notes): pass-scoped Triangle Size excludes the "
                "selected draw itself; pass-scoped Quad Overdraw leaves zeros on partially covered "
                "2x2 quads (silhouettes, thin leaves, dithered materials), so its sum is below the "
                "hardware fragment count; the histogram is pixel-weighted, so a triangle that covers "
                "no pixel centre never appears; overlays run RenderDoc's own pixel shader, so masked "
                "materials count their whole card."
            ),
            {
                "event_id": {
                    "type": "integer",
                    "description": "Event ID of the draw to overlay.",
                },
                "overlay": {
                    "type": "string",
                    "enum": ["highlight", "depth_test", "triangle_size", "quad_overdraw"],
                    "description": "Which overlay to render.",
                },
                "scope": {
                    "type": "string",
                    "enum": ["draw", "pass"],
                    "default": "draw",
                    "description": "Only for triangle_size / quad_overdraw: this draw alone, or every draw of its render pass up to it (pass excludes the selected draw for triangle_size).",
                },
                "scale": {
                    "type": "string",
                    "default": "fixed",
                    "description": "triangle_size colour scale: fixed (0.25..256 px^2), auto (p2..p98 of lit pixels), 'lo,hi', or the path of a previous output JSON to reuse its scale.",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Folder for the PNG and JSON; default an 'overlays' folder next to the capture file (created if missing).",
                },
                "tag": {
                    "type": "string",
                    "description": "Optional prefix for the file names, e.g. before / after.",
                },
            },
            ["event_id", "overlay"],
        ),
        _tool(
            "renderdoc_spotlight",
            (
                "Show which pixels some draws finally own in the frame, and save the frame with "
                "every other pixel dimmed to grey (soft, bilinearly upscaled edge; optional "
                "outline colour per mesh / id in request order). Select by exactly one of: meshes "
                "(UE draw markers '<material> <mesh> (N instances)'; exact match on the mesh part, "
                "case-insensitive, substring only when nothing matches exactly; draws in one pass, "
                "default BasePass) or event_ids (any draws in any pass, one group each; all must "
                "land on one screen - a depth-only prepass or velocity draw lands on scene colour "
                "through its depth buffer; non-draws, shadow-map draws and ids on different "
                "screens are refused with the reason). Mask per "
                "draw = passed the Depth Test overlay at the draw AND the depth buffer right after "
                "the draw still equals the depth at the end of the pass (by event id: the draw's "
                "Vulkan render pass) (a later draw that covers "
                "the pixel writes a nearer depth; with a depth prepass the base pass writes no "
                "depth and every EQUAL-passed pixel stays). base=final (default): the swapchain "
                "image the frame last draws to, a pre-rotated portrait swapchain turned 90 degrees "
                "whichever way matches the pass image; base=pass: the pass's own colour target "
                "(pre-tonemap, darker). Output: <tag_>spotlight_<mesh[+N] | eid<N>[+N]>_<base>.png, "
                "an *_unmasked.png of the same base, and a JSON with per_group (by mesh: matched "
                "mesh names, draws in other passes; by id: mesh, material, pass) draws, depth-pass "
                "px, visible px, screen %; per draw event_id, material, depth_pass_px, visible_px, "
                "covered_later_px; unmatched names (all unmatched = error listing the closest mesh "
                "names). Cost: about 0.75 s per draw on the phone. Limits (also in notes): the "
                "depth-test mask runs RenderDoc's own pixel shader, so masked materials count their "
                "whole card; a pixel under later translucency stays the draw's; with base=final, "
                "post-processing and UI are in the picture but not in the mask."
            ),
            {
                "meshes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Mesh names, e.g. [\"SM_Rock\"] or a group. Not with event_ids.",
                },
                "event_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Draw event ids, one or a group. Not with meshes.",
                },
                "pass_filter": {
                    "type": "string",
                    "default": "BasePass",
                    "description": "With meshes only: draws under a marker containing this text (case-insensitive).",
                },
                "base": {
                    "type": "string",
                    "enum": ["final", "pass"],
                    "default": "final",
                    "description": "Picture under the mask: final swapchain image, or the pass's colour target.",
                },
                "dim": {
                    "type": "number",
                    "default": 0.25,
                    "description": "Brightness 0..1 of the greyed-out pixels.",
                },
                "outline_px": {
                    "type": "integer",
                    "description": "Outline width, one colour per mesh; default none.",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Folder for the PNGs and JSON; default an 'overlays' folder next to the capture file.",
                },
                "tag": {
                    "type": "string",
                    "description": "Optional prefix for the file names, e.g. before / after.",
                },
            },
            [],
        ),
        _tool(
            "renderdoc_get_triangle_shapes",
            "Measure every triangle of some draws in model space (VS In) and on screen (VS Out), classify it, and optionally draw the mesh as a clean model-space line drawing. Use it to check whether a draw's extra fragment-shader work (quad overshading) comes from long thin or tiny triangles, and whether the thinness is in the mesh or comes from the view angle. Select by exactly one of meshes (UE draw markers '<material> <mesh> (N instances)', exact match on the mesh part, case-insensitive, substring only when nothing matches exactly; draws in pass_filter, default BasePass) or event_ids (any draws). Per triangle: model_aspect = longest edge / its altitude in model space (1.15 = equilateral); per instance on screen: area_px, width_px = 2 x area / longest edge (pixels wide). Class per triangle x instance: not_drawn (near-clipped, off the viewport, culled by the pipeline's cull mode, zero area), micro (area_px < micro_area_px), long_thin_mesh / long_thin_view (width_px < thin_width_px; mesh when model_aspect >= thin_aspect, else the view made it thin), normal. Geometric only: depth, overdraw and the material are not considered. Output: <tag_>shapes_<mesh[+N] | eidN[+N]>.json with per group and per draw counts, shares of drawn triangles, area per class, model-aspect p50 / p90 / share >= thin_aspect and > 20, the VS In position input used; one *.geom.json per distinct geometry (positions, triangles, per-instance classes, widths, areas) for offline drawings; with draw_wireframe, <tag_>wire_<group>_eid<N>.png per distinct geometry: every edge as a 1 px line on white, seam duplicates merged, one view and scale per group (auto = looking along the mesh's thinnest axis, so flat parts are face on). Plain lines in line_color; class_colors colours the edges of triangles of the named classes (a triangle's colour class = its most common class over the instances that draw it). Cost: one post-VS readback per instance.",
            {
                "meshes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Mesh names, e.g. [\"SM_Rock\"]. Not with event_ids.",
                },
                "event_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "Draw event ids. Not with meshes.",
                },
                "pass_filter": {
                    "type": "string",
                    "default": "BasePass",
                    "description": "With meshes only: draws under a marker containing this text (case-insensitive).",
                },
                "micro_area_px": {
                    "type": "number",
                    "default": 4,
                    "description": "A drawn triangle smaller than this many pixels on screen is micro.",
                },
                "thin_width_px": {
                    "type": "number",
                    "default": 2,
                    "description": "A drawn, non-micro triangle narrower than this many pixels is long thin.",
                },
                "thin_aspect": {
                    "type": "number",
                    "default": 10,
                    "description": "Model aspect from which a long thin triangle counts as thin in the mesh (else the view made it thin).",
                },
                "draw_wireframe": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also write a model-space line drawing (PNG) per distinct geometry.",
                },
                "view": {
                    "type": "string",
                    "enum": ["auto", "+x", "-x", "+y", "-y", "+z", "-z"],
                    "default": "auto",
                    "description": "Drawing view: auto (along the mesh's thinnest axis) or looking from an axis towards the origin.",
                },
                "size_px": {
                    "type": "integer",
                    "default": 1200,
                    "description": "Longest side of the group's drawing area in pixels.",
                },
                "line_color": {
                    "type": "string",
                    "default": "#000000",
                    "description": "Colour of plain lines, #rrggbb.",
                },
                "class_colors": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Optional {class: #rrggbb}; classes: normal, micro, long_thin_mesh, long_thin_view, not_drawn, long_thin (both long_thin_*), model_thin (model_aspect >= thin_aspect). Earlier keys win on shared edges. Default: plain lines.",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Folder for the JSON and PNGs; default an 'overlays' folder next to the capture file.",
                },
                "tag": {
                    "type": "string",
                    "description": "Optional prefix for the file names.",
                },
            },
            [],
        ),
        _tool(
            "renderdoc_get_frame_summary",
            "Return frame-wide statistics, marker overview, and resource counts.",
            {},
            [],
        ),
        _tool(
            "renderdoc_get_draw_calls",
            "Return the action tree for the current capture with optional filters.",
            {
                **action_filter_props,
                "only_actions": {
                    "type": "boolean",
                    "default": False,
                    "description": "Exclude marker actions and return only executable actions.",
                },
                "flags_filter": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only include actions with these flag names, for example Drawcall or Dispatch.",
                },
            },
            [],
        ),
        _tool(
            "renderdoc_get_draw_call_details",
            "Return details for a specific draw or action event.",
            {
                "event_id": {
                    "type": "integer",
                    "description": "Event ID to inspect.",
                }
            },
            ["event_id"],
        ),
        _tool(
            "renderdoc_get_pipeline_state",
            "Return pipeline state, shaders, resources, render targets, and IA state for an event.",
            {
                "event_id": {
                    "type": "integer",
                    "description": "Event ID to inspect.",
                }
            },
            ["event_id"],
        ),
        _tool(
            "renderdoc_detect_vulkan_dynamic_rendering",
            "Heuristically detect whether the current Vulkan capture appears to use vkCmdBeginRendering.",
            action_filter_props,
            [],
        ),
    ]


_TOOL_PREFIX = "renderdoc_"
TOOLS = {tool.name: (tool.name[len(_TOOL_PREFIX):], tool) for tool in _tool_defs()}


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [tool for _method, tool in TOOLS.values()]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    entry = TOOLS.get(name)
    if entry is None:
        return _response({"ok": False, "error": f"Unknown tool: {name}"})
    method, tool = entry
    schema = tool.inputSchema
    arguments = arguments or {}
    missing = [key for key in schema.get("required", []) if key not in arguments]
    if missing:
        return _response({"ok": False, "error": f"{name}: missing required argument(s): {', '.join(missing)}"})
    params = {key: value for key, value in arguments.items() if key in schema["properties"]}
    try:
        return _response(RenderDocBridge().call(method, params))
    except RenderDocBridgeError as exc:
        return _response(
            {
                "ok": False,
                "error": str(exc),
                "tool_root": str(_TOOL_ROOT),
                "next_steps": [
                    "Make sure qrenderdoc is running.",
                    "Make sure the RenderDoc MCP Bridge extension is installed "
                    "(scripts/install_extension.py) and enabled in Tools > Manage Extensions.",
                    "Make sure this process can read and write the bridge files in "
                    "%TEMP%\\renderdoc_mcp.",
                    "If the repo is not next to this script, set RENDERDOC_MCP_ROOT.",
                ],
            }
        )
    except Exception as exc:
        return _response(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "tool_root": str(_TOOL_ROOT),
            }
        )


async def _main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(_main())
