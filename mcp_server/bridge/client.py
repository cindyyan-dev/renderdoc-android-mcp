import json
import os
import tempfile
import time
import uuid
from typing import Any


IPC_DIR = os.path.join(tempfile.gettempdir(), "renderdoc_mcp")
REQUEST_FILE = os.path.join(IPC_DIR, "request.json")
RESPONSE_FILE = os.path.join(IPC_DIR, "response.json")
LOCK_FILE = os.path.join(IPC_DIR, "lock")

DEFAULT_TIMEOUT = 120.0

METHOD_TIMEOUTS = {
    "open_capture": 330.0,
    "get_perdraw_primitive_counts": 900.0,
    "render_overlay": 600.0,
    "spotlight": 1800.0,
    "get_triangle_shapes": 1800.0,
}


class RenderDocBridgeError(Exception):
    pass


class RenderDocBridge:

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        if not os.path.exists(IPC_DIR):
            raise RenderDocBridgeError(
                "RenderDoc MCP bridge not found (no IPC directory %s). Make sure RenderDoc "
                "is running with the RenderDoc MCP Bridge extension loaded." % IPC_DIR
            )

        if timeout is None:
            timeout = METHOD_TIMEOUTS.get(method, DEFAULT_TIMEOUT)

        request_id = str(uuid.uuid4())
        request = {"id": request_id, "method": method, "params": params or {}}

        try:
            if os.path.exists(RESPONSE_FILE):
                os.remove(RESPONSE_FILE)

            with open(LOCK_FILE, "w") as f:
                f.write("lock")
            with open(REQUEST_FILE, "w", encoding="utf-8") as f:
                json.dump(request, f)
            os.remove(LOCK_FILE)

            start_time = time.monotonic()
            while True:
                if os.path.exists(RESPONSE_FILE):
                    try:
                        with open(RESPONSE_FILE, "r", encoding="utf-8") as f:
                            response = json.load(f)
                    except (json.JSONDecodeError, OSError):
                        time.sleep(0.02)
                        continue

                    if response.get("id") != request_id:
                        time.sleep(0.05)
                        continue

                    os.remove(RESPONSE_FILE)

                    if "error" in response:
                        error = response["error"]
                        raise RenderDocBridgeError(f"[{error['code']}] {error['message']}")
                    return response.get("result")

                if time.monotonic() - start_time > timeout:
                    raise RenderDocBridgeError(
                        f"Request timed out after {timeout:.0f}s (method={method})"
                    )
                time.sleep(0.05)

        except RenderDocBridgeError:
            raise
        except Exception as e:
            raise RenderDocBridgeError(f"Communication error: {e}")
