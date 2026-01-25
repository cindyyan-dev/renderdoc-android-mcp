import json
import os
import traceback
import tempfile

from PySide2.QtCore import QObject, QTimer


IPC_DIR = os.path.join(tempfile.gettempdir(), "renderdoc_mcp")
REQUEST_FILE = os.path.join(IPC_DIR, "request.json")
RESPONSE_FILE = os.path.join(IPC_DIR, "response.json")
LOCK_FILE = os.path.join(IPC_DIR, "lock")


class MCPBridgeServer(QObject):

    def __init__(self, handler, parent=None):
        super(MCPBridgeServer, self).__init__(parent)
        self.handler = handler
        self._timer = None
        self._running = False

        os.makedirs(IPC_DIR, exist_ok=True)

    def start(self):
        self._running = True

        self._cleanup_files()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_request)
        self._timer.start(100)

        print("[MCP Bridge] File-based IPC server started")
        print("[MCP Bridge] IPC directory: %s" % IPC_DIR)
        return True

    def stop(self):
        self._running = False
        if self._timer:
            self._timer.stop()
            self._timer = None
        self._cleanup_files()
        print("[MCP Bridge] Server stopped")

    def is_running(self):
        return self._running

    def _cleanup_files(self):
        for f in [REQUEST_FILE, RESPONSE_FILE, LOCK_FILE]:
            try:
                if os.path.exists(f):
                    os.remove(f)
            except Exception:
                pass

    def _poll_request(self):
        if not self._running:
            return

        if not os.path.exists(REQUEST_FILE):
            return

        if os.path.exists(LOCK_FILE):
            return

        try:
            with open(REQUEST_FILE, "r", encoding="utf-8") as f:
                request = json.load(f)

            os.remove(REQUEST_FILE)

            try:
                response = self.handler.handle(request)
            except Exception as e:
                traceback.print_exc()
                response = {
                    "id": request.get("id"),
                    "error": {"code": -32603, "message": str(e)}
                }

            tmp_file = RESPONSE_FILE + ".tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(response, f, default=str)
            os.replace(tmp_file, RESPONSE_FILE)

        except Exception as e:
            print("[MCP Bridge] Error processing request: %s" % str(e))
            traceback.print_exc()
