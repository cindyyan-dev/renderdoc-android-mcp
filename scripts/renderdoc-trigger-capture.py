import os
import sys
import time

import renderdoc
from PySide2 import QtCore, QtWidgets

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import rdmcp_common as common

CLIENT_NAME = "RenderDocAndroidMCP"


def trigger(params):
    log_path = params["status"]

    def log(msg):
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(str(msg) + "\n")

    def pump(tc, seconds, label):
        saw_new_capture = False
        deadline = time.time() + seconds
        while time.time() < deadline:
            msg = tc.ReceiveMessage(None)
            typ = getattr(msg, "type", None)
            if typ != renderdoc.TargetControlMessageType.Noop:
                log(
                    f"{label}: type={typ!r} windows={getattr(msg, 'capturableWindowCount', None)!r} "
                    f"progress={getattr(msg, 'capProgress', None)!r} api={tc.GetAPI()!r}"
                )
            if typ == renderdoc.TargetControlMessageType.NewCapture:
                saw_new_capture = True
            QtWidgets.QApplication.processEvents()
            time.sleep(0.25)
        return saw_new_capture

    with open(log_path, "w", encoding="utf-8") as f:
        f.write("start\n")
    try:
        url = "adb://" + common.resolve_serial(params.get("serial"))
        ident = 0
        deadline = time.time() + 30
        while time.time() < deadline:
            ident = renderdoc.EnumerateRemoteTargets(url, 0)
            log(f"enumerate={ident!r}")
            if isinstance(ident, int) and ident:
                break
            QtWidgets.QApplication.processEvents()
            time.sleep(1)
        if not ident:
            raise RuntimeError("no target ident")

        tc = renderdoc.CreateTargetControl(url, ident, CLIENT_NAME, True)
        if tc is None:
            raise RuntimeError("no target control")

        for i in range(40):
            log(f"wait {i}: connected={tc.Connected()} target={tc.GetTarget()!r} api={tc.GetAPI()!r} pid={tc.GetPID()}")
            if tc.GetAPI():
                break
            tc.ReceiveMessage(None)
            QtWidgets.QApplication.processEvents()
            time.sleep(0.5)

        pump(tc, 2, "pre")
        log("TriggerCapture")
        tc.TriggerCapture(1)
        log("TriggerCapture returned")
        saw_new_capture = pump(tc, 45, "post")
        log(f"saw_new_capture={saw_new_capture}")
    except Exception as e:
        log("ERROR " + repr(e))


try:
    trigger(common.load_params())
except common.ParamsError as exc:
    common.report_params_error(exc)

QtCore.QTimer.singleShot(100, QtWidgets.QApplication.instance().quit)
