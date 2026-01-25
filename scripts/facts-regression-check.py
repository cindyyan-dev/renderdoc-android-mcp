#!/usr/bin/env python3
import json
import os
import subprocess
import sys

LOADOP_MARKER = "load_store_ops_not_exported_by_this_lowlevel_exporter"
VALUE_WHITELIST = ("remote_check_attempts",)


def drift(old, new, path, out, limit=30):
    if len(out) >= limit:
        return
    if isinstance(old, dict):
        if not isinstance(new, dict):
            out.append("%s: dict became %s" % (path, type(new).__name__))
            return
        for k, ov in old.items():
            p = "%s.%s" % (path, k)
            if k not in new:
                out.append("%s: key disappeared" % p)
            else:
                drift(ov, new[k], p, out, limit)
    elif isinstance(old, list):
        if not isinstance(new, list):
            out.append("%s: list became %s" % (path, type(new).__name__))
            return
        if len(old) != len(new):
            out.append("%s: list length %d -> %d" % (path, len(old), len(new)))
            return
        for i, (ov, nv) in enumerate(zip(old, new)):
            drift(ov, nv, "%s[%d]" % (path, i), out, limit)
    else:
        if old != new:
            out.append("%s: %r -> %r" % (path, old, new))


def check_file(repo, facts_path):
    rel = os.path.relpath(os.path.abspath(facts_path), os.path.abspath(repo))
    rel = rel.replace(os.sep, "/")
    try:
        blob = subprocess.run(
            ["git", "-C", repo, "show", "HEAD:" + rel],
            capture_output=True, check=True)
        old = json.loads(blob.stdout.decode("utf-8"))
    except subprocess.CalledProcessError as exc:
        return ("NO_BASELINE", ["git show HEAD:%s failed: %s" % (rel, exc.stderr.decode("utf-8", "replace").strip())])
    with open(facts_path, "r", encoding="utf-8") as f:
        new = json.load(f)

    problems = []

    old_missing = list(old.pop("missing_fields", []))
    new_missing = list(new.pop("missing_fields", []))
    expected = [m for m in old_missing if m != LOADOP_MARKER]
    if sorted(new_missing) not in (sorted(expected), sorted(old_missing)):
        problems.append("missing_fields: %r -> %r (only the loadOp marker may be dropped)"
                        % (old_missing, new_missing))
    for k in VALUE_WHITELIST:
        old.pop(k, None)
        new.pop(k, None)

    drift(old, new, "$", problems)
    return ("PASS" if not problems else "FAIL", problems)


def main(argv):
    if len(argv) < 3 or argv[0] != "--repo":
        print("usage: python facts-regression-check.py --repo <git_repo_root> <facts.json> [<facts.json>...]")
        return 2
    repo = argv[1]
    failures = 0
    for facts_path in argv[2:]:
        status, problems = check_file(repo, facts_path)
        print("[%s] %s" % (status, facts_path))
        for p in problems:
            print("        " + p)
        if status != "PASS":
            failures += 1
    print("regression_check=%s (%d/%d files clean)"
          % ("PASS" if failures == 0 else "FAIL", len(argv[2:]) - failures, len(argv[2:])))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
