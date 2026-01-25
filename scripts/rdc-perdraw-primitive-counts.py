import os
import sys
import time

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))
sys.path.insert(0, os.path.join(_ROOT, "renderdoc_extension", "services"))

import rdmcp_common as common


def job(controller, params, doc):
    import draw_counts_service as core
    args = params["args"]
    out = params["status"]
    started = time.time()
    doc["result"] = core.measure(
        controller,
        sort_by=args.get("sort_by") or "primitives",
        pass_filter=args.get("pass_filter") or None,
        top_per_pass=int(args.get("top_per_pass") or 0),
        progress=common.progress_writer(os.path.splitext(out)[0] + ".progress.txt"),
        exact_topology=bool(args.get("exact_topology")),
        counters=bool(args.get("counters")),
    )
    doc["walk_seconds"] = round(time.time() - started, 1)
    with open(os.path.splitext(out)[0] + ".md", "w", encoding="utf-8") as fh:
        fh.write(core.markdown_table(doc["result"]) + "\n")


common.run_replay_job(rd, "renderdoc.perdraw_primitive_counts.v1", job)
common.quit_qrenderdoc()
