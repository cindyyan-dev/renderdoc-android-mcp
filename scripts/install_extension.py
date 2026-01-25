import json
import os
import shutil
import sys
from pathlib import Path

INSTALL_NAME = "renderdoc_android_mcp"
LEGACY_NAME = "renderdoc_mcp_bridge"

REPO_ROOT = Path(__file__).resolve().parent.parent
EXTENSION_SRC = REPO_ROOT / "renderdoc_extension"


def get_extension_dir():
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "qrenderdoc" / "extensions"
        raise RuntimeError("APPDATA is not set; cannot locate the RenderDoc extension folder")
    return Path.home() / ".local" / "share" / "qrenderdoc" / "extensions"


def extension_name():
    try:
        with open(EXTENSION_SRC / "extension.json", "r", encoding="utf-8") as fh:
            return json.load(fh).get("name") or INSTALL_NAME
    except (OSError, ValueError):
        return INSTALL_NAME


def install():
    if not EXTENSION_SRC.exists():
        sys.exit("Error: extension source not found at %s" % EXTENSION_SRC)

    ext_dir = get_extension_dir()
    ext_dir.mkdir(parents=True, exist_ok=True)
    dest = ext_dir / INSTALL_NAME

    if dest.exists():
        print("Removing existing installation at %s" % dest)
        shutil.rmtree(dest)

    shutil.copytree(
        EXTENSION_SRC,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    print("Extension installed to %s" % dest)

    legacy = ext_dir / LEGACY_NAME
    if legacy.exists():
        print("")
        print("WARNING: an older copy of the bridge is installed at %s." % legacy)
        print("  Both copies use the same %TEMP%\\renderdoc_mcp IPC folder, so enable only one of")
        print("  them in Tools > Manage Extensions (this installer leaves the old folder in place).")

    print("")
    print("Restart RenderDoc and enable the extension in:")
    print("  Tools > Manage Extensions > %s" % extension_name())


def uninstall():
    dest = get_extension_dir() / INSTALL_NAME
    if dest.exists():
        shutil.rmtree(dest)
        print("Extension uninstalled from %s" % dest)
    else:
        print("Extension not found at %s" % dest)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "uninstall":
        uninstall()
    else:
        install()
