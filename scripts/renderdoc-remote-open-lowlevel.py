import os
import sys
import traceback
from PySide2 import QtCore, QtWidgets

import renderdoc as rd

_ROOT = os.environ.get("RENDERDOC_MCP_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd())
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

import rdmcp_common as common


def describe_result(res):
    data = {"repr": repr(res), "str": str(res)}
    for name in ("OK", "Message", "Code"):
        try:
            attr = getattr(res, name)
            data[name] = attr() if callable(attr) else attr
        except Exception as exc:
            data[name + "_error"] = repr(exc)
    return data


def probe(params):
    result = {
        "remote_capture": params.get("remote_capture", ""),
        "loaded": False,
        "progress": [],
    }

    def progress(value):
        if len(result["progress"]) < 50:
            result["progress"].append(value)
        return True

    server = None
    controller = None
    try:
        hostname = "adb://" + common.resolve_serial(params.get("serial"))
        result["hostname"] = hostname
        check = rd.CheckRemoteServerConnection(hostname)
        result["check"] = describe_result(check)

        connect_res, server = rd.CreateRemoteServerConnection(hostname)
        result["connect"] = describe_result(connect_res)
        if not connect_res.OK():
            raise RuntimeError("CreateRemoteServerConnection failed: %s" % connect_res.Message())

        result["local_proxies"] = [str(x) for x in server.LocalProxies()]
        result["remote_supported_replays"] = [str(x) for x in server.RemoteSupportedReplays()]

        open_res, controller = server.OpenCapture(
            rd.RemoteServer.NoPreference, params.get("remote_capture", ""), rd.ReplayOptions(), progress)
        result["open"] = describe_result(open_res)
        if not open_res.OK():
            raise RuntimeError("OpenCapture failed: %s" % open_res.Message())

        result["loaded"] = True
        props = controller.GetAPIProperties()
        result["api"] = str(props.pipelineType)
        result["summary"] = {
            "root_action_count": len(controller.GetRootActions()),
            "texture_count": len(controller.GetTextures()),
            "buffer_count": len(controller.GetBuffers()),
        }
    except Exception as exc:
        result["error"] = repr(exc)
        result["traceback"] = traceback.format_exc()
    finally:
        try:
            if server is not None and controller is not None:
                server.CloseCapture(controller)
        except Exception as exc:
            result["close_error"] = repr(exc)
        try:
            if server is not None:
                server.ShutdownConnection()
        except Exception as exc:
            result["shutdown_error"] = repr(exc)
    return result


def main():
    try:
        params = common.load_params()
    except common.ParamsError as exc:
        common.report_params_error(exc)
    else:
        common.write_json(params["status"], probe(params), indent=2)
    QtCore.QTimer.singleShot(100, QtWidgets.QApplication.instance().quit)


QtCore.QTimer.singleShot(0, main)
