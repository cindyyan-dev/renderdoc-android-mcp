import renderdoc as rd
from ..utils import Helpers


class PipelineService:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def get_pipeline_state(self, event_id):
        self.ctx.require_capture()
        event_id = int(event_id)
        result = {}

        def callback(controller):
            result["pipeline"] = self._build_pipeline_info(controller, event_id)

        self.ctx.run_fresh(callback)
        return result["pipeline"]

    def _build_pipeline_info(self, controller, event_id):
        controller.SetFrameEvent(event_id, True)

        pipe = controller.GetPipelineState()
        api = self.ctx.GetAPIString(controller)

        pipeline_info = {
            "event_id": event_id,
            "api": api,
        }

        stages = {}
        stage_list = Helpers.get_all_shader_stages()
        for stage in stage_list:
            shader = pipe.GetShader(stage)
            if shader != rd.ResourceId.Null():
                stage_info = {
                    "resource_id": str(shader),
                    "entry_point": pipe.GetShaderEntryPoint(stage),
                }

                reflection = pipe.GetShaderReflection(stage)

                stage_info["resources"] = self._get_stage_resources(
                    controller, pipe, stage, reflection
                )
                stage_info["uavs"] = self._get_stage_uavs(
                    controller, pipe, stage, reflection
                )
                stage_info["samplers"] = self._get_stage_samplers(
                    pipe, stage, reflection
                )
                stage_info["constant_buffers"] = self._get_stage_cbuffers(
                    controller, pipe, stage, reflection
                )

                stages[str(stage)] = stage_info

        pipeline_info["shaders"] = stages

        try:
            vp_scissor = pipe.GetViewportScissor()
            if vp_scissor:
                viewports = []
                for v in vp_scissor.viewports:
                    viewports.append(
                        {
                            "x": v.x,
                            "y": v.y,
                            "width": v.width,
                            "height": v.height,
                            "min_depth": v.minDepth,
                            "max_depth": v.maxDepth,
                        }
                    )
                pipeline_info["viewports"] = viewports
        except Exception:
            pass

        try:
            def bound_resource_id(bound):
                res = getattr(bound, "resource", None)
                if res is None:
                    res = getattr(bound, "resourceId", None)
                return res

            rts = []
            for i, rt in enumerate(pipe.GetOutputTargets()):
                res_id = bound_resource_id(rt)
                if res_id is not None and res_id != rd.ResourceId.Null():
                    rt_info = {"index": i, "resource_id": str(res_id)}
                    rt_info.update(
                        self._get_resource_details(controller, res_id)
                    )
                    rts.append(rt_info)
            pipeline_info["render_targets"] = rts

            depth_id = bound_resource_id(pipe.GetDepthTarget())
            if depth_id is not None and depth_id != rd.ResourceId.Null():
                depth_info = {"resource_id": str(depth_id)}
                depth_info.update(
                    self._get_resource_details(controller, depth_id)
                )
                pipeline_info["depth_target"] = depth_info

            if hasattr(pipe, "GetDepthResolveTarget"):
                depth_resolve_id = bound_resource_id(
                    pipe.GetDepthResolveTarget()
                )
                if (
                    depth_resolve_id is not None
                    and depth_resolve_id != rd.ResourceId.Null()
                ):
                    resolve_info = {"resource_id": str(depth_resolve_id)}
                    resolve_info.update(
                        self._get_resource_details(controller, depth_resolve_id)
                    )
                    pipeline_info["depth_resolve_target"] = resolve_info
        except Exception as e:
            pipeline_info["render_targets_error"] = str(e)

        try:
            pipeline_info["input_assembly"] = {
                "topology": str(pipe.GetPrimitiveTopology())
            }
        except Exception as e:
            pipeline_info["input_assembly_error"] = str(e)

        if "Vulkan" in str(api):
            vk = None
            try:
                vk = controller.GetVulkanPipelineState()
            except Exception as e:
                pipeline_info["render_pass_error"] = str(e)

            if vk is not None:
                try:
                    pipeline_info["render_pass"] = self._get_vulkan_render_pass(
                        controller, vk
                    )
                except Exception as e:
                    pipeline_info["render_pass_error"] = str(e)

                try:
                    pipeline_info["fixed_function"] = (
                        self._get_vulkan_fixed_function(vk)
                    )
                except Exception as e:
                    pipeline_info["fixed_function_error"] = str(e)

        return pipeline_info

    def _get_vulkan_render_pass(self, controller, vk):
        current = vk.currentPass
        rp = current.renderpass
        fb = current.framebuffer

        info = {
            "renderpass_id": str(rp.resourceId),
            "framebuffer_id": str(fb.resourceId),
        }

        subpass_index = getattr(rp, "subpassIndex", getattr(rp, "subpass", None))
        if subpass_index is not None:
            info["subpass_index"] = subpass_index

        for attr, key in (
            ("dynamic", "dynamic_rendering"),
            ("suspended", "suspended"),
            ("multiviews", "multiviews"),
            ("tileOnlyMSAASampleCount", "tile_only_msaa_sample_count"),
        ):
            if hasattr(rp, attr):
                value = getattr(rp, attr)
                if isinstance(value, (list, tuple)):
                    value = list(value)
                info[key] = value

        for attr, key in (
            ("colorAttachments", "subpass_color_attachments"),
            ("inputAttachments", "subpass_input_attachments"),
            ("resolveAttachments", "subpass_resolve_attachments"),
            ("depthstencilAttachment", "subpass_depth_attachment"),
            ("depthstencilResolveAttachment", "subpass_depth_resolve_attachment"),
        ):
            if hasattr(rp, attr):
                value = getattr(rp, attr)
                if isinstance(value, (list, tuple)) or hasattr(value, "__iter__"):
                    try:
                        value = [
                            el if isinstance(el, (int, float, str, bool)) else str(el)
                            for el in value
                        ]
                    except Exception:
                        value = str(value)
                elif not isinstance(value, (int, float, str, bool, type(None))):
                    value = str(value)
                info[key] = value
            else:
                info.setdefault("missing_fields", []).append(attr)

        attachments = []
        for i, att in enumerate(fb.attachments):
            att_info = {"index": i}

            img_id = getattr(att, "imageResourceId", None)
            if img_id is not None and img_id != rd.ResourceId.Null():
                att_info["image_resource_id"] = str(img_id)
                att_info.update(self._get_resource_details(controller, img_id))

            view_format = getattr(att, "viewFormat", None)
            if view_format is not None:
                try:
                    att_info["view_format"] = str(view_format.Name())
                except Exception:
                    att_info["view_format"] = str(view_format)

            for attr, key in (
                ("loadOp", "load_op"),
                ("storeOp", "store_op"),
                ("stencilLoadOp", "stencil_load_op"),
                ("stencilStoreOp", "stencil_store_op"),
            ):
                if hasattr(att, attr):
                    att_info[key] = str(getattr(att, attr))

            attachments.append(att_info)
        info["framebuffer_attachments"] = attachments

        return info

    def _get_vulkan_fixed_function(self, vk):
        info = {}

        try:
            ms = vk.multisample
            info["multisample"] = {
                "raster_samples": ms.rasterSamples,
                "sample_shading_enable": bool(ms.sampleShadingEnable),
                "min_sample_shading": ms.minSampleShading,
            }
        except Exception as e:
            info["multisample_error"] = str(e)

        try:
            ds = vk.depthStencil
            info["depth_stencil"] = {
                "depth_test_enable": bool(ds.depthTestEnable),
                "depth_write_enable": bool(ds.depthWriteEnable),
                "depth_function": str(ds.depthFunction),
                "stencil_test_enable": bool(ds.stencilTestEnable),
            }
        except Exception as e:
            info["depth_stencil_error"] = str(e)

        try:
            raster = vk.rasterizer
            info["rasterizer"] = {
                "cull_mode": str(raster.cullMode),
                "fill_mode": str(raster.fillMode),
                "front_ccw": bool(raster.frontCCW),
                "depth_clamp_enable": bool(raster.depthClampEnable),
            }
        except Exception as e:
            info["rasterizer_error"] = str(e)

        try:
            blends = []
            for i, blend in enumerate(vk.colorBlend.blends):
                blend_info = {
                    "index": i,
                    "enabled": bool(blend.enabled),
                    "write_mask": blend.writeMask,
                }
                try:
                    blend_info["color_blend"] = {
                        "source": str(blend.colorBlend.source),
                        "destination": str(blend.colorBlend.destination),
                        "operation": str(blend.colorBlend.operation),
                    }
                    blend_info["alpha_blend"] = {
                        "source": str(blend.alphaBlend.source),
                        "destination": str(blend.alphaBlend.destination),
                        "operation": str(blend.alphaBlend.operation),
                    }
                except Exception:
                    pass
                blends.append(blend_info)
            info["color_blend"] = blends
        except Exception as e:
            info["color_blend_error"] = str(e)

        return info

    def _get_stage_resources(self, controller, pipe, stage, reflection):
        resources = []
        try:
            srvs = pipe.GetReadOnlyResources(stage, False)

            name_map = {}
            if reflection:
                for res in reflection.readOnlyResources:
                    name_map[res.fixedBindNumber] = res.name

            for srv in srvs:
                if srv.descriptor.resource == rd.ResourceId.Null():
                    continue

                slot = srv.access.index
                res_info = {
                    "slot": slot,
                    "name": name_map.get(slot, ""),
                    "resource_id": str(srv.descriptor.resource),
                }

                res_info.update(
                    self._get_resource_details(controller, srv.descriptor.resource)
                )

                res_info["first_mip"] = srv.descriptor.firstMip
                res_info["num_mips"] = srv.descriptor.numMips
                res_info["first_slice"] = srv.descriptor.firstSlice
                res_info["num_slices"] = srv.descriptor.numSlices

                resources.append(res_info)
        except Exception as e:
            resources.append({"error": str(e)})

        return resources

    def _get_stage_uavs(self, controller, pipe, stage, reflection):
        uavs = []
        try:
            uav_list = pipe.GetReadWriteResources(stage, False)

            name_map = {}
            if reflection:
                for res in reflection.readWriteResources:
                    name_map[res.fixedBindNumber] = res.name

            for uav in uav_list:
                if uav.descriptor.resource == rd.ResourceId.Null():
                    continue

                slot = uav.access.index
                uav_info = {
                    "slot": slot,
                    "name": name_map.get(slot, ""),
                    "resource_id": str(uav.descriptor.resource),
                }

                uav_info.update(
                    self._get_resource_details(controller, uav.descriptor.resource)
                )

                uav_info["first_element"] = uav.descriptor.firstMip
                uav_info["num_elements"] = uav.descriptor.numMips

                uavs.append(uav_info)
        except Exception as e:
            uavs.append({"error": str(e)})

        return uavs

    def _get_stage_samplers(self, pipe, stage, reflection):
        samplers = []
        try:
            sampler_list = pipe.GetSamplers(stage, False)

            name_map = {}
            if reflection:
                for samp in reflection.samplers:
                    name_map[samp.fixedBindNumber] = samp.name

            for samp in sampler_list:
                slot = samp.access.index
                samp_info = {
                    "slot": slot,
                    "name": name_map.get(slot, ""),
                }

                desc = samp.descriptor
                try:
                    samp_info["address_u"] = str(desc.addressU)
                    samp_info["address_v"] = str(desc.addressV)
                    samp_info["address_w"] = str(desc.addressW)
                except AttributeError:
                    pass

                try:
                    samp_info["filter"] = str(desc.filter)
                except AttributeError:
                    pass

                try:
                    samp_info["max_anisotropy"] = desc.maxAnisotropy
                except AttributeError:
                    pass

                try:
                    samp_info["min_lod"] = desc.minLOD
                    samp_info["max_lod"] = desc.maxLOD
                    samp_info["mip_lod_bias"] = desc.mipLODBias
                except AttributeError:
                    pass

                try:
                    samp_info["border_color"] = [
                        desc.borderColor[0],
                        desc.borderColor[1],
                        desc.borderColor[2],
                        desc.borderColor[3],
                    ]
                except (AttributeError, TypeError):
                    pass

                try:
                    samp_info["compare_function"] = str(desc.compareFunction)
                except AttributeError:
                    pass

                samplers.append(samp_info)
        except Exception as e:
            samplers.append({"error": str(e)})

        return samplers

    def _get_stage_cbuffers(self, controller, pipe, stage, reflection):
        cbuffers = []
        try:
            if not reflection:
                return cbuffers

            for cb in reflection.constantBlocks:
                slot = cb.bindPoint if hasattr(cb, 'bindPoint') else cb.fixedBindNumber
                cb_info = {
                    "slot": slot,
                    "name": cb.name,
                    "byte_size": cb.byteSize,
                    "variable_count": len(cb.variables) if cb.variables else 0,
                    "variables": [],
                }
                if cb.variables:
                    for var in cb.variables:
                        cb_info["variables"].append({
                            "name": var.name,
                            "byte_offset": var.byteOffset,
                            "type": str(var.type.name) if var.type else "",
                        })
                cbuffers.append(cb_info)

        except Exception as e:
            cbuffers.append({"error": str(e)})

        return cbuffers

    def _get_resource_details(self, controller, resource_id):
        details = {}

        try:
            resource_name = self.ctx.GetResourceName(resource_id)
            if resource_name:
                details["resource_name"] = resource_name
        except Exception:
            pass

        for tex in controller.GetTextures():
            if tex.resourceId == resource_id:
                details["type"] = "texture"
                details["width"] = tex.width
                details["height"] = tex.height
                details["depth"] = tex.depth
                details["array_size"] = tex.arraysize
                details["mip_levels"] = tex.mips
                details["format"] = str(tex.format.Name())
                details["dimension"] = str(tex.type)
                details["msaa_samples"] = tex.msSamp
                return details

        for buf in controller.GetBuffers():
            if buf.resourceId == resource_id:
                details["type"] = "buffer"
                details["length"] = buf.length
                return details

        return details
