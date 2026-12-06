#!/usr/bin/env python3
"""Publish bkbfanssv leader stories (+ Dream Team) to Instagram via the Instagram API with Instagram Login,
with the team and player mentions set by the API.

usage:
  python3 publish_story.py out/u18f out/u18m            # real publish, women first (order = argument order)
  python3 publish_story.py out/u18f out/u18m --dry-run  # print what would be published, call nothing
  python3 publish_story.py out/u18m --only 01,08        # just some stories

Each folder holds NN-<cat>.mp4 plus tags.json written by build_leaders.py / build_dreamteam.py:
  {"01-points.mp4": {"handles": ["@team", ...], "players": ["@player"], ...}, "08-dreamteam.mp4": {...}}
Tags = team handles + player handles (confirmed only; they come from handles.md / the photo library).

Per-game content (Oct 17 2026, game/run.py in bkbfanssv-studio): a folder may also hold NN-*.jpg files. tags.json then says
what each one is:
  "01-post.jpg":  {"kind": "post",  "caption": "...", "handles": [...], "positions": {"user": [x, y]}}   feed image post
  "02-story.jpg": {"kind": "story", "handles": [...], "positions": {"user": [x, y]}}                      image story
x/y are 0..1 from the top-left corner (required for a feed image, optional for a story). Videos stay as they were.
A feed image post may also invite up to 3 collaborators (Collab post; rules in collab.py):
  "01-post.jpg":  {"kind": "post", "caption": "...", "handles": [...], "collaborators": ["club"]}
Stories cannot have collaborators: the run stops before publishing anything if a story spec has them. If Instagram
rejects the collaborators (any 4xx on that container request), the post is recreated once without them and the
SUMMARY / published.json note says so.

env (never put the token in a file or a URL):
  IG_TOKEN        Instagram User access token (secret)
  IG_USER_ID      17841478415958357 (@bkbfanssv)
  MEDIA_BASE_URL  public base URL of the repo files (GitHub Pages), e.g. https://nelsonbolanos.github.io/bkbfanssv-publisher
                  The story video is <base>/<folder>/<file>. REQUIRED: Instagram Login stories reject the resumable
                  upload ("The parameter video_url is required", tested Oct 15 2026).
  IG_API_VERSION  optional, default v23.0

Safety:
  - published.json in each folder records what went out; reruns skip those files (no duplicate stories).
  - If creating a container fails because of a tag (e.g. a private account), it is recreated once WITHOUT
    tags (nothing was published yet, so that is safe) and the story is reported as "published without tags".
  - A container that reaches media_publish is never retried blindly.
"""
import json, os, sys, time, glob, urllib.parse, urllib.request, urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import collab

DRY = "--dry-run" in sys.argv
ONLY = None
argv = sys.argv[1:]
if "--only" in argv:
    i = argv.index("--only"); ONLY = set(argv[i + 1].split(",")); del argv[i:i + 2]
dirs = [a for a in argv if not a.startswith("--")]
if not dirs:
    sys.exit(__doc__)

VER = os.environ.get("IG_API_VERSION", "v23.0")
BASE = f"https://graph.instagram.com/{VER}"
UID = os.environ.get("IG_USER_ID", "")
TOKEN = os.environ.get("IG_TOKEN", "")
MEDIA = os.environ.get("MEDIA_BASE_URL", "").rstrip("/")


class ApiError(Exception):
    def __init__(self, code, body): super().__init__(f"HTTP {code}: {body}"); self.code, self.body = code, body


RATE_CODES = ('"code":4,', '"code":17,', '"code":32,', '"code":613,', '"error_subcode":2207051')


def rate_limited(body):
    """Instagram/Meta rate limit (app, user or account level). The request was rejected, nothing happened."""
    b = (body or "").replace(" ", "")
    return "requestlimit" in b.lower() or any(c in b for c in RATE_CODES)


RATE_WAITS = [60, 120, 240, 480, 600]   # up to ~25 min of back-off per request (Oct 16 2026: 18 stories hit code 4)


