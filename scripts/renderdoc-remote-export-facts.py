import json
import os
import sys
import time
import traceback
from PySide2 import QtCore, QtWidgets

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import rdmcp_common as common

SCHEMA_VERSION = "renderdoc_android.frame_facts.v1"


def result_to_dict(res):
    data = {"repr": repr(res), "str": str(res)}
    for name in ("OK", "Message"):
        try:
            attr = getattr(res, name)
            data[name] = attr() if callable(attr) else attr
        except Exception as exc:
            data[name + "_error"] = repr(exc)
    return data


def flags_to_list(flags):
    out = []
    for name in dir(rd.ActionFlags):
        if name.startswith("_"):
            continue
        value = getattr(rd.ActionFlags, name)
        try:
            if flags & value:
                out.append(name)
        except Exception:
            pass
    return sorted(set(out))


def texture_map(controller):
    return {tex.resourceId: tex for tex in controller.GetTextures()}


RESOURCE_NAMES = {}
IMAGE_USAGE = {}
RENDER_PASS_DESCRIPTIONS = {}

VK_IMAGE_USAGE_BITS = (
    (0x00000001, "transfer_src"),
    (0x00000002, "transfer_dst"),
    (0x00000004, "sampled"),
    (0x00000008, "storage"),
    (0x00000010, "color_attachment"),
    (0x00000020, "depth_stencil_attachment"),
    (0x00000040, "transient_attachment"),
    (0x00000080, "input_attachment"),
    (0x00000200, "fragment_density_map"),
    (0x00000100, "fragment_shading_rate_attachment"),
)

VK_LOAD_OP = {0: "load", 1: "clear", 2: "dont_care", 1000400000: "none"}
VK_STORE_OP = {0: "store", 1: "dont_care", 1000301000: "none"}
VK_IMAGE_LAYOUT = {
    0: "undefined",
    1: "general",
    2: "color_attachment_optimal",
    3: "depth_stencil_attachment_optimal",
    4: "depth_stencil_read_only_optimal",
    5: "shader_read_only_optimal",
    6: "transfer_src_optimal",
    7: "transfer_dst_optimal",
    8: "preinitialized",
    1000117000: "depth_read_only_stencil_attachment_optimal",
    1000117001: "depth_attachment_stencil_read_only_optimal",
    1000241000: "depth_attachment_optimal",
    1000241001: "depth_read_only_optimal",
    1000241002: "stencil_attachment_optimal",
    1000241003: "stencil_read_only_optimal",
    1000314000: "read_only_optimal",
    1000314001: "attachment_optimal",
    1000232000: "rendering_local_read",
    1000339000: "attachment_feedback_loop_optimal",
    1000001002: "present_src_khr",
}


def decode_usage(mask):
    out = []
    seen = 0
    for bit, name in VK_IMAGE_USAGE_BITS:
        if mask & bit:
            out.append(name)
            seen |= bit
    rest = mask & ~seen
    b = 1
    while rest:
        if rest & b:
            out.append("bit_0x%x" % b)
            rest &= ~b
        b <<= 1
    return out


def decode_enum(table, value):
    if value is None:
        return None
    return table.get(value, "vk_%d" % value)


def _sd_find(obj, name):
    try:
        child = obj.FindChild(name)
        if child is not None:
            return child
    except Exception:
        pass
    try:
        for i in range(obj.NumChildren()):
            ch = obj.GetChild(i)
            if ch.name == name:
                return ch
    except Exception:
        pass
    return None


def _sd_u(obj, name, default=None):
    ch = _sd_find(obj, name)
    if ch is None:
        return default
    try:
        return int(ch.data.basic.u)
    except Exception:
        return default


def _sd_s(obj, name, default=""):
    ch = _sd_find(obj, name)
    if ch is None:
        return default
    try:
        return ch.AsString()
    except Exception:
        return default


def _created_resource_u(chunk, prefer_names):
    for nm in prefer_names:
        val = _sd_u(chunk, nm)
        if val is not None:
            return val
    try:
        for i in range(chunk.NumChildren() - 1, -1, -1):
            ch = chunk.GetChild(i)
            if str(ch.type.basetype).endswith("Resource") and ch.name != "device":
                return int(ch.data.basic.u)
    except Exception:
        pass
    return None


