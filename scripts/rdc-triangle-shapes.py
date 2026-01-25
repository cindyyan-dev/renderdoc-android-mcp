import json
import os
import sys
import time

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))
sys.path.insert(0, os.path.join(_ROOT, "renderdoc_extension", "services"))

import rdmcp_common as common


def job(_controller, params, doc):
    import triangle_shape_service as core
    args = params["args"]
    class_colors = args.get("class_colors") or {}
    if isinstance(class_colors, str):
        class_colors = json.loads(class_colors)
    opens = []

    def with_fresh_controller(fn):
        t_open = time.time()
        server, controller = common.open_remote(rd, params["serial"], params["remote_capture"],
                                                check_seconds=60)
        opens.append(round(time.time() - t_open, 1))
        try:
            fn(controller)
        finally:
            common.close_remote(server, controller)

    doc["result"] = core.triangle_shapes_batched(
        with_fresh_controller,
        meshes=args.get("meshes") or [],
        event_ids=[int(e) for e in (args.get("event_ids") or [])],
        pass_filter=args.get("pass_filter") or "BasePass",
        micro_area_px=float(args.get("micro_area_px", 4)),
        thin_width_px=float(args.get("thin_width_px", 2)),
        thin_aspect=float(args.get("thin_aspect", 10)),
        draw_wireframe=bool(args.get("draw_wireframe")),
        view=args.get("view") or "auto",
        size_px=int(args.get("size_px", 1200)),
        line_color=args.get("line_color") or "#000000",
        class_colors=class_colors,
        out_dir=args["out_dir"],
        tag=args.get("tag") or None,
        capture_info=doc["capture"],
        progress=common.progress_writer(params["status"] + ".progress.txt"),
    )
    doc["open_seconds"] = opens


common.run_replay_job(rd, "renderdoc.triangle_shapes.run.v1", job, open_capture=False)
common.quit_qrenderdoc()
