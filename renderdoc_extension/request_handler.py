import inspect
import traceback

from .capture_context import ActiveCaptureContext
from .services import (
    ActionService,
    CaptureManager,
    DrawCountsService,
    OverlayService,
    PipelineService,
    SpotlightService,
    TriangleShapeService,
)

METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
SERVER_ERROR = -32000


class RequestHandler:

    def __init__(self, renderdoc_ctx):
        self.ctx = ActiveCaptureContext(renderdoc_ctx)
        invoke = self.ctx.BlockInvoke

        capture = CaptureManager(self.ctx, invoke)
        action = ActionService(self.ctx, invoke)
        pipeline = PipelineService(self.ctx, invoke)
        primitive_counts = DrawCountsService(self.ctx, invoke)
        overlay = OverlayService(self.ctx, invoke)
        spotlight = SpotlightService(self.ctx, invoke)
        shapes = TriangleShapeService(self.ctx, invoke)

        self._methods = {
            "ping": lambda: {"status": "ok", "message": "pong"},
            "get_capture_status": capture.get_capture_status,
            "list_captures": capture.list_captures,
            "open_capture": capture.open_capture,
            "get_frame_summary": action.get_frame_summary,
            "get_draw_calls": action.get_draw_calls,
            "get_draw_call_details": action.get_draw_call_details,
            "detect_vulkan_dynamic_rendering": action.detect_vulkan_dynamic_rendering,
            "get_pipeline_state": pipeline.get_pipeline_state,
            "get_perdraw_primitive_counts": primitive_counts.get_perdraw_primitive_counts,
            "render_overlay": overlay.render_overlay,
            "spotlight": spotlight.spotlight,
            "get_triangle_shapes": shapes.get_triangle_shapes,
        }

    def handle(self, request):
        request_id = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}

        fn = self._methods.get(method)
        if fn is None:
            return self._error(request_id, METHOD_NOT_FOUND, "Method not found: %s" % method)
        if not isinstance(params, dict):
            return self._error(request_id, INVALID_PARAMS, "params must be an object")
        try:
            inspect.signature(fn).bind(**params)
        except TypeError as e:
            return self._error(request_id, INVALID_PARAMS, "%s: %s" % (method, e))

        try:
            return {"id": request_id, "result": fn(**params)}
        except ValueError as e:
            return self._error(request_id, INVALID_PARAMS, str(e))
        except Exception as e:
            traceback.print_exc()
            return self._error(request_id, SERVER_ERROR, str(e))

    @staticmethod
    def _error(request_id, code, message):
        return {"id": request_id, "error": {"code": code, "message": message}}