def _parse_attachment_desc(el, index):
    return {
        "index": index,
        "format_vk": _sd_u(el, "format"),
        "samples": _sd_u(el, "samples"),
        "load_op": decode_enum(VK_LOAD_OP, _sd_u(el, "loadOp")),
        "store_op": decode_enum(VK_STORE_OP, _sd_u(el, "storeOp")),
        "stencil_load_op": decode_enum(VK_LOAD_OP, _sd_u(el, "stencilLoadOp")),
        "stencil_store_op": decode_enum(VK_STORE_OP, _sd_u(el, "stencilStoreOp")),
        "initial_layout": decode_enum(VK_IMAGE_LAYOUT, _sd_u(el, "initialLayout")),
        "final_layout": decode_enum(VK_IMAGE_LAYOUT, _sd_u(el, "finalLayout")),
    }


_VK_ATTACHMENT_UNUSED = 0xFFFFFFFF


def _parse_subpass(sp):
    def refs(name):
        arr = _sd_find(sp, name)
        out = []
        if arr is not None:
            try:
                for i in range(arr.NumChildren()):
                    a = _sd_u(arr.GetChild(i), "attachment")
                    out.append(None if a is None or a == _VK_ATTACHMENT_UNUSED else a)
            except Exception:
                pass
        return out

    entry = {
        "input": refs("pInputAttachments"),
        "color": refs("pColorAttachments"),
        "resolve": refs("pResolveAttachments"),
    }
    ds = _sd_find(sp, "pDepthStencilAttachment")
    a = _sd_u(ds, "attachment") if ds is not None else None
    entry["depth_stencil"] = None if a is None or a == _VK_ATTACHMENT_UNUSED else a
    return entry


def collect_capture_metadata(controller, errors):
    engine_info = None
    resource_names = {}
    image_usage = {}
    rp_descs = {}

    try:
        for r in controller.GetResources():
            if not r.autogeneratedName:
                resource_names[str(r.resourceId)] = r.name
    except Exception as exc:
        errors.append("GetResources: " + repr(exc))

    swapchain_usage = {}
    swapchain_images = {}
    try:
        for chunk in controller.GetStructuredFile().chunks:
            name = getattr(chunk, "name", "")
            if name == "vkCreateInstance" and engine_info is None:
                init = _sd_find(chunk, "InitParams")
                if init is not None:
                    api_ver = _sd_u(init, "APIVersion")
                    engine_info = {
                        "source": "vkCreateInstance.VkApplicationInfo",
                        "app_name": _sd_s(init, "AppName"),
                        "engine_name": _sd_s(init, "EngineName"),
                        "app_version": _sd_u(init, "AppVersion"),
                        "engine_version": _sd_u(init, "EngineVersion"),
                        "api_version": api_ver,
                    }
                    if api_ver is not None:
                        engine_info["api_version_string"] = "%d.%d.%d" % (
                            (api_ver >> 22) & 0x7F, (api_ver >> 12) & 0x3FF, api_ver & 0xFFF)
            elif name == "vkCreateImage":
                img = _sd_u(chunk, "Image")
                ci = _sd_find(chunk, "CreateInfo")
                usage = _sd_u(ci, "usage") if ci is not None else None
                if img is not None and usage is not None:
                    image_usage["ResourceId::%d" % img] = {"usage_mask": usage}
            elif name == "vkCreateSwapchainKHR":
                sc = _created_resource_u(chunk, ("SwapChain", "Swapchain", "pSwapchain"))
                ci = _sd_find(chunk, "CreateInfo")
                usage = _sd_u(ci, "imageUsage") if ci is not None else None
                if sc is not None and usage is not None:
                    swapchain_usage[sc] = usage
            elif name == "vkGetSwapchainImagesKHR":
                img = _sd_u(chunk, "SwapchainImage")
                sc = _sd_u(chunk, "Swapchain")
                if img is not None and sc is not None:
                    swapchain_images[img] = sc
            elif name in ("vkCreateRenderPass", "vkCreateRenderPass2"):
                rp = _created_resource_u(chunk, ("RenderPass", "pRenderPass"))
                ci = _sd_find(chunk, "CreateInfo")
                if rp is None or ci is None:
                    continue
                desc = {"created_by": name, "attachments": [], "subpasses": []}
                atts = _sd_find(ci, "pAttachments")
                if atts is not None:
                    try:
                        desc["attachments"] = [
                            _parse_attachment_desc(atts.GetChild(i), i)
                            for i in range(atts.NumChildren())
                        ]
                    except Exception as exc:
                        errors.append("%s pAttachments: %r" % (name, exc))
                subs = _sd_find(ci, "pSubpasses")
                if subs is not None:
                    try:
                        desc["subpasses"] = [
                            _parse_subpass(subs.GetChild(i))
                            for i in range(subs.NumChildren())
                        ]
                    except Exception as exc:
                        errors.append("%s pSubpasses: %r" % (name, exc))
                rp_descs["ResourceId::%d" % rp] = desc
    except Exception as exc:
        errors.append("structured_file: " + repr(exc))

    for img, sc in swapchain_images.items():
        usage = swapchain_usage.get(sc)
        if usage is not None:
            image_usage.setdefault("ResourceId::%d" % img, {"usage_mask": usage})

    return engine_info, resource_names, image_usage, rp_descs


