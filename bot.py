"""TikTok -> TikTok bot (GitHub Actions). Editing: process.py (Facebook wali, bina kisi badlao ke).
PUBLIC REPO: log mein koi naam, link, token ya error body nahi. Tafseel sirf Google Sheet mein."""
import os, re, sys, json, time
from datetime import datetime, timezone
import requests
from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession

E = os.environ
MAX_PAGES = int(E.get("MAX_PAGES", "40"))
MIN_DUR = int(E.get("MIN_DURATION_SEC", "3"))
MAX_DUR = int(E.get("MAX_DURATION_SEC", "194"))
MAX_FAIL = int(E.get("MAX_FAIL_RETRIES", "2"))
POST_MODE = E.get("POST_MODE", "self_only")          # self_only | inbox
TT = "https://open.tiktokapis.com/v2/"
# In masail mein video "used" ya "failed" nahi gini jati, agle run mein dobara try hogi
LATER = ("spam_risk", "rate_limit", "reached_active_user_cap", "unaudited_client", "privacy_level_option_mismatch",
         "scope_not_authorized", "scope_permission_missed", "access_token_invalid")


class Stop(Exception):
    def __init__(self, result, msg):
        super().__init__(msg)
        self.result = result


def mask(v):
    if v and "\n" not in v:
        print("::add-mask::" + v, flush=True)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_editor():
    """process.py se sirf editing ke functions lo (uska Facebook wala main job nahi chalta)."""
    for k in ("JOB_ID", "DATA_REPO", "DATA_TOKEN"):
        E.setdefault(k, "local")
    src = open("process.py", encoding="utf-8").read()
    head = src.split("# ---------- safety net step ----------")[0]
    tail = src.split("# ---------- main job ----------")[1].split('\nstage = "job"')[0]
    ns = {"__name__": "editor"}
    exec(compile(head + tail, "process.py", "exec"), ns)
    return ns


# ---------- Google Sheet ----------
class Sheet:
    def __init__(self):
        creds = service_account.Credentials.from_service_account_info(
            json.loads(E["GOOGLE_SERVICE_ACCOUNT_JSON"]), scopes=["https://www.googleapis.com/auth/spreadsheets"])
        self.s = AuthorizedSession(creds)
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/%s/values" % E["SHEET_ID"]
        self.head = {}

    def call(self, method, path, **kw):
        for i in range(4):
            r = self.s.request(method, self.base + path, timeout=60, **kw)
            if r.status_code not in (429, 500, 502, 503):
                break
            time.sleep(3 * (i + 1))
        r.raise_for_status()
        return r.json()

    def read(self, tab, required):
        v = self.call("GET", "/" + tab).get("values") or [[]]
        head = self.head[tab] = [str(h).strip() for h in v[0]]
        missing = [h for h in required if h not in head]
        if missing:
            print("Sheet %s mein column nahi: %s" % (tab, ", ".join(missing)))
            sys.exit(1)
        rows = []
        for n, row in enumerate(v[1:], start=2):
            d = {h: str(row[i]).strip() if i < len(row) else "" for i, h in enumerate(head)}
            d["_row"] = n
            rows.append(d)
        return rows

    def update(self, tab, row, values):
        data = []
        for k, val in values.items():
            if k not in self.head[tab]:
                continue
            i, col = self.head[tab].index(k) + 1, ""
            while i:
                i, rem = divmod(i - 1, 26)
                col = chr(65 + rem) + col
            data.append({"range": "%s!%s%d" % (tab, col, row), "values": [[str(val)]]})
        if data:
            self.call("POST", ":batchUpdate", json={"valueInputOption": "RAW", "data": data})

    def append(self, tab, values):
        r = self.call("POST", "/%s:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS" % tab,
                      json={"values": [[str(values.get(h, "")) for h in self.head[tab]]]})
        return int(re.search(r"![A-Z]+(\d+)", r["updates"]["updatedRange"]).group(1))


