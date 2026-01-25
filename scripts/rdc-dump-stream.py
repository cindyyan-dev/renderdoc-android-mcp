import json
import os
import sys
import traceback

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import rdmcp_common as common

DETAIL_NAMES = (
    "vkCmdPipelineBarrier",
    "vkCmdPipelineBarrier2",
    "vkCmdCopyBuffer",
    "vkCmdCopyImage",
    "vkCmdCopyBufferToImage",
    "vkCmdCopyImageToBuffer",
    "vkCmdBlitImage",
    "vkCmdBeginRenderPass",
    "vkCmdEndRenderPass",
    "vkCmdClearColorImage",
    "vkCmdClearDepthStencilImage",
    "vkCmdClearAttachments",
    "vkCmdDispatch",
    "vkCmdDispatchIndirect",
    "vkCmdDraw",
    "vkCmdDrawIndexed",
    "vkCmdDrawIndirect",
    "vkCmdDrawIndexedIndirect",
    "vkCmdWaitEvents",
    "vkCmdSetEvent",
    "vkCmdResetQueryPool",
    "vkQueueSubmit",
    "vkBeginCommandBuffer",
    "vkEndCommandBuffer",
    "vkCmdExecuteCommands",
    "vkCmdWriteTimestamp",
    "vkCmdBeginDebugUtilsLabelEXT",
    "vkCmdInsertDebugUtilsLabelEXT",
    "vkCreateRenderPass",
    "vkCreateRenderPass2",
    "vkCreateFramebuffer",
    "vkCreateImageView",
    "vkCreateImage",
    "vkCreateBuffer",
    "vkCreateBufferView",
    "vkCreateSwapchainKHR",
)

_MAX_DEPTH = 5
_MAX_CHILDREN = 24
_SD_FILE = None

def serialize_sdobject(obj, depth=0, max_depth=None, max_children=None):
    max_depth = _MAX_DEPTH if max_depth is None else max_depth
    max_children = _MAX_CHILDREN if max_children is None else max_children
    out = {}
    try:
        out["name"] = obj.name
    except Exception:
        out["name"] = "?"
    try:
        basetype = obj.type.basetype
        out["t"] = str(basetype)
    except Exception:
        basetype = None
    try:
        if basetype == rd.SDBasic.String:
            out["v"] = obj.data.str
            return out
        if basetype in (rd.SDBasic.UnsignedInteger, rd.SDBasic.Boolean):
            out["v"] = obj.data.basic.u
            return out
        if basetype == rd.SDBasic.SignedInteger:
            out["v"] = obj.data.basic.i
            return out
        if basetype == rd.SDBasic.Float:
            out["v"] = obj.data.basic.d
            return out
        if basetype == rd.SDBasic.Enum:
            out["v"] = obj.data.basic.u
            try:
                out["vs"] = obj.data.str
            except Exception:
                pass
            return out
        if basetype == rd.SDBasic.ResourceId:
            out["v"] = str(obj.data.basic.id)
            return out
        if str(basetype).endswith("Buffer"):
            bufidx = obj.data.basic.u
            out["v"] = bufidx
            try:
                if _SD_FILE is not None and bufidx < len(_SD_FILE.buffers):
                    raw = bytes(_SD_FILE.buffers[bufidx])
                    if len(raw) <= 64:
                        out["hex"] = raw.hex()
                    else:
                        out["bytes"] = len(raw)
            except Exception as exc:
                out["hexerr"] = repr(exc)[:120]
            return out
        if basetype == rd.SDBasic.Null:
            out["v"] = None
            return out
    except Exception:
        pass
    kids = []
    try:
        n = obj.NumChildren()
    except Exception:
        n = 0
    if n == 0:
        try:
            s = obj.data.str
            if s:
                out["v"] = s
                return out
        except Exception:
            pass
        try:
            out["v"] = obj.data.basic.u
            return out
        except Exception:
            pass
    if depth < max_depth and n > 0:
        for i in range(min(n, max_children)):
            try:
                kids.append(serialize_sdobject(obj.GetChild(i), depth + 1, max_depth, max_children))
            except Exception as exc:
                kids.append({"err": repr(exc)})
        if n > max_children:
            kids.append({"truncated": n - max_children})
    if kids:
        out["c"] = kids
    return out


def main():
    global DETAIL_NAMES, _MAX_DEPTH, _MAX_CHILDREN, _SD_FILE
    try:
        params = common.load_params()
    except common.ParamsError as exc:
        common.report_params_error(exc)
        common.quit_qrenderdoc(200)
        return
    args = params["args"]
    rdc_in = args.get("capture", "")
    extra = args.get("detail_extra") or []
    if isinstance(extra, str):
        extra = extra.split(",")
    DETAIL_NAMES = DETAIL_NAMES + tuple(s.strip() for s in extra if s.strip())
    _MAX_DEPTH = int(args.get("max_depth", 5))
    _MAX_CHILDREN = int(args.get("max_children", 24))

    result = {"rdc": rdc_in, "ok": False, "chunks": []}
    cap = None
    try:
        if not rdc_in or not os.path.exists(rdc_in):
            raise RuntimeError("args.capture missing or not found: %r" % rdc_in)
        cap = rd.OpenCaptureFile()
        res = cap.OpenFile(rdc_in, "", None)
        ok = None
        try:
            ok = res.OK() if callable(getattr(res, "OK", None)) else None
        except Exception:
            ok = None
        if ok is None:
            try:
                ok = (res == rd.ResultCode.Succeeded)
            except Exception:
                ok = False
        if not ok:
            raise RuntimeError("OpenFile failed: %s" % repr(res))
        sd = cap.GetStructuredData()
        _SD_FILE = sd
        chunks = sd.chunks
        result["num_chunks"] = len(chunks)
        for idx, ch in enumerate(chunks):
            name = ch.name
            entry = {"i": idx, "n": name}
            if any(name.startswith(dn) for dn in DETAIL_NAMES):
                entry["p"] = serialize_sdobject(ch)
            result["chunks"].append(entry)
        result["ok"] = True
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        try:
            if cap is not None:
                cap.Shutdown()
        except Exception:
            pass
    with open(params["status"], "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    common.quit_qrenderdoc(200)


main()
