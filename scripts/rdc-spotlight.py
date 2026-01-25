import os
import sys

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))
sys.path.insert(0, os.path.join(_ROOT, "renderdoc_extension", "services"))

import rdmcp_common as common


def job(controller, params, doc):
    import spotlight_service as core
    args = params["args"]
    outline = args.get("outline_px")
    doc["result"] = core.spotlight(
        controller,
        meshes=args.get("meshes") or [],
        event_ids=[int(e) for e in (args.get("event_ids") or [])],
        pass_filter=args.get("pass_filter") or "BasePass",
        base=args.get("base") or "final",
        dim=float(args.get("dim", 0.25)),
        outline_px=int(outline) if outline not in (None, "") else None,
        out_dir=args["out_dir"],
        tag=args.get("tag") or None,
        capture_info=doc["capture"],
        progress=common.progress_writer(params["status"] + ".progress.txt"),
    )


common.run_replay_job(rd, "renderdoc.spotlight.run.v2", job)
common.quit_qrenderdoc()
