#!/usr/bin/python3 -I -S
"""R4-9 (lockgen only): turn `pip install --dry-run --report` output into a hash-locked requirements file.

    lock_from_report.py REPORT.json > video-tools.lock

Every package becomes `name==version --hash=sha256:...` with the hash pip saw for the exact file it chose. The lock is
refused (exit 1, nothing printed) if any package: has no sha256, is not a wheel (an sdist runs build code while it is
installed), or comes from anything but https. The job then installs with `pip install --require-hashes --no-deps
--only-binary :all: -r video-tools.lock`, so a changed file on the index is refused instead of installed.
"""
import json
import re
import sys

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
VER = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+!_-]{0,63}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")


class Bad(Exception):
    pass


def lock_lines(report):
    if not isinstance(report, dict) or not isinstance(report.get("install"), list) or not report["install"]:
        raise Bad("the report lists nothing to install")
    out, seen = [], set()
    for it in report["install"]:
        meta = it.get("metadata") or {}
        name, ver = str(meta.get("name", "")), str(meta.get("version", ""))
        di = it.get("download_info") or {}
        url = str(di.get("url", ""))
        hashes = (di.get("archive_info") or {}).get("hashes") or {}
        h = str(hashes.get("sha256", ""))
        if not NAME.match(name) or not VER.match(ver):
            raise Bad("a package without a plain name and version")
        if not url.startswith("https://"):
            raise Bad("%s does not come from https" % name)
        if not url.split("#", 1)[0].split("?", 1)[0].endswith(".whl"):
            raise Bad("%s is not a wheel (an sdist would run build code)" % name)
        if not HEX64.match(h):
            raise Bad("%s has no sha256 in the report" % name)
        key = name.lower().replace("_", "-").replace(".", "-")
        if key in seen:
            raise Bad("%s twice" % name)
        seen.add(key)
        if it.get("is_direct"):
            out.append("%s @ %s --hash=sha256:%s" % (name, url.split("#", 1)[0], h))
        else:
            out.append("%s==%s --hash=sha256:%s" % (name, ver, h))
    return sorted(out, key=str.lower)


def main(argv):
    if len(argv) != 1:
        raise Bad("usage: lock_from_report.py REPORT.json")
    try:
        report = json.load(open(argv[0], encoding="utf-8"))
    except (OSError, ValueError):
        raise Bad("report not readable")
    lines = lock_lines(report)
    sys.stdout.write("# made by lockgen (lock_from_report.py); review before committing to next72h ci/video-tools.lock\n"
                     + "\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Bad as e:
        sys.stderr.write("lock_from_report: STOPPED: %s\n" % e)
        sys.exit(1)