def texture_info(tex):
    data = {
        "resource_id": str(tex.resourceId),
        "width": tex.width,
        "height": tex.height,
        "depth": tex.depth,
        "array_size": tex.arraysize,
        "mip_levels": tex.mips,
        "format": str(tex.format.Name()),
        "dimension": str(tex.type),
        "msaa_samples": tex.msSamp,
    }
    if hasattr(tex, "name"):
        data["name"] = tex.name
    rid = data["resource_id"]
    debug_name = RESOURCE_NAMES.get(rid)
    if debug_name is not None:
        data["resource_name"] = debug_name
    usage = IMAGE_USAGE.get(rid)
    if usage is not None:
        data["usage_mask"] = usage["usage_mask"]
        data["usage_flags"] = decode_usage(usage["usage_mask"])
    return data


def action_name(action, structured_file):
    try:
        return action.GetName(structured_file)
    except Exception:
        return str(action.customName or action.eventId)


def serialize_action(action, structured_file, tex_by_id, depth=0):
    item = {
        "event_id": action.eventId,
        "action_id": action.actionId,
        "name": action_name(action, structured_file),
        "flags": flags_to_list(action.flags),
        "num_indices": action.numIndices,
        "num_instances": action.numInstances,
        "children": [],
    }
    outputs = []
    for i, rid in enumerate(action.outputs):
        if rid != rd.ResourceId.Null():
            entry = {"index": i, "resource_id": str(rid)}
            tex = tex_by_id.get(rid)
            if tex is not None:
                entry.update(texture_info(tex))
            outputs.append(entry)
    if outputs:
        item["outputs"] = outputs
    if action.depthOut != rd.ResourceId.Null():
        depth_entry = {"resource_id": str(action.depthOut)}
        tex = tex_by_id.get(action.depthOut)
        if tex is not None:
            depth_entry.update(texture_info(tex))
        item["depth_output"] = depth_entry

    if depth < 12:
        item["children"] = [
            serialize_action(child, structured_file, tex_by_id, depth + 1)
            for child in action.children
        ]
    else:
        item["truncated_children"] = len(action.children)
    return item


def collect_action_stats(actions, stats):
    for action in actions:
        stats["total_actions"] += 1
        for flag in flags_to_list(action.flags):
            stats["flags"][flag] = stats["flags"].get(flag, 0) + 1
        collect_action_stats(action.children, stats)


def flatten_actions(actions):
    out = []
    for action in actions:
        out.append(action)
        out.extend(flatten_actions(action.children))
    return out