# ---------- TikTok source (TikWM) ----------
def fetch_videos(username):
    videos, cursor, err, start = [], 0, "Is profile se koi video nahi mili", time.time()
    for _ in range(MAX_PAGES):
        res = None
        for _try in range(3):
            time.sleep(2)
            try:
                j = requests.get("https://api.tikwmapi.com/user/posts", timeout=60, headers={"x-tikwmapi-key": E["TIKWM_KEY"]},
                                 params={"unique_id": username, "count": 35, "cursor": cursor}).json()
                if j.get("code") == 0:
                    res = j
                    break
                err = "TikWM: " + str(j.get("msg"))[:150]
            except Exception as e:
                err = "TikWM request failed: " + type(e).__name__
        if not res:
            break
        data = res.get("data") or {}
        videos += data.get("videos") or []
        if not data.get("hasMore") or data.get("cursor") is None or time.time() - start > 300:
            break
        cursor = data["cursor"]
    if not videos:
        raise Stop("SKIPPED", err)
    return videos


def pick(videos, username, history):
    """Pehle latest, warna sab se viral, phir us se kam viral. Purani-nayi ki koi limit nahi."""
    done, fails = set(), {}
    for h in history:
        vid, res = h.get("source_video_id", ""), h.get("result", "").upper()
        if res == "FAILED":
            fails[vid] = fails.get(vid, 0) + 1
        elif res != "WAIT":
            done.add(vid)

    def url(u):
        return "" if not u else u if u.startswith("http") else "https://www.tikwm.com/" + u.lstrip("/")

    items = {}
    for v in videos:
        media = url(v.get("play")) or url(v.get("hdplay"))
        dur = int(v.get("duration") or 0)
        if not v.get("video_id") or v.get("images") or not media or (dur and not MIN_DUR <= dur <= MAX_DUR):
            continue
        n = lambda k: int(v.get(k) or 0)
        topic = re.sub(r"#\w+|@[\w.]+|https?://\S+", "", str(v.get("title") or ""))
        items[str(v["video_id"])] = {
            "key": "tt_%s" % v["video_id"], "media": media, "created": n("create_time"), "plays": n("play_count"),
            "score": n("play_count") + 2 * n("digg_count") + 3 * n("comment_count") + 5 * n("share_count") + 2 * n("collect_count"),
            "url": "https://www.tiktok.com/@%s/video/%s" % (username, v["video_id"]),
            "topic": " ".join(topic.split())[:160]}
    ok = lambda v: v["key"] not in done and fails.get(v["key"], 0) < MAX_FAIL
    newest = max(items.values(), key=lambda v: v["created"], default=None)
    if newest and ok(newest):
        return dict(newest, reason="LATEST")
    best = max(filter(ok, items.values()), key=lambda v: v["score"], default=None)
    return dict(best, reason="VIRAL") if best else None


# ---------- Caption ----------
def caption_for(page, topic, transcript):
    prompt = """Write ONE short, human, searchable TikTok caption.
ACCOUNT NICHE (tone only): %s
VIDEO TOPIC (facts): %s
SPOKEN WORDS (facts): %s
Never invent events, people, reactions or results. If the facts are only filler, write a broad niche caption.
Exactly 2 emojis. Then exactly 6 unique hashtags on the same line: 4 from #fyp #foryou #foryoupage #viral #viralvideo #trending #tiktok #xyzbca and 2 about the real topic.
Return ONLY JSON: {"caption": "..."}""" % (page, topic, transcript[:700])
    text = ""
    for i in range(4):
        try:
            r = requests.post("https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-lite-latest:generateContent",
                              headers={"x-goog-api-key": E["GEMINI_API_KEY"]}, timeout=60,
                              json={"contents": [{"parts": [{"text": prompt}]}]})
            out = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            text = json.loads(re.search(r"\{.*\}", out, re.S).group(0))["caption"]
            break
        except Exception:
            time.sleep(5 * (i + 1))
    tags = list(dict.fromkeys(t.lower() for t in re.findall(r"#\w+", text)))[:6]
    for t in ("#fyp", "#foryou", "#viral", "#trending", "#tiktok", "#foryoupage"):
        if len(tags) < 6 and t not in tags:
            tags.append(t)
    body = " ".join(re.sub(r"#\w+", "", text).split()) or topic or (page + " Moments")
    return (body + " " + " ".join(tags))[:2200]


