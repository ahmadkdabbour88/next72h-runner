#!/usr/bin/env python3
"""ci/ytupload.py - job upload of video.yml (R4-6, review 2026-12-09): sends the shorts job make rendered to YouTube.

Run with python3 -I -S. Standard library only, plus ci/artifact.py (an exact copy of next72h's ci/artifact.py) next to
this file. It runs NO video library and installs nothing; the job that runs it holds only the YouTube keys and the video
hand-over key (environment youtube, with a required reviewer: every upload is approved by hand), no GitHub and no
Cloudflare credential.

    ytupload.py --in ARTIFACT --run-id N --attempt N --transport-attempt N --current-attempt N --orig SHA --tree SHA
                --repo OWNER/NAME --sign-pub B64 --transport-eph B64 --out-digest HEX

R4-10: --attempt is the attempt in which job make ran and --transport-attempt the one in which job prep ran (their job
outputs: after "Re-run failed jobs" this job can be in a later attempt, --current-attempt); --out-digest is the digest
of the result folder job push showed (and pushed to the branch the person watched before approving): a hand-over whose
result folder gives another digest is refused before anything is sent. A test hand-over (label video-test) is refused.

Environment: ARTIFACT_KEY (the video hand-over key), YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN; GITHUB_OUTPUT.

It checks the artifact (ci/artifact.py --kind video: key, this run, the make job's commit, safe extraction), reads
out/upload.json (the metadata job make wrote), checks every item strictly (a plain .mp4 name inside out/, a 10-hex id,
ar or en, metadata of the expected shape and sizes), refreshes the access token, uploads each short (resumable upload),
and writes ONE job output: uploaded=<compact JSON list of {"id","lang","yt"}>, for job record_uploads (shorts-log).
Nothing secret is printed: only counts, and the public video ids.

R4-8 (review 2026-12-10, item 1): YouTube itself is the record of what was sent. Every short carries a machine tag
"n72-<id>-<lang>". Before anything is sent, and again right before each short, the channel's latest uploads are read
(channels -> uploads playlist -> videos, about 3 quota units) and a short whose tag is already there is NOT sent
again: it is reported with the id YouTube has, so job record_uploads writes it to the shorts log even when an earlier
run uploaded it but could not record it. If the channel cannot be read (an OAuth grant without a read scope, a network
error, an answer of an unexpected shape), nothing is sent: a failure to read is never taken as "not uploaded yet".
The shorts log in the hand-over is checked too (older uploads than the channel list shows).
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile
import shutil
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import artifact as A  # noqa: E402

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
MAX_ITEMS = 12
MAX_FILE = 95_000_000
NAME_RX = re.compile(r"^[A-Za-z0-9_.-]{1,120}\.mp4$")
ID_RX = re.compile(r"^[0-9a-f]{10}$")
YT_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")


class Stop(Exception):
    pass


CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels?part=contentDetails&mine=true"
ITEMS_URL = "https://www.googleapis.com/youtube/v3/playlistItems?part=contentDetails&maxResults=50&playlistId="
VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos?part=snippet&id="
TAG_RX = re.compile(r"^n72-[0-9a-f]{10}-(ar|en)$")


def tag_of(item):
    return "n72-%s-%s" % (item["id"], item["lang"])


def _get(url, token, opener):
    r = opener(urllib.request.Request(url, headers={"Authorization": "Bearer " + token}), timeout=30)
    try:
        d = json.load(r)
    except ValueError:
        raise Stop("YouTube answered something that is not JSON")
    if not isinstance(d, dict):
        raise Stop("YouTube answered something of an unexpected shape")
    return d


def channel_tags(token, opener):
    """{tag: video id} for the n72 tags among the channel's latest 50 uploads. Any failure stops everything."""
    try:
        ch = _get(CHANNELS_URL, token, opener).get("items")
        if not (isinstance(ch, list) and len(ch) == 1):
            raise Stop("YouTube did not name exactly one channel for this grant")
        pl = ((ch[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        if not (isinstance(pl, str) and re.fullmatch(r"[A-Za-z0-9_-]{10,64}", pl)):
            raise Stop("the channel's uploads list has no usable id")
        items = _get(ITEMS_URL + urllib.parse.quote(pl), token, opener).get("items")
        if not isinstance(items, list):
            raise Stop("the channel's uploads list has an unexpected shape")
        ids = [((x or {}).get("contentDetails") or {}).get("videoId") for x in items]
        if not all(isinstance(v, str) and YT_RX.match(v) for v in ids):
            raise Stop("the channel's uploads list holds an unexpected video id")
        found = {}
        if ids:
            vids = _get(VIDEOS_URL + ",".join(ids), token, opener).get("items")
            if not isinstance(vids, list):
                raise Stop("the channel's videos have an unexpected shape")
            for v in vids:
                vid, tags = (v or {}).get("id"), ((v or {}).get("snippet") or {}).get("tags") or []
                if not (isinstance(vid, str) and YT_RX.match(vid) and isinstance(tags, list)):
                    raise Stop("a video of the channel has an unexpected shape")
                for t in tags:
                    if isinstance(t, str) and TAG_RX.match(t):
                        found.setdefault(t, vid)
        return found
    except Stop:
        raise
    except Exception as e:   # HTTP 403 (a grant without a read scope), network: never "not uploaded"
        raise Stop("the channel's uploads could not be read (%s): nothing is sent" % type(e).__name__)


def with_tag(meta, tag):
    sn = dict(meta["snippet"])
    tags = [t for t in (sn.get("tags") or []) if isinstance(t, str) and not t.startswith("n72-")]
    sn["tags"] = tags + [tag]
    if sum(len(t) + 3 for t in sn["tags"]) > 480:
        raise Stop("an item's tags are too long to carry its machine tag")
    return dict(meta, snippet=sn)


def check_plan(plan, out_dir):
    """The items to send, each checked; anything unexpected stops the whole upload (nothing is sent)."""
    if not isinstance(plan, dict) or plan.get("version") != 1 or not isinstance(plan.get("items"), list):
        raise Stop("upload.json has not the expected shape")
    items = plan["items"]
    if not 1 <= len(items) <= MAX_ITEMS:
        raise Stop("upload.json lists %d items (1 to %d allowed)" % (len(items), MAX_ITEMS))
    seen = set()
    for it in items:
        if not isinstance(it, dict) or set(it) != {"file", "id", "lang", "meta"}:
            raise Stop("an item has not the expected fields")
        f, i, lang, meta = it["file"], it["id"], it["lang"], it["meta"]
        if not (isinstance(f, str) and NAME_RX.match(f) and isinstance(i, str) and ID_RX.match(i) and lang in ("ar", "en")):
            raise Stop("an item has a bad file name, id or language")
        if (f, lang) in seen or ("id", i, lang) in seen:
            raise Stop("an item is listed twice")
        seen.add((f, lang))
        seen.add(("id", i, lang))                  # R4-7: one story in one language is sent once per run
        p = os.path.join(out_dir, f)
        if os.path.islink(p) or not os.path.isfile(p) or not 0 < os.path.getsize(p) <= MAX_FILE:
            raise Stop("an item's file is missing, not a plain file, or too large")
        sn, st = (meta or {}).get("snippet"), (meta or {}).get("status")
        if set(meta) != {"snippet", "status"} or not isinstance(sn, dict) or not isinstance(st, dict):
            raise Stop("an item's metadata has not the expected shape")
        if not (isinstance(sn.get("title"), str) and 0 < len(sn["title"]) <= 100
                and isinstance(sn.get("description"), str) and len(sn["description"]) <= 5000):
            raise Stop("an item's title or description is out of bounds")
        if set(sn) - {"title", "description", "categoryId", "tags", "defaultLanguage", "defaultAudioLanguage"}:
            raise Stop("an item's snippet has unexpected fields")
        if set(st) - {"privacyStatus", "publishAt", "selfDeclaredMadeForKids", "containsSyntheticMedia"} \
           or st.get("privacyStatus") not in ("public", "private") or st.get("containsSyntheticMedia") is not True:
            raise Stop("an item's status has unexpected fields or values")
    return items


def already_sent(dest):
    """R4-7 (item 16): the (story id, language) pairs the shorts log in the hand-over says were already uploaded."""
    p = os.path.join(dest, "logb", "shorts_log.json")
    if not os.path.exists(p):
        return set()
    try:
        log = json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        raise Stop("the shorts log in the hand-over cannot be read")
    if not isinstance(log, dict):
        raise Stop("the shorts log in the hand-over has not the expected shape")
    return {(x.get("id"), x.get("lang")) for v in log.values() if isinstance(v, list) for x in v
            if isinstance(x, dict) and x.get("yt")}


def fix_status(meta, now):
    """A scheduled publish time that is no longer 20 minutes ahead (the upload was approved late) becomes public now."""
    st = dict(meta["status"])
    when = st.get("publishAt")
    if when:
        try:
            t = dt.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            raise Stop("an item's publishAt is not a time")
        if t <= now + dt.timedelta(minutes=20):
            st.pop("publishAt", None)
            st["privacyStatus"] = "public"
    return dict(meta, status=st)


def access_token(env, opener):
    body = urllib.parse.urlencode({"client_id": env["YT_CLIENT_ID"], "client_secret": env["YT_CLIENT_SECRET"],
                                   "refresh_token": env["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode()
    r = opener(urllib.request.Request(TOKEN_URL, body), timeout=30)
    tok = json.load(r).get("access_token")
    if not isinstance(tok, str) or not tok:
        raise Stop("YouTube gave no access token")
    return tok


def send(path, meta, token, opener):
    init = urllib.request.Request(UPLOAD_URL, json.dumps(meta).encode(),
                                  {"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=UTF-8",
                                   "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(os.path.getsize(path))})
    loc = opener(init, timeout=60).headers["Location"]
    if not isinstance(loc, str) or not loc.startswith("https://www.googleapis.com/upload/youtube/"):
        raise Stop("the upload address YouTube gave is not a YouTube upload address")
    with open(path, "rb") as fh:
        put = urllib.request.Request(loc, fh.read(), {"Authorization": "Bearer " + token, "Content-Type": "video/mp4"},
                                     method="PUT")
    vid = json.load(opener(put, timeout=600)).get("id")
    if not (isinstance(vid, str) and YT_RX.match(vid)):
        raise Stop("YouTube gave no video id")
    return vid


def run(args, env, done, opener=None, now=None):
    """Uploads; appends each short sent to DONE at once, so that a later failure still reports the ones already sent."""
    opener = opener or urllib.request.urlopen
    for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"):
        if not env.get(k):
            raise Stop("%s is not set" % k)
    for k in ("PUSH_TOKEN", "NEXT72H_TOKEN", "CLOUDFLARE_API_TOKEN", "CF_PAGES_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        if env.get(k):
            raise Stop("this job must not be given %s" % k)
    work = tempfile.mkdtemp(prefix="ytup-")
    try:
        dest = os.path.join(work, "x")
        # R4-9: the hand-over key of this run, from VIDEO_ARTIFACT_KEY and job make's public half (job make never
        # holds VIDEO_ARTIFACT_KEY)
        att, t_att, cur = int(args["--attempt"]), int(args["--transport-attempt"]), int(args["--current-attempt"])
        A.check_attempts(att, t_att, cur)              # R4-10: prep <= make <= this job's attempt
        hand = A._key_env(A.transport_key(env, int(args["--run-id"]), t_att, args["--repo"], args["--transport-eph"]))
        A.unpack(args["--in"], dest, int(args["--run-id"]), int(args["--attempt"]), args["--orig"],
                 A.DEFAULT_MAX_BYTES, 2000, hand, kind="video", tree=args["--tree"], repo=args["--repo"], label="video",
                 sign_pub=args["--sign-pub"])   # R4-7: only what job make signed (its key: needs.make.outputs.sigpub)
        out_dir = os.path.join(dest, "out")
        want = args["--out-digest"]
        if not re.fullmatch(r"[0-9a-f]{64}", want or ""):
            raise Stop("no upload digest from job push: nothing is sent")
        if not os.path.isdir(out_dir) or A.out_digest(out_dir)[0] != want:   # R4-10: exactly what was approved
            raise Stop("the result folder is not the one job push showed for approval: nothing is sent")
        try:
            plan = json.load(open(os.path.join(out_dir, "upload.json"), encoding="utf-8"))
        except (OSError, ValueError):
            raise Stop("the hand-over holds no readable out/upload.json")
        items = check_plan(plan, out_dir)
        sent = already_sent(dest)
        if any((it["id"], it["lang"]) in sent for it in items):
            raise Stop("an item is already in the shorts log as uploaded: nothing is sent again")
        now = now or dt.datetime.now(dt.timezone.utc)
        token = access_token(env, opener)
        channel_tags(token, opener)                    # R4-8: the channel must be readable before anything is sent
        for it in items:
            tag = tag_of(it)
            meta = with_tag(fix_status(it["meta"], now), tag)
            have = channel_tags(token, opener)         # again right before this short: another run may have sent it
            if tag in have:
                done.append({"id": it["id"], "lang": it["lang"], "yt": have[tag]})
                print("already on YouTube %s %s: https://youtube.com/shorts/%s (not sent again)" % (it["id"], it["lang"], have[tag]))
                continue
            vid = send(os.path.join(out_dir, it["file"]), meta, token, opener)
            done.append({"id": it["id"], "lang": it["lang"], "yt": vid})
            print("uploaded %s %s: https://youtube.com/shorts/%s" % (it["id"], it["lang"], vid))
        return done
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv, env):
    names = ("--in", "--run-id", "--attempt", "--transport-attempt", "--current-attempt", "--orig", "--tree", "--repo",
             "--sign-pub", "--transport-eph", "--out-digest")
    usage = ("usage: ytupload.py --in FILE --run-id N --attempt N --transport-attempt N --current-attempt N --orig SHA "
             "--tree SHA --repo OWNER/NAME --sign-pub B64 --transport-eph B64 --out-digest HEX")
    args, it = {}, iter(argv)
    for a in it:
        if a not in names or a in args:
            raise SystemExit(usage)
        args[a] = next(it, "")
    if len(args) != len(names):
        raise SystemExit(usage)
    done = []
    try:
        run(args, env, done)
        rc = 0
    except A.Refused as e:
        print("upload STOPPED: the hand-over from job make was refused (%s): nothing was sent" % e)
        rc = 1
    except Stop as e:
        print("upload STOPPED: %s" % e)
        rc = 1
    except Exception as e:  # no traceback: it could carry a token or a header
        print("upload FAILED (%s)" % type(e).__name__)
        rc = 1
    out = env.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write("uploaded=%s\n" % json.dumps(done, separators=(",", ":")))
    print("uploaded %d short(s)" % len(done))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