def call(method, path, data=None, url=None, headers=None, raw=None):
    url = url or f"{BASE}/{path}"
    h = {"Authorization": f"Bearer {TOKEN}"}; h.update(headers or {})
    body = raw
    if method == "POST" and raw is None:
        body = urllib.parse.urlencode(data or {}).encode()
    elif method == "GET" and data:
        url += "?" + urllib.parse.urlencode(data)
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    is_publish = (path or "").endswith("media_publish")
    attempt = rate = 0
    while True:
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")
            if rate_limited(msg) and rate < len(RATE_WAITS):
                # a rate-limited request is rejected outright, so retrying is safe even for media_publish
                print(f"  rate limit, waiting {RATE_WAITS[rate]} s"); time.sleep(RATE_WAITS[rate]); rate += 1; continue
            if e.code >= 500 and attempt < 3 and not is_publish:
                attempt += 1; time.sleep(3 * attempt); continue
            raise ApiError(e.code, msg)
        except urllib.error.URLError as e:
            if attempt < 3 and not is_publish:
                attempt += 1; time.sleep(3 * attempt); continue
            raise ApiError(0, str(e))


def wait_finished(cid, tries=40):
    for _ in range(tries):
        r = call("GET", cid, {"fields": "status_code,status"})
        st = r.get("status_code")
        if st == "FINISHED": return
        if st in ("ERROR", "EXPIRED"): raise ApiError(0, f"container {cid} {st}: {r}")
        time.sleep(15)   # was 5 s: polling is what used up the rate limit
    raise ApiError(0, f"container {cid} not FINISHED after {tries * 15}s")


def tag_list(t):
    out = []
    for h in t.get("handles", []) + t.get("players", []):
        u = h.lstrip("@").lower()
        if u and u not in out: out.append(u)
    return out[:20]


def wait_public(url, tries=24):
    """GitHub Pages can take a minute or two to serve a new file; Instagram fails if it can't download it."""
    for _ in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30) as r:
                if r.status == 200:
                    print(f"  public OK ({r.headers.get('Content-Type')}): {url}"); return
        except urllib.error.HTTPError:
            pass
        time.sleep(10)
    raise ApiError(0, f"video not publicly reachable: {url}")


def user_tags(spec, tags):
    """user_tags payload: with x/y when tags.json has positions (feed images need them), else username only."""
    pos = (spec or {}).get("positions") or {}
    out = []
    for u in tags:
        if u in pos: out.append({"username": u, "x": pos[u][0], "y": pos[u][1]})
        elif (spec or {}).get("kind") != "post": out.append({"username": u})   # a feed image tag without x/y is invalid
    return out


def check_specs(folder, specs):
    """Errors in tags.json (list of strings): collaborators only on feed image posts, valid usernames."""
    err = []
    for name, spec in specs.items():
        if not isinstance(spec, dict) or "collaborators" not in spec: continue
        if not (name.lower().endswith(".jpg") and spec.get("kind") == "post"):
            err.append(f"{folder}/{name}: collaborators are only supported on feed image posts (kind post), not on stories")
        err += [f"{folder}/{name}: {e}" for e in collab.check(spec["collaborators"])]
    return err


COLLAB_DROPPED = {}   # image path -> warning, once Instagram rejected its collaborators (later retries go without)


def create_image(path, tags, spec):
    """Feed image post (kind post: image_url + caption) or image story (kind story: media_type STORIES)."""
    if not MEDIA: raise ApiError(0, "MEDIA_BASE_URL is required for images (image_url)")
    kind = (spec or {}).get("kind", "story")
    p = {"image_url": f"{MEDIA}/{path.lstrip('./')}"}
    if kind == "post": p["caption"] = (spec or {}).get("caption", "")
    else: p["media_type"] = "STORIES"
    ut = user_tags(spec, tags)
    if ut: p["user_tags"] = json.dumps(ut)
    if kind == "post" and path not in COLLAB_DROPPED: collab.add(p, collab.names(spec))
    wait_public(p["image_url"])
    try:
        return call("POST", f"{UID}/media", p)["id"]
    except ApiError as e:
        if not collab.should_retry(p, e.code, e.body) or rate_limited(e.body): raise
        COLLAB_DROPPED[path] = collab.warn(e)
        return call("POST", f"{UID}/media", collab.without(p))["id"]