# ---------- TikTok destination ----------
def tt(path, token, body=None):
    r = requests.post(TT + path, timeout=60, json=body,
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json; charset=UTF-8"})
    j = r.json()
    code = (j.get("error") or {}).get("code", "")
    if code != "ok":
        later = any(k in code for k in LATER)
        hint = " (TikTok account Private karein)" if "unaudited" in code else ""
        raise Stop("WAIT" if later else "FAILED", "TikTok %s: %s%s" % (code, (j.get("error") or {}).get("message", "")[:150], hint))
    return j.get("data") or {}


def refresh(sheet, a):
    j = requests.post(TT + "oauth/token/", timeout=30, data={
        "client_key": a["dest_client_key"], "client_secret": a["dest_client_secret"],
        "grant_type": "refresh_token", "refresh_token": a["dest_refresh_token"]}).json()
    if not j.get("access_token"):
        raise Stop("TOKEN_INVALID", "Token refresh fail: %s %s" % (j.get("error"), str(j.get("error_description"))[:150]))
    mask(j["access_token"])
    mask(j.get("refresh_token"))
    # naya refresh token FORAN sheet mein, warna agli dafa login toot sakta hai
    sheet.update("Sheet1", a["_row"], {"dest_access_token": j["access_token"],
                                       "dest_refresh_token": j.get("refresh_token") or a["dest_refresh_token"]})
    return j["access_token"]


def send(upload_url, path):
    size = os.path.getsize(path)
    chunk, count = plan(size)
    with open(path, "rb") as f:
        for i in range(count):
            first = i * chunk
            data = f.read(chunk if i < count - 1 else size - first)
            r = requests.put(upload_url, data=data, timeout=600, headers={
                "Content-Type": "video/mp4", "Content-Range": "bytes %d-%d/%d" % (first, first + len(data) - 1, size)})
            if r.status_code not in (200, 201, 206):
                raise Stop("FAILED", "Video upload HTTP %d" % r.status_code)


def plan(size):
    if size <= 64_000_000:
        return size, 1
    return 10 * 1024 * 1024, size // (10 * 1024 * 1024)


def process_account(sheet, ed, a, history, info):
    token = refresh(sheet, a)
    mode = (a.get("post_mode") or POST_MODE).lower()
    max_sec = int(E.get("MAX_SEC", "180"))
    if mode != "inbox":                       # edit par waqt lagane se pehle account check
        c = tt("post/publish/creator_info/query/", token)
        if "SELF_ONLY" not in c.get("privacy_level_options", []):
            raise Stop("WAIT", "SELF_ONLY option nahi mila")
        max_sec = min(max_sec, int(c.get("max_video_post_duration_sec") or max_sec))

    m = re.search(r"@([A-Za-z0-9._]+)", a["source_tiktok_url"]) or re.fullmatch(r"([A-Za-z0-9._]+)", a["source_tiktok_url"])
    if not m:
        raise Stop("FAILED", "source_tiktok_url ghalat hai")
    v = pick(fetch_videos(m.group(1)), m.group(1), [h for h in history if h["account_key"] == a["account_key"]])
    if not v:
        raise Stop("SKIPPED", "Koi nayi video nahi")
    info.update(v)

    for f in ("source.mp4", "edited.mp4", "audio.wav", "cap.ass", "stats.txt"):
        if os.path.exists(f):
            os.remove(f)
    ed["MAX_SEC"] = max_sec
    try:
        ed["download"](v["media"], "source.mp4")
        transcript, words = ed["transcribe"]("source.mp4")
        regions = []
        if ed["OCR_BLUR"]:
            try:
                regions = ed["find_text_regions"]("source.mp4")
            except Exception:
                print("ocr skipped")
        try:
            ed["edit_pro"]("source.mp4", "edited.mp4", a.get("page_name", ""), v["topic"], words, transcript, regions)
        except Exception:
            print("pro edit fail, blur ke baghair / basic edit")
            try:
                ed["edit_pro"]("source.mp4", "edited.mp4", a.get("page_name", ""), v["topic"], words, transcript, [])
            except Exception:
                ed["edit_basic"]("source.mp4", "edited.mp4", a.get("page_name", ""), v["topic"])
    except Exception as e:
        raise Stop("FAILED", "Download/edit fail: " + str(e)[:200])

    info["caption"] = caption_for(a.get("page_name", ""), v["topic"], transcript)
    # Upload se PEHLE row, taake run beech mein ruk jaye to video dobara na jaye
    info["row"] = sheet.append("History", history_row(a, info, "PUBLISHING", "Agar yahin atki ho to TikTok check karein", mode))
    size = os.path.getsize("edited.mp4")
    chunk, count = plan(size)
    source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}
    if mode == "inbox":
        d = tt("post/publish/inbox/video/init/", token, {"source_info": source})
    else:
        d = tt("post/publish/video/init/", token, {"source_info": source, "post_info": {
            "title": info["caption"], "privacy_level": "SELF_ONLY",
            "disable_comment": False, "disable_duet": False, "disable_stitch": False}})
    info["publish_id"] = d["publish_id"]
    send(d["upload_url"], "edited.mp4")

    for _ in range(20):
        time.sleep(int(E.get("POLL_SEC", "15")))
        try:
            s = tt("post/publish/status/fetch/", token, {"publish_id": d["publish_id"]})
        except Exception:
            continue
        if s.get("status") == "PUBLISH_COMPLETE":
            return "PUBLISHED", "Upload ho gayi (Only me)" if mode != "inbox" else "Post ho gayi", mode
        if s.get("status") == "SEND_TO_USER_INBOX":
            return "SENT_TO_INBOX", "TikTok app ke inbox mein kholein, caption sheet se paste karke Post karein", mode
        if s.get("status") == "FAILED":
            raise Stop("FAILED", "TikTok publish failed: " + str(s.get("fail_reason"))[:150])
    return "PUBLISHED_UNVERIFIED", "Abhi processing; dobara upload nahi hogi", mode



