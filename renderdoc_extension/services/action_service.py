import renderdoc as rd

from ..utils import Serializers, Helpers


class ActionService:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def get_draw_calls(
        self,
        include_children=True,
        marker_filter=None,
        exclude_markers=None,
        event_id_min=None,
        event_id_max=None,
        only_actions=False,
        flags_filter=None,
    ):
        self.ctx.require_capture()

        result = {"actions": []}

        def callback(controller):
            root_actions = controller.GetRootActions()
            structured_file = controller.GetStructuredFile()
            result["actions"] = Serializers.serialize_actions(
                root_actions,
                structured_file,
                include_children,
                marker_filter=marker_filter,
                exclude_markers=exclude_markers,
                event_id_min=event_id_min,
                event_id_max=event_id_max,
                only_actions=only_actions,
                flags_filter=flags_filter,
            )

        self._invoke(callback)
        return result

    def get_frame_summary(self):
        self.ctx.require_capture()

        result = {"summary": None}

        def callback(controller):
            root_actions = controller.GetRootActions()
            structured_file = controller.GetStructuredFile()
            api = self.ctx.GetAPIString(controller)

            stats = {
                "draw_calls": 0,
                "dispatches": 0,
                "clears": 0,
                "copies": 0,
                "presents": 0,
                "markers": 0,
            }
            total_actions = [0]

            def count_actions(actions):
                for action in actions:
                    total_actions[0] += 1
                    flags = action.flags

                    if flags & rd.ActionFlags.Drawcall:
                        stats["draw_calls"] += 1
                    if flags & rd.ActionFlags.Dispatch:
                        stats["dispatches"] += 1
                    if flags & rd.ActionFlags.Clear:
                        stats["clears"] += 1
                    if flags & rd.ActionFlags.Copy:
                        stats["copies"] += 1
                    if flags & rd.ActionFlags.Present:
                        stats["presents"] += 1
                    if flags & (rd.ActionFlags.PushMarker | rd.ActionFlags.SetMarker):
                        stats["markers"] += 1

                    if action.children:
                        count_actions(action.children)

            count_actions(root_actions)

            top_markers = []
            for action in root_actions:
                if action.flags & rd.ActionFlags.PushMarker:
                    child_count = Helpers.count_children(action)
                    top_markers.append({
                        "name": action.GetName(structured_file),
                        "event_id": action.eventId,
                        "child_count": child_count,
                    })

            textures = controller.GetTextures()
            buffers = controller.GetBuffers()

            result["summary"] = {
                "api": api,
                "total_actions": total_actions[0],
                "statistics": stats,
                "top_level_markers": top_markers,
                "resource_counts": {
                    "textures": len(textures),
                    "buffers": len(buffers),
                },
            }

        self._invoke(callback)
        return result["summary"]

    def get_draw_call_details(self, event_id):
        self.ctx.require_capture()
        event_id = int(event_id)

        result = {"details": None, "error": None}

        def callback(controller):
            controller.SetFrameEvent(event_id, True)

            action = self.ctx.GetAction(event_id)
            if not action:
                result["error"] = "No action at event %d" % event_id
                return

            structured_file = controller.GetStructuredFile()

            details = {
                "event_id": action.eventId,
                "action_id": action.actionId,
                "name": action.GetName(structured_file),
                "flags": Serializers.serialize_flags(action.flags),
                "num_indices": action.numIndices,
                "num_instances": action.numInstances,
                "base_vertex": action.baseVertex,
                "vertex_offset": action.vertexOffset,
                "instance_offset": action.instanceOffset,
                "index_offset": action.indexOffset,
            }

            tex_map = {}
            for tex in controller.GetTextures():
                tex_map[tex.resourceId] = tex

            def describe_output(resource_id):
                out_info = {"resource_id": str(resource_id)}
                tex = tex_map.get(resource_id)
                if tex is not None:
                    out_info["format"] = str(tex.format.Name())
                    out_info["width"] = tex.width
                    out_info["height"] = tex.height
                    out_info["msaa_samples"] = tex.msSamp
                return out_info

            outputs = []
            for i, output in enumerate(action.outputs):
                if output != rd.ResourceId.Null():
                    out_info = describe_output(output)
                    out_info["index"] = i
                    outputs.append(out_info)
            details["outputs"] = outputs

            if action.depthOut != rd.ResourceId.Null():
                details["depth_output"] = describe_output(action.depthOut)

            result["details"] = details

        self._invoke(callback)

        if result["error"]:
            raise ValueError(result["error"])
        return result["details"]

    def detect_vulkan_dynamic_rendering(
        self,
        include_children=True,
        marker_filter=None,
        exclude_markers=None,
        event_id_min=None,
        event_id_max=None,
    ):
        self.ctx.require_capture()

        result = {"data": None}

        def callback(controller):
            api = self.ctx.GetAPIString(controller)
            structured_file = controller.GetStructuredFile()
            root_actions = controller.GetRootActions()

            findings = {
                "vk_cmd_begin_rendering": [],
                "begin_rendering_labels": [],
                "begin_render_pass_labels": [],
                "begin_pass_flags": [],
            }

            def maybe_record(bucket, action, name, markers):
                if len(findings[bucket]) >= 20:
                    return
                findings[bucket].append(
                    {
                        "event_id": action.eventId,
                        "action_id": action.actionId,
                        "name": name,
                        "flags": Serializers.serialize_flags(action.flags),
                        "marker_path": " / ".join(markers),
                    }
                )

            def scan(actions, parent_markers=None):
                if parent_markers is None:
                    parent_markers = []

                for action in actions:
                    name = action.GetName(structured_file)
                    lower_name = name.lower()
                    flags = Serializers.serialize_flags(action.flags)
                    is_marker = bool(
                        action.flags & (rd.ActionFlags.PushMarker | rd.ActionFlags.SetMarker)
                    )

                    current_markers = list(parent_markers)
                    if is_marker:
                        current_markers.append(name)

                    if exclude_markers:
                        marker_text = " / ".join(current_markers)
                        if any(ex.lower() in marker_text.lower() for ex in exclude_markers):
                            continue

                    if marker_filter:
                        marker_text = " / ".join(current_markers)
                        marker_match = marker_filter.lower() in marker_text.lower()
                    else:
                        marker_match = True

                    in_range = True
                    if event_id_min is not None and action.eventId < event_id_min:
                        in_range = False
                    if event_id_max is not None and action.eventId > event_id_max:
                        in_range = False

                    if marker_match and in_range:
                        if "vkcmdbeginrendering" in lower_name:
                            maybe_record("vk_cmd_begin_rendering", action, name, current_markers)
                        elif "begin rendering" in lower_name:
                            maybe_record("begin_rendering_labels", action, name, current_markers)
                        elif "vkcmdbeginrenderpass" in lower_name or "begin render pass" in lower_name:
                            maybe_record("begin_render_pass_labels", action, name, current_markers)

                        if "BeginPass" in flags:
                            maybe_record("begin_pass_flags", action, name, current_markers)

                    if include_children and action.children:
                        scan(action.children, current_markers)

            scan(root_actions)

            if "Vulkan" not in api:
                verdict = "not_vulkan_capture"
                detected = False
                confidence = "high"
                notes = ["Capture API is not Vulkan, so vkCmdBeginRendering is not applicable."]
            elif findings["vk_cmd_begin_rendering"]:
                verdict = "confirmed_dynamic_rendering"
                detected = True
                confidence = "high"
                notes = ["Confirmed from action names containing vkCmdBeginRendering."]
            elif findings["begin_rendering_labels"]:
                verdict = "probable_dynamic_rendering"
                detected = True
                confidence = "medium"
                notes = [
                    "Detected action labels containing Begin Rendering.",
                    "This is an inference unless the label explicitly includes vkCmdBeginRendering.",
                ]
            else:
                verdict = "not_observed"
                detected = False
                confidence = "low"
                notes = [
                    "No explicit vkCmdBeginRendering-style action name was observed in the scanned range.",
                    "This is not strict proof of absence because RenderDoc may normalize or hide API call names.",
                ]

            result["data"] = {
                "api": api,
                "verdict": verdict,
                "detected": detected,
                "confidence": confidence,
                "is_inference": verdict in {"probable_dynamic_rendering", "not_observed"},
                "notes": notes,
                "scan_filters": {
                    "include_children": include_children,
                    "marker_filter": marker_filter,
                    "exclude_markers": exclude_markers,
                    "event_id_min": event_id_min,
                    "event_id_max": event_id_max,
                },
                "match_counts": {key: len(value) for key, value in findings.items()},
                "matches": findings,
            }

        self._invoke(callback)
        return result["data"]
