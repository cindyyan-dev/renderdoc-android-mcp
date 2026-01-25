import os
import sys
import time
from PySide2 import QtCore, QtWidgets

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import rdmcp_common as common


def describe_result(res):
    parts = [repr(res)]
    for meth in ("OK", "Message"):
        try:
            parts.append("%s=%r" % (meth, getattr(res, meth)()))
        except Exception as exc:
            parts.append("%serr=%r" % (meth, exc))
    return " ".join(parts)


def start_server(params):
    log_path = params["status"]

    def log(msg):
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(str(msg) + "\n")

    with open(log_path, "w", encoding="utf-8") as f:
        f.write("start\n")
    try:
        log("script_loaded")
        hostname = "adb://" + common.resolve_serial(params.get("serial"))
        host = pyrenderdoc.Config().GetRemoteHost(hostname)
        log("host=%r name=%r hostname=%r valid=%r" % (
            host,
            host.Name(),
            host.Hostname(),
            host.IsValid(),
        ))
        log("before running=%r connected=%r busy=%r" % (
            host.IsServerRunning(),
            host.IsConnected(),
            host.IsBusy(),
        ))
        if not host.IsServerRunning():
            res = host.Launch()
            log("launch result: " + describe_result(res))
        for i in range(60):
            QtWidgets.QApplication.processEvents()
            host.CheckStatus()
            log("wait %d: running=%r connected=%r busy=%r" % (
                i,
                host.IsServerRunning(),
                host.IsConnected(),
                host.IsBusy(),
            ))
            if host.IsServerRunning():
                break
            time.sleep(0.5)
    except Exception as exc:
        log("ERROR " + repr(exc))


try:
    start_server(common.load_params())
except common.ParamsError as exc:
    common.report_params_error(exc)

_app = QtWidgets.QApplication.instance()
if _app is not None:
    QtCore.QTimer.singleShot(100, _app.quit)