def history_row(a, info, result, msg, mode):
    return {"posted_at": now(), "account_key": a["account_key"], "page_name": a.get("page_name", ""),
            "source_video_id": info.get("key", ""), "source_video_url": info.get("url", ""),
            "tiktok_publish_id": info.get("publish_id", ""), "result": result, "result_message": msg,
            "selection_reason": info.get("reason", ""), "play_count": info.get("plays", ""),
            "caption": info.get("caption", ""), "privacy_level": "INBOX" if mode == "inbox" else "SELF_ONLY"}


def main():
    for k in ("GOOGLE_SERVICE_ACCOUNT_JSON", "SHEET_ID", "TIKWM_KEY", "GEMINI_API_KEY"):
        if not E.get(k):
            print("Secret missing: " + k)
            return 1
    ed = load_editor()
    sheet = Sheet()
    need = ["account_key", "source_tiktok_url", "dest_client_key", "dest_client_secret", "dest_refresh_token"]
    accounts = [a for a in sheet.read("Sheet1", need + ["dest_access_token"])
                if all(a[k] for k in need)
                and a.get("status", "").upper() not in ("PAUSED", "STOP", "STOPPED", "OFF", "DISABLED", "INACTIVE")]
    history = sheet.read("History", ["account_key", "source_video_id", "result"])
    for a in accounts:
        for k in ("dest_client_secret", "dest_refresh_token", "dest_access_token"):
            mask(a[k])
    print("Accounts: %d" % len(accounts), flush=True)
    problems = 0
    for n, a in enumerate(accounts, 1):
        info, mode = {}, (a.get("post_mode") or POST_MODE).lower()
        try:
            result, msg, mode = process_account(sheet, ed, a, history, info)
        except Stop as e:
            result, msg = e.result, str(e)
        except Exception as e:
            result, msg = "ERROR", type(e).__name__
        print("Account #%d: %s" % (n, result), flush=True)
        problems += result in ("FAILED", "ERROR", "TOKEN_INVALID")
        try:
            if info.get("row"):
                sheet.update("History", info["row"], {"result": result, "result_message": msg[:300],
                                                      "tiktok_publish_id": info.get("publish_id", "")})
            elif result == "FAILED" and info.get("key"):
                sheet.append("History", history_row(a, info, result, msg[:300], mode))
            sheet.update("Sheet1", a["_row"], {"last_run": now(), "last_result": result, "last_message": msg[:300]})
        except Exception:
            print("Account #%d: sheet update fail" % n)
            problems += 1
    return 1 if problems else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("Run ruk gaya: " + type(e).__name__)
        sys.exit(1)
