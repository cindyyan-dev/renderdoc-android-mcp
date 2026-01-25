import renderdoc as rd


class Serializers:

    @staticmethod
    def serialize_flags(flags):
        flag_names = []
        flag_map = [
            (rd.ActionFlags.Drawcall, "Drawcall"),
            (rd.ActionFlags.Dispatch, "Dispatch"),
            (rd.ActionFlags.Clear, "Clear"),
            (rd.ActionFlags.PushMarker, "PushMarker"),
            (rd.ActionFlags.PopMarker, "PopMarker"),
            (rd.ActionFlags.SetMarker, "SetMarker"),
            (rd.ActionFlags.Present, "Present"),
            (rd.ActionFlags.Copy, "Copy"),
            (rd.ActionFlags.Resolve, "Resolve"),
            (rd.ActionFlags.GenMips, "GenMips"),
            (rd.ActionFlags.PassBoundary, "PassBoundary"),
            (rd.ActionFlags.Indexed, "Indexed"),
            (rd.ActionFlags.Instanced, "Instanced"),
            (rd.ActionFlags.Auto, "Auto"),
            (rd.ActionFlags.Indirect, "Indirect"),
            (rd.ActionFlags.ClearColor, "ClearColor"),
            (rd.ActionFlags.ClearDepthStencil, "ClearDepthStencil"),
            (rd.ActionFlags.BeginPass, "BeginPass"),
            (rd.ActionFlags.EndPass, "EndPass"),
        ]
        for flag, name in flag_map:
            if flags & flag:
                flag_names.append(name)
        return flag_names

    @staticmethod
    def serialize_actions(
        actions,
        structured_file,
        include_children,
        marker_filter=None,
        exclude_markers=None,
        event_id_min=None,
        event_id_max=None,
        only_actions=False,
        flags_filter=None,
        _in_matching_marker=False,
    ):
        serialized = []

        flags_filter_set = None
        if flags_filter:
            flags_filter_set = set(flags_filter)

        for action in actions:
            name = action.GetName(structured_file)
            flags = action.flags

            is_push_marker = flags & rd.ActionFlags.PushMarker
            is_set_marker = flags & rd.ActionFlags.SetMarker
            is_pop_marker = flags & rd.ActionFlags.PopMarker
            is_marker = is_push_marker or is_set_marker or is_pop_marker

            if exclude_markers and is_marker:
                if any(ex in name for ex in exclude_markers):
                    continue

            in_matching = _in_matching_marker
            if marker_filter:
                if is_push_marker and marker_filter in name:
                    in_matching = True

            in_range = True
            if not is_marker:
                if event_id_min is not None and action.eventId < event_id_min:
                    in_range = False
                if event_id_max is not None and action.eventId > event_id_max:
                    in_range = False

            if only_actions and is_marker:
                if include_children and action.children:
                    child_actions = Serializers.serialize_actions(
                        action.children,
                        structured_file,
                        include_children,
                        marker_filter=marker_filter,
                        exclude_markers=exclude_markers,
                        event_id_min=event_id_min,
                        event_id_max=event_id_max,
                        only_actions=only_actions,
                        flags_filter=flags_filter,
                        _in_matching_marker=in_matching,
                    )
                    serialized.extend(child_actions)
                continue

            if flags_filter_set and not is_marker:
                flag_names = Serializers.serialize_flags(flags)
                if not any(f in flags_filter_set for f in flag_names):
                    continue

            passes_marker_filter = not marker_filter or in_matching

            children_result = []
            has_passing_children = False
            if include_children and action.children:
                children_result = Serializers.serialize_actions(
                    action.children,
                    structured_file,
                    include_children,
                    marker_filter=marker_filter,
                    exclude_markers=exclude_markers,
                    event_id_min=event_id_min,
                    event_id_max=event_id_max,
                    only_actions=only_actions,
                    flags_filter=flags_filter,
                    _in_matching_marker=in_matching,
                )
                has_passing_children = len(children_result) > 0

            should_include = False
            if is_marker:
                should_include = has_passing_children and passes_marker_filter
            else:
                should_include = in_range and passes_marker_filter

            if should_include:
                flag_names = Serializers.serialize_flags(flags)
                item = {
                    "event_id": action.eventId,
                    "action_id": action.actionId,
                    "name": name,
                    "flags": flag_names,
                    "num_indices": action.numIndices,
                    "num_instances": action.numInstances,
                }
                if children_result:
                    item["children"] = children_result
                serialized.append(item)

        return serialized
