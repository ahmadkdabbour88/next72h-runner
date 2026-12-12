#!/usr/bin/python3 -I -S
"""R4-9 (lockgen only): turn `pip install --dry-run --report` output into a hash-locked requirements file.

    lock_from_report.py REPORT.json [PYPI-REPORT.json] > video-tools.lock
    lock_from_report.py --missing REPORT.json > missing.txt

Some mirrors list a wheel without its hash (download.pytorch.org/whl/cpu lists Jinja2 3.1.6 without "#sha256="), and
pip then reports no sha256 for it. --missing prints those packages as "name==version"; lockgen resolves exactly those
from PyPI alone (--no-deps), and that second report gives their sha256. Only the hash is taken from it, for the same
name and version, from an https wheel; nothing else changes. The proving install (--require-hashes) then fails if the
file pip actually installs does not have that hash.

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


def _items(report):
    if not isinstance(report, dict) or not isinstance(report.get("install"), list) or not report["install"]:
        raise Bad("the report lists nothing to install")
    for it in report["install"]:
        if not isinstance(it, dict):
            raise Bad("a report entry that is not an object")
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
        yield it, name, ver, url, h


def _key(name):
    return name.lower().replace("_", "-").replace(".", "-")


def missing(report):
    """name==version for each package the report gives no sha256 for (direct URLs excluded: they need their own)."""
    out = []
    for it, name, ver, url, h in _items(report):
        if not HEX64.match(h):
            if it.get("is_direct"):
                raise Bad("%s has no sha256 in the report" % name)
            out.append("%s==%s" % (name, ver))
    return out


def pypi_hashes(report):
    """(key, version) -> sha256 from the PyPI-only report; every entry must be a hashed https wheel."""
    got = {}
    for it, name, ver, url, h in _items(report):
        if not HEX64.match(h):
            raise Bad("%s has no sha256 in the PyPI report either" % name)
        got[(_key(name), ver)] = h
    return got


def lock_lines(report, fallback=None):
    out, seen = [], set()
    for it, name, ver, url, h in _items(report):
        if not HEX64.match(h) and fallback is not None and not it.get("is_direct"):
            h = fallback.get((_key(name), ver), "")
        if not HEX64.match(h):
            raise Bad("%s has no sha256 in the report" % name)
        key = _key(name)
        if key in seen:
            raise Bad("%s twice" % name)
        seen.add(key)
        if it.get("is_direct"):
            out.append("%s @ %s --hash=sha256:%s" % (name, url.split("#", 1)[0], h))
        else:
            out.append("%s==%s --hash=sha256:%s" % (name, ver, h))
    return sorted(out, key=str.lower)


def _load(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        raise Bad("report not readable")


def main(argv):
    if len(argv) == 2 and argv[0] == "--missing":
        lines = missing(_load(argv[1]))
        sys.stdout.write("".join(x + "\n" for x in lines))
        return 0
    if len(argv) not in (1, 2) or argv[0].startswith("-"):
        raise Bad("usage: lock_from_report.py REPORT.json [PYPI-REPORT.json] | --missing REPORT.json")
    fallback = pypi_hashes(_load(argv[1])) if len(argv) == 2 else None
    lines = lock_lines(_load(argv[0]), fallback)
    sys.stdout.write("# made by lockgen (lock_from_report.py); review before committing to next72h ci/video-tools.lock\n"
                     + "\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Bad as e:
        sys.stderr.write("lock_from_report: STOPPED: %s\n" % e)
        sys.exit(1)