def create(folder, mp4, tags, spec=None):
    if mp4.lower().endswith(".jpg"): return create_image(mp4, tags, spec)
    p = {"media_type": "STORIES"}
    if tags: p["user_tags"] = json.dumps([{"username": u} for u in tags])
    if MEDIA:
        p["video_url"] = f"{MEDIA}/{mp4.lstrip('./')}"
        wait_public(p["video_url"])
        return call("POST", f"{UID}/media", p)["id"]
    p["upload_type"] = "resumable"
    r = call("POST", f"{UID}/media", p)
    size = os.path.getsize(mp4)
    call("POST", None, url=r["uri"], raw=open(mp4, "rb").read(),
         headers={"Authorization": f"OAuth {TOKEN}", "offset": "0", "file_size": str(size)})
    return r["id"]


if not DRY and not (TOKEN and UID and MEDIA):
    sys.exit("IG_TOKEN, IG_USER_ID and MEDIA_BASE_URL must be set")

report = []

_bad = []
for _d in dirs:
    _tp = os.path.join(_d, "tags.json")
    if os.path.exists(_tp): _bad += check_specs(_d, json.load(open(_tp, encoding="utf-8")))
if _bad:
    sys.exit("tags.json:\n  " + "\n  ".join(_bad))


def quota_now(label):
    """Log Instagram's own counter, to learn how many 'uses' each publication costs (Oct 19: 51/100 yet blocked at ~51)."""
    if DRY: return
    try:
        q = call("GET", f"{UID}/content_publishing_limit", {"fields": "quota_usage,config"})["data"][0]
        print(f"quota {label}: usage {q['quota_usage']} / {q['config']['quota_total']}, published this run: {len(report)}")
    except Exception as ex:
        print(f"(quota {label} unavailable: {str(ex)[:100]})")


def quota_stop(why):
    quota_now("at stop")
    print(f"QUOTA: {why}. Nothing is lost: the folders stay unpublished (no published.json entry) and the next run "
          f"(any READY push or the daily schedule) continues when Instagram frees slots (24 h moving window).")
    if report:
        print("\nSUMMARY")
        for f_, n_, t_, note_ in report: print(f"  {f_}/{n_}: {len(t_)} tags {note_}")
    sys.exit(0)


REMAIN = None
if not DRY:
    try:   # Content Publishing API quota (moving 24 h window): do not start what cannot finish
        _q = call("GET", f"{UID}/content_publishing_limit", {"fields": "quota_usage,config"})["data"][0]
        _tot = int(_q["config"]["quota_total"]); _use = int(_q["quota_usage"])
        # the API reports 100 but Instagram actually blocked at 50/100 used (Oct 19 2026: usage 50, 0 published, error 2207042)
        _cap = int(os.environ.get("IG_REAL_CAP", "50"))
        REMAIN = max(0, min(_tot, _cap) - _use)
        print(f"publishing quota: {_use}/{_tot} used in the last 24 h, {REMAIN} left")
        if REMAIN == 0:
            quota_stop("Instagram publishing quota exhausted")
    except SystemExit:
        raise
    except Exception as ex:
        print(f"(quota check unavailable: {str(ex)[:120]})")
