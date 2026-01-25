import os
import sys

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))
sys.path.insert(0, os.path.join(_ROOT, "renderdoc_extension", "services"))

import rdmcp_common as common


def job(controller, params, doc):
    import overlay_service as core
    args = params["args"]
    doc["result"] = core.render_overlay(
        controller, int(args["event_id"]), args["overlay"],
        scope=args.get("scope") or "draw", scale=args.get("scale") or "fixed",
        out_dir=args["out_dir"], tag=args.get("tag") or None,
        capture_info=doc["capture"],
    )


common.run_replay_job(rd, "renderdoc.render_overlay.run.v1", job)
common.quit_qrenderdoc()
