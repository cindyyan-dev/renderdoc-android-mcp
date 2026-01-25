import json
import os
import subprocess
import time
import traceback


PARAMS_ENV = "RDMCP_PARAMS"
SERIAL_ENV = "RENDERDOC_ANDROID_SERIAL"


class ParamsError(RuntimeError):
    pass


def load_params():
    path = os.environ.get(PARAMS_ENV, "").strip()
    if not path:
        raise ParamsError("%s is not set; run this script through its PowerShell wrapper or "
                          "point %s at a params json" % (PARAMS_ENV, PARAMS_ENV))
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            params = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ParamsError("cannot read %s=%s: %s" % (PARAMS_ENV, path, exc))
    if not isinstance(params, dict):
        raise ParamsError("%s must hold a json object" % path)
    if not params.get("status"):
        raise ParamsError("%s has no \"status\" path to write the result to" % path)
    params.setdefault("args", {})
    return params


def report_params_error(exc):
    path = os.environ.get(PARAMS_ENV, "").strip()
    if not path:
        return
    try:
        with open(path + ".error.json", "w", encoding="utf-8") as fh:
            json.dump({"status": "failed", "error": str(exc)}, fh, indent=1)
    except OSError:
        pass


def resolve_serial(serial):
    serial = (serial or "").strip() or os.environ.get(SERIAL_ENV, "").strip()
    if serial:
        return serial
    try:
        out = subprocess.run(["adb", "devices"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                             timeout=15).stdout
    except Exception as exc:
        raise RuntimeError("no serial given and `adb devices` failed: %r" % exc)
    devices = [line.split()[0] for line in out.splitlines()[1:] if line.split()[1:2] == ["device"]]
    if len(devices) == 1:
        return devices[0]
    if not devices:
        raise RuntimeError("no adb device is online")
    raise RuntimeError("several adb devices are online (%s); set serial or %s"
                       % (", ".join(devices), SERIAL_ENV))


def open_remote(rd, serial, remote_capture, check_seconds=40, poll_seconds=2.0):
    host = "adb://" + serial
    deadline = time.time() + check_seconds
    while True:
        check = rd.CheckRemoteServerConnection(host)
        if check.OK() or time.time() >= deadline:
            break
        time.sleep(poll_seconds)
    if not check.OK():
        raise RuntimeError("remote check failed: " + check.Message())
    connect_res, server = rd.CreateRemoteServerConnection(host)
    if not connect_res.OK():
        raise RuntimeError("connect failed: " + connect_res.Message())
    try:
        open_res, controller = server.OpenCapture(
            rd.RemoteServer.NoPreference, remote_capture, rd.ReplayOptions(), None)
        if not open_res.OK():
            raise RuntimeError("open failed: " + open_res.Message())
    except Exception:
        close_remote(server, None)
        raise
    return server, controller


def close_remote(server, controller):
    try:
        if server is not None and controller is not None:
            server.CloseCapture(controller)
    except Exception:
        pass
    try:
        if server is not None:
            server.ShutdownConnection()
    except Exception:
        pass


def write_json(path, doc, indent=1):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=indent, ensure_ascii=False, default=str)


def progress_writer(path):
    started = time.time()

    def progress(index, total):
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("%d/%d draws, %.1fs\n" % (index, total, time.time() - started))
        except OSError:
            pass

    return progress


def run_replay_job(rd, schema, job, check_seconds=40, open_capture=True):
    try:
        params = load_params()
    except ParamsError as exc:
        report_params_error(exc)
        return None
    t0 = time.time()
    doc = {
        "schema": schema,
        "capture": {"remote_path": params.get("remote_capture", ""), "replay_host": None},
        "request": params.get("args", {}),
        "status": "failed",
    }
    server = controller = None
    try:
        params["serial"] = resolve_serial(params.get("serial"))
        doc["capture"]["replay_host"] = "adb://" + params["serial"]
        if open_capture:
            server, controller = open_remote(rd, params["serial"], params.get("remote_capture", ""),
                                             check_seconds=check_seconds)
            doc["open_seconds"] = round(time.time() - t0, 1)
        job(controller, params, doc)
        doc["status"] = "success"
    except Exception:
        doc["error"] = traceback.format_exc()
    finally:
        close_remote(server, controller)
        doc["total_seconds"] = round(time.time() - t0, 1)
        write_json(params["status"], doc)
    return doc


def quit_qrenderdoc(delay_ms=100):
    try:
        from PySide2 import QtCore, QtWidgets
        app = QtWidgets.QApplication.instance()
        if app is not None:
            QtCore.QTimer.singleShot(delay_ms, app.quit)
    except Exception:
        pass
