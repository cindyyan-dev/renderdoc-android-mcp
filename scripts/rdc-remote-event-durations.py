import os
import subprocess
import sys

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import rdmcp_common as common


def adb_gpuclk(serial):
    try:
        r = subprocess.run(["adb", "-s", serial, "shell", "cat", "/sys/class/kgsl/kgsl-3d0/gpuclk"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
        return r.stdout.strip()
    except Exception as exc:
        return "ERR " + repr(exc)


def action_name(action, structured_file):
    try:
        return action.GetName(structured_file)
    except Exception:
        return str(action.customName or action.eventId)


def flatten(actions, structured_file, depth=0):
    out = []
    for a in actions:
        out.append({
            "event_id": a.eventId,
            "depth": depth,
            "name": action_name(a, structured_file),
            "flags": str(a.flags),
        })
        out.extend(flatten(a.children, structured_file, depth + 1))
    return out


def job(_controller, params, doc):
    serial = params["serial"]
    doc["variant"] = params["args"].get("variant", "")
    doc["gpuclk_before"] = adb_gpuclk(serial)
    server = controller = None
    try:
        server, controller = common.open_remote(rd, serial, params["remote_capture"],
                                                check_seconds=30, poll_seconds=1.0)
        measure(controller, serial, doc)
    finally:
        common.close_remote(server, controller)


def measure(controller, serial, doc):
    structured_file = controller.GetStructuredFile()
    actions = flatten(controller.GetRootActions(), structured_file)
    doc["action_count"] = len(actions)

    available = controller.EnumerateCounters()
    doc["counters_available"] = [str(c) for c in available]
    target = rd.GPUCounter.EventGPUDuration
    if target not in available:
        raise RuntimeError("EventGPUDuration not offered by this replay")
    desc = controller.DescribeCounter(target)
    doc["counter_description"] = {
        "name": desc.name, "unit": str(desc.unit), "type": str(desc.resultType)}

    doc["gpuclk_at_fetch"] = adb_gpuclk(serial)
    results = controller.FetchCounters([target])
    doc["gpuclk_after"] = adb_gpuclk(serial)

    durations = {}
    for r in results:
        try:
            durations[r.eventId] = r.value.d
        except Exception:
            durations[r.eventId] = None

    rows = []
    for a in actions:
        row = dict(a)
        row["gpu_duration_s"] = durations.get(a["event_id"])
        rows.append(row)
    doc["events"] = rows
    timed = [r for r in rows if r["gpu_duration_s"] is not None and r["gpu_duration_s"] > 0]
    doc["timed_event_count"] = len(timed)
    doc["frame_gpu_sum_ms"] = 1000.0 * sum(r["gpu_duration_s"] for r in timed)

    try:
        draws = [r for r in rows if "Drawcall" in (r["flags"] or "")]
        if draws:
            last_draw = draws[-1]
            doc["last_draw"] = last_draw
            controller.SetFrameEvent(last_draw["event_id"], True)
            state = controller.GetPipelineState()
            pipe_obj = state.GetGraphicsPipelineObject()
            targets = controller.GetDisassemblyTargets(True)
            doc["disasm_targets"] = list(targets)
            target = targets[0] if targets else ""
            disasm = {}
            for stage_name, stage in (("vs", rd.ShaderStage.Vertex), ("ps", rd.ShaderStage.Pixel)):
                try:
                    refl = state.GetShaderReflection(stage)
                    if refl is None:
                        disasm[stage_name] = {"error": "no reflection"}
                        continue
                    text = controller.DisassembleShader(pipe_obj, refl, target)
                    disasm[stage_name] = {
                        "relaxed_precision_lines": [
                            ln.strip() for ln in text.splitlines() if "RelaxedPrecision" in ln],
                        "relaxed_precision_count": text.count("RelaxedPrecision"),
                        "chars": len(text),
                        "text": text,
                    }
                except Exception as exc:
                    disasm[stage_name] = {"error": repr(exc)}
            doc["last_draw_disasm"] = disasm
    except Exception as exc:
        doc["disasm_error"] = repr(exc)


common.run_replay_job(rd, "renderdoc.event_durations.v1", job, open_capture=False)
common.quit_qrenderdoc()