def render_pass_attachments(rp, fb):
    roles_by_index = {}

    def add_role(idx, role):
        if idx is None:
            return
        try:
            idx = int(idx)
        except Exception:
            return
        if idx == _VK_ATTACHMENT_UNUSED:
            return
        roles_by_index.setdefault(idx, []).append(role)

    for idx in getattr(rp, "colorAttachments", []) or []:
        add_role(idx, "color")
    for idx in getattr(rp, "inputAttachments", []) or []:
        add_role(idx, "input")
    for idx in getattr(rp, "resolveAttachments", []) or []:
        add_role(idx, "resolve")
    add_role(getattr(rp, "depthstencilAttachment", None), "depth_stencil")
    add_role(getattr(rp, "depthstencilResolveAttachment", None), "depth_stencil_resolve")

    desc = RENDER_PASS_DESCRIPTIONS.get(str(rp.resourceId))
    desc_atts = (desc or {}).get("attachments") or []

    entries = []
    for i, att in enumerate(fb.attachments):
        entry = {
            "index": i,
            "view_resource_id": str(att.view),
            "image_resource_id": str(att.resource),
            "roles": roles_by_index.get(i, []),
        }
        debug_name = RESOURCE_NAMES.get(entry["image_resource_id"])
        if debug_name is not None:
            entry["resource_name"] = debug_name
        if i < len(desc_atts):
            for key in ("load_op", "store_op", "stencil_load_op", "stencil_store_op",
                        "initial_layout", "final_layout"):
                entry[key] = desc_atts[i].get(key)
        entries.append(entry)
    return entries


def describe_pipeline(controller, event_id):
    data = {"event_id": event_id}
    try:
        controller.SetFrameEvent(event_id, True)
        pipe = controller.GetPipelineState()
        data["topology"] = str(pipe.GetPrimitiveTopology())
        data["shaders"] = {}
        for stage in (rd.ShaderStage.Vertex, rd.ShaderStage.Pixel, rd.ShaderStage.Compute):
            shader = pipe.GetShader(stage)
            if shader != rd.ResourceId.Null():
                stage_data = {
                    "resource_id": str(shader),
                    "entry_point": pipe.GetShaderEntryPoint(stage),
                }
                try:
                    refl = pipe.GetShaderReflection(stage)
                    if refl:
                        stage_data["reflection"] = {
                            "resource_id": str(refl.resourceId),
                            "entry_point": refl.entryPoint,
                            "constant_blocks": [cb.name for cb in refl.constantBlocks],
                            "read_only_resources": [res.name for res in refl.readOnlyResources],
                            "read_write_resources": [res.name for res in refl.readWriteResources],
                            "samplers": [samp.name for samp in refl.samplers],
                        }
                except Exception as exc:
                    stage_data["reflection_error"] = repr(exc)
                data["shaders"][str(stage)] = stage_data

        outputs = []
        tex_by_id = texture_map(controller)
        for i, target in enumerate(pipe.GetOutputTargets()):
            rid = getattr(target, "resource", None) or getattr(target, "resourceId", None)
            if rid is not None and rid != rd.ResourceId.Null():
                entry = {"index": i, "resource_id": str(rid)}
                tex = tex_by_id.get(rid)
                if tex is not None:
                    entry.update(texture_info(tex))
                outputs.append(entry)
        data["render_targets"] = outputs

        depth = pipe.GetDepthTarget()
        rid = getattr(depth, "resource", None) or getattr(depth, "resourceId", None)
        if rid is not None and rid != rd.ResourceId.Null():
            entry = {"resource_id": str(rid)}
            tex = tex_by_id.get(rid)
            if tex is not None:
                entry.update(texture_info(tex))
            data["depth_target"] = entry

        vk = controller.GetVulkanPipelineState()
        data["vulkan"] = {}
        try:
            data["vulkan"]["multisample"] = {
                "raster_samples": vk.multisample.rasterSamples,
                "sample_shading_enable": bool(vk.multisample.sampleShadingEnable),
            }
        except Exception as exc:
            data["vulkan"]["multisample_error"] = repr(exc)
        try:
            current = vk.currentPass
            rp = current.renderpass
            fb = current.framebuffer
            data["vulkan"]["render_pass"] = {
                "renderpass_id": str(rp.resourceId),
                "framebuffer_id": str(fb.resourceId),
                "subpass_index": getattr(rp, "subpassIndex", getattr(rp, "subpass", None)),
                "framebuffer_attachment_count": len(fb.attachments),
            }
            try:
                data["vulkan"]["render_pass"]["attachments"] = render_pass_attachments(rp, fb)
            except Exception as exc:
                data["vulkan"]["render_pass"]["attachments_error"] = repr(exc)
        except Exception as exc:
            data["vulkan"]["render_pass_error"] = repr(exc)
    except Exception as exc:
        data["error"] = repr(exc)
    return data


