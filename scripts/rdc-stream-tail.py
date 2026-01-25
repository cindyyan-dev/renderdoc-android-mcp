import json
import sys

path = sys.argv[1]
start = int(sys.argv[2]) if len(sys.argv) > 2 else 0
end = int(sys.argv[3]) if len(sys.argv) > 3 else 10**9

with open(path, "r", encoding="utf-8") as f:
    data = json.load(f)

for ch in data["chunks"]:
    if start <= ch["i"] <= end:
        print("%4d  %s" % (ch["i"], ch["n"]))
