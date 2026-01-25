import datetime
import os

REMOTE_MODES = ("android_remote", "remote", "android")
LOCAL_MODES = ("local", "desktop", "pc")


class CaptureManager:

    def __init__(self, ctx, invoke_fn):
        self.ctx = ctx
        self._invoke = invoke_fn

    def _api_string(self):
        if self.ctx.IsRemoteReplay():
            return self.ctx.GetAPIString(None)
        api = {"value": None}

        def callback(controller):
            try:
                api["value"] = self.ctx.GetAPIString(controller)
            except Exception:
                pass

        try:
            self._invoke(callback)
        except Exception:
            pass
        return api["value"]

    def get_capture_status(self):
        if not self.ctx.IsCaptureLoaded():
            return {"loaded": False}

        result = {
            "loaded": True,
            "api": None,
            "filename": None,
            "replay_mode": "android_remote" if self.ctx.IsRemoteReplay() else "local",
        }
        try:
            result["filename"] = self.ctx.GetCaptureFilename()
        except Exception:
            pass
        result["api"] = self._api_string()
        return result

    def list_captures(self, directory):
        directory = str(directory)
        if not os.path.isdir(directory):
            raise ValueError("Directory not found: %s" % directory)

        captures = []
        try:
            for filename in os.listdir(directory):
                if not filename.lower().endswith(".rdc"):
                    continue
                filepath = os.path.join(directory, filename)
                if os.path.isfile(filepath):
                    stat = os.stat(filepath)
                    captures.append({
                        "filename": filename,
                        "path": filepath,
                        "size_bytes": stat.st_size,
                        "modified_time": datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    })
        except OSError as e:
            raise ValueError("Failed to list directory: %s" % str(e))

        captures.sort(key=lambda x: x["modified_time"], reverse=True)
        return {"directory": directory, "count": len(captures), "captures": captures}

    def open_capture(self, capture_path, replay_mode=None, serial=None, remote_capture_path=None):
        capture_path = str(capture_path)
        replay_mode = replay_mode or "android_remote"

        if not capture_path.startswith("/") and not os.path.isfile(capture_path):
            raise ValueError("Capture file not found: %s" % capture_path)
        if not capture_path.lower().endswith(".rdc"):
            raise ValueError("Invalid file type. Expected .rdc file: %s" % capture_path)

        open_info = {}
        if replay_mode in REMOTE_MODES:
            open_info = self.ctx.open_android_remote_capture(
                capture_path, serial=serial, remote_capture_path=remote_capture_path
            )
            replay_mode = "android_remote"
        elif replay_mode in LOCAL_MODES:
            if capture_path.startswith("/"):
                raise ValueError("Local replay requires a host filesystem path")
            try:
                self.ctx.open_local_capture(capture_path)
            except Exception as e:
                raise ValueError("Failed to open local capture: %s" % str(e))
            replay_mode = "local"
        else:
            raise ValueError("Unknown replay_mode: %s" % replay_mode)

        result = {
            "success": True,
            "capture_path": capture_path,
            "filename": os.path.basename(capture_path),
            "replay_mode": replay_mode,
        }
        result.update(open_info)
        api = self._api_string()
        if api:
            result["api"] = api
        return result