def main():
    try:
        params = common.load_params()
    except common.ParamsError as exc:
        common.report_params_error(exc)
        QtCore.QTimer.singleShot(100, QtWidgets.QApplication.instance().quit)
        return
    args = params["args"]
    facts = {
        "schema_version": SCHEMA_VERSION,
        "variant": args.get("variant", ""),
        "package": args.get("package", ""),
        "capture": {
            "local_path": args.get("local_capture", ""),
            "remote_path": params.get("remote_capture", ""),
            "replay_host": None,
        },
        "export_status": "failed",
        "missing_fields": [],
        "risks": [],
    }

    server = None
    controller = None
    try:
        serial = common.resolve_serial(params.get("serial"))
        host = "adb://" + serial
        facts["capture"]["replay_host"] = host
        deadline = time.time() + 30
        attempts = 0
        while True:
            attempts += 1
            check = rd.CheckRemoteServerConnection(host)
            if check.OK() or time.time() >= deadline:
                break
            time.sleep(1)
        facts["remote_check"] = result_to_dict(check)
        facts["remote_check_attempts"] = attempts
        connect_res, server = rd.CreateRemoteServerConnection(host)
        facts["remote_connect"] = result_to_dict(connect_res)
        if not connect_res.OK():
            raise RuntimeError(connect_res.Message())

        facts["remote_supported_replays"] = [str(x) for x in server.RemoteSupportedReplays()]
        open_res, controller = server.OpenCapture(
            rd.RemoteServer.NoPreference, params.get("remote_capture", ""), rd.ReplayOptions(), None)
        facts["remote_open"] = result_to_dict(open_res)
        if not open_res.OK():
            raise RuntimeError(open_res.Message())

        api = controller.GetAPIProperties()
        structured_file = controller.GetStructuredFile()
        roots = controller.GetRootActions()

        metadata_errors = []
        engine_info, resource_names, image_usage, rp_descs = collect_capture_metadata(
            controller, metadata_errors)
        RESOURCE_NAMES.clear()
        RESOURCE_NAMES.update(resource_names)
        IMAGE_USAGE.clear()
        IMAGE_USAGE.update(image_usage)
        RENDER_PASS_DESCRIPTIONS.clear()
        RENDER_PASS_DESCRIPTIONS.update(rp_descs)
        if engine_info is not None:
            facts["engine_info"] = engine_info
        if rp_descs:
            facts["render_pass_descriptions"] = rp_descs
        if metadata_errors:
            facts["metadata_errors"] = metadata_errors

        tex_by_id = texture_map(controller)
        buffers = controller.GetBuffers()

        stats = {"total_actions": 0, "flags": {}}
        collect_action_stats(roots, stats)
        facts["summary"] = {
            "api": str(api.pipelineType),
            "action_stats": stats,
            "texture_count": len(tex_by_id),
            "buffer_count": len(buffers),
        }
        facts["action_tree"] = [
            serialize_action(action, structured_file, tex_by_id)
            for action in roots
        ]

        all_actions = flatten_actions(roots)
        executable = [
            action for action in all_actions
            if action.flags & (rd.ActionFlags.Drawcall | rd.ActionFlags.Dispatch)
        ]
        facts["pipeline_samples"] = [
            describe_pipeline(controller, action.eventId)
            for action in executable[:40]
        ]
        if len(executable) > 40:
            facts["risks"].append("pipeline_samples_truncated_to_first_40_executable_actions")

        facts["export_status"] = "success"
        if not rp_descs:
            facts["missing_fields"].append("load_store_ops_not_exported_by_this_lowlevel_exporter")
        facts["missing_fields"].append("full_resource_binding_list_only_sampled_via_pipeline_samples")
    except Exception as exc:
        facts["export_error"] = repr(exc)
        facts["traceback"] = traceback.format_exc()
    finally:
        try:
            if server is not None and controller is not None:
                server.CloseCapture(controller)
        except Exception as exc:
            facts["close_error"] = repr(exc)
        try:
            if server is not None:
                server.ShutdownConnection()
        except Exception as exc:
            facts["shutdown_error"] = repr(exc)

    payload = json.dumps(facts, indent=2, ensure_ascii=False, default=str) + "\n"
    payload = payload.encode("utf-8", "replace").decode("utf-8")
    with open(params["status"], "w", encoding="utf-8") as f:
        f.write(payload)
    QtCore.QTimer.singleShot(100, QtWidgets.QApplication.instance().quit)


QtCore.QTimer.singleShot(0, main)
