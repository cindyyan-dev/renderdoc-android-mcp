import json
import sys

path = sys.argv[1]
want = set(int(x) for x in sys.argv[2:])

with open(path, "r", encoding="utf-8") as f:
    data = json.load(f)


def fmt(obj, indent=0):
    pad = "  " * indent
    name = obj.get("name", "?")
    if "v" in obj:
        vs = obj.get("vs")
        val = vs if vs else obj["v"]
        return "%s%s = %s\n" % (pad, name, val)
    s = "%s%s:\n" % (pad, name)
    for c in obj.get("c", []):
        if "truncated" in c:
            s += "%s  ...(+%d more)\n" % (pad, c["truncated"])
        else:
            s += fmt(c, indent + 1)
    return s


for ch in data["chunks"]:
    if ch["i"] in want:
        print("=== chunk %d %s ===" % (ch["i"], ch["n"]))
        if "p" in ch:
            print(fmt(ch["p"]))
        else:
            print("  (no detail captured)")
