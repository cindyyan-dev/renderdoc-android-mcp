from . import request_handler
from . import socket_server

_server = None

try:
    import qrenderdoc as qrd

    _has_qrenderdoc = True
except ImportError:
    _has_qrenderdoc = False


def register(version, ctx):
    global _server
    handler = request_handler.RequestHandler(ctx)
    _server = socket_server.MCPBridgeServer(handler)
    _server.start()

    if _has_qrenderdoc:
        try:
            ctx.Extensions().RegisterWindowMenu(
                qrd.WindowMenu.Tools, ["MCP Bridge", "Status"], _show_status
            )
        except Exception as e:
            print("[MCP Bridge] Could not register menu: %s" % str(e))

    print("[MCP Bridge] Extension loaded (RenderDoc %s), file IPC in %s"
          % (version, socket_server.IPC_DIR))


def unregister():
    global _server
    if _server:
        _server.stop()
        _server = None
    print("[MCP Bridge] Extension unloaded")


def _show_status(ctx, data):
    if _server and _server.is_running():
        ctx.Extensions().MessageDialog(
            "MCP Bridge is serving requests via file IPC in %s" % socket_server.IPC_DIR,
            "MCP Bridge Status",
        )
    else:
        ctx.Extensions().ErrorDialog("MCP Bridge is not running", "MCP Bridge Status")
