#!/usr/bin/env python3
"""E4 (phase 3, run B): the Cloudflare KV replies that agent/reader.py (v10.3) relies on, checked LIVE on a TEMPORARY
namespace, with next72h's own reader code. It never touches the production namespace:

  * before any write it reads the namespace's title, which must start with "n72-test-" (made for this check only),
    and the namespace id must differ from CF_KV_NAMESPACE_ID_PROD when that is given;
  * it writes only keys "pending:kvcheck-<random>" / "kept:kvcheck-<random>" and removes them at the end.

    kv_live_check.py --repo PATH_TO_NEXT72H        (environment: CF_ACCOUNT_ID, KV_TEST_NAMESPACE_ID, KV_TEST_TOKEN)

Checks (each printed PASS / FAIL; exit 1 if any fails, exit 2 if the namespace is not a test one: nothing written):
  C1 the namespace is a test namespace             C5 reader._clear: pending -> kept, confirmed, read back, deleted
  C2 a PUT is confirmed ({"success": true})        C6 a PUT with a wrong token is NOT confirmed
  C3 the value reads back the same                 C7 (information) the reply to deleting a missing key
  C4 the key is listed under its prefix            C8 clean-up: no kvcheck key left
KV is eventually consistent: reads and lists are retried for up to 60 s before a FAIL. No token value is printed.
"""
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.cloudflare.com/client/v4"
TITLE_PREFIX = "n72-test-"
WAIT = float(os.environ.get("KV_CHECK_WAIT", "60"))


def _ns_title(acc, ns, tok, opener):
    req = urllib.request.Request("%s/accounts/%s/storage/kv/namespaces/%s" % (API, acc, ns))
    req.add_header("Authorization", "Bearer " + tok)
    with opener(req, timeout=25) as r:
        res = json.loads(r.read().decode("utf-8"))
    if not res.get("success"):
        raise RuntimeError("namespace not readable")
    return str((res.get("result") or {}).get("title", ""))


def until(fn, wait=None):
    end = time.time() + (WAIT if wait is None else wait)
    while True:
        try:
            if fn():
                return True
        except Exception:
            pass
        if time.time() >= end:
            return False
        time.sleep(3)


def main(argv, env, opener=None):
    opener = opener or urllib.request.urlopen
    if len(argv) != 2 or argv[0] != "--repo":
        print("usage: kv_live_check.py --repo PATH_TO_NEXT72H")
        return 2
    acc, ns, tok = (env.get(k, "").strip() for k in ("CF_ACCOUNT_ID", "KV_TEST_NAMESPACE_ID", "KV_TEST_TOKEN"))
    if not (acc and ns and tok):
        print("STOPPED: CF_ACCOUNT_ID, KV_TEST_NAMESPACE_ID and KV_TEST_TOKEN are needed: nothing written")
        return 2
    prod = env.get("CF_KV_NAMESPACE_ID_PROD", "").strip()
    if prod and prod == ns:
        print("STOPPED: KV_TEST_NAMESPACE_ID is the production namespace: nothing written")
        return 2
    try:
        title = _ns_title(acc, ns, tok, opener)
    except Exception as e:
        print("STOPPED: the namespace could not be read (%s): nothing written" % type(e).__name__)
        return 2
    if not title.startswith(TITLE_PREFIX):
        print("STOPPED: the namespace title does not start with %s: not a test namespace, nothing written" % TITLE_PREFIX)
        return 2
    print("PASS C1 test namespace (title starts with %s)" % TITLE_PREFIX)

    sys.path.insert(0, os.path.abspath(argv[1]))
    os.environ.update({"CF_ACCOUNT_ID": acc, "CF_KV_NAMESPACE_ID": ns, "CF_KV_TOKEN": tok})
    from agent import reader as R                      # next72h's own reader code (v10.3)

    ok = True

    def check(name, cond, what):
        nonlocal ok
        ok = ok and bool(cond)
        print("%s %s %s" % ("PASS" if cond else "FAIL", name, what))

    rid = "kvcheck-" + secrets.token_hex(5)
    pkey, kkey = urllib.parse.quote("pending:" + rid, safe=""), urllib.parse.quote("kept:" + rid, safe="")
    entry = {"created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "name": "kv check", "text": "x",
             "about": ""}
    value = json.dumps(entry, separators=(",", ":"))
    exp = int(time.time()) + 3600
    try:
        res = R._kv("PUT", "values/%s?expiration=%d" % (pkey, exp), acc, ns, tok, body=value.encode())
        check("C2", R._confirmed(res), "a PUT is confirmed by {\"success\": true}")
        check("C3", until(lambda: R._same(R._kv("GET", "values/" + pkey, acc, ns, tok), value)), "the value reads back the same")
        check("C4", until(lambda: rid in R._queued_ids(acc, ns, tok, "pending:")), "the key is listed under pending:")
        why = R._clear(rid, datetime.now(timezone.utc), acc, ns, tok)
        check("C5", why is None, "reader._clear moved pending -> kept, confirmed and read back (%s)" % (why or "ok"))
        check("C5b", until(lambda: rid not in R._queued_ids(acc, ns, tok, "pending:")
                           and rid in R._queued_ids(acc, ns, tok, "kept:")), "pending gone and kept listed")
        try:
            bad = R._kv("PUT", "values/%s?expiration=%d" % (pkey, exp), acc, ns, "not-a-valid-token")
            check("C6", not R._confirmed(bad), "a PUT with a wrong token is not confirmed (reply)")
        except urllib.error.HTTPError as e:
            check("C6", True, "a PUT with a wrong token is not confirmed (HTTP %d)" % e.code)
        try:
            miss = R._kv("DELETE", "values/" + urllib.parse.quote("pending:kvcheck-none-" + rid, safe=""), acc, ns, tok)
            print("INFO C7 deleting a missing key: success=%s" % (miss.get("success") if isinstance(miss, dict) else "?"))
        except urllib.error.HTTPError as e:
            print("INFO C7 deleting a missing key: HTTP %d" % e.code)
    finally:
        for k in (pkey, kkey):
            try:
                R._kv("DELETE", "values/" + k, acc, ns, tok)
            except Exception:
                pass
    check("C8", until(lambda: rid not in R._queued_ids(acc, ns, tok, "pending:")
                      and rid not in R._queued_ids(acc, ns, tok, "kept:")), "clean-up: no kvcheck key left")
    print("RESULT %s" % ("ALL PASS" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