for folder in dirs:
    tp = os.path.join(folder, "tags.json")
    tags_all = json.load(open(tp, encoding="utf-8")) if os.path.exists(tp) else {}
    logp = os.path.join(folder, "published.json")
    done = json.load(open(logp)) if os.path.exists(logp) else {}
    files = sorted(f for f in glob.glob(os.path.join(folder, "[0-9][0-9]-*.mp4")) + glob.glob(os.path.join(folder, "[0-9][0-9]-*.jpg"))
                   if ".silent" not in f and ".tmp" not in f)
    for mp4 in files:
        name = os.path.basename(mp4)
        if ONLY and name[:2] not in ONLY: continue
        if name in done:
            print(f"skip {folder}/{name} (already published {done[name]['at']})"); continue
        spec = tags_all.get(name, {})
        tags = tag_list(spec)
        kind = "video story" if name.endswith(".mp4") else ("feed post" if spec.get("kind") == "post" else "image story")
        if DRY:
            print(f"DRY {folder}/{name}  {kind}  {os.path.getsize(mp4) // 1024} KB  tags={['@' + t for t in tags]}"
                  f"  via={'video_url' if MEDIA else 'resumable upload'}")
            if spec.get("kind") == "post": print("    caption: " + spec.get("caption", "").replace("\n", " | ")[:300])
            if spec.get("collaborators"): print(f"    collaborators: {json.dumps(collab.names(spec))}")
            continue
        note = ""
        if REMAIN is not None and len(report) >= REMAIN:
            quota_stop("quota reached for this window")
        try:
            cid = create(folder, mp4, tags, spec); wait_finished(cid)
        except ApiError as e:
            if not tags or rate_limited(e.body): raise   # rate limit is not a tag problem: keep the tags, stop
            if "video_url" in e.body or "image_url" in e.body or e.code >= 500 and "user" not in e.body.lower():
                raise  # not a tag problem: stop, nothing was published
            print(f"{name}: container failed with tags ({e}); retrying")
            # One bad tag (private profile / invalid user) makes Instagram reject ALL of them (Oct 18: Luz Muñoz's private
            # account cost the whole post its tags). Try dropping one tag at a time; only if that never works, post untagged.
            cid = None
            for drop in tags if len(tags) > 1 else []:
                sub = [t for t in tags if t != drop]
                try:
                    cid = create(folder, mp4, sub, spec); wait_finished(cid)
                except ApiError as e2:
                    if rate_limited(e2.body): raise
                    cid = None; continue
                tags = sub; note = f"published WITHOUT @{drop} (Instagram rejected it: private or invalid; tag error: {str(e)[:120]})"
                print(f"  {name}: posted with {len(sub)} tags, without @{drop}")
                break
            if cid is None:
                tags = []
                note = f"published WITHOUT tags (tag error: {str(e)[:200]})"
                cid = create(folder, mp4, [], spec); wait_finished(cid)
        # 2207027 "Media ID is not available": Instagram sometimes rejects media_publish right after the container
        # reports FINISHED (Dec 6: it stopped all 3 game posts). Rejected = not published, so waiting and retrying is safe.
        for wait in (20, 40, 60, 0):
            try:
                mid = call("POST", f"{UID}/media_publish", {"creation_id": cid})["id"]
                break
            except ApiError as e:
                if "2207042" in e.body or "Media Publish Limit" in e.body:
                    quota_stop("Instagram says: Media Publish Limit Exceeded")
                if "2207027" not in e.body or not wait: raise
                print(f"  {name}: media not ready yet (2207027), retrying in {wait}s")
                time.sleep(wait)
        if mp4 in COLLAB_DROPPED:
            note = (note + "; " if note else "") + f"published WITHOUT collaborators ({COLLAB_DROPPED[mp4]})"
        elif spec.get("kind") == "post" and spec.get("collaborators"):
            note = (note + "; " if note else "") + f"collaborators invited: {', '.join(collab.names(spec))}"
        done[name] = {"media_id": mid, "tags": tags, "note": note, "at": time.strftime("%Y-%m-%d %H:%M")}
        json.dump(done, open(logp, "w"), indent=1)
        report.append((folder, name, tags, note))
        print(f"published {folder}/{name} media={mid} tags={len(tags)} {note}")
        time.sleep(10)

quota_now("after run")
if report:
    print("\nSUMMARY")
    for f, n, t, note in report: print(f"  {f}/{n}: {len(t)} tags {note}")
