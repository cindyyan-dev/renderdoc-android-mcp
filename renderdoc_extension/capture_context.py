import os
import re
import subprocess
import time

import renderdoc as rd


SERIAL_ENV = "RENDERDOC_ANDROID_SERIAL"


def _is_busy(message):
    return "busy" in (message or "").lower()


def _single_adb_device():
    try:
        out = subprocess.run(
            ["adb", "devices"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = [line.split() for line in out.splitlines()[1:]]
    serials = [row[0] for row in rows if len(row) >= 2 and row[1] == "device"]
    return serials[0] if len(serials) == 1 else None


def resolve_serial(serial=None):
    serial = (serial or os.environ.get(SERIAL_ENV, "")).strip()
    if serial:
        return serial
    serial = _single_adb_device()
    if serial:
        return serial
    raise ValueError(
        "No Android device serial: pass serial, set %s, or connect exactly one "
        "device (adb devices)" % SERIAL_ENV
    )


class ActiveCaptureContext:

    def __init__(self, ctx):
        self._ctx = ctx
        self._remote_server = None
        self._remote_controller = None
        self._remote_capture_path = None
        self._remote_host = None
        self._remote_api = None
        self._local_capture_path = None


    def IsCaptureLoaded(self):
        return self._remote_capture_path is not None or self._ctx.IsCaptureLoaded()

    def require_capture(self):
        if not self.IsCaptureLoaded():
            raise ValueError("No capture loaded")

    def IsRemoteReplay(self):
        return self._remote_capture_path is not None

    def GetCaptureFilename(self):
        if self._remote_capture_path is not None:
            return self._remote_capture_path
        return self._ctx.GetCaptureFilename()

    def _local_capture_filename(self):
        if self._local_capture_path is not None:
            return self._local_capture_path
        if self._remote_capture_path is None:
            try:
                return self._ctx.GetCaptureFilename()
            except Exception:
                return None
        return None

    def default_out_dir(self):
        local = self._local_capture_filename()
        if not local:
            raise ValueError(
                "out_dir is required: the capture was opened by its device path, so there is "
                "no host capture file to put an 'overlays' folder next to"
            )
        return os.path.join(os.path.dirname(os.path.abspath(local)), "overlays")

    def GetAPIString(self, controller):
        if self._remote_capture_path is not None and self._remote_api:
            return self._remote_api
        return str(controller.GetAPIProperties().pipelineType)


    def BlockInvoke(self, callback):
        if self._remote_controller is not None:
            callback(self._remote_controller)
            return
        if self._remote_capture_path is not None:
            self.run_fresh(callback)
            return
        self._ctx.Replay().BlockInvoke(callback)

    def run_fresh(self, callback):
        if self._remote_capture_path is None:
            self._ctx.Replay().BlockInvoke(callback)
            return

        remote_host = self._remote_host
        remote_capture_path = self._remote_capture_path

        self._close_remote_controller()

        check = None
        for _ in range(30):
            check = rd.CheckRemoteServerConnection(remote_host)
            if check.OK() or not _is_busy(check.Message()):
                break
            time.sleep(0.1)
        if not check.OK():
            raise ValueError("Android remote replay server unavailable: %s" % check.Message())

        connect_result, server = rd.CreateRemoteServerConnection(remote_host)
        if not connect_result.OK():
            raise ValueError(
                "Failed to connect Android remote replay server: %s"
                % connect_result.Message()
            )

        controller = None
        try:
            open_result, controller = server.OpenCapture(
                rd.RemoteServer.NoPreference,
                remote_capture_path,
                rd.ReplayOptions(),
                None,
            )
            if not open_result.OK():
                raise ValueError(
                    "Failed to open Android remote capture %s on %s: %s"
                    % (remote_capture_path, remote_host, open_result.Message())
                )
            self._remote_server = server
            self._remote_controller = controller
            callback(controller)
        finally:
            if self._remote_controller is controller:
                self._remote_controller = None
            if self._remote_server is server:
                self._remote_server = None
            if controller is not None:
                try:
                    server.CloseCapture(controller)
                except Exception:
                    pass
            try:
                server.ShutdownConnection()
            except Exception:
                pass
            time.sleep(0.25)

    def GetAction(self, event_id):
        if self._remote_controller is None:
            return self._ctx.GetAction(event_id)

        def scan(actions):
            for action in actions:
                if action.eventId == event_id:
                    return action
                found = scan(action.children)
                if found is not None:
                    return found
            return None

        return scan(self._remote_controller.GetRootActions())

    def GetResourceName(self, resource_id):
        if self._remote_controller is None:
            return self._ctx.GetResourceName(resource_id)
        for res in self._remote_controller.GetResources():
            if res.resourceId == resource_id:
                return res.name
        return str(resource_id)


    def close(self):
        self._close_remote_controller()
        self._remote_capture_path = None
        self._remote_host = None
        self._remote_api = None
        self._local_capture_path = None

    def _close_remote_controller(self):
        if self._remote_server is not None and self._remote_controller is not None:
            try:
                self._remote_server.CloseCapture(self._remote_controller)
            except Exception:
                pass
        if self._remote_server is not None:
            try:
                self._remote_server.ShutdownConnection()
            except Exception:
                pass
        self._remote_server = None
        self._remote_controller = None

    @staticmethod
    def infer_android_remote_path(capture_path):
        if capture_path.startswith("/"):
            return capture_path
        filename = os.path.basename(capture_path)
        match = re.match(r"^(?P<package>.+?)_\d{4}\.\d{2}\.\d{2}_", filename)
        if not match:
            return None
        return "/sdcard/Android/media/%s/files/RenderDoc/%s" % (match.group("package"), filename)

    def open_local_capture(self, capture_path):
        self.close()
        self._ctx.LoadCapture(capture_path, rd.ReplayOptions(), capture_path, False, True)
        if not self._ctx.IsCaptureLoaded():
            raise ValueError("Failed to load capture (unknown error)")
        self._local_capture_path = capture_path

    def open_android_remote_capture(self, capture_path, serial=None, remote_capture_path=None):
        self.close()
        remote_path = remote_capture_path or self.infer_android_remote_path(capture_path)
        if not remote_path:
            raise ValueError(
                "Could not infer Android remote capture path from %s; pass remote_capture_path"
                % capture_path
            )

        host = "adb://%s" % resolve_serial(serial)
        check = rd.CheckRemoteServerConnection(host)
        if not check.OK():
            raise ValueError("Android remote replay server unavailable: %s" % check.Message())

        connect_result, server = rd.CreateRemoteServerConnection(host)
        if not connect_result.OK():
            raise ValueError(
                "Failed to connect Android remote replay server: %s"
                % connect_result.Message()
            )

        proxies = list(server.LocalProxies())
        supported = [str(x) for x in server.RemoteSupportedReplays()]
        device_can_replay = any("Vulkan" in s for s in supported)
        proxy_id = rd.RemoteServer.NoPreference
        if not device_can_replay:
            for i, proxy in enumerate(proxies):
                if str(proxy) == "Vulkan":
                    proxy_id = i
                    break

        open_result, controller = server.OpenCapture(
            proxy_id, remote_path, rd.ReplayOptions(), None
        )
        if not open_result.OK():
            try:
                server.ShutdownConnection()
            except Exception:
                pass
            raise ValueError(
                "Failed to open Android remote capture %s on %s: %s"
                % (remote_path, host, open_result.Message())
            )

        self._remote_server = server
        self._remote_controller = controller
        self._remote_capture_path = remote_path
        self._remote_host = host
        self._remote_api = "GraphicsAPI.Vulkan"
        self._local_capture_path = None if capture_path.startswith("/") else capture_path
        return {
            "remote_path": remote_path,
            "remote_host": host,
            "remote_supported_replays": supported,
            "local_proxies": [str(x) for x in proxies],
            "selected_proxy": (
                "NoPreference(device)"
                if proxy_id == rd.RemoteServer.NoPreference
                else "local:Vulkan"
            ),
        }
