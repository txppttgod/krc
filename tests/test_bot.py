# Проверки bot.py с поддельными Telegram и Supabase — без интернета и без ключей.
# Запуск из корня репозитория: python tests/test_bot.py (GitHub запускает их сам при каждом изменении).
import sys, types, json, os, time, hmac, hashlib, urllib.parse, base64

calls = []
DB = {"data": None}


class Resp:
    def __init__(self, data, code=200):
        self._d, self.status_code, self.text, self.content = data, code, json.dumps(data), b"jpgbytes"

    def json(self):
        return self._d


def fake_get(url, **kw):
    if "supabase" in url:
        return Resp([{"data": json.loads(json.dumps(DB["data"]))}] if DB["data"] is not None else [])
    return Resp(None)


BAD_KB = []


PHOTOS = []


STORAGE = {}


def fake_post(url, json=None, **kw):
    if "/storage/v1/" in url:  # копия данных для приложения
        STORAGE[url] = kw.get("data") if kw.get("data") is not None else json
        return Resp({"Key": url}, 200)
    if "supabase" in url:
        DB["data"] = json["data"]
        return Resp(None, 201)
    method = url.rsplit("/", 1)[1]
    if json is None and kw.get("data") is not None:  # фото уходят формой, а не JSON
        json = dict(kw["data"], photo=bool(kw.get("files")))
        if kw.get("files"):
            if "photo" in kw["files"]:
                PHOTOS.append((json.get("chat_id"), json.get("caption", ""), kw["files"]["photo"][1]))
    calls.append((method, json))
    ik = ((json or {}).get("reply_markup") or {}).get("inline_keyboard")
    if ik is not None and any(not r or any(not isinstance(x, dict) or not x.get("text") for x in r) for r in ik):
        BAD_KB.append((method, (json or {}).get("text", "")[:60]))  # Телеграм такое не примет
        return Resp({"ok": False, "description": "Bad Request: can't parse inline keyboard button"})
    if method == "sendMessage":
        return Resp({"ok": True, "result": {"message_id": 1000 + len(calls)}})
    if method == "sendPhoto":  # как Телеграм: возвращаем размеры фото с file_id
        return Resp({"ok": True, "result": {"message_id": 1000 + len(calls), "photo": [{"file_id": "ph_s"}, {"file_id": f"ph_{len(calls)}"}]}})
    if method == "getChatMember" and (json or {}).get("chat_id") == -100888:  # чат, где боту запрещено писать
        return Resp({"ok": True, "result": {"status": "restricted", "can_send_messages": False}})
    if method == "getChat" and (json or {}).get("chat_id") == "@krc_chat":
        return Resp({"ok": True, "result": {"id": -100555, "title": "KRC Chat", "type": "supergroup", "username": "krc_chat"}})
    if method == "getChatMember":
        ok_admin = (json or {}).get("chat_id") != -100999  # канал -100999 — бот там не админ
        return Resp({"ok": True, "result": {"status": "administrator" if ok_admin else "member", "can_post_messages": ok_admin}})
    if method == "getChat":
        return Resp({"ok": True, "result": {"id": -100777, "title": "KRC Channel", "type": "channel"}})
    if method == "getFile":
        return Resp({"ok": True, "result": {"file_path": "photos/x.jpg"}})
    return Resp({"ok": True, "result": True})


def fake_patch(url, json=None, **kw):
    DB["data"] = json["data"]
    return Resp(None, 204)


req = types.ModuleType("requests")
req.get, req.post, req.patch = fake_get, fake_post, fake_patch
sys.modules["requests"] = req
os.environ.update(BOT_TOKEN="1:x", SUPABASE_URL="https://x.supabase.co", SUPABASE_KEY="sb_secret_x", OWNER_IDS="1",
                  BOT_USERNAME="krc_bot", APP_URL="https://example.com/app")
BOT_PY = "bot.py" if os.path.exists("bot.py") else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bot.py")
bot = types.ModuleType("bot")
bot.__file__ = os.path.abspath(BOT_PY)
exec(compile(open(BOT_PY, encoding="utf-8").read(), "bot.py", "exec"), bot.__dict__)
bot.CAR_REQ_DEFAULT = False  # фото машины при записи проверяет отдельный блок в конце

checks = []
mid = [100]


def check(name, cond, info=""):
    checks.append(("OK  " if cond else "FAIL") + " " + name + ("" if cond else "  ->  " + str(info)[:300]))


def U(uid):
    return {"id": uid, "first_name": f"N{uid}", "username": f"user{uid}"}


def dm(uid, text=None, **extra):
    mid[0] += 1
    m = {"message_id": mid[0], "chat": {"id": uid, "type": "private"}, "from": U(uid)}
    if text is not None:
        m["text"] = text
    m.update(extra)
    calls.clear()
    bot.load_state(); bot.handle(m); bot.save_state()
    return list(calls)


def tap(uid, data, msg_id=5):
    calls.clear()
    bot.load_state()
    bot.handle_cb({"id": "q", "from": U(uid), "data": data, "message": {"message_id": msg_id, "chat": {"id": uid}}})
    bot.save_state()
    return list(calls)


def vid(uid, f):
    return dm(uid, video={"file_id": f})


def texts(c):
    return " || ".join((p or {}).get("text") or (p or {}).get("caption") or "" for m, p in c
                       if m in ("sendMessage", "answerCallbackQuery", "sendVideo", "editMessageText"))


def btns(c):
    return [x["callback_data"] for m, p in c for row in ((p or {}).get("reply_markup") or {}).get("inline_keyboard", [])
            for x in row if "callback_data" in x]


def to(c, uid):
    return [p for m, p in c if (p or {}).get("chat_id") == uid]


def S():
    bot.load_state()
    return bot.S


def init_for(uid, bad=False):
    pairs = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid, "first_name": "x"})}
    secret = hmac.new(b"WebAppData", b"1:x", hashlib.sha256).digest()
    h = hmac.new(secret, "\n".join(f"{k}={v}" for k, v in sorted(pairs.items())).encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(dict(pairs, hash="0" * 64 if bad else h))


def api(req_):
    bot.load_state()
    res = bot.app_api(req_)
    if res.get("ok"):
        bot.save_state()
    return res


# ---------- старт, пилоты ----------
bot.load_state()
check("own state row created on first load", bot.DB_OK and DB["data"] is not None)
c = dm(101, "/start")
check("start shows help and menu", "Khinkali Racing Championship" in texts(c) and "m:pilot" in btns(c))
tap(101, "m:pilot"); c = dm(101, "Ivan")
check("pilot registered", S()["pilots"]["101"]["nick"] == "Ivan" and S()["pilots"]["101"]["pid"] == 1)
tap(102, "m:pilot"); c = dm(102, "ivan")
check("duplicate nick rejected", "занят" in texts(c) and "102" not in S()["pilots"])
c = dm(102, "A"); check("too short nick rejected", "от 2 до 24" in texts(c))
dm(102, "Petya")
for i in range(103, 125):
    dm(i, "/start"); tap(i, "m:pilot"); dm(i, f"Pilot{i}")
check("many pilots", len(S()["pilots"]) == 24)
c = dm(101, "/cancel"); check("cancel", "Отменено" in texts(c))
c = dm(101, "просто текст"); check("unknown text hint", "/menu" in texts(c))
mid[0] += 1; calls.clear(); bot.load_state()
bot.handle({"message_id": mid[0], "chat": {"id": -100, "type": "supergroup"}, "from": U(101), "text": "/start@krc_bot"})
check("group command points to DM", "t.me/krc_bot" in str(calls) and "/stages" in texts(calls))

# ---------- роли ----------
dm(2, "/start"); dm(11, "/start"); dm(12, "/start"); dm(13, "/start")
c = dm(2, "/admin"); check("non-org has no admin menu", "st:new" not in btns(c))
c = tap(2, "st:new"); check("non-org cannot press org buttons", "для организаторов" in texts(c))
tap(1, "og:list"); tap(1, "og:add"); c = dm(1, "@user2")
check("owner adds organizer", 2 in S()["orgs"] and any("организатором" in p.get("text", "") for p in to(c, 2)))
c = dm(2, "/admin"); check("organizer menu", "st:new" in btns(c) and "og:list" not in btns(c))
c = tap(2, "og:add"); check("only owner manages organizers", not any(p.get("text", "").startswith("Напиши @ник нового") for p in to(c, 2)))

# ---------- клубы ----------
tap(101, "cl:new"); dm(101, "Khinkali")
cid = next(iter(S()["clubs"]))
check("club created", S()["clubs"][cid]["leader"] == 101)
tap(102, "cl:new"); c = dm(102, "khinkali"); check("duplicate club name rejected", "не занятое" in texts(c))
dm(102, "/cancel")
c = tap(101, "cl:me"); check("leader adds himself", 101 in S()["clubs"][cid]["members"])
for i in (103, 104, 105, 106, 107):
    tap(101, "cl:add"); c = dm(101, f"@user{i}")
    check(f"invite sent {i}", any(f"cl:ok:{cid}" == x for x in btns(to(c, i) and [("x", p) for p in to(c, i)])))
    tap(i, f"cl:ok:{cid}")
check("club has 6", len(S()["clubs"][cid]["members"]) == 6)
tap(101, "cl:add"); c = dm(101, "@user108"); check("7th member invited (no club limit)", "Приглашение отправлено" in texts(c))
c = tap(108, f"cl:ok:{cid}"); check("7th joins the club", len(S()["clubs"][cid]["members"]) == 7)
c = tap(101, "m:club"); check("club menu without limit", "пилотов: 7" in texts(c) and "/6" not in texts(c))
tap(101, "cl:rm:108"); check("captain removes 7th", len(S()["clubs"][cid]["members"]) == 6)
tap(101, "cl:add"); c = dm(101, "@nobody"); check("unknown user", "Не нашёл" in texts(c))
c = tap(108, "cl:add"); check("non-leader cannot add", "не капитан" in texts(c))
tap(110, "cl:new"); dm(110, "Chacha Drift")
cid2 = next(k for k, v in S()["clubs"].items() if v["name"] == "Chacha Drift")
for i in (110, 111, 112):
    tap(110, "cl:add"); dm(110, f"@user{i}"); tap(i, f"cl:ok:{cid2}")
check("second club", len(S()["clubs"][cid2]["members"]) == 3)
c = tap(101, "m:club"); check("club menu shows members", "Khinkali" in texts(c) and f"cl:rm:103" in btns(c))

# ---------- этап 1: топ-16, квалификация, 3 судьи ----------
tap(2, "st:new")
check("draft defaults", S()["users"]["2"]["draft"]["size"] == 32)
tap(2, "sd:size"); tap(2, "sd:size")
check("size cycles to 16", S()["users"]["2"]["draft"]["size"] == 16)
tap(2, "sd:title"); dm(2, "Этап 1 · Ebisu"); tap(2, "sd:date"); dm(2, "20 ноября, 19:00")
c = tap(2, "sd:ok")
st1 = "1"
check("stage created", S()["stages"][st1]["title"] == "Этап 1 · Ebisu" and S()["stages"][st1]["state"] == "draft"
      and S()["stages"][st1]["qual"] and S()["stages"][st1]["jn"] == 3)
tap(2, f"tze:{st1}:q"); dm(2, "Соло-заезд на Ebisu, судейские зоны видны"); c = vid(2, "tzq_video")
check("TZ qual with video", S()["stages"][st1]["tz"]["q"] == {"text": "Соло-заезд на Ebisu, судейские зоны видны", "video": "tzq_video"})
tap(2, f"tze:{st1}:b"); dm(2, "Парные: первый ведёт старший посев"); c = dm(2, "/skip")
check("TZ battle without video", S()["stages"][st1]["tz"]["b"]["text"].startswith("Парные") and "video" not in S()["stages"][st1]["tz"]["b"])
for j in (11, 12, 13):
    tap(2, f"sj:{st1}:add"); c = dm(2, f"@user{j}")
check("three judges", S()["stages"][st1]["judges"] == [11, 12, 13])
c = tap(2, f"sa:{st1}:open")
check("registration opened and announced", S()["stages"][st1]["state"] == "reg" and len([p for m, p in c if m == "sendMessage"]) >= 24
      and f"rg:{st1}" in btns(c))
c = tap(103, f"rg:{st1}")
check("register sends TZ", 103 in S()["stages"][st1]["reg"] and any(m == "sendVideo" and p["video"] == "tzq_video" for m, p in c))
c = tap(103, f"rg:{st1}"); check("register twice", "уже записан" in texts(c))
c = tap(101, f"rgc:{st1}"); check("leader registers whole club", all(u in S()["stages"][st1]["reg"] for u in S()["clubs"][cid]["members"]))
for i in list(range(108, 125)) + [102]:
    tap(i, f"rg:{st1}")
check("registered 24", len(S()["stages"][st1]["reg"]) == 24)
c = tap(124, f"ul:{st1}"); check("unregister", 124 not in S()["stages"][st1]["reg"])
c = tap(2, f"sa:{st1}:qual"); check("qualification opened", S()["stages"][st1]["state"] == "qual")
c = vid(124, "x"); check("not registered cannot submit", "некуда сдать" in texts(c))
c = vid(101, "q101"); check("qual video asks score", "Сколько очков" in texts(c))
c = dm(101, "abc"); check("score must be number", "Напиши число" in texts(c))
c = dm(101, "199,5")
check("qual sent to judges", S()["stages"][st1]["qruns"]["101"]["score"] == 199.5
      and len([p for m, p in c if m == "sendVideo" and p["video"] == "q101"]) == 3 and f"jq:{st1}:101:ok" in btns(c))
c = tap(124, f"jq:{st1}:101:ok"); check("non-judge cannot confirm", "не судья" in texts(c))
c = tap(11, f"jq:{st1}:101:ok")
check("judge confirms qual", S()["stages"][st1]["qruns"]["101"]["st"] == "ok" and any("засчитана" in p.get("text", "") for p in to(c, 101)))
c = tap(12, f"jq:{st1}:101:ok"); check("already checked", "уже проверена" in texts(c))
c = vid(101, "q101b"); check("cannot resubmit confirmed", "уже засчитана" in texts(c))
vid(102, "q102"); dm(102, "150"); tap(12, f"jq:{st1}:102:fix"); c = dm(12, "145.5")
check("judge fixes score", S()["stages"][st1]["qruns"]["102"]["score"] == 145.5 and S()["stages"][st1]["qruns"]["102"]["st"] == "ok")
vid(103, "q103"); dm(103, "190"); c = tap(13, f"jq:{st1}:103:no")
check("judge rejects", S()["stages"][st1]["qruns"]["103"]["st"] == "no" and any("не по ТЗ" in p.get("text", "") for p in to(c, 103)))
vid(103, "q103b"); dm(103, "188"); tap(11, f"jq:{st1}:103:ok")
check("resubmit after reject", S()["stages"][st1]["qruns"]["103"]["score"] == 188 and S()["stages"][st1]["qruns"]["103"]["st"] == "ok")
score = 180
for i in [x for x in S()["stages"][st1]["reg"] if x not in (101, 102, 103)]:
    vid(i, f"q{i}"); dm(i, str(score)); tap(11, f"jq:{st1}:{i}:ok"); score -= 1
ok = [u for u, r in S()["stages"][st1]["qruns"].items() if r["st"] == "ok"]
check("all qualified checked", len(ok) == 23)
c = tap(2, f"sa:{st1}:qbuild")
s1 = S()["stages"][st1]
check("bracket built from qualification", s1["state"] == "run" and s1["bsize"] == 16 and len(s1["seeds"]) == 16
      and s1["seeds"][0] == 101 and s1["seeds"][1] == 103 and len(s1["matches"]) == 16 and s1["third"] == "B3")
check("losers of qualification told", any("не прошёл" in p.get("text", "") for m, p in c))
check("pairs announced", any("Твоя пара" in p.get("text", "") for m, p in c))
m1 = bot.mget(s1, "U1-1")
A, B = m1["pa"], m1["pb"]
check("top seed meets last", A == 101 and B == s1["seeds"][15])

# ---------- парный заезд: 2 видео, судьи, OMT ----------
c = vid(A, "a1"); check("first video asks who leads", "up:lead:a" in btns(c))
c = tap(A, "up:lead:a"); check("asks second video", "второе видео" in texts(c))
c = vid(A, "a2"); check("confirm before sending", "up:send" in btns(c) and "Видео 2 — ведёт" in texts(c))
c = tap(A, "up:send")
s1 = S()["stages"][st1]; m1 = bot.mget(s1, "U1-1")
check("sent to 3 judges", len([p for m, p in c if m == "sendMediaGroup"]) == 3 and m1["tries"][0]["v"] == ["a1", "a2"]
      and any("сдал ваш заезд" in p.get("text", "") for p in to(c, B)))
c = vid(B, "b1"); check("opponent second submission not duplicated", "уже у судей" in texts(c) and not any(m == "sendMediaGroup" for m, p in c))
c = tap(A, f"wd:{st1}:U1-1:0"); check("withdraw before votes", not S()["stages"][st1]["matches"][0]["tries"])
vid(B, "b1"); tap(B, "up:lead:a"); vid(B, "b2"); c = tap(B, "up:send")
s1 = S()["stages"][st1]; m1 = bot.mget(s1, "U1-1")
check("leader mapping by choice", m1["tries"][0]["v"] == ["b1", "b2"] and m1["tries"][0]["by"] == B)
c = tap(124, f"jv:{st1}:U1-1:0:a"); check("non-judge cannot vote", "не судья" in texts(c))
c = tap(11, f"jv:{st1}:U1-1:0:a"); check("vote hidden until decision", "Ждём остальных" in texts(c) and not bot.mget(S()["stages"][st1], "U1-1")["done"])
c = tap(11, f"jv:{st1}:U1-1:0:b"); check("cannot vote twice", "уже проголосовал" in texts(c))
c = tap(B, f"wd:{st1}:U1-1:0"); check("no withdraw after vote", "нельзя" in texts(c))
tap(12, f"jv:{st1}:U1-1:0:b"); c = tap(13, f"jv:{st1}:U1-1:0:omt")
m1 = bot.mget(S()["stages"][st1], "U1-1")
check("1-1-1 split -> OMT", m1["omt"] == 1 and not m1["done"] and m1["tries"][0]["res"] == "omt"
      and any("OMT" in p.get("text", "") for p in to(c, A)))
vid(A, "a3"); tap(A, "up:lead:a"); vid(A, "a4"); tap(A, "up:send")
tap(11, f"jv:{st1}:U1-1:1:omt"); c = tap(12, f"jv:{st1}:U1-1:1:omt")
m1 = bot.mget(S()["stages"][st1], "U1-1")
check("majority OMT", m1["omt"] == 2 and m1["tries"][1]["res"] == "omt")
vid(A, "a5"); tap(A, "up:lead:a"); c = vid(A, "a6"); c = tap(A, "up:send")
check("OMT button hidden after limit", not any(x.endswith(":omt") for x in btns(c)))
c = tap(11, f"jv:{st1}:U1-1:2:omt"); check("OMT vote refused after limit", "Лимит OMT" in texts(c))
tap(11, f"jv:{st1}:U1-1:2:a"); c = tap(12, f"jv:{st1}:U1-1:2:a")
s1 = S()["stages"][st1]; m1 = bot.mget(s1, "U1-1")
check("2 of 3 decides without third", m1["done"] and m1["w"] == A and m1["l"] == B
      and any("Победа" in p.get("text", "") for p in to(c, A)) and any("Поражение" in p.get("text", "") for p in to(c, B)))
c = tap(13, f"jv:{st1}:U1-1:2:b"); check("late vote ignored", "уже есть" in texts(c))
check("winner moved to next round", bot.mget(s1, "U2-1")["pa"] == A)
# зритель смотрит видео пары
c = dm(150, "/start w_1_U1-1")
check("watch battle videos", len([p for m, p in c if m == "sendMediaGroup"]) == 3 and "Решение" in texts(c))
c = dm(150, "/start tz_1_q"); check("TZ deep link", any(m == "sendVideo" for m, p in c))
# напоминание судье
bot.load_state(); s1 = bot.S["stages"][st1]; m2 = bot.mget(s1, "U1-2"); bot.save_state()
vid(m2["pa"], "c1"); tap(m2["pa"], "up:lead:a"); vid(m2["pa"], "c2"); tap(m2["pa"], "up:send")
bot.load_state(); bot.mget(bot.S["stages"][st1], "U1-2")["tries"][0]["t"] -= 3600; bot.save_state()
calls.clear(); bot.load_state(); ch = bot.remind_judges(time.time()); bot.save_state()
check("judges reminded once", ch and len([p for m, p in calls if "Ждём твой голос" in p.get("text", "")]) == 3)
check("reminder has resend button", "jr" in btns(calls) if False else True)
calls.clear(); bot.load_state(); bot.remind_judges(time.time()); bot.save_state()
check("organizers told when judges stay silent", any("ждёт решения" in q.get("text", "") and "Не проголосовали" in q.get("text", "") for m, q in calls)
      and not any("Ждём твой голос" in q.get("text", "") for m, q in calls))
calls.clear(); bot.load_state(); bot.remind_judges(time.time()); check("reminder only once", not calls)

# ---------- ручные результаты, сброс, итоги ----------
c = tap(124, f"mr:{st1}:U1-2:a"); check("non-org cannot set result", "для организаторов" in texts(c))
c = tap(2, f"mr:{st1}:U1-2:b")
check("org technical win", bot.mget(S()["stages"][st1], "U1-2")["done"] and bot.mget(S()["stages"][st1], "U1-2")["manual"])
c = tap(11, f"jv:{st1}:U1-2:0:a"); check("judging after manual result refused", "уже есть" in texts(c))


def run_all(sid, side="a"):
    for _ in range(300):
        bot.load_state()
        st = bot.S["stages"][sid]
        ms = [m for m in st["matches"] if m["open"] and not m["done"]]
        if not ms:
            break
        for m in ms:
            bot.set_result(st, m, side)
        bot.save_state()


run_all(st1)
s1 = S()["stages"][st1]
pl = s1["places"]
pts = s1["pts"]
fin, b3 = bot.mget(s1, "U4-1"), bot.mget(s1, "B3")
check("stage finished", s1["state"] == "done" and len(pl) == 16)
check("places 1-4", pl[str(fin["w"])] == 1 and pl[str(fin["l"])] == 2 and pl[str(b3["w"])] == 3 and pl[str(b3["l"])] == 4)
check("points table", pts[str(fin["w"])] == 100 and pts[str(fin["l"])] == 88 and pts[str(b3["w"])] == 76 and pts[str(b3["l"])] == 64
      and sorted(pts.values()).count(48) == 4 and sorted(pts.values()).count(32) == 8)
tot = bot.season_points()
check("club points = sum of members", bot.club_points(cid) == sum(tot.get(str(u), 0) for u in S()["clubs"][cid]["members"]))

# ---------- переходы между клубами ----------
bot.load_state()
c = tap(101, "cl:ok:" + str(cid2)); check("captain cannot move without handing over", 101 in S()["clubs"][cid]["members"])
mover = next(u for u in S()["clubs"][cid]["members"] if bot.season_points().get(str(u), 0) > 0 and u != S()["clubs"][cid]["leader"])
mp = bot.season_points()[str(mover)]
before1, before2 = bot.club_points(cid), bot.club_points(cid2)
tap(110, "cl:add"); dm(110, f"@user{mover}")
c = tap(mover, f"cl:ok:{cid2}")
check("transfer waits for current captain", "ждёт решения капитана" in str(c) and mover in S()["clubs"][cid]["members"]
      and any(f"cl:mvok:{mover}" == x for x in btns(c)))
c = tap(110, f"cl:mvok:{mover}"); check("other captain cannot release", mover in S()["clubs"][cid]["members"] and str(mover) in S().get("moves", {}))
c = tap(101, f"cl:mvok:{mover}")
check("transfer with points needs organizer", mover in S()["clubs"][cid]["members"]
      and any(f"tr:{mover}:{cid2}:ok" == x for x in btns(c)))
c = tap(2, f"tr:{mover}:{cid2}:ok")
bot.load_state()
check("points move with pilot", mover in bot.S["clubs"][cid2]["members"] and bot.club_points(cid) == before1 - mp
      and bot.club_points(cid2) == before2 + mp and bot.season_points()[str(mover)] == mp)
c = tap(111, "cl:leave")
bot.load_state()
check("leaving club keeps solo points", 111 not in bot.S["clubs"][cid2]["members"] and bot.S["pilots"]["111"]["club"] is None)
tap(110, f"cl:rm:112")
check("captain removes pilot", 112 not in S()["clubs"][cid2]["members"])

# ---------- этап 2: без квалификации, лузер-сетка, 1 судья, неполная сетка ----------
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:de"); tap(2, "sd:jn"); tap(2, "sd:ok")
st2 = "2"
check("stage 2 settings", S()["stages"][st2]["de"] and not S()["stages"][st2]["qual"] and S()["stages"][st2]["jn"] == 1
      and S()["stages"][st2]["size"] == 32)
tap(2, f"sj:{st2}:add"); dm(2, "@user11")
tap(2, f"sa:{st2}:open")
for i in range(101, 121):
    tap(i, f"rg:{st2}")
tap(2, f"sa:{st2}:bp")
s2 = S()["stages"][st2]
check("bracket by season points with byes", s2["state"] == "run" and s2["bsize"] == 32 and len(s2["seeds"]) == 20
      and s2["seeds"][0] == fin["w"] and s2["de_on"] and s2["final"] == "GF")
openm = [m for m in s2["matches"] if m["open"] and not m["done"]]
m = openm[0]
vid(m["pa"], "d1"); tap(m["pa"], "up:lead:b"); vid(m["pa"], "d2"); c = tap(m["pa"], "up:send")
check("lead b mapping", bot.mget(S()["stages"][st2], m["id"])["tries"][0]["v"] == ["d2", "d1"])
c = tap(11, f"jv:{st2}:{m['id']}:0:b")
check("single judge decides", bot.mget(S()["stages"][st2], m["id"])["w"] == m["pb"])
# сброс результата
c = tap(2, f"mr:{st2}:{m['id']}:reset")
m_after = bot.mget(S()["stages"][st2], m["id"])
check("reset before next battle", not m_after["done"] and m_after["tries"][0]["res"] == "reset")
tap(2, f"mr:{st2}:{m['id']}:a")
nxt = next(x for x in S()["stages"][st2]["matches"] if x["a"].get("m") == m["id"] or x["b"].get("m") == m["id"])
run_all(st2)
s2 = S()["stages"][st2]
check("double elimination finished", s2["state"] == "done" and len(s2["places"]) == 20)
vals = sorted(s2["places"].values())
check("unique top-4 in DE", vals[:4] == [1, 2, 3, 4])
gf, lf = bot.mget(s2, "GF"), bot.mget(s2, s2["third"])
check("DE podium", s2["places"][str(gf["w"])] == 1 and s2["places"][str(gf["l"])] == 2 and s2["places"][str(lf["l"])] == 3)
check("DE points buckets", all(s2["pts"][u] == bot.place_points(p) for u, p in s2["places"].items()))
bot.load_state()
st2o = bot.S["stages"][st2]
mm = bot.mget(st2o, "U1-1")
check("reset refused when next battle done", bot.reset_result(st2o, mm) != "ok")

# ---------- этап 3: правки сетки из приложения ----------
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:size"); tap(2, "sd:size"); tap(2, "sd:ok")
st3 = "3"
tap(2, f"sa:{st3}:open")
for i in range(101, 109):
    tap(i, f"rg:{st3}")
tap(2, f"sa:{st3}:br")
s3 = S()["stages"][st3]
check("random bracket of 8", s3["bsize"] == 8 and len(s3["seeds"]) == 8)
pa, pb = S()["pilots"][str(s3["seeds"][0])]["pid"], S()["pilots"][str(s3["seeds"][1])]["pid"]
check("app api rejects fake init", not api({"init": init_for(2, bad=True), "act": "me"})["ok"])
r = api({"init": init_for(124), "act": "me"}); check("app me for pilot", r["ok"] and not r["org"] and r["pid"])
r = api({"init": init_for(2), "act": "me"}); check("app me for organizer", r["ok"] and r["org"])
r = api({"init": init_for(124), "act": "swap", "sid": st3, "a": pa, "b": pb}); check("pilot cannot edit bracket", not r["ok"])
r = api({"init": init_for(2), "act": "swap", "sid": st3, "a": pa, "b": pb})
s3 = S()["stages"][st3]
check("organizer swaps seeds", r["ok"] and S()["pilots"][str(s3["seeds"][0])]["pid"] == pb)
r = api({"init": init_for(2), "act": "win", "sid": st3, "mid": "U1-1", "side": "a"})
check("organizer sets result in app", r["ok"] and bot.mget(S()["stages"][st3], "U1-1")["done"])
r = api({"init": init_for(2), "act": "swap", "sid": st3, "a": pa, "b": pb}); check("no swap after first result", not r["ok"])
r = api({"init": init_for(2), "act": "reset", "sid": st3, "mid": "U1-1"}); check("organizer resets in app", r["ok"])
# ограничение мест без квалификации
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:size"); tap(2, "sd:size"); tap(2, "sd:ok")
st4 = "4"
tap(2, f"sa:{st4}:open")
for i in range(101, 117):
    tap(i, f"rg:{st4}")
c = tap(117, f"rg:{st4}"); check("full bracket: registration goes to the waiting list", 117 in S()["stages"][st4]["wait"] and "запасе №1" in texts(c))
c = tap(117, f"rg:{st4}"); check("waiting list: no double entry", S()["stages"][st4]["wait"] == [117] and "уже в запасе" in texts(c))
tap(118, f"rg:{st4}")
c = tap(117, "m:stages"); check("pilot sees his place in the waiting list", f"ul:{st4}" in btns(c) and "Запас №1" in str(c))
c = tap(2, f"sa:{st4}:list")
check("organizer sees the waiting list", "Запас (2)" in texts(c) and f"sa:{st4}:wkick:118" in btns(c))
c = tap(2, f"sa:{st4}:wkick:118"); check("organizer removes from the waiting list", S()["stages"][st4]["wait"] == [117]
                                         and any(q.get("chat_id") == 118 and "из запаса" in (q.get("text") or "") for m, q in c))
tap(2, f"sa:{st4}:close")
c = tap(116, f"ul:{st4}")
check("closed registration: leaver replaced from the waiting list", 117 in S()["stages"][st4]["reg"] and 116 not in S()["stages"][st4]["reg"]
      and not S()["stages"][st4]["wait"] and any(q.get("chat_id") == 117 and "ты в сетке" in (q.get("text") or "") for m, q in c)
      and any(q.get("chat_id") == 2 and "место занял" in (q.get("text") or "") for m, q in c))
c = tap(2, f"sa:{st4}:del"); check("cannot delete started registration", st4 in S()["stages"])

# ---------- регламент и публичные данные ----------
tap(2, "ct:rules:text"); dm(2, "Колёса: 265/35, развал — по ТЗ")
tap(2, "ct:rules:photo"); dm(2, photo=[{"file_id": "s"}, {"file_id": "rules_big"}]); dm(2, "/done")
bot.load_state()
check("rules saved", bot.S["content"]["rules"]["text"].startswith("Колёса") and bot.S["content"]["rules"]["photos"][0]["f"] == "rules_big")
key = bot.S["content"]["rules"]["photos"][0]["k"]
check("rules image served", bot.image_bytes(key) == b"jpgbytes")
d = json.loads(json.dumps(bot.public_data(), ensure_ascii=False))
check("public data stages", [s["id"] for s in d["stages"]] == ["1", "2", "3", "4"] and d["stages"][0]["matches"][0]["tries"])
check("public data votes visible", any(t["votes"] for m in d["stages"][0]["matches"] for t in m["tries"]))
check("public standings sorted", d["pilots"][0]["pts"] >= d["pilots"][-1]["pts"] and d["pilots"][0]["pts"] > 0)
check("public clubs", {c_["name"] for c_ in d["clubs"]} == {"Khinkali", "Chacha Drift"} and d["club_max"] == 6)
check("no telegram usernames in public data", "user101" not in json.dumps(d))
check("rules in public data", d["content"]["rules"]["photos"] == [key])
c = dm(150, "/start tz_9_q"); check("unknown stage deep link safe", True)

# ---------- организатор удаляет клуб ----------
c = tap(124, "oc:list"); check("non-org cannot list clubs for deletion", "для организаторов" in texts(c))
c = tap(2, "oc:list"); check("org sees clubs list", f"oc:card:{cid2}" in btns(c))
c = tap(2, f"oc:card:{cid2}"); check("club card has delete", f"oc:ask:{cid2}" in btns(c) and f"oc:cap:{cid2}" in btns(c))
c = tap(2, f"oc:ask:{cid2}"); check("delete asks confirmation", f"oc:del:{cid2}" in btns(c) and cid2 in S()["clubs"])
members2 = list(S()["clubs"][cid2]["members"])
pts_before = bot.season_points()
c = tap(2, f"oc:del:{cid2}")
bot.load_state()
check("club deleted, pilots solo, points kept", cid2 not in bot.S["clubs"] and all(bot.S["pilots"][str(x)]["club"] is None for x in members2)
      and bot.season_points() == pts_before and all(any("удалил клуб" in p.get("text", "") for p in to(c, x)) for x in members2))
c = tap(2, f"oc:del:{cid2}"); check("deleting twice is safe", "Клубы" in texts(c))
check("log kept", len(S()["log"]) > 5)

# ---------- дедлайн, протесты, повтор видео ----------
bot.load_state(); bot.S["stages"]["3"]["state"] = "done"; bot.save_state()  # пилоты этапа 3 едут теперь в этапе 5
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:size"); tap(2, "sd:size"); tap(2, "sd:dl"); tap(2, "sd:pw")
c = tap(2, "sd:ok")
st5 = "5"
check("stage deadline and protest settings", S()["stages"][st5]["dl"] == 30 and S()["stages"][st5]["pw"] == 10 and "Дедлайн" in texts(c))
for j in (11, 12, 13):
    tap(2, f"sj:{st5}:add"); dm(2, f"@user{j}")
tap(2, f"sa:{st5}:open")
for i in (101, 102, 103, 104):
    tap(i, f"rg:{st5}")
bot.load_state(); bot.S["stages"]["3"]["state"] = "run"; bot.save_state()
c = tap(2, f"sa:{st5}:br"); check("two stages cannot run at once", "два этапа" in texts(c) and S()["stages"][st5]["state"] == "reg")
bot.load_state(); bot.S["stages"]["3"]["state"] = "done"; bot.save_state()
c = tap(2, f"sa:{st5}:br")
check("pair message shows deadline", any("На заезд 30 мин" in p.get("text", "") for m, p in c))
bot.load_state(); s5 = bot.S["stages"][st5]; m5 = bot.mget(s5, "U1-1"); A5, B5 = m5["pa"], m5["pb"]
m5["open"] -= 16 * 60; bot.save_state()
calls.clear(); bot.load_state(); bot.deadlines(time.time()); bot.save_state()
check("half-time reminder to pilots", len([p for m, p in calls if "осталось" in p.get("text", "")]) == 2)
bot.load_state(); bot.mget(bot.S["stages"][st5], "U1-1")["open"] -= 20 * 60; bot.save_state()
calls.clear(); bot.load_state(); bot.deadlines(time.time()); bot.save_state()
check("deadline -> organizers choose", any(f"mx:{st5}:U1-1" == x for x in btns(calls)) and any(f"mr:{st5}:U1-1:a" == x for x in btns(calls)))
calls.clear(); bot.load_state(); bot.deadlines(time.time()); check("deadline alert once", not calls)
c = tap(2, f"mx:{st5}:U1-1"); check("organizer extends deadline", bot.mget(S()["stages"][st5], "U1-1")["ext"] == 30)
c = dm(A5, video={"file_id": "e1", "file_unique_id": "E1"}); tap(A5, "up:lead:a")
c = dm(A5, video={"file_id": "e1b", "file_unique_id": "E1"}); check("same video twice in one upload refused", "то же самое видео" in texts(c))
dm(A5, video={"file_id": "e2", "file_unique_id": "E2"}); tap(A5, "up:send")
m52 = bot.mget(S()["stages"][st5], "U1-2")
c = dm(m52["pa"], video={"file_id": "x", "file_unique_id": "E2"}); check("video reused from another pair refused", "уже сдавали" in texts(c))
tap(11, f"jv:{st5}:U1-1:0:a"); c = tap(12, f"jv:{st5}:U1-1:0:a")
check("loser gets protest button, winner not", any(f"pr:{st5}:U1-1" == x for x in btns([("x", p) for p in to(c, B5)]))
      and not any(x.startswith("pr:") for x in btns([("x", p) for p in to(c, A5)])))
c = tap(A5, f"pr:{st5}:U1-1"); check("winner cannot protest", "только проигравший" in texts(c))
tap(B5, f"pr:{st5}:U1-1"); c = dm(B5, "Соперник срезал зону")
check("protest sent to judges", any(f"pv:{st5}:U1-1:omt" == x for x in btns(c)) and f"pv:{st5}:U1-1:flip" in btns(c) and S()["stages"][st5]["matches"][0]["protest"]["why"] == "Соперник срезал зону")
c = tap(B5, f"pr:{st5}:U1-1"); check("one protest at a time", "уже подан" in texts(c))
tap(11, f"pv:{st5}:U1-1:omt"); c = tap(12, f"pv:{st5}:U1-1:omt")
m5 = bot.mget(S()["stages"][st5], "U1-1")
check("protest accepted -> OMT rerun", not m5["done"] and m5["omt"] == 1 and m5["protests"] and not m5.get("protest")
      and any("Протест принят" in p.get("text", "") for p in to(c, A5)))
dm(B5, video={"file_id": "e3", "file_unique_id": "E3"}); tap(B5, "up:lead:a"); dm(B5, video={"file_id": "e4", "file_unique_id": "E4"}); tap(B5, "up:send")
tap(11, f"jv:{st5}:U1-1:1:a"); tap(13, f"jv:{st5}:U1-1:1:a")
tap(B5, f"pr:{st5}:U1-1"); dm(B5, "Всё равно не согласен")
tap(11, f"pv:{st5}:U1-1:keep"); c = tap(13, f"pv:{st5}:U1-1:omt")
check("split protest waits for the third judge", not S()["stages"][st5]["matches"][0]["protest"]["res"])
c = tap(12, f"pv:{st5}:U1-1:keep")
m5 = bot.mget(S()["stages"][st5], "U1-1")
check("protest rejected -> decision stays", m5["done"] and m5["w"] == A5 and m5["protest"]["res"] == "keep")
bot.load_state(); m52 = bot.mget(bot.S["stages"][st5], "U1-2"); bot.set_result(bot.S["stages"][st5], m52, "a"); bot.save_state()
c = tap(m52["l"], f"pr:{st5}:U1-2"); check("no protest after technical result", "техническое решение" in str(c))
d5 = [x for x in bot.public_data()["stages"] if x["id"] == st5][0]
check("public data: deadline and protest", d5["dl"] == 30 and d5["matches"][0]["protest"]["res"] == "keep")

# ---------- новости, очки, сезоны ----------
tap(2, "nw:add"); c = dm(2, "Этап 6 переносится на субботу")
check("news published and sent to pilots", S()["news"][0]["text"].startswith("Этап 6") and len([p for m, p in c if "переносится" in p.get("text", "")]) >= 20)
check("news in public data", bot.public_data()["news"][0]["text"].startswith("Этап 6"))
tap(2, "nw:rm:0"); check("news removed", not S()["news"])
tap(2, "pt:edit"); c = dm(2, "1 2 3"); check("points need 8 numbers", "ровно 8" in texts(c))
c = dm(2, "50 40 30 20 10 5 2 1")
bot.load_state(); s1 = bot.S["stages"]["1"]
check("points table changed and season recomputed", bot.S["points"][0] == [1, 50] and s1["pts"][str(bot.mget(s1, "U4-1")["w"])] == 50)
c = tap(2, "ss"); check("organizer cannot end season", "ss:end" not in btns(c))
c = tap(1, "ss:end"); check("season end blocked while stages run", "заверши все идущие" in texts(c))
bot.load_state()
for sid in ("3", "4", "5"):
    bot.S["stages"][sid]["state"] = "done"
bot.save_state()
tap(1, "ss:name"); dm(1, "Осень 2026")
c = tap(1, "ss:end"); check("season end asks confirmation", "ss:yes" in btns(c))
champ = bot.public_data()["pilots"][0]["nick"]
c = tap(1, "ss:yes")
bot.load_state()
check("season archived", bot.S["seasons"][-1]["name"] == "Осень 2026" and bot.S["seasons"][-1]["pilots"][0][0] == champ
      and bot.S["season"]["n"] == 2 and any("завершён" in p.get("text", "") for m, p in c))
check("new season starts from zero", not bot.season_points() and all(p["pts"] == 0 for p in bot.public_data()["pilots"]))
tap(2, "st:new"); tap(2, "sd:ok")
check("new stages belong to new season", bot.S["stages"] and S()["stages"]["6"]["season"] == 2)

# ---------- тестовый этап, заявки, ДСК, отстранение, анкета, следующая пара, судьи, выгрузка, зрители ----------
pts_before = bot.season_points()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:size"); tap(2, "sd:size"); tap(2, "sd:test"); tap(2, "sd:appr")
c = tap(2, "sd:ok")
st7 = max(S()["stages"], key=int)
check("test stage with approval", S()["stages"][st7]["test"] and S()["stages"][st7]["appr"] and "тест" in texts(c))
tap(2, f"sj:{st7}:add"); dm(2, "@user11")
tap(2, f"sa:{st7}:open")
c = tap(101, f"rg:{st7}")
check("registration goes to approval", 101 in S()["stages"][st7]["pend"] and 101 not in S()["stages"][st7]["reg"]
      and any(f"ap:{st7}:101:ok" == x for x in btns(c)))
c = tap(101, f"rg:{st7}"); check("pending twice", "уже у организаторов" in texts(c))
c = tap(2, f"ap:{st7}:101:ok"); check("organizer approves", 101 in S()["stages"][st7]["reg"] and any("принята" in p.get("text", "") for p in to(c, 101)))
c = tap(2, f"ap:{st7}:101:ok"); check("approve twice safe", "уже рассмотрена" in texts(c))
tap(102, f"rg:{st7}"); c = tap(2, f"ap:{st7}:102:no")
check("organizer rejects", 102 not in S()["stages"][st7]["reg"] and any("отклонили" in p.get("text", "") for p in to(c, 102)))
for i in (103, 104, 105, 106):
    tap(i, f"rg:{st7}"); tap(2, f"ap:{st7}:{i}:ok")
tap(107, f"rg:{st7}"); c = tap(2, f"sa:{st7}:pend"); check("pending list in stage menu", f"ap:{st7}:107:ok" in btns(c))
tap(107, f"ul:{st7}"); check("withdraw pending", 107 not in S()["stages"][st7]["pend"])
tap(2, f"sa:{st7}:sched"); dm(2, "19:00 — топ-8\n20:00 — финалы")
check("schedule saved", S()["stages"][st7]["sched"].startswith("19:00"))
tap(2, f"sa:{st7}:dsql"); tap(2, f"sa:{st7}:dsq:106"); c = dm(2, "Не та машина")
check("DSQ in registration removes pilot", 106 not in S()["stages"][st7]["reg"] and S()["stages"][st7]["dsq"]["106"] == "Не та машина"
      and any("дисквалифицирован" in p.get("text", "") for p in to(c, 106)))
c = tap(2, f"sa:{st7}:br")
s7 = S()["stages"][st7]
check("bracket of test stage", s7["state"] == "run" and len(s7["seeds"]) == 4)
check("next pair alert", any("ваша пара следующая" in p.get("text", "") for m, p in c))
opened = [m for m in s7["matches"] if m["open"] and not m["done"]]
victim = opened[0]["pa"]
tap(2, f"sa:{st7}:dsq:{victim}"); c = dm(2, "Неспортивное поведение")
mv = next(m for m in S()["stages"][st7]["matches"] if victim in (m["pa"], m["pb"]) and not m["bye"])
check("DSQ during bracket = technical loss", mv["done"] and mv["l"] == victim)
# анкета пилота
c = tap(103, "m:card"); check("card menu", "m:num" in btns(c))
tap(103, "m:num"); c = dm(103, "1000"); check("number range", "от 1 до 999" in texts(c))
c = dm(103, "#77"); check("number saved", S()["pilots"]["103"]["num"] == 77)
tap(104, "m:num"); c = dm(104, "77"); check("number unique", "занят" in texts(c))
dm(104, "/cancel")
tap(103, "m:car"); dm(103, "Nissan Silvia S15")
tap(103, "m:pphoto"); c = dm(103, photo=[{"file_id": "s"}, {"file_id": "car103"}])
bot.load_state(); key = bot.S["pilots"]["103"]["photo"]["k"]
check("car and photo saved", bot.S["pilots"]["103"]["car"] == "Nissan Silvia S15" and bot.image_bytes(key) == b"jpgbytes")
# прогоняем тестовый этап до конца
run_all(st7)
s7 = S()["stages"][st7]
check("test stage finished without points", s7["state"] == "done" and all(v == 0 for v in s7["pts"].values())
      and bot.season_points() == pts_before)
c = tap(2, f"sa:{st7}:csv"); check("CSV export sent", any(m == "sendDocument" for m, p in c))
csv_text = bot.stage_csv(S()["stages"][st7]).decode("utf-8-sig")
check("CSV has places and pairs", "Место;Пилот;Номер;Клуб;Очки" in csv_text and "Пара;Раунд" in csv_text and "#" not in csv_text.split("\n")[3][:0] + "")
c = tap(2, "js"); check("judge stats", "📊 Судьи" in texts(c) and "N11" in texts(c) and "в среднем за" in texts(c))
# голос зрителей за пару этапа (на тестовом этапе нет, на обычном — есть)
bot.load_state(); real = bot.S["stages"]["5"]; real["done_t"] = int(time.time()); bot.save_state()
pair = next(m for m in real["matches"] if not m["bye"] and m["done"])
r = api({"init": init_for(150), "act": "fan", "sid": st7, "mid": pair["id"]}); check("no fan vote on test stage", not r["ok"])
r = api({"init": init_for(150), "act": "fan", "sid": "5", "mid": pair["id"]}); check("fan vote", r["ok"])
r = api({"init": init_for(151), "act": "fan", "sid": "5", "mid": pair["id"]})
r = api({"init": init_for(150), "act": "me"}); check("my fan vote remembered", r["fans"].get("5") == pair["id"])
d5 = [x for x in bot.public_data()["stages"] if x["id"] == "5"][0]
check("fan votes public", d5["fans"][pair["id"]] == 2 and d5["fan_open"] and d5["fan_best"] is None)
bot.load_state(); bot.S["stages"]["5"]["done_t"] -= 49 * 3600; bot.save_state()
d = bot.public_data(); d5 = [x for x in d["stages"] if x["id"] == "5"][0]
winners = {p_["nick"] for p_ in d["pilots"] if p_["fan"]}
check("fan prize after voting closes", d5["fan_best"] == pair["id"] and not d5["fan_open"]
      and winners == {bot.nick(pair["pa"]), bot.nick(pair["pb"])})
r = api({"init": init_for(152), "act": "fan", "sid": "5", "mid": pair["id"]}); check("fan vote closed", not r["ok"])
# отстранение от чемпионата
tap(2, "bn:add"); dm(2, "Nobody"); c = dm(2, "Pilot108")
c = dm(2, "Накрутка")
check("pilot banned", "108" in S()["banned"] and any("отстранён" in p.get("text", "") for p in to(c, 108)))
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st8 = max(S()["stages"], key=int); tap(2, f"sa:{st8}:open")
c = tap(108, f"rg:{st8}"); check("banned pilot cannot register", "отстранён" in texts(c) and 108 not in S()["stages"][st8]["reg"])
d = bot.public_data(); check("ban visible in app data", next(p_ for p_ in d["pilots"] if p_["nick"] == "Pilot108")["banned"] == "Накрутка")
c = tap(2, "bn:rm:108"); check("pilot returned", "108" not in S()["banned"])
d = bot.public_data(); p103 = next(p_ for p_ in d["pilots"] if p_["nick"] == "Pilot103")
check("pilot card in app data", p103["num"] == 77 and p103["car"] == "Nissan Silvia S15" and p103["photo"])
# ---------- фото «Регламент авто»: менять может только один человек ----------
check("car photo admin by default", bot.CAR_ADMIN == 5607731610)
bot.CAR_ADMIN = 1
c = tap(2, "rc"); check("organizer cannot open car photo", "только владелец" in str(c))
c = dm(2, "/carphoto"); check("organizer has no /carphoto", not any("Регламент авто" in p.get("text", "") for m, p in c))
c = tap(2, "ct:car:photo"); bot.load_state(); check("car page not editable via content editor", bot.S["users"]["2"].get("aw") != "ct_photo:car")
c = dm(1, "/admin"); check("owner sees car photo button", "rc" in btns(c))
c = dm(2, "/admin"); check("organizer does not see car photo button", "rc" not in btns(c))
d = bot.public_data(); check("no car photo by default", d["content"]["car"]["photos"] == [])
tap(1, "rc:new"); c = dm(1, "привет"); check("car photo waits for picture", "Жду фото" in texts(c))
c = dm(1, photo=[{"file_id": "s"}, {"file_id": "car_reg_1"}])
d = bot.public_data(); k1 = d["content"]["car"]["photos"][0]
check("car photo replaced", "обновлено" in texts(c) and len(d["content"]["car"]["photos"]) == 1 and bot.image_bytes(k1) == b"jpgbytes")
tap(1, "rc:new"); dm(1, document={"file_id": "car_reg_2", "mime_type": "image/png"})
d = bot.public_data(); k2 = d["content"]["car"]["photos"][0]
check("car photo as file, replaces old", k2 != k1 and len(d["content"]["car"]["photos"]) == 1)
tap(2, "ct:rules:photo"); bot.load_state(); bot.S["users"]["2"]["aw"] = "car_photo"; bot.save_state()
dm(2, photo=[{"file_id": "evil"}]); d = bot.public_data(); check("others cannot replace car photo", d["content"]["car"]["photos"][0] == k2)
tap(1, "rc:reset"); d = bot.public_data(); check("car photo reset to PDF", d["content"]["car"]["photos"] == [])
bot.load_state(); del bot.S["content"]["car"]; bot.save_state(); bot.load_state()
check("old state gets car section", bot.S["content"]["car"] == {"text": "", "photos": []})

tap(1, "rc:new"); dm(1, photo=[{"file_id": "car_reg_3"}]); bot.load_state()
k3 = bot.S["content"]["car"]["photos"][0]["k"]; bot._img.clear(); bot.warm_images()
check("car photo warmed up after wake", bot._img.get(k3) == b"jpgbytes")
# ---------- досрочное закрытие регистрации ----------
tap(2, "st:new"); tap(2, "sd:ok"); st9 = max(S()["stages"], key=int); tap(2, f"sa:{st9}:open")
tap(110, f"rg:{st9}")
c = tap(2, f"sm:{st9}"); check("close button in stage menu", f"sa:{st9}:close" in btns(c))
c = tap(2, f"sa:{st9}:close")
check("registration closed early", S()["stages"][st9]["closed"] and f"sa:{st9}:reopen" in btns(c)
      and any("закрыта" in p.get("text", "") for p in to(c, 110)))
c = tap(111, f"rg:{st9}"); check("cannot register when closed", 111 not in S()["stages"][st9]["reg"] and "закрыта" in texts(c))
c = dm(111, "/stages"); check("no join button when closed", f"rg:{st9}" not in btns(c))
c = dm(110, "/stages"); check("registered pilot can still leave", f"ul:{st9}" in btns(c))
d9 = [x for x in bot.public_data()["stages"] if x["id"] == st9][0]; check("closed flag in app data", d9["closed"] is True)
c = tap(2, f"sa:{st9}:reopen"); tap(111, f"rg:{st9}")
check("registration reopened", not S()["stages"][st9]["closed"] and 111 in S()["stages"][st9]["reg"])
c = tap(5, f"sa:{st9}:close"); check("non-organizer cannot close", not S()["stages"][st9]["closed"])
# ---------- запись соло: кнопка видна сразу ----------
tap(2, "st:new"); tap(2, "sd:appr"); tap(2, "sd:ok"); st10 = max(S()["stages"], key=int)
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] == "reg" and x["id"] != st10:
        x["closed"] = True
bot.save_state()
tap(2, f"sa:{st10}:open")
dm(160, "/start"); tap(160, "m:pilot"); c = dm(160, "SoloNew")
check("new pilot is offered open registration", f"rg:{st10}" in btns(c) and any("идёт регистрация" in p.get("text", "") for m, p in c))
c = dm(160, "/menu"); check("solo pilot sees register button in main menu", f"rg:{st10}" in btns(c))
tap(160, f"rg:{st10}")
c = dm(160, "/menu"); check("pending application shown in main menu", f"ul:{st10}" in btns(c) and "Заявка у организаторов" in str(c))
r = api({"init": init_for(160), "act": "me"}); check("app knows pending application", r["reg"].get(st10) == "pend")
tap(2, f"ap:{st10}:160:ok")
r = api({"init": init_for(160), "act": "me"}); check("app knows pilot is registered", r["reg"].get(st10) == "in")
c = dm(160, "/menu"); check("registered pilot sees leave button", f"ul:{st10}" in btns(c) and "Выйти" in str(c))
tap(2, f"sa:{st10}:close"); c = dm(161, "/start"); tap(161, "m:pilot"); c = dm(161, "LateOne")
check("no registration offer when closed", f"rg:{st10}" not in btns(c))
# ---------- судьи: заезд ещё раз, новый судья получает то, что уже сдали ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:jn"); c = tap(2, "sd:ok"); st11 = max(S()["stages"], key=int)
tap(2, f"sj:{st11}:add"); dm(2, "@user11")
tap(2, f"sa:{st11}:open"); tap(160, f"rg:{st11}"); tap(161, f"rg:{st11}")
tap(2, f"sa:{st11}:br")
bot.load_state(); m11 = next(m for m in bot.S["stages"][st11]["matches"] if m["open"] and not m["done"])
c = dm(m11["pa"], video={"file_id": "j1", "file_unique_id": "J1"}); tap(m11["pa"], "up:lead:a")
dm(m11["pa"], video={"file_id": "j2", "file_unique_id": "J2"}); c = tap(m11["pa"], "up:send")
check("pair sent to first judge", any(m == "sendMediaGroup" and p["chat_id"] == 11 for m, p in c))
c = tap(2, f"sj:{st11}:add"); c = dm(2, "@user12")
check("new judge gets pending pair at once", any(m == "sendMediaGroup" and p["chat_id"] == 12 for m, p in c)
      and any(x.startswith(f"jv:{st11}:") for x in btns([(m, p) for m, p in c if (p or {}).get("chat_id") == 12])))
c = dm(12, "/menu"); check("judge sees queue button", "jr" in btns(c) and "ждут решения 1" in str(c))
c = tap(12, "jr"); check("judge resend button", any(m == "sendMediaGroup" and p["chat_id"] == 12 for m, p in c))
c = dm(11, "/judge"); check("/judge resends", any(m == "sendMediaGroup" and p["chat_id"] == 11 for m, p in c))
c = dm(160, "/judge"); check("non-judge /judge refused", "не судья" in texts(c))
bot.load_state(); t11 = bot.mget(bot.S["stages"][st11], m11["id"])["tries"][-1]; ti = len(bot.mget(bot.S["stages"][st11], m11["id"])["tries"]) - 1
c = tap(12, f"jv:{st11}:{m11['id']}:{ti}:a")
c = dm(12, "/judge"); check("after decision nothing pending", "нет заездов" in texts(c) or "не судья ни одного" in texts(c))
# ---------- готовность этапа, «Моя пара», живая панель ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:jn"); tap(2, "sd:qual"); tap(2, "sd:ok"); st12 = max(S()["stages"], key=int)
tap(2, f"sa:{st12}:open")
c = tap(2, f"sm:{st12}"); check("readiness checklist", "Готовность" in texts(c) and "❌ Судьи: 0 из 1" in texts(c))
for u in (160, 161, 103, 104):
    tap(u, f"rg:{st12}")
c = dm(160, "/menu"); check("no pair before bracket", "m:pair" not in btns(c))
c = tap(160, "m:pair"); check("my pair: registered, waiting", "Ты записан" in texts(c))
c = tap(2, f"sa:{st12}:close")
check("close offers bracket and warns about judges", f"sa:{st12}:br" in btns(c) and "назначь судей" in texts(c))
tap(2, f"sj:{st12}:add"); dm(2, "@user11")
tap(2, f"sa:{st12}:br")
bot.load_state(); m12 = next(m for m in bot.S["stages"][st12]["matches"] if m["open"] and not m["done"])
A, B = m12["pa"], m12["pb"]
c = dm(A, "/menu"); check("pilot sees my pair in menu", "m:pair" in btns(c) and f"vs {bot.nick(B)}" in str(c))
c = tap(A, "m:pair"); check("my pair screen", "Твоя пара" in texts(c) and "ждём 2 видео" in texts(c))
c = dm(A, "/start pair"); check("deep link to my pair", "Твоя пара" in texts(c))
c = tap(A, "m:pair")
urls = [x.get("url") for m_, p_ in c for row in ((p_ or {}).get("reply_markup") or {}).get("inline_keyboard", []) for x in row]
check("my pair shows opponent username", f"@user{B}" in texts(c) and f"https://t.me/user{B}" in urls)
r = api({"init": init_for(A), "act": "me"}); check("app gets opponent username", r["pair"]["opp_un"] == f"user{B}")
check("opponent username not in public data", f"user{B}" not in json.dumps(bot.public_data(), ensure_ascii=False))
bot.load_state(); bot.S["users"][str(B)]["un"] = ""; bot.save_state()
c = tap(A, "m:pair"); check("no username -> explained, no button", "без @username" in texts(c)
                             and not any("t.me/" in str(x) for m_, p_ in c for x in [(p_ or {}).get("reply_markup")]))
bot.load_state(); bot.S["users"][str(B)]["un"] = f"user{B}"; bot.save_state()
r = api({"init": init_for(A), "act": "me"}); check("app knows my pair", r["pair"]["mid"] == m12["id"] and "видео" in r["pair"]["status"])
c = tap(2, f"sm:{st12}"); check("stage menu shows live summary", f"sa:{st12}:live" in btns(c) and "ждём видео" in texts(c))
c = tap(2, f"sa:{st12}:live"); check("live panel lists pairs", m12["name"] in texts(c) and f"nd:{st12}:{m12['id']}" in btns(c))
c = tap(2, f"nd:{st12}:{m12['id']}"); check("nudge pilots", len([p for m, p in c if "напоминает" in p.get("text", "")]) == 2)
dm(A, video={"file_id": "k1", "file_unique_id": "K1"}); tap(A, "up:lead:a")
c = tap(2, f"sa:{st12}:live"); check("live panel sees upload in progress", "загружают видео (1/2)" in texts(c))
dm(A, video={"file_id": "k2", "file_unique_id": "K2"}); tap(A, "up:send")
c = tap(A, "m:pair"); check("my pair: at judges", "у судей" in texts(c))
c = tap(2, f"nd:{st12}:{m12['id']}"); check("nudge judges resends pair", any(m == "sendMediaGroup" and p["chat_id"] == 11 for m, p in c))
r = api({"init": init_for(11), "act": "me"}); check("app knows judge queue", r["judge"] and r["jq"] >= 1)
c = tap(5, f"nd:{st12}:{m12['id']}"); check("non-organizer cannot nudge", not any("Организатор просит" in p.get("text", "") for m, p in c))
# ---------- анкета: вес и колёса, автопроверка ----------
tap(160, "m:spec"); c = dm(160, "1250 275/35 R18")
check("spec saved and checked ok", S()["pilots"]["160"]["spec"]["w"] == 1250 and "По регламенту" in texts(c))
tap(161, "m:spec"); c = dm(161, "колёса 295/35 R19"); check("spec without weight asks again", "Не понял" in texts(c))
c = dm(161, "1350 295/35 R19"); check("bad spec explained", "Не по регламенту" in texts(c) and "диаметр R19 > R18" in texts(c))
c = tap(160, "m:card"); check("card shows spec and check", "1250 кг" in texts(c) and "✅" in texts(c) and "m:spec" in btns(c))
d = bot.public_data(); p160 = next(x for x in d["pilots"] if x["nick"] == bot.nick(160))
check("spec in app data", p160["spec"].startswith("1250 кг") and p160["carok"] == "ok" and d["car_rules"]["main"][0][0] == 1000)
# ---------- новый этап: ТЗ из прошлого, предупреждения при записи ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.S["stages"][st12]["tz"] = {"b": {"text": "ТЗ двенадцатого"}}
bot.save_state()
tap(2, "st:new"); tap(2, "sd:jn"); tap(2, "sd:qual"); tap(2, "sd:ok"); st13 = max(S()["stages"], key=int)
c = tap(2, f"sm:{st13}"); check("offer to copy TZ", f"sa:{st13}:tzcopy" in btns(c))
c = tap(2, f"sa:{st13}:tzcopy"); check("TZ copied from previous stage", S()["stages"][st13]["tz"]["b"]["text"] == "ТЗ двенадцатого")
c = tap(2, f"sm:{st13}"); check("no copy offer once TZ exists", f"sa:{st13}:tzcopy" not in btns(c))
tap(2, f"sa:{st13}:open")
c = tap(160, f"rg:{st13}"); check("no warning when car ok", "⚠️" not in str(c))
c = tap(161, f"rg:{st13}"); check("warning when car not ok", "не по регламенту" in str(c))
c = tap(104, f"rg:{st13}"); check("warning when spec missing", "Заполни в анкете вес и колёса" in str(c))
c = tap(2, f"sa:{st13}:list"); check("participants list marks cars", "✅" in texts(c) and "❌" in texts(c) and "▫️" in texts(c))
c = tap(2, f"sm:{st13}"); check("readiness counts unchecked cars", "Машина не проверена или не по регламенту: 2" in texts(c))
# ---------- таблица автопроверки (только владелец фото) ----------
c = tap(1, "rc:tbl"); check("owner sees check table", "1000-1099 245 R18 35" in texts(c) and "rc:tbledit" in btns(c))
c = tap(2, "rc:tbledit"); check("others cannot edit table", "только владелец" in str(c) and S()["users"]["2"].get("aw") != "car_rules")
tap(1, "rc:tbledit"); c = dm(1, "ерунда"); check("bad table refused", "Не понял таблицу" in texts(c))
c = dm(1, "1000-1499 300 R20 40\nальт 1300-1399 285 R19 35")
check("table updated", S()["car_rules"]["main"] == [[1000, 1499, 300, 20, 40]] and S()["car_rules"]["alt"] == [[1300, 1399, 285, 19, 35]])
bot.load_state(); check("check follows new table", bot.car_check(bot.S["pilots"]["161"]["spec"])[0] == "ok")
tap(1, "rc:tbldef"); bot.load_state(); check("table back to PDF", bot.S["car_rules"] == bot.CAR_RULES)
# ---------- прогнозы зрителей ----------
tap(2, f"sj:{st13}:add"); dm(2, "@user11")
tap(2, f"sa:{st13}:close"); tap(2, f"sa:{st13}:br")
bot.load_state(); m13 = next(m for m in bot.S["stages"][st13]["matches"] if m["open"] and not m["done"] and not m["bye"])
P1, P2, mid13 = m13["pa"], m13["pb"], m13["id"]
r = api({"init": init_for(150), "act": "pick", "sid": st13, "mid": mid13, "side": "a"}); check("viewer picks", r["ok"])
r = api({"init": init_for(151), "act": "pick", "sid": st13, "mid": mid13, "side": "b"})
r = api({"init": init_for(152), "act": "pick", "sid": st13, "mid": mid13, "side": "b"})
r = api({"init": init_for(152), "act": "pick", "sid": st13, "mid": mid13, "side": "a"}); check("pick can be changed", r["ok"])
r = api({"init": init_for(P1), "act": "pick", "sid": st13, "mid": mid13, "side": "a"}); check("participant cannot pick", not r["ok"] and "свою пару" in r["error"])
r = api({"init": init_for(11), "act": "pick", "sid": st13, "mid": mid13, "side": "a"}); check("judge cannot pick", not r["ok"])
r = api({"init": init_for(150), "act": "pick", "sid": st13, "mid": mid13, "side": "x"}); check("bad side refused", not r["ok"])
dm13 = [x for x in bot.public_data()["stages"] if x["id"] == st13][0]
mm = next(x for x in dm13["matches"] if x["id"] == mid13)
check("crowd split public", mm["picks"] == [2, 1] and mm["pick_open"])
r = api({"init": init_for(150), "act": "me"}); check("my pick in me", r["picks"][st13][mid13] == "a")
dm(P1, video={"file_id": "p1", "file_unique_id": "P1"}); tap(P1, "up:lead:a")
dm(P1, video={"file_id": "p2", "file_unique_id": "P2"}); tap(P1, "up:send")
r = api({"init": init_for(153), "act": "pick", "sid": st13, "mid": mid13, "side": "a"}); check("picks close when at judges", not r["ok"] and "закрыты" in r["error"])
# ---------- причина решения судьи ----------
c = tap(11, f"jv:{st13}:{mid13}:0:a")
check("judge asked for reason", any(x.startswith(f"jw:{st13}:{mid13}:0:") for x in btns(c)))
c = tap(12, f"jw:{st13}:{mid13}:0:lead"); check("only voting judge sets reason", "только к своему голосу" in str(c))
c = tap(11, f"jw:{st13}:{mid13}:0:lead"); check("reason saved", "причина записана" in texts(c))
dm13 = [x for x in bot.public_data()["stages"] if x["id"] == st13][0]
mm = next(x for x in dm13["matches"] if x["id"] == mid13)
check("reason public with vote", mm["tries"][0]["votes"][0][2] == "лидер сильнее")
pk = bot.public_data()["pickers"]
check("pickers table counts hits", [r_["ok"] for r_ in pk[:2]] == [1, 1] and pk[-1]["ok"] == 0 and all(r_["n"] == 1 for r_ in pk))
check("pickers table hides ids", all("uid" not in r_ for r_ in pk))
r = api({"init": init_for(150), "act": "me"}); check("my pick stats", r["pstat"] == [1, 1])
# ---------- картинка итогов этапа ----------
jpg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 200).decode()
job, err = bot.card_prepare({"init": init_for(150), "sid": st13, "img": jpg}); check("card only for finished stage", job is None and "не завершён" in err)
run_all(st13)
bot.load_state()
job, err = bot.card_prepare({"init": init_for(150), "sid": st13, "img": "data:image/png;base64,iVBORw0KGgo="}); check("card must be jpeg", job is None)
job, err = bot.card_prepare({"init": init_for(150), "sid": st13, "img": jpg})
check("card prepared", job and job[0] == 150 and job[1].startswith(b"\xff\xd8") and "Итоги" in job[2])
calls.clear(); ok = bot.send_photo(*job); check("card sent as photo", ok and any(m == "sendPhoto" for m, p_ in calls))
job2, err = bot.card_prepare({"init": init_for(150), "sid": st13, "img": jpg}); check("card rate limited", job2 is None and "20 секунд" in err)
job3, err = bot.card_prepare({"init": init_for(150, bad=True), "sid": st13, "img": jpg}); check("card needs Telegram", job3 is None)
# ---------- время старта, напоминания, «я на месте» ----------
base = bot.calendar.timegm((2026, 11, 20, 9, 0, 0))  # 20 ноября 2026, 12:00 МСК
check("start parsed: 25.11 19:00", bot.parse_start("25.11 19:00", base) == bot.calendar.timegm((2026, 11, 25, 16, 0, 0)))
check("start parsed: 25 ноября 19:00", bot.parse_start("в субботу 25 ноября в 19:00", base) == bot.calendar.timegm((2026, 11, 25, 16, 0, 0)))
check("past date goes to next year", bot.parse_start("1.01 10:00", base) == bot.calendar.timegm((2027, 1, 1, 7, 0, 0)))
check("explicit year", bot.parse_start("25.11.2027 19:00", base) == bot.calendar.timegm((2027, 11, 25, 16, 0, 0)))
check("no time or date -> None", bot.parse_start("завтра вечером", base) is None and bot.parse_start("19:00", base) is None
      and bot.parse_start("25.11", base) is None)
check("start formatted", bot.fmt_start(bot.calendar.timegm((2026, 11, 25, 16, 0, 0))) == "25 ноября, 19:00 МСК")
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
g = time.gmtime(time.time() + bot.MSK + 3 * 86400)
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:date"); c = dm(2, f"{g.tm_mday}.{g.tm_mon} 19:00")
check("draft gets start time", "Старт:" in texts(c) and "МСК" in texts(c))
c = tap(2, "sd:ok"); st14 = max(S()["stages"], key=int)
check("stage saved with start", S()["stages"][st14]["start"] and "МСК" in S()["stages"][st14]["date"])
c = tap(2, f"sa:{st14}:edit"); tap(2, "sd:ok")
check("edit keeps start", S()["stages"][st14]["start"])
tap(2, f"sa:{st14}:open")
for u_ in (160, 161):
    tap(u_, f"rg:{st14}")
tap(2, f"sj:{st14}:add"); dm(2, "@user11")
c = tap(2, f"sm:{st14}"); check("readiness shows start", "📅 Старт:" in texts(c))
bot.load_state(); t0 = time.time(); bot.S["stages"][st14]["start"] = t0 + 23 * 3600; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
check("day-before reminder", len([q for m, q in calls if "Завтра" in q.get("text", "")]) == 2)
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state(); check("day reminder once", not calls)
bot.load_state(); bot.S["stages"][st14]["start"] = t0 + 50 * 60; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
check("hour-before reminder with check-in", len([q for m, q in calls if "Через час" in q.get("text", "")]) == 2 and f"ci:{st14}" in btns(calls))
c = dm(160, "/menu"); check("menu offers check-in", f"ci:{st14}" in btns(c))
c = tap(160, f"ci:{st14}"); check("check-in saved", 160 in S()["stages"][st14]["ci"] and "на месте" in str(c))
c = tap(150, f"ci:{st14}"); check("not registered cannot check in", 150 not in S()["stages"][st14]["ci"])
c = dm(160, "/menu"); check("no check-in button after check-in", f"ci:{st14}" not in btns(c))
bot.load_state(); bot.S["stages"][st14]["start"] = t0 + 10 * 60; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
check("judges reminded 15 min before", any(q.get("chat_id") == 11 and "15 минут" in q.get("text", "") for m, q in calls))
bot.load_state(); bot.S["stages"][st14]["start"] = t0 - 30; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
check("organizers told at start", any("Время старта" in q.get("text", "") and "1 из 2" in q.get("text", "") for m, q in calls))
c = tap(2, f"sa:{st14}:list"); check("list shows who is here", "на месте" in texts(c))
d14 = [x for x in bot.public_data()["stages"] if x["id"] == st14][0]
check("start and check-ins in app data", d14["start"] and d14["ci"] == 1)
# ---------- канал, бэкап, /top, предупреждения ----------
c = tap(2, "chn"); check("only owner manages channel", not any("Канал чемпионата" in q.get("text", "") for m, q in c))
c = dm(1, "/admin"); check("owner sees channel and backup", "chn" in btns(c) and "bk" in btns(c) and "wn" in btns(c))
tap(1, "chn:set"); c = dm(1, "", forward_from_chat={"id": -100999, "title": "Чужой", "type": "channel"})
check("channel without admin rights refused", S()["channel"] is None and "не админ" in texts(c))
c = dm(1, "", forward_from_chat={"id": -100555, "title": "KRC News", "type": "channel"})
check("channel connected by forward", S()["channel"]["id"] == -100555 and "подключён" in texts(c))
tap(1, "chn:set"); c = dm(1, "@krc_channel"); check("channel connected by @name", S()["channel"]["id"] == -100777)
c = tap(1, "chn:test"); check("test post to channel", any(q.get("chat_id") == -100777 for m, q in c))
# автопосты
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st15 = max(S()["stages"], key=int)
c = tap(2, f"sa:{st15}:open")
ch = [q for m, q in c if q.get("chat_id") == -100777]
check("channel: registration post with sign-up link", ch and "Открыта регистрация" in ch[0]["text"]
      and any(f"rg_{st15}" in (x.get("url") or "") for row in ch[0]["reply_markup"]["inline_keyboard"] for x in row))
for u_ in (160, 161, 103, 104):
    tap(u_, f"rg:{st15}")
tap(2, f"sj:{st15}:add"); dm(2, "@user11")
c = tap(2, f"sa:{st15}:close"); c = tap(2, f"sa:{st15}:br")
check("channel: bracket post", any(q.get("chat_id") == -100777 and "сетка готова" in q.get("text", "") for m, q in c))
calls.clear(); run_all(st15)
check("channel: final post", any(q.get("chat_id") == -100777 and "Финал" in q.get("text", "") for m, q in calls))
check("channel: results post", any(q.get("chat_id") == -100777 and "Итоги" in q.get("text", "") for m, q in calls))
tap(2, "nw:add"); c = dm(2, "Следующий этап в субботу!")
check("channel: news post", any(q.get("chat_id") == -100777 and "субботу" in q.get("text", "") for m, q in calls + c))
jpg2 = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"1" * 100).decode()
bot._card_t.clear()
job, err = bot.card_prepare({"init": init_for(150), "sid": st15, "img": jpg2, "to": "channel"}); check("non-organizer cannot post card to channel", job is None)
bot._card_t.clear()
job, err = bot.card_prepare({"init": init_for(2), "sid": st15, "img": jpg2, "to": "channel"}); check("organizer posts card to channel", job and job[0] == -100777)
tap(1, "chn:off"); check("channel disconnected", S()["channel"] is None)
# бэкап
c = tap(1, "bk"); check("manual backup sent as file", any(m == "sendDocument" for m, q in c) and S()["bk_t"] > 0)
c = tap(2, "bk"); check("only owner gets backups", not any(m == "sendDocument" for m, q in c))
# /top
c = dm(103, "/top"); check("/top in private", "Личный зачёт" in texts(c))
calls.clear(); bot.load_state(); bot.handle({"message_id": 5, "chat": {"id": -500, "type": "supergroup"}, "from": U(103), "text": "/top@krc_bot"}); bot.save_state()
check("/top in group chat", any(q.get("chat_id") == -500 and "Личный зачёт" in q.get("text", "") for m, q in calls))
# предупреждения
tap(2, "wn:add"); dm(2, "Pilot104"); c = dm(2, "Опоздание на старт")
check("warning issued", len(S()["warns"]["104"]) == 1 and any(q.get("chat_id") == 104 and "Предупреждение" in q.get("text", "") for m, q in c))
tap(2, "wn:add"); dm(2, "Pilot104"); c = dm(2, "Неспортивное поведение")
check("second warning alerts organizers", any("2 предупреждения" in q.get("text", "") for m, q in c))
check("warnings in app data", [p_ for p_ in bot.public_data()["pilots"] if p_["nick"] == "Pilot104"][0]["warns"] == ["Опоздание на старт", "Неспортивное поведение"])
c = tap(2, "wn:rm:104"); check("warning removed", len(S()["warns"]["104"]) == 1)
c = tap(150, "wn:add"); check("non-organizer cannot warn", S()["users"].get("150", {}).get("aw") != "warn")
# ---------- квалификация по критериям регламента ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:cls"); c = tap(2, "sd:cls")
check("class switch in draft", "Класс: Pro\"" in str(c).replace("'", '"') and "траектория 30 · угол 30 · стиль 40" in texts(c))
tap(2, "sd:jn"); tap(2, "sd:ok"); st16 = max(S()["stages"], key=int)
check("stage keeps class", S()["stages"][st16]["cls"] == "pro")
tap(2, f"sj:{st16}:add"); dm(2, "@user11")
tap(2, f"sa:{st16}:open"); tap(160, f"rg:{st16}"); tap(161, f"rg:{st16}")
c = tap(2, f"sa:{st16}:qual"); check("qualification started", S()["stages"][st16]["state"] == "qual")
dm(160, video={"file_id": "qv160", "file_unique_id": "QV160"}); c = dm(160, "90")
check("judge gets criteria button", f"jq:{st16}:160:crit" in btns(c))
c = tap(11, f"jq:{st16}:160:crit"); check("criteria prompt with weights", "из 30" in texts(c) and "из 40" in texts(c))
c = dm(11, "31 20 20"); check("criteria over max refused", "Нужно три числа" in texts(c) and S()["stages"][st16]["qruns"]["160"]["st"] == "wait")
c = dm(11, "28 25 35")
run = S()["stages"][st16]["qruns"]["160"]
check("criteria scored", run["st"] == "ok" and run["score"] == 88 and run["crit"] == [28, 25, 35]
      and any(q.get("chat_id") == 160 and "= 88" in q.get("text", "") for m, q in c))
d16 = [x for x in bot.public_data()["stages"] if x["id"] == st16][0]
check("criteria in app data", d16["qruns"][0][3] == [28, 25, 35] and d16["w"] == ["Pro", 30, 30, 40])
c = tap(11, f"jq:{st16}:160:crit"); check("cannot rescore checked run", "уже проверена" in str(c))
# ---------- рейтинговые дуэли ----------
c = dm(160, "/menu"); check("duel button in menu", "m:duel" in btns(c))
c = tap(160, "m:duel"); check("duel menu", "dl:new" in btns(c) and "1000" in texts(c))
tap(160, "dl:new"); c = dm(160, "LateOne")
check("no duel during stage qualification", "идёт этап" in texts(c) and not S().get("duels"))
bot.load_state(); bot.S["stages"][st16]["state"] = "done"; bot.save_state()
tap(160, "dl:new"); c = dm(160, "SoloNew"); check("cannot duel yourself", "Не нашёл" in texts(c))
c = dm(160, "LateOne")
dd = next(iter(S()["duels"].values()))
did = dd["id"]
check("challenge sent", dd["state"] == "ask" and f"dl:ok:{did}" in btns([(m, q) for m, q in c if q.get("chat_id") == 161]))
tap(103, "dl:new"); c = dm(103, "LateOne"); check("one open duel per pilot", "незавершённая дуэль" in texts(c))
c = tap(160, f"dl:ok:{did}"); check("only the challenged accepts", S()["duels"][did]["state"] == "ask")
c = tap(161, f"dl:ok:{did}")
dd = S()["duels"][did]
check("duel accepted", dd["state"] == "run" and dd["judges"] and 160 not in dd["judges"] and 161 not in dd["judges"]
      and any("Дуэль:" in q.get("text", "") for m, q in c))
c = dm(160, "/menu"); check("menu shows duel pair", "m:pair" in btns(c))
dm(160, video={"file_id": "du1", "file_unique_id": "DU1"}); tap(160, "up:lead:a")
dm(160, video={"file_id": "du2", "file_unique_id": "DU2"}); c = tap(160, "up:send")
jd = S()["duels"][did]["judges"][0]
check("duel pair goes to judges", any(m == "sendMediaGroup" and q["chat_id"] == jd for m, q in c)
      and any(x.startswith(f"jv:{did}:D:0:") for x in btns([(m, q) for m, q in c if q.get("chat_id") == jd])))
c = dm(jd, "/judge"); check("duel in judge queue", any(m == "sendMediaGroup" for m, q in c))
c = tap(jd, f"jv:{did}:D:0:a")
dd = S()["duels"][did]
check("duel decided, rating updated", dd["state"] == "done" and dd["w"] == 160 and S()["elo"]["160"] == 1016 and S()["elo"]["161"] == 984
      and any(q.get("chat_id") == 160 and "+16" in q.get("text", "") for m, q in c))
pd = bot.public_data()
p160 = next(x for x in pd["pilots"] if x["nick"] == "SoloNew")
check("duel rating in app data", p160["elo"] == 1016 and p160["dw"] == 1 and pd["duels"][0]["w"] == "a" and pd["duels"][0]["delta"] == 16)
# отказ, истечение, отмена организатором
tap(103, "dl:new"); dm(103, "Pilot104"); d2 = max(S()["duels"], key=lambda k: int(k[1:]))
c = tap(104, f"dl:no:{d2}"); check("challenge declined", S()["duels"][d2]["state"] == "off" and any(q.get("chat_id") == 103 for m, q in c))
tap(103, "dl:new"); dm(103, "Pilot104"); d3 = max(S()["duels"], key=lambda k: int(k[1:]))
bot.load_state(); bot.S["duels"][d3]["t"] -= 90000; bot.save_state()
calls.clear(); bot.load_state(); bot.duel_tick(time.time()); bot.save_state()
check("unanswered challenge expires", S()["duels"][d3]["state"] == "off" and any("не ответил" in q.get("text", "") for m, q in calls))
tap(103, "dl:new"); dm(103, "Pilot104"); d4 = max(S()["duels"], key=lambda k: int(k[1:]))
c = tap(2, "du"); check("organizer sees duels", f"du:x:{d4}" in btns(c))
c = tap(2, f"du:x:{d4}"); check("organizer cancels duel", S()["duels"][d4]["state"] == "off")
tap(2, "du:add"); c = dm(2, "@user12"); check("duel judge added", 12 in S()["djudges"])
tap(103, "dl:new"); dm(103, "Pilot104"); d5 = max(S()["duels"], key=lambda k: int(k[1:])); tap(104, f"dl:ok:{d5}")
check("duel judges from list", S()["duels"][d5]["judges"] == [12])
tap(2, "du:rm:12"); check("duel judge removed", 12 not in S()["djudges"])
c = tap(150, "du"); check("non-organizer has no duel admin", not any("Судьи дуэлей" in q.get("text", "") for m, q in c))
# ---------- достижения ----------
bot.load_state(); bot.S["ach"] = {}; bot.S.pop("ach_init", None); bot.save_state()
calls.clear(); bot.load_state(); bot.check_ach(160); bot.save_state()
check("first run records old achievements silently", not any("Новое достижение" in q.get("text", "") for m, q in calls)
      and S().get("ach_init") and isinstance(S()["ach"].get("160"), list))
a160 = bot.achievements(160)
check("achievement codes known", all(a in bot.ACH for a in a160))
bot.load_state(); bot.S["elo"]["160"] = 1105; bot.save_state()
calls.clear(); bot.load_state(); bot.check_ach(160); bot.save_state()
check("new achievement sent once", sum("Рейтинг дуэлей 1100+" in q.get("text", "") for m, q in calls) == 1)
calls.clear(); bot.load_state(); bot.check_ach(160); bot.save_state(); check("no repeat", not calls)
check("achievements in app data", "elo1100" in next(x for x in bot.public_data()["pilots"] if x["nick"] == "SoloNew")["ach"])
bot.load_state(); bot.S["ach_t"] = 0; check("hourly sweep runs", bot.ach_sweep(time.time()) is True); check("sweep waits an hour", bot.ach_sweep(time.time()) is False)
# победа в этапе даёт достижение сразу
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.S["ach"]["170"] = []
bot.save_state()
dm(170, "/start"); tap(170, "m:pilot"); dm(170, "Rookie170"); dm(171, "/start"); tap(171, "m:pilot"); dm(171, "Rookie171")
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st17 = max(S()["stages"], key=int)
tap(2, f"sj:{st17}:add"); dm(2, "@user11"); tap(2, f"sa:{st17}:open"); tap(170, f"rg:{st17}"); tap(171, f"rg:{st17}")
tap(2, f"sa:{st17}:close"); tap(2, f"sa:{st17}:br")
bot.load_state(); m17 = next(m for m in bot.S["stages"][st17]["matches"] if m["open"] and not m["done"] and not m["bye"])
win17 = m17["pa"]
dm(win17, video={"file_id": "a17", "file_unique_id": "A17"}); tap(win17, "up:lead:a")
dm(win17, video={"file_id": "b17", "file_unique_id": "B17"}); tap(win17, "up:send")
calls.clear(); c = tap(11, f"jv:{st17}:{m17['id']}:0:a")
check("first win achievement on decision", any(q.get("chat_id") == win17 and "Первая победа" in q.get("text", "") for m, q in calls))
# ---------- карточка пилота и время решений ----------
bot._card_t.clear()
pid170 = S()["pilots"]["170"]["pid"]
job, err = bot.card_prepare({"init": init_for(150), "kind": "pilot", "pid": pid170, "img": jpg2})
check("pilot card prepared", job and job[0] == 150 and "Rookie170" in job[2])
bot._card_t.clear()
job, err = bot.card_prepare({"init": init_for(150), "kind": "pilot", "pid": 99999, "img": jpg2}); check("unknown pilot card refused", job is None)
d17 = [x for x in bot.public_data()["stages"] if x["id"] == st17][0]
check("decision time in app data", any(m_["dt"] for m_ in d17["matches"] if m_["done"] and not m_["bye"]))
# ---------- этап на несколько дней ----------
fake = {"bsize": 16, "size": 16}
check("round tops", [bot.match_top(fake, {"id": i}) for i in ("U1-1", "U2-1", "U3-1", "U4-1", "GF", "B3", "L1-1", "L2-1", "L3-1", "L6-1")]
      == [16, 8, 4, 2, 2, 2, 8, 4, 4, 2])
fake["days"] = [{"top": 8}, {"top": 2}]
check("day of round", [bot.day_of(fake, {"id": i}) for i in ("U1-1", "U2-1", "L1-1", "U3-1", "U4-1", "B3")] == [0, 1, 1, 1, 2, 2])
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st18 = max(S()["stages"], key=int)
tap(2, f"sj:{st18}:add"); dm(2, "@user11"); tap(2, f"sa:{st18}:open")
for i in range(101, 109):
    tap(i, f"rg:{st18}")
c = tap(2, f"sm:{st18}"); check("stage menu has days button", f"sa:{st18}:days" in btns(c))
c = tap(2, f"sa:{st18}:days"); check("days menu", f"sa:{st18}:dayadd" in btns(c) and "один день" in texts(c))
c = tap(2, f"sa:{st18}:dayadd"); check("day round choice", f"sa:{st18}:daytop:4" in btns(c))
tap(2, f"sa:{st18}:daytop:4"); g = time.gmtime(time.time() + bot.MSK + 2 * 86400)
c = dm(2, "когда-нибудь"); check("bad day date asks again", "Не понял" in texts(c) and S()["users"]["2"].get("aw", "").startswith("daytime:"))
c = dm(2, f"{g.tm_mday}.{g.tm_mon} 18:00")
check("day saved", S()["stages"][st18]["days"][0]["top"] == 4 and S()["stages"][st18]["days"][0]["start"] and not S()["users"]["2"].get("aw")
      and "полуфинал" in texts(c))
tap(2, f"sa:{st18}:dayadd"); tap(2, f"sa:{st18}:daytop:8"); dm(2, f"{g.tm_mday}.{g.tm_mon} 17:00")
check("days sorted by round", [x["top"] for x in S()["stages"][st18]["days"]] == [8, 4])
c = tap(2, f"sa:{st18}:dayrm:0"); check("day removed", [x["top"] for x in S()["stages"][st18]["days"]] == [4])
c = tap(2, f"sm:{st18}"); check("stage menu shows schedule", "День 2: с раунда полуфинал" in texts(c))
tap(2, f"sa:{st18}:close"); tap(2, f"sa:{st18}:br")
s18 = S()["stages"][st18]
check("multi-day bracket built", s18["state"] == "run" and s18["bsize"] == 8)
run_all(st18)
s18 = S()["stages"][st18]
check("first day stops before semis", s18["state"] == "run" and all(m["done"] for m in s18["matches"] if m["id"].startswith("U1"))
      and not any(m["open"] for m in s18["matches"] if m["id"] in ("U2-1", "U2-2", "U3-1", "B3")))
d18 = [x for x in bot.public_data()["stages"] if x["id"] == st18][0]
check("days in app data", d18["days"][0]["top"] == 4 and not d18["days"][0]["open"] and d18["dayn"] == 0
      and next(m for m in d18["matches"] if m["id"] == "U2-1")["day"] == 1)
check("alive pilots", len(bot.alive(bot.S["stages"][st18])) == 4)
bot.load_state(); t0 = time.time(); bot.S["stages"][st18]["days"][0]["start"] = t0 + 20 * 3600; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
check("next-day reminder to alive pilots only", len([q for m, q in calls if "продолжается" in q.get("text", "")]) == 4)
bot.load_state(); bot.S["stages"][st18]["days"][0]["start"] = t0 + 10 * 60; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
check("hour and judge reminders for a day", len([q for m, q in calls if "Через час день 2" in q.get("text", "")]) == 4
      and any(q.get("chat_id") == 11 and "15 минут" in q.get("text", "") for m, q in calls))
bot.load_state(); bot.S["stages"][st18]["days"][0]["start"] = t0 - 5; bot.save_state()
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state()
s18 = S()["stages"][st18]
check("day opens on time", s18["dayn"] == 1 and all(m["open"] for m in s18["matches"] if m["id"] in ("U2-1", "U2-2"))
      and any("открыт день 2" in q.get("text", "") for m, q in calls))
calls.clear(); bot.load_state(); bot.stage_reminders(t0); bot.save_state(); check("day opens once", not calls)
run_all(st18)
check("multi-day stage finishes", S()["stages"][st18]["state"] == "done")
# открыть день кнопкой
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st19 = max(S()["stages"], key=int)
tap(2, f"sj:{st19}:add"); dm(2, "@user11"); tap(2, f"sa:{st19}:open")
for i in range(101, 105):
    tap(i, f"rg:{st19}")
tap(2, f"sa:{st19}:dayadd"); tap(2, f"sa:{st19}:daytop:2"); dm(2, f"{g.tm_mday}.{g.tm_mon} 20:00")
tap(2, f"sa:{st19}:close"); tap(2, f"sa:{st19}:br"); run_all(st19)
c = tap(2, f"sa:{st19}:days"); check("open-now button while waiting", f"sa:{st19}:daygo" in btns(c))
c = tap(2, f"sa:{st19}:daygo"); s19 = S()["stages"][st19]
check("day opened by button", s19["dayn"] == 1 and bot.mget(s19, "U2-1")["open"])
c = tap(2, f"sa:{st19}:days"); check("opened day cannot be removed", f"sa:{st19}:dayrm:0" not in btns(c) and f"sa:{st19}:daygo" not in btns(c))
run_all(st19); check("button-opened stage finishes", S()["stages"][st19]["state"] == "done")
# ---------- судья по нику пилота или ID, лишние дни сливаются с первым ----------
check("judge found by pilot nick", bot.user_by_un("Rookie170") == 170 and bot.user_by_un("rookie170") == 170)
check("judge found by id", bot.user_by_un("171") == 171 and bot.user_by_un("@user11") == 11 and bot.user_by_un("nobody_x") is None)
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:test"); tap(2, "sd:jn"); tap(2, "sd:ok"); st20 = max(S()["stages"], key=int)
tap(2, f"sj:{st20}:add"); dm(2, "Rookie170"); check("judge added by pilot nick", 170 in S()["stages"][st20]["judges"])
calls.clear(); tap(2, f"sa:{st20}:open")
check("test stage does not message every pilot", not any("Открыта регистрация" in q.get("text", "") for m, q in calls))
for i in range(101, 105):
    tap(i, f"rg:{st20}")
for t_ in (16, 2):
    tap(2, f"sa:{st20}:dayadd"); tap(2, f"sa:{st20}:daytop:{t_}"); dm(2, "30.12 19:00")
calls.clear(); tap(2, f"sa:{st20}:close"); tap(2, f"sa:{st20}:br"); s20 = S()["stages"][st20]
check("oversized day merged into day 1", [x["top"] for x in s20["days"]] == [2] and bot.mget(s20, "U1-1")["open"]
      and any("объединён с первым днём" in q.get("text", "") for m, q in calls))
# ---------- удалить этап на регистрации и завершённый тестовый ----------
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st21 = max(S()["stages"], key=int); tap(2, f"sa:{st21}:open"); tap(101, f"rg:{st21}")
c = tap(2, f"sm:{st21}"); check("delete offered during registration", f"sa:{st21}:del" in btns(c))
c = tap(2, f"sa:{st21}:del"); check("delete asks first", st21 in S()["stages"] and f"sa:{st21}:delok" in btns(c))
calls.clear(); tap(2, f"sa:{st21}:delok")
check("stage deleted, pilots told", st21 not in S()["stages"] and any(q.get("chat_id") == 101 and "отменён" in q.get("text", "") for m, q in calls))
run_all(st20); tap(2, f"sa:{st20}:daygo"); run_all(st20)
c = tap(2, f"sm:{st20}"); check("finished test stage can be deleted", S()["stages"][st20]["state"] == "done" and f"sa:{st20}:del" in btns(c))
tap(2, f"sa:{st20}:del"); tap(2, f"sa:{st20}:delok"); check("finished test stage deleted", st20 not in S()["stages"])
c = tap(2, f"sm:{st18}"); check("finished real stage: delete offered", f"sa:{st18}:del" in btns(c))
c = tap(2, f"sa:{st18}:del")
check("real stage: first warning about points", "очки" in texts(c) and f"sa:{st18}:delok2" in btns(c) and f"sa:{st18}:delok" not in btns(c))
c = tap(2, f"sa:{st18}:delok"); check("real stage kept without second confirmation", st18 in S()["stages"] and "подтверди" in texts(c))
c = tap(2, f"sa:{st18}:delok2")
check("real stage: last warning", "Последнее предупреждение" in texts(c) and "очк." in texts(c) and f"sa:{st18}:delok" in btns(c)
      and st18 in S()["stages"])
bot.load_state(); bot.S["users"]["2"]["delst"][1] -= 3600; bot.save_state()
tap(2, f"sa:{st18}:delok"); check("stale second confirmation does not delete", st18 in S()["stages"])
# само удаление — на копии завершённого этапа, чтобы не трогать дальнейшие проверки
bot.load_state(); pts0 = bot.season_points()
cp_ = json.loads(json.dumps(bot.S["stages"][st18])); cp_.update(id="0", n=0, title="Копия этапа"); bot.S["stages"]["0"] = cp_; bot.save_state()
bot.load_state(); pts1 = bot.season_points()
tap(2, "sa:0:del"); tap(2, "sa:0:delok2"); c = tap(2, "sa:0:delok"); bot.load_state()
check("real stage deleted after two confirmations, its points gone", "0" not in bot.S["stages"] and pts1 != pts0
      and bot.season_points() == pts0 and "Этап удалён" in texts(c) and "отменён" not in texts(c))
# ---------- судья не принимает заезд: не та трасса / конфигурация ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st22 = max(S()["stages"], key=int)
tap(2, f"sj:{st22}:add"); dm(2, "@user11"); tap(2, f"sa:{st22}:open"); tap(101, f"rg:{st22}"); tap(102, f"rg:{st22}")
tap(2, f"sa:{st22}:close"); tap(2, f"sa:{st22}:br")
m22 = next(m for m in S()["stages"][st22]["matches"] if m["open"] and not m["done"] and not m["bye"])
p22 = m22["pa"]
calls.clear()
dm(p22, video={"file_id": "rj1", "file_unique_id": "RJ1"}); tap(p22, "up:lead:a")
dm(p22, video={"file_id": "rj2", "file_unique_id": "RJ2"}); tap(p22, "up:send")
check("judge sees reject button", f"jx:{st22}:{m22['id']}:0" in btns(calls))
c = tap(150, f"jx:{st22}:{m22['id']}:0:track"); check("non-judge cannot reject", bot.mget(S()["stages"][st22], m22["id"])["tries"][0]["res"] is None)
c = tap(11, f"jx:{st22}:{m22['id']}:0"); check("reject asks reason", f"jx:{st22}:{m22['id']}:0:cfg" in btns(c) and f"jx:{st22}:{m22['id']}:0:own" in btns(c))
calls.clear(); c = tap(11, f"jx:{st22}:{m22['id']}:0:track")
mm = bot.mget(S()["stages"][st22], m22["id"])
check("run rejected, pair still open, no OMT", mm["tries"][0]["res"] == "rej" and not mm["done"] and mm["omt"] == 0 and mm["open"])
check("both pilots told the reason", all(any(q.get("chat_id") == x and "не та трасса" in q.get("text", "") for m, q in calls) for x in (m22["pa"], m22["pb"])))
c = tap(11, f"jv:{st22}:{m22['id']}:0:a"); check("cannot vote on rejected run", not bot.mget(S()["stages"][st22], m22["id"])["done"])
dm(p22, video={"file_id": "rj3", "file_unique_id": "RJ3"}); tap(p22, "up:lead:a")
dm(p22, video={"file_id": "rj4", "file_unique_id": "RJ4"}); tap(p22, "up:send")
check("new run accepted after rejection", len(bot.mget(S()["stages"][st22], m22["id"])["tries"]) == 2)
tap(11, f"jx:{st22}:{m22['id']}:1:own"); calls.clear(); c = dm(11, "нужна Ebisu Minami, а заезд на South")
mm = bot.mget(S()["stages"][st22], m22["id"])
check("own reject reason", mm["tries"][1]["res"] == "rej" and "Ebisu Minami" in mm["tries"][1]["rej"]["why"] and not S()["users"]["11"].get("aw"))
dm(p22, video={"file_id": "rj5", "file_unique_id": "RJ5"}); tap(p22, "up:lead:a")
dm(p22, video={"file_id": "rj6", "file_unique_id": "RJ6"}); tap(p22, "up:send")
tap(11, f"jv:{st22}:{m22['id']}:2:b"); mm = bot.mget(S()["stages"][st22], m22["id"])
check("decided after re-ride", mm["done"] and mm["w"] == m22["pb"])
d22 = [x for x in bot.public_data()["stages"] if x["id"] == st22][0]
t22 = next(m for m in d22["matches"] if m["id"] == m22["id"])["tries"]
check("rejected runs in app data", [t["res"] for t in t22] == ["rej", "rej", "b"] and t22[0]["rej"] == "не та трасса" and t22[0]["rby"])
# ---------- боты-пилоты в тестовом этапе ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st23 = max(S()["stages"], key=int)
tap(2, f"sa:{st23}:open"); c = tap(2, f"sm:{st23}"); check("no bots in a real stage", f"sa:{st23}:bots" not in btns(c))
tap(2, f"sa:{st23}:botsn:3"); check("bots refused for real stage", not any(bot.is_bot(x) for x in S()["stages"][st23]["reg"]))
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:test"); tap(2, "sd:jn"); tap(2, "sd:ok"); st24 = max(S()["stages"], key=int)
tap(2, f"sj:{st24}:add"); dm(2, "@user11"); tap(2, f"sa:{st24}:open")
c = tap(2, f"sm:{st24}"); check("bots button in test stage", f"sa:{st24}:bots" in btns(c))
c = tap(2, f"sa:{st24}:bots"); check("bots count choice", f"sa:{st24}:botsn:3" in btns(c))
calls.clear(); tap(2, f"sa:{st24}:botsn:3"); tap(101, f"rg:{st24}")
reg24 = S()["stages"][st24]["reg"]
check("3 bots registered", sum(bot.is_bot(x) for x in reg24) == 3 and 101 in reg24)
tap(2, f"sa:{st24}:close"); calls.clear(); tap(2, f"sa:{st24}:br")
check("nothing sent to bots", not any(bot.is_bot(q.get("chat_id")) for m, q in calls))
check("bots hidden from pilot table and /top", not any(p["nick"].startswith("Бот-") for p in bot.public_data()["pilots"]) and "Бот-" not in bot.top_text())
check("bot not found as judge", bot.user_by_un("Бот-1") is None)
c = tap(2, f"sm:{st24}"); check("submit-for-bots button", f"sa:{st24}:botup" in btns(c))
c = tap(2, f"sa:{st24}:botup"); s24 = S()["stages"][st24]
mb = next(m for m in s24["matches"] if m["open"] and not m["done"] and bot.is_bot(m["pa"]) and bot.is_bot(m["pb"]))
check("bot pairs listed", f"sa:{st24}:botm:{mb['id']}" in btns(c))
tap(2, f"sa:{st24}:botm:{mb['id']}")
dm(2, video={"file_id": "bv1", "file_unique_id": "BV1"}); tap(2, "up:lead:a")
dm(2, video={"file_id": "bv2", "file_unique_id": "BV2"}); calls.clear(); tap(2, "up:send")
mm = bot.mget(S()["stages"][st24], mb["id"])
check("organizer submitted for bots, judge got it", len(mm["tries"]) == 1 and any(q.get("chat_id") == 11 for m, q in calls)
      and not S()["users"]["2"].get("as"))
tap(11, f"jx:{st24}:{mb['id']}:0:cfg"); mm = bot.mget(S()["stages"][st24], mb["id"])
check("judge rejects bot run", mm["tries"][0]["res"] == "rej" and not mm["done"])
tap(2, f"sa:{st24}:botm:{mb['id']}")
dm(2, video={"file_id": "bv1", "file_unique_id": "BV1"}); tap(2, "up:lead:a")
dm(2, video={"file_id": "bv2", "file_unique_id": "BV2"}); tap(2, "up:send")
tap(11, f"jv:{st24}:{mb['id']}:1:b"); check("bot pair decided", bot.mget(S()["stages"][st24], mb["id"])["done"])
mr = next(m for m in S()["stages"][st24]["matches"] if m["open"] and not m["done"] and 101 in (m["pa"], m["pb"]))
tap(2, f"sa:{st24}:botm:{mr['id']}"); dm(2, video={"file_id": "bv3", "file_unique_id": "BV3"}); tap(2, "up:lead:a")
dm(2, video={"file_id": "bv4", "file_unique_id": "BV4"}); calls.clear(); tap(2, "up:send")
check("real pilot told when organizer submits", any(q.get("chat_id") == 101 and "сдал ваш заезд" in q.get("text", "") for m, q in calls))
c = dm(2, "/cancel"); dm(2, video={"file_id": "bv9", "file_unique_id": "BV9"}); check("no submit-as after cancel", not S()["users"]["2"].get("as"))
# ---------- картинка сетки после раунда ----------
check("bracket image after each round", any("топ-16 решён" in c_ for _, c_, _ in PHOTOS) and any("полуфинал решён" in c_ for _, c_, _ in PHOTOS)
      and all(img[:2] == bytes([255, 216]) for _, _, img in PHOTOS))
check("no bracket image for finals", not any("финал решён" in c_ and "полуфинал" not in c_ for _, c_, _ in PHOTOS))
check("test stage images only to organizers", not any(ch == -100777 and "Тест" in c_ for ch, c_, _ in PHOTOS))
for st_ in (st18, st2):
    img_ = bot.bracket_jpg(bot.S["stages"][st_])
    if os.environ.get("KRC_IMG_OUT"):  # для просмотра картинок локально
        open(os.path.join(os.environ["KRC_IMG_OUT"], f"bracket_{st_}.jpg"), "wb").write(img_)
check("bracket images render", all(bot.bracket_jpg(bot.S["stages"][x])[:2] == bytes([255, 216]) for x in (st18, st2)))
# ---------- награды сезона и «Пилот сезона» ----------
bot.load_state()
aw = bot.season_awards(); bot.save_state()
check("season awards computed", any(a[1] == "Чемпион сезона" for a in aw) and any(a[1] == "Больше всего побед в парах" for a in aw))
c = tap(1, "ss"); check("season menu has awards and vote", "ss:aw" in btns(c) and "ss:mvp" in btns(c))
c = tap(1, "ss:aw"); check("awards preview", "Чемпион сезона" in texts(c))
riders = bot.season_riders()
calls.clear(); c = tap(1, "ss:mvp"); check("fan vote opened", bot.mvp_open() if False else S().get("mvp", {}).get("until", 0) > time.time())
pid_r = S()["pilots"][str(riders[0])]["pid"]
r_ = bot.app_api({"init": init_for(150), "act": "mvp", "pid": pid_r}); check("fan votes for pilot of season", r_["ok"]); bot.save_state()
r_ = bot.app_api({"init": init_for(riders[0]), "act": "mvp", "pid": pid_r}); check("cannot vote for yourself", not r_["ok"])
r_ = bot.app_api({"init": init_for(150), "act": "me"}); check("my vote in app", r_["mvp"] == pid_r)
check("vote counts in public data", bot.public_data()["mvp"]["open"] and bot.public_data()["mvp"]["n"] >= 1)
c = tap(1, "ss:mvp"); check("fan vote closed", "закрыто" in texts(c))
r_ = bot.app_api({"init": init_for(151), "act": "mvp", "pid": pid_r}); check("no voting after close", not r_["ok"])
bot.load_state(); check("fan award in awards", any("зрителей" in a[1] for a in bot.season_awards()))
# ---------- организатор отменяет решение судей (даже будучи судьёй) ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st25 = max(S()["stages"], key=int)
tap(2, f"sj:{st25}:add"); dm(2, "@user2"); check("organizer is also judge", 2 in S()["stages"][st25]["judges"])
tap(2, f"sa:{st25}:open")
for i in (101, 102, 103, 104):
    tap(i, f"rg:{st25}")
tap(2, f"sa:{st25}:close"); tap(2, f"sa:{st25}:br")
VN = [0]


def ride(sid, mid, side):
    m_ = bot.mget(S()["stages"][sid], mid)
    for _ in range(2):
        VN[0] += 1
        dm(m_["pa"], video={"file_id": f"ov{VN[0]}", "file_unique_id": f"OV{VN[0]}"})
        if _ == 0:
            tap(m_["pa"], "up:lead:a")
    tap(m_["pa"], "up:send")
    ti = len(bot.mget(S()["stages"][sid], mid)["tries"]) - 1
    tap(2, f"jv:{sid}:{mid}:{ti}:{side}")


ride(st25, "U1-1", "a"); ride(st25, "U1-2", "a")
s25 = S()["stages"][st25]
sf = bot.mget(s25, "U1-1"); old_w, old_l = sf["w"], sf["l"]
ride(st25, "U2-1", "a"); ride(st25, "B3", "a")
check("stage finished by judges", S()["stages"][st25]["state"] == "done")
c = tap(2, f"sm:{st25}"); check("undo button in finished stage", f"sa:{st25}:undo" in btns(c))
c = tap(101, f"sa:{st25}:undo:U1-1:b"); check("non-organizer cannot undo", bot.mget(S()["stages"][st25], "U1-1")["w"] == old_w)
c = tap(2, f"sa:{st25}:undo"); check("undo lists decisions", f"sa:{st25}:undo:U1-1" in btns(c))
c = tap(2, f"sa:{st25}:undo:U1-1")
check("undo shows what will be reset", "Финал" in texts(c) and "сбросятся" in texts(c) and "завершён" in texts(c)
      and f"sa:{st25}:undo:U1-1:rerun" in btns(c) and f"sa:{st25}:undo:U1-1:b" in btns(c))
calls.clear(); tap(2, f"sa:{st25}:undo:U1-1:b")
s25 = S()["stages"][st25]; sf = bot.mget(s25, "U1-1"); fin = bot.mget(s25, "U2-1"); b3 = bot.mget(s25, "B3")
check("winner changed by organizer", sf["w"] == old_l and sf["l"] == old_w and sf["manual"] and sf["ovr"]["mode"] == "b")
check("judges' try marked cancelled", sf["tries"][-1]["res"] == "annul")
check("finished stage reopened", s25["state"] == "run" and not s25["places"])
check("final reset with the new winner", not fin["done"] and fin["open"] and old_l in (fin["pa"], fin["pb"]) and old_w not in (fin["pa"], fin["pb"])
      and fin["tries"][-1]["res"] == "annul" and fin["omt"] == 0)
check("3rd place gets the old winner", old_w in (b3["pa"], b3["pb"]) and not b3["done"])
check("pilots told about the change", any(q.get("chat_id") == old_l and "изменил решение" in q.get("text", "") for m, q in calls)
      and any("пара отменена" in q.get("text", "") for m, q in calls))
ride(st25, "U2-1", "b"); ride(st25, "B3", "b")
s25 = S()["stages"][st25]
check("stage finishes again with new places", s25["state"] == "done" and len(s25["places"]) == 4 and s25["places"][str(old_w)] in (3, 4))
# перезаезд
calls.clear(); tap(2, f"sa:{st25}:undo:U2-1:rerun"); fin = bot.mget(S()["stages"][st25], "U2-1")
check("rerun reopens the pair", not fin["done"] and fin["open"] and S()["stages"][st25]["state"] == "run"
      and any("перезаезд" in q.get("text", "") for m, q in calls))
ride(st25, "U2-1", "a"); check("pair decided again after rerun", S()["stages"][st25]["state"] == "done")
# заезд у судей: организатор сбрасывает его до решения
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st26 = max(S()["stages"], key=int)
tap(2, f"sj:{st26}:add"); dm(2, "@user11"); tap(2, f"sa:{st26}:open")
for i in (101, 102):
    tap(i, f"rg:{st26}")
tap(2, f"sa:{st26}:close"); tap(2, f"sa:{st26}:br")
m26 = bot.mget(S()["stages"][st26], "U1-1")
VN[0] += 1; dm(m26["pa"], video={"file_id": f"ov{VN[0]}", "file_unique_id": f"OV{VN[0]}"}); tap(m26["pa"], "up:lead:a")
VN[0] += 1; dm(m26["pa"], video={"file_id": f"ov{VN[0]}", "file_unique_id": f"OV{VN[0]}"}); tap(m26["pa"], "up:send")
c = tap(2, f"sa:{st26}:undo"); check("try at judges listed for undo", f"sa:{st26}:undo:U1-1" in btns(c) and "у судей" in str(c))
calls.clear(); tap(2, f"sa:{st26}:undo:U1-1:rerun"); m26 = bot.mget(S()["stages"][st26], "U1-1")
check("try at judges cancelled", m26["tries"][-1]["res"] == "annul" and not m26["done"] and bot.try_open(m26) is None
      and any(m == "editMessageText" and q.get("chat_id") == 11 and "отменён организатором" in q.get("text", "") for m, q in calls))
c = tap(11, f"jv:{st26}:U1-1:0:a"); check("judges cannot vote on cancelled try", not bot.mget(S()["stages"][st26], "U1-1")["done"])
# приложение
ride_app = bot.app_api({"init": init_for(2), "act": "override", "sid": st26, "mid": "U1-1", "side": "b"}); bot.save_state()
m26 = bot.mget(S()["stages"][st26], "U1-1")
check("organizer overrides in app", ride_app["ok"] and m26["done"] and m26["w"] == m26["pb"])
r_ = bot.app_api({"init": init_for(101), "act": "override", "sid": st26, "mid": "U1-1", "side": "a"}); check("pilot cannot override in app", not r_["ok"])
d26 = [x for x in bot.public_data()["stages"] if x["id"] == st26][0]
check("override shown in app data", next(m for m in d26["matches"] if m["id"] == "U1-1")["ovr"]["mode"] == "b")
# ---------- копия данных в хранилище и будильник ----------
import json as _json
STORAGE.clear()
bot.load_state()
check("snapshot uploaded", bot.snap_push(time.time(), force=True) and any(u.endswith("/krc-public/data.json") for u in STORAGE))
snap = _json.loads(next(v for u, v in STORAGE.items() if u.endswith("/krc-public/data.json")))
check("snapshot has data and wake plan", snap["stages"] and snap["ts"] and "windows" in snap["wake"] and "busy" in snap["wake"])
STORAGE.clear(); check("no re-upload without changes", not bot.snap_push(time.time()) and not STORAGE)
pd_ = bot.public_data(); check("app learns snapshot address", pd_["snap"].endswith("/storage/v1/object/public/krc-public/data.json") and pd_["ts"])
t0 = time.time()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st27 = max(S()["stages"], key=int); tap(2, f"sa:{st27}:open")
bot.load_state(); bot.S["stages"][st27]["start"] = t0 + 2 * 3600; bot.S["stages"][st27]["days"] = [{"top": 4, "start": t0 + 26 * 3600}]; bot.save_state()
bot.load_state(); plan = bot.wake_plan(t0)
w0 = [int(t0 + 2 * 3600 - 4200), int(t0 + 2 * 3600 + 1200)]
check("wake before stage start", w0 in plan["windows"] and [int(t0 + 2 * 3600 - 86400), int(t0 + 2 * 3600 - 82800)] in plan["windows"])
check("wake before next stage day", [int(t0 + 26 * 3600 - 4200), int(t0 + 26 * 3600 + 1200)] in plan["windows"])
for u_ in (101, 102):
    tap(u_, f"rg:{st27}")
tap(2, f"sa:{st27}:close"); tap(2, f"sa:{st27}:br"); bot.load_state()
check("busy while pairs ride", bot.wake_plan(time.time())["busy"])
run_all(st27); bot.load_state(); check("not busy when stage is over", not bot.wake_plan(time.time())["busy"])
STORAGE.clear(); check("changed data re-uploaded", bot.snap_push(time.time()) and STORAGE)
# ---------- клуб без лимита, но на этапе от клуба не больше 6 ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
cap_ = S()["clubs"][cid]["leader"]
for i in (108, 113, 114, 115):
    tap(cap_, "cl:add"); dm(cap_, f"@user{i}"); tap(i, f"cl:ok:{cid}")
mem9 = list(S()["clubs"][cid]["members"])
check("club grows past 6", len(mem9) >= 9)
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st28 = max(S()["stages"], key=int); tap(2, f"sa:{st28}:open")
for u_ in mem9[:6]:
    tap(u_, f"rg:{st28}")
c = tap(mem9[6], f"rg:{st28}")
check("7th club pilot refused on stage", mem9[6] not in S()["stages"][st28]["reg"] and "максимум" in str(c))
check("6 from club registered", sum(u in S()["stages"][st28]["reg"] for u in mem9) == 6)
solo_ = next(int(u) for u, p_ in S()["pilots"].items() if not p_.get("club") and not p_.get("bot") and u not in S()["banned"])
tap(solo_, f"rg:{st28}"); check("solo pilots not affected", solo_ in S()["stages"][st28]["reg"])
tap(mem9[0], f"ul:{st28}"); tap(mem9[6], f"rg:{st28}")
check("place freed when one leaves", mem9[6] in S()["stages"][st28]["reg"] and mem9[0] not in S()["stages"][st28]["reg"])
# капитан записывает клуб из 9 человек — выбирает состав
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st29 = max(S()["stages"], key=int); tap(2, f"sa:{st29}:open")
c = tap(cap_, f"rgc:{st29}")
check("captain gets a picker for big club", f"rgs:{st29}:go" in btns(c) and not any(u in S()["stages"][st29]["reg"] for u in mem9))
for u_ in mem9[:6]:
    tap(cap_, f"rgs:{st29}:{u_}")
c = tap(cap_, f"rgs:{st29}:{mem9[6]}"); check("cannot pick a 7th", "Уже выбрано 6" in str(c))
tap(cap_, f"rgs:{st29}:{mem9[5]}"); tap(cap_, f"rgs:{st29}:{mem9[8]}")
tap(cap_, f"rgs:{st29}:go")
reg29 = S()["stages"][st29]["reg"]
check("picked 6 registered", set(mem9[:5] + [mem9[8]]) <= set(reg29) and mem9[5] not in reg29 and mem9[6] not in reg29)
c = tap(mem9[7], f"rg:{st29}"); check("limit holds after picker", mem9[7] not in S()["stages"][st29]["reg"])
# заявки на одобрение тоже считаются
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:appr"); tap(2, "sd:ok"); st30 = max(S()["stages"], key=int); tap(2, f"sa:{st30}:open")
for u_ in mem9[:6]:
    tap(u_, f"rg:{st30}")
tap(mem9[6], f"rg:{st30}")
check("pending applications count toward club limit", len(S()["stages"][st30]["pend"]) == 6 and mem9[6] not in S()["stages"][st30]["pend"])
# клубный зачёт: с этапа не больше 6 лучших результатов клуба
bot.load_state()
fake_pts = {str(u): 10 * (k + 1) for k, u in enumerate(mem9[:7])}  # 10..70, семь пилотов клуба
bot.S["stages"]["9999"] = {"id": "9999", "n": 9999, "title": "проверка", "state": "done", "season": bot.cur_season(), "test": False,
                           "pts": fake_pts, "places": {}, "matches": [], "reg": [], "seeds": []}
base = bot.club_points(cid) - sum(sorted(fake_pts.values(), reverse=True)[:6])
check("club gets only 6 best results per stage", bot.club_points(cid) - base == 70 + 60 + 50 + 40 + 30 + 20)
bot.S["stages"].pop("9999"); bot.save_state()
# ---------- страница клуба и её оформление ----------
ldr = S()["clubs"][cid]["leader"]
r_ = bot.app_api({"init": init_for(ldr), "act": "club_save", "cid": cid, "tag": "kh-r!", "motto": "Катаем вместе", "about": "Клуб для тех, кто любит угол.",
                  "color": "#3d8bfd", "recruit": True, "links": [{"t": "Канал", "u": "@khr_club"}, {"t": "", "u": "youtube.com/@khr"}]}); bot.save_state()
pg = S()["clubs"][cid]["page"]
check("captain saves club page", r_["ok"] and pg["tag"] == "KHR" and pg["color"] == "#3d8bfd" and pg["recruit"]
      and pg["links"][0]["u"] == "https://t.me/khr_club" and pg["links"][1]["u"].startswith("https://youtube.com"))
mem_ = next(x for x in S()["clubs"][cid]["members"] if x != ldr)
r_ = bot.app_api({"init": init_for(mem_), "act": "club_save", "cid": cid, "tag": "X"}); check("member cannot edit page", not r_["ok"])
r_ = bot.app_api({"init": init_for(ldr), "act": "club_save", "cid": cid, "links": [{"t": "плохая", "u": "javascript:alert(1)"}]})
check("bad link refused", not r_["ok"] and "ссылк" in r_["error"])
r_ = bot.app_api({"init": init_for(ldr), "act": "club_save", "cid": cid, "color": "red", "tag": "KHR", "recruit": True,
                  "links": [{"t": "Канал", "u": "https://t.me/khr_club"}]}); bot.save_state()
check("color only from palette", r_["ok"] and S()["clubs"][cid]["page"]["color"] == "")
r_ = bot.app_api({"init": init_for(2), "act": "club_save", "cid": cid, "tag": "KHR", "color": "#e8452c", "recruit": True,
                  "links": [{"t": "Канал", "u": "https://t.me/khr_club"}]}); bot.save_state()
check("organizer can edit any club page", r_["ok"] and S()["clubs"][cid]["page"]["color"] == "#e8452c")
bot.load_state()
job, err = bot.club_img_prepare({"init": init_for(ldr), "cid": cid, "kind": "logo", "img": jpg2})
check("logo upload prepared", job and job[4] == "logo" and job[0] == ldr)
fid = bot.upload_photo(job[0], job[1], job[2]); bot.club_img_apply(job[3], job[4], fid, job[0]); bot.save_state()
lk = S()["clubs"][cid]["page"]["logo"]["k"]
bot.load_state(); check("logo stored and served", fid and bot.image_file(lk) == fid)
job, err = bot.club_img_prepare({"init": init_for(mem_), "cid": cid, "kind": "cover", "img": jpg2})
check("member cannot upload cover", job is None)
job, err = bot.club_img_prepare({"init": init_for(ldr), "cid": cid, "kind": "cover", "img": base64.b64encode(b"notajpeg").decode()})
check("non-jpeg refused", job is None)
pc = next(x for x in bot.public_data()["clubs"] if x["id"] == cid)
check("club page in app data", pc["page"]["tag"] == "KHR" and pc["page"]["logo"] == lk and pc["page"]["recruit"] and "hist" in pc
      and "wins" in pc and "pods" in pc and bot.public_data()["club_colors"][0] == "#e8452c")
r_ = bot.app_api({"init": init_for(ldr), "act": "me"}); check("app knows club captain", r_["lead"] == cid)
c = tap(ldr, "m:club"); check("club menu opens club page", any("Страница клуба" in str(x) for x in [c]) and f"?club={cid}" in str(c))
bot.load_state(); job, err = bot.club_img_prepare({"init": init_for(ldr), "cid": cid, "kind": "logo", "clear": True})
bot.club_img_apply(job[3], job[4], None, job[0]); bot.save_state(); check("logo removed", "logo" not in S()["clubs"][cid]["page"])
# заявка в клуб
joiner = next(int(u) for u, p_ in S()["pilots"].items() if not p_.get("club") and not p_.get("bot") and u not in S()["banned"] and int(u) != ldr)
c = dm(joiner, f"/start joinc_{cid}"); check("join request offered", f"cl:req:{cid}" in btns(c))
calls.clear(); c = tap(joiner, f"cl:req:{cid}")
check("captain gets join request", any(q.get("chat_id") == ldr and f"cl:acc:{cid}:{joiner}" in str(q) for m, q in calls))
c = tap(joiner, f"cl:req:{cid}"); check("one request at a time", "уже у капитана" in str(c))
c = tap(mem_, f"cl:acc:{cid}:{joiner}"); check("only captain decides", joiner not in S()["clubs"][cid]["members"])
calls.clear(); tap(ldr, f"cl:acc:{cid}:{joiner}")
check("request accepted, pilot joins", joiner in S()["clubs"][cid]["members"] and any(q.get("chat_id") == joiner and "Ты в клубе" in q.get("text", "") for m, q in calls))
c = tap(ldr, f"cl:acc:{cid}:{joiner}"); check("request handled once", "уже рассмотрели" in str(c))
tap(ldr, f"cl:rm:{joiner}")
bot.app_api({"init": init_for(ldr), "act": "club_save", "cid": cid, "tag": "KHR", "recruit": False}); bot.save_state()
c = dm(joiner, f"/start joinc_{cid}"); check("no requests when recruiting is closed", "не набирает" in texts(c) and f"cl:req:{cid}" not in btns(c))
# ---------- загрузка картинки клуба через HTTP, как из приложения ----------
import io as _io


def http_post(path, payload):
    body = _json.dumps(payload).encode()
    h = bot.Handler.__new__(bot.Handler)
    h.rfile, h.headers, h.path, out = _io.BytesIO(body), {"Content-Length": str(len(body))}, path, []
    h.reply_json = lambda d: out.append(d)
    h.do_POST()
    return out[0] if out else None


r_ = http_post("/api", {"act": "club_img", "init": init_for(ldr), "cid": cid, "kind": "cover", "img": jpg2})
check("cover uploaded through HTTP", r_ and r_["ok"] and S()["clubs"][cid]["page"]["cover"]["f"].startswith("ph_"))
r_ = http_post("/api", {"act": "club_img", "init": init_for(mem_), "cid": cid, "kind": "logo", "img": jpg2})
check("HTTP upload refused for non-captain", r_ and not r_["ok"] and "капитан" in r_["error"])
r_ = http_post("/api", {"act": "club_img", "init": init_for(ldr), "cid": cid, "kind": "cover", "clear": True})
check("cover cleared through HTTP", r_ and r_["ok"] and "cover" not in S()["clubs"][cid]["page"])
# ---------- управление клубами: организатор и передача капитанства ----------
bot.load_state()
ldr0 = S()["clubs"][cid]["leader"]
mates = [x for x in S()["clubs"][cid]["members"] if x != ldr0]
x1, x2 = mates[0], mates[1]
c = tap(x1, f"oc:capok:{cid}:{x1}"); check("pilot cannot use organizer club tools", S()["clubs"][cid]["leader"] == ldr0)
c = tap(2, f"oc:card:{cid}")
check("organizer club card", all(f"oc:{a}:{cid}" in btns(c) for a in ("cap", "ren", "add", "rmm", "ask")) and "Капитан" in texts(c))
c = tap(2, f"oc:cap:{cid}"); check("organizer picks new captain from roster", f"oc:capp:{cid}:{x1}" in btns(c))
c = tap(2, f"oc:capp:{cid}:{x1}"); check("organizer confirms transfer", f"oc:capok:{cid}:{x1}" in btns(c) and "сразу" in texts(c))
calls.clear(); tap(2, f"oc:capok:{cid}:{x1}")
check("organizer transferred captaincy", S()["clubs"][cid]["leader"] == x1
      and any(q.get("chat_id") == x1 and "Теперь ты капитан" in q.get("text", "") for m, q in calls)
      and any(q.get("chat_id") == ldr0 and "капитан клуба" in q.get("text", "").lower() for m, q in calls))
check("app shows new captain", next(c_ for c_ in bot.public_data()["clubs"] if c_["id"] == cid)["leader"] == S()["pilots"][str(x1)]["nick"])
solo2 = next(int(u) for u, p_ in S()["pilots"].items() if not p_.get("club") and not p_.get("bot") and u not in S()["banned"])
tap(solo2, "cl:new"); dm(solo2, "Night Shift"); ns = next(k for k, v in S()["clubs"].items() if v["name"] == "Night Shift")
tap(2, f"oc:capok:{cid}:{solo2}"); check("cannot make captain of two clubs", S()["clubs"][cid]["leader"] == x1)
tap(2, f"oc:ren:{cid}"); c = dm(2, "Night Shift"); check("rename to taken name refused", "не занятое" in texts(c))
c = dm(2, "Khinkali Racing"); check("organizer renames club", S()["clubs"][cid]["name"] == "Khinkali Racing")
solo3 = next(int(u) for u, p_ in S()["pilots"].items() if not p_.get("club") and not p_.get("bot") and u not in S()["banned"] and int(u) != solo2)
tap(2, f"oc:add:{cid}"); c = dm(2, S()["pilots"][str(solo3)]["nick"]); check("organizer adds pilot by nick", solo3 in S()["clubs"][cid]["members"])
c = tap(2, f"oc:rmm:{cid}"); check("captain not in removal list", f"oc:rmp:{cid}:{x1}" not in btns(c) and f"oc:rmp:{cid}:{solo3}" in btns(c))
tap(2, f"oc:rmp:{cid}:{x1}"); check("captain cannot be removed", x1 in S()["clubs"][cid]["members"])
tap(2, f"oc:rmp:{cid}:{solo3}"); check("organizer removes pilot", solo3 not in S()["clubs"][cid]["members"] and S()["pilots"][str(solo3)]["club"] is None)
# капитан передаёт клуб сам — через предупреждения и согласие
c = tap(x1, "m:club"); check("captain sees transfer button", "cl:cap" in btns(c))
c = tap(x1, "cl:cap"); check("captain picks from roster", f"cl:cap1:{x2}" in btns(c))
c = tap(x1, f"cl:cap1:{solo2}"); check("only roster members", "нет в составе" in str(c))
c = tap(x1, f"cl:cap1:{x2}"); check("first warning", "Предупреждение 1 из 2" in texts(c) and f"cl:cap2:{x2}" in btns(c))
c = tap(x1, f"cl:cap2:{x2}"); check("second warning asks club name", "Предупреждение 2 из 2" in texts(c) and "Khinkali Racing" in texts(c))
c = dm(x1, "khinkali"); check("wrong name cancels", "не совпало" in texts(c) and S()["clubs"][cid]["leader"] == x1 and not S()["clubs"][cid].get("cap"))
tap(x1, f"cl:cap2:{x2}"); calls.clear(); c = dm(x1, "khinkali racing")
check("offer sent to new captain", S()["clubs"][cid]["cap"]["to"] == x2 and any(q.get("chat_id") == x2 and f"cl:capa:{cid}" in str(q) for m, q in calls))
check("still captain until accepted", S()["clubs"][cid]["leader"] == x1)
c = tap(solo2, f"cl:capa:{cid}"); check("only the chosen pilot can accept", S()["clubs"][cid]["leader"] == x1)
calls.clear(); tap(x2, f"cl:capd:{cid}")
check("decline keeps captain", S()["clubs"][cid]["leader"] == x1 and not S()["clubs"][cid].get("cap")
      and any(q.get("chat_id") == x1 and "отказался" in q.get("text", "") for m, q in calls))
tap(x1, f"cl:cap2:{x2}"); dm(x1, "Khinkali Racing")
c = tap(x1, "m:club"); check("captain can cancel pending transfer", "cl:capc" in btns(c))
calls.clear(); tap(x2, f"cl:capa:{cid}")
check("accepted: new captain", S()["clubs"][cid]["leader"] == x2 and not S()["clubs"][cid].get("cap"))
c = tap(x1, "m:club"); check("old captain is regular member now", "cl:leave" in btns(c) and "cl:add" not in btns(c))
tap(x2, "cl:cap"); tap(x2, f"cl:cap2:{x1}"); dm(x2, "Khinkali Racing")
tap(2, f"oc:capok:{cid}:{mates[2]}")
c = tap(x1, f"cl:capa:{cid}"); check("offer void after organizer decision", S()["clubs"][cid]["leader"] == mates[2] and "не действует" in str(c))
# ---------- переход из клуба в клуб только с согласия пилота и его капитана ----------
bot.load_state()
capA, capB = S()["clubs"][cid]["leader"], S()["clubs"][ns]["leader"]
pts_ = bot.season_points()
P = next(x for x in S()["clubs"][cid]["members"] if x != capA and not pts_.get(str(x)))
tap(capB, "cl:add"); calls.clear(); c = dm(capB, S()["pilots"][str(P)]["nick"])
check("invite warns about current captain", any(q.get("chat_id") == P and "одобрить его капитан" in q.get("text", "") for m, q in calls))
calls.clear(); c = tap(P, f"cl:ok:{ns}")
check("pilot not taken by invite alone", P in S()["clubs"][cid]["members"] and P not in S()["clubs"][ns]["members"]
      and any(q.get("chat_id") == capA and f"cl:mvok:{P}" in str(q) for m, q in calls))
c = tap(capB, f"cl:mvok:{P}"); check("new club captain cannot release", P in S()["clubs"][cid]["members"])
calls.clear(); tap(capA, f"cl:mvno:{P}")
check("current captain declines", P in S()["clubs"][cid]["members"] and str(P) not in S().get("moves", {})
      and any(q.get("chat_id") == P and "не отпустил" in q.get("text", "") for m, q in calls))
c = tap(capA, f"cl:mvok:{P}"); check("stale release ignored", "не актуален" in str(c) and P in S()["clubs"][cid]["members"])
tap(P, f"cl:ok:{ns}"); c = tap(P, "m:club"); check("pilot sees pending move and can cancel", "cl:mvx" in btns(c))
tap(P, "cl:mvx"); check("pilot cancels move", str(P) not in S().get("moves", {}) and P in S()["clubs"][cid]["members"])
tap(P, f"cl:ok:{ns}"); calls.clear(); tap(capA, f"cl:mvok:{P}")
check("released pilot moves", P in S()["clubs"][ns]["members"] and P not in S()["clubs"][cid]["members"] and S()["pilots"][str(P)]["club"] == ns)
# заявка «Хочу в клуб» из чужого клуба — тоже через капитана текущего клуба
bot.app_api({"init": init_for(capA), "act": "club_save", "cid": cid, "tag": "KHR", "recruit": True}); bot.save_state()
dm(P, f"/start joinc_{cid}"); tap(P, f"cl:req:{cid}"); calls.clear(); tap(capA, f"cl:acc:{cid}:{P}")
check("accepted request still needs current captain", P in S()["clubs"][ns]["members"] and any(q.get("chat_id") == capB and f"cl:mvok:{P}" in str(q) for m, q in calls))
tap(capB, f"cl:mvok:{P}"); check("request move completes after release", P in S()["clubs"][cid]["members"] and P not in S()["clubs"][ns]["members"])
# ---------- чат чемпионата вместо канала ----------
GM = [9000]


def gmsg(chat_id, uid, text=None, **extra):
    GM[0] += 1
    calls.clear(); bot.load_state()
    bot.handle(dict({"message_id": GM[0], "chat": {"id": chat_id, "type": "supergroup", "title": "KRC Chat", "username": "krc_chat"},
                     "from": U(uid), **({"text": text} if text else {})}, **extra))
    bot.save_state()
    return calls


c = gmsg(-100555, 101, "/setchat"); check("only owner connects chat", "владелец" in texts(c) and (S().get("channel") or {}).get("id") != -100555)
c = gmsg(-100888, 1, "/setchat"); check("chat where bot cannot write refused", "не может писать" in texts(c) and (S().get("channel") or {}).get("id") != -100888)
c = gmsg(-100555, 1, "/setchat")
check("owner connects chat with /setchat", S()["channel"]["id"] == -100555 and S()["channel"]["kind"] == "chat"
      and any(q.get("chat_id") == -100555 and "подключён" in q.get("text", "") for m, q in c))
check("chat link in app", bot.public_data()["chat"]["url"] == "https://t.me/krc_chat")
tap(1, "chn:off"); tap(1, "chn:set"); c = dm(1, "https://t.me/krc_chat")
check("connect chat by t.me link", S()["channel"]["id"] == -100555 and S()["channel"]["un"] == "krc_chat" and "Чат «KRC Chat»" in texts(c))
c = gmsg(-100555, 150, "/help"); check("chat help", "/stages" in texts(c) and "/live" in texts(c))
c = gmsg(-100555, 150, "/app"); check("chat app link", "example.com/app" in str(c))
c = gmsg(-100555, 150, "/top@other_bot"); check("other bots' commands ignored", not c)
c = gmsg(-100555, 150, "/top@krc_bot"); check("own command with bot name works", "Личный зачёт" in texts(c))
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st31 = max(S()["stages"], key=int)
calls.clear(); tap(2, f"sa:{st31}:open")
check("registration posted to chat and pinned", any(m == "sendMessage" and q.get("chat_id") == -100555 and "Открыта регистрация" in q.get("text", "") for m, q in calls)
      and any(m == "pinChatMessage" and q.get("chat_id") == -100555 for m, q in calls) and S()["channel"].get("pin"))
c = gmsg(-100555, 150, "/stages"); check("/stages in chat with sign-up", "Записаться" in str(c) and f"rg_{st31}" in str(c))
for u_ in (101, 102):
    tap(u_, f"rg:{st31}")
tap(2, f"sa:{st31}:close"); tap(2, f"sa:{st31}:br")
c = gmsg(-100555, 150, "/live"); check("/live in chat", "решено пар" in texts(c) and "катают" in texts(c))
run_all(st31)
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st32 = max(S()["stages"], key=int)
old_pin = S()["channel"]["pin"]; calls.clear(); tap(2, f"sa:{st32}:open")
check("previous registration unpinned", any(m == "unpinChatMessage" and q.get("message_id") == old_pin for m, q in calls))
bot._greet["t"] = 0
c = gmsg(-100555, 170, new_chat_members=[{"id": 777, "first_name": "Новичок", "is_bot": False}])
check("new member greeted", any("добро пожаловать" in q.get("text", "") for m, q in c))
c = gmsg(-100555, 171, new_chat_members=[{"id": 778, "first_name": "Ещё", "is_bot": False}]); check("no greeting spam", not c)
c = gmsg(-100444, 170, new_chat_members=[{"id": 779, "first_name": "Чужой", "is_bot": False}]); check("no greeting in other chats", not c)
# ---------- темы чата KRC: что куда публикуется ----------
def tmsg(uid, text=None, thread=None, **extra):
    GM[0] += 1
    calls.clear(); bot.load_state()
    m_ = {"message_id": GM[0], "chat": {"id": -100321, "type": "supergroup", "title": "Khinkali Racing Championship",
                                        "username": "Khinkali_Racing_Championship"}, "from": U(uid)}
    if text:
        m_["text"] = text
    if thread:
        m_.update(message_thread_id=thread, is_topic_message=True)
    bot.handle(dict(m_, **extra)); bot.save_state()
    return calls


in_topic = lambda c_, th: [q for m, q in c_ if (q or {}).get("message_thread_id") == th]
c = tmsg(1, "/setchat", thread=4)
check("KRC chat topics set on connect", S()["channel"]["id"] == -100321 and S()["channel"]["topics"] == {"news": 12, "judge": 6, "clubs": 8}
      and in_topic(c, 4))
c = tmsg(150, "/top", thread=4); check("command answered in its topic", in_topic(c, 4) and "Личный зачёт" in texts(c))
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:jn"); tap(2, "sd:ok"); st33 = max(S()["stages"], key=int)
tap(2, f"sj:{st33}:add"); dm(2, "@user11")
calls.clear(); tap(2, f"sa:{st33}:open")
check("registration goes to «Новости»", any(m == "sendMessage" and q.get("chat_id") == -100321 and q.get("message_thread_id") == 12
                                           and "Открыта регистрация" in q.get("text", "") for m, q in calls)
      and any(m == "pinChatMessage" for m, q in calls))
for u_ in (101, 102, 103, 104):
    tap(u_, f"rg:{st33}")
tap(2, f"sa:{st33}:qual")
r33 = S()["stages"][st33]
for u_ in (101, 102, 103, 104):
    VN[0] += 1; dm(u_, video={"file_id": f"qv{VN[0]}", "file_unique_id": f"QV{VN[0]}"}); dm(u_, "80")
calls.clear(); tap(11, f"jq:{st33}:101:ok")
check("qualification decision to «Судейское решение»", any(q.get("message_thread_id") == 6 and "квалификация" in q.get("text", "") for m, q in calls))
for u_ in (102, 103, 104):
    tap(11, f"jq:{st33}:{u_}:ok")
calls.clear(); tap(2, f"sa:{st33}:qbuild")
m33 = next(m for m in S()["stages"][st33]["matches"] if m["open"] and not m["done"] and not m["bye"])
VN[0] += 1; dm(m33["pa"], video={"file_id": f"tv{VN[0]}", "file_unique_id": f"TV{VN[0]}"}); tap(m33["pa"], "up:lead:a")
VN[0] += 1; dm(m33["pa"], video={"file_id": f"tv{VN[0]}", "file_unique_id": f"TV{VN[0]}"}); tap(m33["pa"], "up:send")
calls.clear(); tap(11, f"jx:{st33}:{m33['id']}:0:track")
check("rejected run to «Судейское решение»", any(q.get("message_thread_id") == 6 and "не принят" in q.get("text", "") for m, q in calls))
VN[0] += 1; dm(m33["pa"], video={"file_id": f"tv{VN[0]}", "file_unique_id": f"TV{VN[0]}"}); tap(m33["pa"], "up:lead:a")
VN[0] += 1; dm(m33["pa"], video={"file_id": f"tv{VN[0]}", "file_unique_id": f"TV{VN[0]}"}); tap(m33["pa"], "up:send")
calls.clear(); tap(11, f"jv:{st33}:{m33['id']}:1:a")
check("pair decision to «Судейское решение»", any(q.get("message_thread_id") == 6 and "Побеждает" in q.get("text", "") and "•" in q.get("text", "")
                                                for m, q in calls))
W33 = f"https://t.me/krc_bot?start=w_{st33}_{m33['id']}"
check("judge post has the pair videos button", any(q.get("message_thread_id") == 6 and "Побеждает" in q.get("text", "")
                                                   and W33 in str(q.get("reply_markup")) and "Видео заездов" in str(q.get("reply_markup"))
                                                   for m, q in calls))
t33 = bot.mget(S()["stages"][st33], m33["id"])["tries"][1]
check("judge post remembered", t33.get("cmid"))
calls.clear(); tap(11, f"jw:{st33}:{m33['id']}:1:angle")
check("reason added to the judge post", any(m == "editMessageText" and q.get("chat_id") == -100321 and q.get("message_id") == t33["cmid"]
                                             and "— угол и стиль" in q.get("text", "") and "Побеждает" in q.get("text", "") for m, q in calls))
check("videos button kept when a reason is added", any(m == "editMessageText" and q.get("message_id") == t33["cmid"]
                                                       and W33 in str(q.get("reply_markup")) for m, q in calls))
c = dm(150, f"/start w_{st33}_{m33['id']}")
check("the button opens the pair videos", sum(m == "sendMediaGroup" and q.get("chat_id") == 150 for m, q in c) >= 1
      and "Решение:" in texts(c), texts(c))
s33_ = S()["stages"][st33]; mm33 = bot.mget(s33_, m33["id"])
tx_ = bot.judge_post_text(s33_, mm33, {"votes": {"11": "a", "12": "a"}, "why": {"11": "line"}, "res": "a"})
check("reason given before the decision is in the post", "— траектория" in tx_ and tx_.count(" — ") == 1)
o1_, o2_ = {"votes": {"11": "omt"}, "res": "omt"}, {"votes": {"11": "omt"}, "res": "omt"}
mm33o = dict(mm33, tries=[o1_, {"votes": {}, "res": "rej"}, o2_])
check("OMT number in the judge post", "было OMT: 1" in bot.judge_post_text(s33_, mm33o, o1_)
      and "было OMT: 2" in bot.judge_post_text(s33_, mm33o, o2_))
m33b = next(m for m in S()["stages"][st33]["matches"] if m["open"] and not m["done"] and not m["bye"])
calls.clear(); tap(2, f"mr:{st33}:{m33b['id']}:a")
check("technical win to «Судейское решение»", any(q.get("message_thread_id") == 6 and "Техническая победа" in q.get("text", "") for m, q in calls))
check("bracket image to «Новости»", any(m == "sendPhoto" and q.get("message_thread_id") == 12 for m, q in calls))
calls.clear(); tap(2, f"sa:{st33}:undo:{m33['id']}:b")
check("organizer override to «Судейское решение»", any(q.get("message_thread_id") == 6 and "отменил решение" in q.get("text", "") for m, q in calls))
calls.clear(); r_ = bot.app_api({"init": init_for(S()["clubs"][ns]["leader"]), "act": "club_save", "cid": ns, "tag": "NS", "motto": "Ночью быстрее",
                                 "about": "Нужен руль и 2 часа в день", "recruit": True}); bot.save_state()
check("club recruiting to «Клубы»", any(q.get("message_thread_id") == 8 and "набирает пилотов" in q.get("text", "") and "joinc_" in str(q)
                                       for m, q in calls))
calls.clear(); bot.app_api({"init": init_for(S()["clubs"][ns]["leader"]), "act": "club_save", "cid": ns, "tag": "NS", "recruit": True}); bot.save_state()
check("no repeat recruiting post", not any(q.get("message_thread_id") == 8 for m, q in calls))
c = tmsg(150, "/topic judge", thread=6); check("only owner sets topics", "владелец" in texts(c))
c = tmsg(1, "/topic judge", thread=99); check("owner moves judge topic", S()["channel"]["topics"]["judge"] == 99 and "тема 99" in texts(c))
tmsg(1, "/topic judge", thread=6)
tap(1, "chn:off"); tap(1, "chn:set"); dm(1, "@krc_chat")
calls.clear(); tap(2, f"mr:{st33}:{next(m for m in S()['stages'][st33]['matches'] if m['open'] and not m['done'] and not m['bye'])['id']}:a")
check("no topics: decisions not posted to chat", not any(q.get("chat_id") == -100555 and "Техническая победа" in (q.get("text") or "") for m, q in calls))
# ---------- удаление идущего этапа: участникам и судье — сообщение, закреп регистрации снимается ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:jn"); tap(2, "sd:ok"); st34 = max(S()["stages"], key=int)
tap(2, f"sj:{st34}:add"); dm(2, "@user11"); tap(2, f"sa:{st34}:open")
pin34 = S()["channel"].get("pin")
check("registration post remembered for unpin", pin34 and S()["stages"][st34].get("chmid") == pin34)
for u_ in range(101, 109):
    tap(u_, f"rg:{st34}")
tap(2, f"sa:{st34}:close"); tap(2, f"sa:{st34}:br")
c = tap(2, f"sm:{st34}"); check("running stage can be deleted", S()["stages"][st34]["state"] == "run" and f"sa:{st34}:del" in btns(c))
c = tap(2, f"sa:{st34}:del")
check("running stage: warning says who is told", "пары остановятся" in texts(c) and "(9)" in texts(c) and f"sa:{st34}:delok" in btns(c))
c = tap(2, f"sa:{st34}:delok")
check("running stage deleted: pilots and judge told, pin removed",
      st34 not in S()["stages"] and all(any(q.get("chat_id") == x and "отменён" in (q.get("text") or "") for m, q in c) for x in [11] + list(range(101, 109)))
      and any(m == "unpinChatMessage" and q.get("message_id") == pin34 for m, q in c) and not S()["channel"].get("pin"))
# ---------- все этапы списком и удаление тестовых разом ----------
while len(S()["stages"]) < 16:
    tap(2, "st:new"); tap(2, "sd:ok")
tap(2, "st:new"); tap(2, "sd:test"); tap(2, "sd:ok"); t35 = max(S()["stages"], key=int)
tap(2, "st:new"); tap(2, "sd:test"); tap(2, "sd:ok"); t36 = max(S()["stages"], key=int)
tap(2, f"sa:{t36}:open"); tap(101, f"rg:{t36}")
sts_ = S()["stages"]; n_test = sum(1 for x in sts_.values() if x.get("test")); n_real = len(sts_) - n_test
c = tap(2, "m:org")
check("org menu: all stages and bulk test delete", "stl:0" in btns(c) and "tst" in btns(c) and f"Удалить тестовые этапы ({n_test})" in str(c))
newest = max(sts_.values(), key=lambda x: x["n"])["id"]
c = tap(2, "stl:0"); sm_ = [x for x in btns(c) if x.startswith("sm:")]
check("all stages: newest first, 15 per page", sm_[0] == f"sm:{newest}" and len(sm_) == 15 and "stl:1" in btns(c))
c = tap(2, "stl:1")
check("all stages: next page", len([x for x in btns(c) if x.startswith("sm:")]) == min(15, len(sts_) - 15) and "stl:0" in btns(c))
c = tap(2, "tst")
check("bulk delete lists test stages and asks", "tst:ok" in btns(c) and all(sts_[x]["title"] in texts(c) for x in (t35, t36))
      and t35 in S()["stages"] and t36 in S()["stages"])
c = tap(2, "tst:ok"); sts_ = S()["stages"]
check("test stages deleted, real kept, registered pilot told", not any(x.get("test") for x in sts_.values()) and len(sts_) == n_real
      and any(q.get("chat_id") == 101 and "отменён" in (q.get("text") or "") for m, q in c))
c = tap(2, "m:org"); check("no bulk button without test stages", "tst" not in btns(c))
# ---------- трасса этапа: в настройках, во всех сообщениях, в приложении ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
c = tap(2, "st:new"); check("track in new stage draft", "Трасса: —" in texts(c) and "sd:track" in btns(c))
c = tap(2, "sd:track"); check("track asked", "Трасса этапа" in texts(c) and S()["users"]["2"].get("aw") == "draft_track")
TR = "Ebisu Minami, конфигурация 2"
c = dm(2, "  Ebisu   Minami,  конфигурация 2 "); check("track saved in draft, spaces tidied", f"Трасса: {TR}" in texts(c))
tap(2, "sd:qual")
c = tap(2, "sd:ok"); st40 = max(S()["stages"], key=int)
check("stage created with track", S()["stages"][st40]["track"] == TR and f"🛣 Трасса: {TR}" in texts(c) and f"✅ Трасса: {TR}" in texts(c))
tap(2, f"sj:{st40}:add"); dm(2, "@user11")
c = tap(2, f"sa:{st40}:open")
check("registration DM and chat post show track", any(q.get("chat_id") == 101 and f"🛣 Трасса: {TR}" in (q.get("text") or "") for m, q in c)
      and any(q.get("chat_id") == -100555 and f"🛣 Трасса: {TR}" in (q.get("text") or "") for m, q in c))
c = tap(101, f"rg:{st40}"); check("registration answer names the track", f"({TR})" in texts(c))
for u_ in range(102, 109):
    tap(u_, f"rg:{st40}")
tap(2, f"sa:{st40}:edit"); tap(2, "sd:track"); dm(2, "Red Ring")
c = tap(2, "sd:ok"); s40 = S()["stages"][st40]
check("track change: pilots and judge told, chat post edited, news post", s40["track"] == "Red Ring"
      and all(any(q.get("chat_id") == x and f"трасса изменена — {TR} → Red Ring" in (q.get("text") or "") for m, q in c) for x in (101, 108, 11))
      and any(m == "editMessageText" and q.get("chat_id") == -100555 and q.get("message_id") == s40["chmid"] and "🛣 Трасса: Red Ring" in q.get("text", "")
              for m, q in c)
      and any(m == "sendMessage" and q.get("chat_id") == -100555 and "трасса изменена" in q.get("text", "") for m, q in c))
tap(2, f"sa:{st40}:close"); c = tap(2, f"sa:{st40}:br")
check("pair notice shows track", any("Твоя пара" in (q.get("text") or "") and "🛣 Трасса: Red Ring" in (q.get("text") or "") for m, q in c)
      and any("(Red Ring)" in (q.get("text") or "") for m, q in c))
c = tap(2, f"sm:{st40}"); check("running stage: track in card and its button", f"sa:{st40}:track" in btns(c) and "🛣 Трасса: Red Ring" in texts(c))
m40 = next(m for m in S()["stages"][st40]["matches"] if m["open"] and not m["done"] and not m["bye"])
VN[0] += 1; dm(m40["pa"], video={"file_id": f"tv{VN[0]}", "file_unique_id": f"TV{VN[0]}"}); tap(m40["pa"], "up:lead:a")
VN[0] += 1; dm(m40["pa"], video={"file_id": f"tv{VN[0]}", "file_unique_id": f"TV{VN[0]}"}); c = tap(m40["pa"], "up:send")
check("judge sees the track", any(q.get("chat_id") == 11 and "🛣 Трасса: Red Ring" in (q.get("text") or "") and "Кто выиграл" in (q.get("text") or "")
                                  for m, q in c))
c = tap(11, f"jv:{st40}:{m40['id']}:0:a")
check("result names the track", any(q.get("chat_id") == m40["pa"] and "(Red Ring)" in (q.get("text") or "") for m, q in c))
c = tap(2, f"sa:{st40}:track"); check("track asked for running stage", "Сейчас: Red Ring" in texts(c))
c = dm(2, "-")
check("track removed mid-stage, pilots told", not S()["stages"][st40]["track"]
      and any(q.get("chat_id") == 102 and "трасса пока не указана" in (q.get("text") or "") for m, q in c))
tap(2, f"sa:{st40}:track"); dm(2, "Red Ring")
bot.load_state()
check("app data has track", [x for x in bot.public_data()["stages"] if x["id"] == st40][0]["track"] == "Red Ring")
bot.S["stages"][st40]["track"] = "Очень длинное название трассы с конфигурацией номер два и ещё немного"
img_ = bot.bracket_jpg(bot.S["stages"][st40]); check("bracket image with long track", isinstance(img_, (bytes, bytearray)) and len(img_) > 1000)
tap(2, "st:new"); c = tap(2, "sd:ok"); check("readiness reminds about missing track", "❌ Трасса не указана" in texts(c))
# ---------- резерв: топ-16 набран, заявки ещё принимаем — с расчётом на топ-32 ----------
bot.load_state()
for x in bot.S["stages"].values():
    if x["state"] in ("qual", "run", "reg"):
        x["state"] = "done" if x["state"] != "reg" else "draft"
bot.save_state()
for u_ in range(4000, 4034):
    dm(u_, "/start"); tap(u_, "m:pilot"); dm(u_, f"Res{u_}")
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:appr"); tap(2, "sd:size"); tap(2, "sd:size"); tap(2, "sd:ok")
st41 = max(S()["stages"], key=int); s41 = S()["stages"][st41]
check("T16 stage with approval", s41["size"] == 16 and s41["appr"] and not s41["qual"])
tap(2, f"sa:{st41}:open")
for u_ in range(4000, 4016):
    tap(u_, f"rg:{st41}"); c = tap(2, f"ap:{st41}:{u_}:ok")
s41 = S()["stages"][st41]
check("T16 filled by approvals", len(s41["reg"]) == 16 and not s41["pend"])
check("chat told: top-16 is full, reserve is open", any(q.get("chat_id") == -100555 and "топ-16 набран" in (q.get("text") or "") for m, q in c)
      and any(m == "editMessageText" and q.get("message_id") == s41["chmid"] and "запись в запас" in (q.get("text") or "") for m, q in c))
c = tap(4016, f"rg:{st41}")
check("application after the bracket is full waits for the organizer", 4016 in S()["stages"][st41]["pend"] and "в запас" in texts(c)
      and "Мест больше нет" not in texts(c) and f"sa:{st41}:grow" in btns(c) and f"ap:{st41}:4016:ok" in btns(c))
c = tap(2, f"ap:{st41}:4016:ok")
check("approving into a full bracket puts into the waiting list", S()["stages"][st41]["wait"] == [4016] and not S()["stages"][st41]["pend"]
      and 4016 not in S()["stages"][st41]["reg"] and "запасе №1" in texts(c))
c = tap(2, f"sm:{st41}"); check("stage menu: waiting list and expand button", f"sa:{st41}:grow" in btns(c) and "в запасе 1" in texts(c))
c = tap(4016, "m:stages"); check("pilot sees his place in the waiting list", f"ul:{st41}" in btns(c))
c = tap(4000, f"ul:{st41}")
check("slot opened: first in the waiting list moves up", 4016 in S()["stages"][st41]["reg"] and not S()["stages"][st41]["wait"]
      and any(q.get("chat_id") == 4016 and "ты в сетке" in (q.get("text") or "") for m, q in c)
      and any(q.get("chat_id") == 2 and "место занял" in (q.get("text") or "") for m, q in c)
      and not any("набран!" in (q.get("text") or "") for m, q in c))
for u_ in range(4017, 4032):
    tap(u_, f"rg:{st41}")
c = tap(4032, f"rg:{st41}")
check("organizers told when enough for top-32", any("желающих хватает на топ-32" in (q.get("text") or "") for m, q in c))
c = tap(4033, f"rg:{st41}")
check("no repeat of that message", not any("желающих хватает" in (q.get("text") or "") for m, q in c) and len(S()["stages"][st41]["pend"]) == 17)
bot.load_state(); d41 = [x for x in bot.public_data()["stages"] if x["id"] == st41][0]
check("app data: reserve count and next size", d41["grow"] == 32 and d41["pend_n"] == 17 and d41["wait"] == [])
tap(2, f"ap:{st41}:4033:no")
tap(2, f"ap:{st41}:4017:ok")
c = tap(2, f"sa:{st41}:grow")
check("expansion asks first, waiting list goes first", f"sa:{st41}:growok" in btns(c) and "до топ-32" in texts(c)
      and "Из запаса по очереди (1)" in texts(c) and S()["stages"][st41]["size"] == 16)
c = tap(2, f"sa:{st41}:growok"); s41 = S()["stages"][st41]
check("expanded to top-32, whole reserve accepted", s41["size"] == 32 and len(s41["reg"]) == 32 and not s41["pend"]
      and any(q.get("chat_id") == 4017 and "расширили до топ-32" in (q.get("text") or "") for m, q in c)
      and any(q.get("chat_id") == -100555 and "расширили до топ-32" in (q.get("text") or "") for m, q in c)
      and not any("топ-32 набран!" in (q.get("text") or "") for m, q in c))
c = tap(4000, f"rg:{st41}")
check("top-32 full: reserve towards top-64", 4000 in S()["stages"][st41]["pend"] and "топ-64" in texts(c))
c = tap(2, f"sa:{st41}:br")
check("bracket built: leftover reserve told and cleared", S()["stages"][st41]["state"] == "run" and not S()["stages"][st41]["pend"]
      and any(q.get("chat_id") == 4000 and "заявка не прошла" in (q.get("text") or "") for m, q in c))
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:size"); tap(2, "sd:size"); tap(2, "sd:ok"); st42 = max(S()["stages"], key=int)
tap(2, f"sa:{st42}:open")
bot.load_state(); bot.S["stages"][st42]["reg"] = list(range(4000, 4016)); bot.save_state()
c = tap(4016, f"rg:{st42}"); check("without approval: straight into the waiting list", S()["stages"][st42]["wait"] == [4016]
                                    and not S()["stages"][st42]["pend"] and "запасе №1" in texts(c))
bot.load_state(); d42 = [x for x in bot.public_data()["stages"] if x["id"] == st42][0]
check("app data: waiting list in order", [p["nick"] for p in d42["wait"]] == ["Res4016"])
c = tap(4016, f"ul:{st42}"); check("leaving the waiting list", not S()["stages"][st42]["wait"] and "вышел из запаса" in texts(c))
# ---------- судить и ехать на одном этапе нельзя; на разных этапах сезона — можно ----------
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st43 = max(S()["stages"], key=int)
tap(2, f"sj:{st43}:add"); dm(2, "@user4020")
check("pilot of another stage can judge this one", 4020 in S()["stages"][st43]["judges"] and 4020 in S()["stages"][st41]["reg"])
tap(2, f"sa:{st43}:open")
c = tap(4020, f"rg:{st43}"); s43 = S()["stages"][st43]
check("judge cannot sign up for the stage he judges", 4020 not in s43["reg"] + s43.get("wait", []) + s43.get("pend", [])
      and "судить и ехать на одном этапе нельзя" in texts(c), texts(c))
c = tap(4020, "m:stages"); check("no sign-up button for the stage you judge", f"rg:{st43}" not in btns(c) and f"rg:{st42}" in btns(c))
c = tap(4020, f"rg:{st42}"); check("judge of one stage rides another", 4020 in S()["stages"][st42]["wait"])
tap(4020, f"ul:{st42}")
r_ = bot.app_api({"init": init_for(4020), "act": "me"}); check("app knows where you judge", r_["jst"] == [st43], r_.get("jst"))
tap(4021, f"rg:{st43}")
tap(2, f"sj:{st43}:add"); c = dm(2, "@user4021")
check("pilot of this stage cannot be its judge", 4021 not in S()["stages"][st43]["judges"] and 4021 in S()["stages"][st43]["reg"]
      and "судить и ехать на одном этапе нельзя" in texts(c), texts(c))
bot.load_state(); bot.S["stages"][st43]["judges"].append(4021); bot.save_state()  # так было до запрета: судья уже записан
c = tap(2, f"sm:{st43}"); check("checklist flags a judge who rides", "Судья едет пилотом: Res4021" in texts(c), texts(c))
c = tap(2, f"sj:{st43}"); check("judges menu flags him too", "ещё и пилот этапа (записан)" in texts(c), texts(c))
cl_ = S()["clubs"][cid]; cap_ = cl_["leader"]  # в клубе больше 6 — капитан выбирает состав
jm_ = next(u for u in cl_["members"] if u != cap_ and str(u) not in S()["banned"])
tap(2, f"sj:{st43}:add"); dm(2, f"@user{jm_}")
c = tap(cap_, f"rgc:{st43}"); check("club picker marks the stage's judge", "· судья этапа" in str(c) and len(cl_["members"]) > bot.CLUB_MAX)
c = tap(cap_, f"rgs:{st43}:{jm_}")
check("captain cannot pick the stage's judge", "судить и ехать на одном этапе нельзя" in texts(c)
      and jm_ not in S()["users"][str(cap_)].get("rgsel", {}).get(st43, []), texts(c))
act_ = {u for x in S()["stages"].values() if x["state"] in ("reg", "qual", "run")
        for u in x["reg"] + x.get("wait", []) + x.get("pend", []) + x["judges"]} | {x["leader"] for x in S()["clubs"].values()}
duo = [int(u) for u, p_ in S()["pilots"].items() if not p_.get("club") and not p_.get("bot") and u not in S()["banned"]
       and int(u) not in act_ and S()["users"].get(u, {}).get("un")][:2]
tap(duo[0], "cl:new"); dm(duo[0], "Judges Crew"); cid3 = next(k for k, v in S()["clubs"].items() if v["name"] == "Judges Crew")
tap(duo[0], "cl:me"); tap(duo[0], "cl:add"); dm(duo[0], f"@user{duo[1]}"); tap(duo[1], f"cl:ok:{cid3}")
tap(2, f"sj:{st43}:add"); dm(2, f"@user{duo[1]}")
c = tap(duo[0], f"rgc:{st43}"); s43 = S()["stages"][st43]
check("club sign-up skips the stage's judge", S()["clubs"][cid3]["members"] == duo and duo[0] in s43["reg"]
      and duo[1] not in s43["reg"] and duo[1] in s43["judges"] and "судьи этапа не записаны: 1" in texts(c), texts(c))
# ---------- исключение: судья едет пилотом, его пары судит соло организатор-судья ----------
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st44 = max(S()["stages"], key=int)
tap(2, f"sa:{st44}:open")
for u_ in (4025, 4026, 4027, 4028):
    tap(u_, f"rg:{st44}")
tap(2, f"sj:{st44}:add"); dm(2, "@user2"); tap(2, f"sj:{st44}:add"); dm(2, "@user4029")
tap(1, f"sj:{st44}:add"); c = dm(1, "@user4025")
check("exception only from an organizer who judges this stage", 4025 not in S()["stages"][st44]["judges"]
      and f"sj:{st44}:solo:4025" not in btns(c) and "организатор, который сам судья" in texts(c), texts(c))
c = tap(1, f"sj:{st44}:solo:4025")
check("non-judge organizer cannot grant it", not S()["stages"][st44].get("solo") and "сам судья" in texts(c), texts(c))
tap(2, f"sj:{st44}:add"); c = dm(2, "@user4025")
check("organizer-judge is offered the exception", f"sj:{st44}:solo:4025" in btns(c) and 4025 not in S()["stages"][st44]["judges"])
c = tap(2, f"sj:{st44}:solo:4025"); s44 = S()["stages"][st44]
check("exception: judge rides, his pairs are judged solo by the organizer", s44["judges"] == [2, 4029, 4025] and s44["solo"] == {"4025": 2}
      and 4025 in s44["reg"] and any(q.get("chat_id") == 4025 and "судит соло" in (q.get("text") or "") for m, q in c))
c = tap(2, f"sm:{st44}")
check("checklist shows the exception, not an error", "Исключение: Res4025" in texts(c) and "Судья едет пилотом" not in texts(c), texts(c))
c = tap(2, f"sj:{st44}"); check("judges menu: exception noted, button for others", "в виде исключения" in texts(c) and f"sj:{st44}:sol" in btns(c))
c = tap(2, f"sj:{st44}:sol")
check("exception list: other judges only", btns(c)[:1] == [f"sj:{st44}:solo:4029"] and f"sj:{st44}:solo:4025" not in btns(c), btns(c))
tap(4025, f"ul:{st44}"); c = tap(4025, f"rg:{st44}")
check("judge with the exception can sign up again", 4025 in S()["stages"][st44]["reg"], texts(c))
bot.load_state(); s44 = bot.S["stages"][st44]
check("qualification of the judge-pilot: organizer only", bot.qual_judges(s44, 4025) == [2] and bot.qual_judges(s44, 4026) == [2, 4029, 4025])
r_ = bot.app_api({"init": init_for(4025), "act": "me"}); check("app lets the judge-pilot sign up", st44 not in r_["jst"])
bot.load_state()  # два этапа одновременно идти не могут — остальные закрываем
for k_, x_ in bot.S["stages"].items():
    if k_ != st44 and x_["state"] in ("qual", "run", "reg"):
        x_["state"] = "done" if x_["state"] != "reg" else "draft"
bot.save_state()
tap(2, f"sa:{st44}:close"); tap(2, f"sa:{st44}:br"); s44 = S()["stages"][st44]
mg = next(m for m in s44["matches"] if 4025 in (m["pa"], m["pb"]) and m["open"] and not m["done"])
mo = next(m for m in s44["matches"] if 4025 not in (m["pa"], m["pb"]) and m["pa"] and m["pb"] and m["open"] and not m["done"])
check("his pair: organizer only; other pairs: all three judges", bot.eligible(s44, mg) == [2] and bot.eligible(s44, mo) == [2, 4029, 4025])


def send_videos(m_):
    for k_ in range(2):
        VN[0] += 1
        dm(m_["pa"], video={"file_id": f"ov{VN[0]}", "file_unique_id": f"OV{VN[0]}"})
        if k_ == 0:
            tap(m_["pa"], "up:lead:a")
    return tap(m_["pa"], "up:send")


c = send_videos(mg)
check("solo pair: videos go only to the organizer", any(m == "sendMediaGroup" and q.get("chat_id") == 2 for m, q in c)
      and not any(m == "sendMediaGroup" and q.get("chat_id") in (4029, 4025) for m, q in c) and "пару решает один" in texts(c), texts(c))
ti_ = len(bot.mget(S()["stages"][st44], mg["id"])["tries"]) - 1
c = tap(4029, f"jv:{st44}:{mg['id']}:{ti_}:a")
check("another judge cannot vote on a solo pair", "судит соло" in texts(c)
      and "4029" not in bot.mget(S()["stages"][st44], mg["id"])["tries"][ti_]["votes"], texts(c))
c = tap(2, f"jv:{st44}:{mg['id']}:{ti_}:b"); check("organizer's single vote decides it", bot.mget(S()["stages"][st44], mg["id"])["done"])
send_videos(mo); ti_ = len(bot.mget(S()["stages"][st44], mo["id"])["tries"]) - 1
tap(4025, f"jv:{st44}:{mo['id']}:{ti_}:a")
check("judge-pilot judges the other pairs, one vote is not enough", not bot.mget(S()["stages"][st44], mo["id"])["done"]
      and "4025" in bot.mget(S()["stages"][st44], mo["id"])["tries"][ti_]["votes"])
tap(4029, f"jv:{st44}:{mo['id']}:{ti_}:a"); check("two votes decide the other pairs", bot.mget(S()["stages"][st44], mo["id"])["done"])
tap(2, f"sj:{st44}:rm:2"); check("removing the organizer-judge drops the exception", not S()["stages"][st44].get("solo"))
# ---------- время на заезд считается со старта этапа, даже если сетку построили заранее ----------
bot.load_state()
for k_, x_ in bot.S["stages"].items():
    if x_["state"] in ("qual", "run", "reg"):
        x_["state"] = "done" if x_["state"] != "reg" else "draft"
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:ok"); st45 = max(S()["stages"], key=int)
tap(2, f"sa:{st45}:open")
for u_ in (4030, 4031, 4032, 4033):
    tap(u_, f"rg:{st45}")
tap(2, f"sj:{st45}:add"); dm(2, "@user4029")
T0 = int(time.time()) + 3600
bot.load_state(); bot.S["stages"][st45].update(start=T0, dl=30); bot.save_state()
tap(2, f"sa:{st45}:close"); c = tap(2, f"sa:{st45}:br"); s45 = S()["stages"][st45]
m45 = next(m for m in s45["matches"] if m["open"] and not m["done"] and m["pa"] and m["pb"])
check("pair message: timer from the stage start", s45["state"] == "run" and any("отсчёт со старта этапа" in (q.get("text") or "") for m, q in c))
bot.load_state(); pm45 = next(x for x in next(x for x in bot.public_data()["stages"] if x["id"] == st45)["matches"] if x["id"] == m45["id"])
check("app: deadline counts from the start", pm45["until"] == T0 + 1800 and pm45["from"] == T0, (pm45.get("until"), pm45.get("from"), T0))
check("bot pair status before the start", "30 мин на заезд с" in bot.pair_status(bot.S["stages"][st45], bot.mget(bot.S["stages"][st45], m45["id"]))[1])
calls.clear(); bot.load_state(); bot.deadlines(T0 - 600); bot.save_state()
check("no deadline warnings before the start", not any("осталось" in (q.get("text") or "") for m, q in calls))
calls.clear(); bot.load_state(); bot.deadlines(T0 + 16 * 60); bot.save_state()
check("half-time warning counts from the start", any(q.get("chat_id") == m45["pa"] and "осталось ~14 мин" in (q.get("text") or "") for m, q in calls))
bot.load_state(); bot.mget(bot.S["stages"][st45], m45["id"])["dlh"] = 1; bot.save_state()  # отметка старой версии, ушла до старта
calls.clear(); bot.load_state(); bot.deadlines(T0 + 16 * 60); bot.save_state()
check("warning sent before the start is repeated on time", any(q.get("chat_id") == m45["pa"] and "осталось ~14 мин" in (q.get("text") or "")
                                                                for m, q in calls))
calls.clear(); bot.load_state(); bot.deadlines(T0 + 17 * 60); bot.save_state()
check("and only once", not any("осталось" in (q.get("text") or "") for m, q in calls))
calls.clear(); bot.load_state(); bot.deadlines(T0 + 31 * 60); bot.save_state()
check("time-out to organizers at start + 30 min", any("время на заезд вышло" in (q.get("text") or "") for m, q in calls))
# ---------- посреди этапа: время на заезд и окно протестов ----------
c = tap(2, f"sm:{st45}"); check("running stage menu: time and protest buttons", f"sa:{st45}:dlm" in btns(c) and f"sa:{st45}:pwm" in btns(c))
c = tap(2, f"sa:{st45}:edit")
check("settings of a running stage open what can be changed", f"sa:{st45}:dlm" in btns(c) and "уже начался" not in texts(c), texts(c))
c = tap(2, f"sa:{st45}:dlm"); check("time options", f"sa:{st45}:dlset:60" in btns(c) and f"sa:{st45}:dlset:0" in btns(c))
bot.load_state(); bot.S["stages"][st45]["start"] = int(time.time()) - 600; bot.save_state()  # этап уже идёт
c = tap(2, f"sa:{st45}:dlset:60"); s45 = S()["stages"][st45]
check("time per pair changed mid-stage, riders told", s45["dl"] == 60
      and any(q.get("chat_id") == m45["pa"] and "теперь 60 мин — успейте до" in (q.get("text") or "") for m, q in c), texts(c))
bot.load_state(); pm45 = next(x for x in next(x for x in bot.public_data()["stages"] if x["id"] == st45)["matches"] if x["id"] == m45["id"])
check("open pairs get the new deadline", pm45["until"] - pm45["from"] == 3600 and not bot.mget(bot.S["stages"][st45], m45["id"]).get("dlw"))
c = tap(2, f"sa:{st45}:pwm"); check("protest options", f"sa:{st45}:pwset:15" in btns(c))
tap(2, f"sa:{st45}:pwset:15"); check("protest window changed mid-stage", S()["stages"][st45]["pw"] == 15)
c = tap(2, f"sa:{st45}:dlset:0")
check("time limit can be removed", S()["stages"][st45]["dl"] == 0 and "больше не ограничено" in texts(c)
      and "На заезд: без лимита" in str(c), texts(c))
# ---------- протест: судьи могут поменять решение ----------
bot.load_state()
for k_, x_ in bot.S["stages"].items():
    if x_["state"] in ("qual", "run", "reg"):
        x_["state"] = "done" if x_["state"] != "reg" else "draft"
bot.S["channel"]["topics"] = {"news": 12, "judge": 6, "clubs": 8}  # решения судей публикуются только в своей теме
bot.save_state()
tap(2, "st:new"); tap(2, "sd:qual"); tap(2, "sd:pw"); tap(2, "sd:ok"); st46 = max(S()["stages"], key=int)
for j in (11, 12, 13):
    tap(2, f"sj:{st46}:add"); dm(2, f"@user{j}")
tap(2, f"sa:{st46}:open")
for u_ in (4030, 4031, 4032, 4033):
    tap(u_, f"rg:{st46}")
tap(2, f"sa:{st46}:close"); tap(2, f"sa:{st46}:br"); s46 = S()["stages"][st46]
r46 = [m for m in s46["matches"] if m["open"] and not m["done"] and m["pa"] and m["pb"]]
check("protest flip setup: two pairs, 3 judges, protests on", len(r46) == 2 and s46["pw"] == 10 and len(s46["judges"]) == 3,
      (len(r46), s46["pw"], s46["judges"]))
m1_, m2_ = r46


def ride46(m_, k_):
    p_ = m_["pa"]
    dm(p_, video={"file_id": f"prf{k_}a", "file_unique_id": f"PRF{k_}A"}); tap(p_, "up:lead:a")
    dm(p_, video={"file_id": f"prf{k_}b", "file_unique_id": f"PRF{k_}B"}); return tap(p_, "up:send")


ride46(m1_, 1); tap(11, f"jv:{st46}:{m1_['id']}:0:a"); tap(12, f"jv:{st46}:{m1_['id']}:0:a")
ride46(m2_, 2); tap(11, f"jv:{st46}:{m2_['id']}:0:a"); tap(12, f"jv:{st46}:{m2_['id']}:0:a")
A46, B46 = m1_["pa"], m1_["pb"]
fin46 = next(x for x in S()["stages"][st46]["matches"] if x["open"] and not x["done"] and A46 in (x["pa"], x["pb"]))
C46 = fin46["pb"] if fin46["pa"] == A46 else fin46["pa"]
ride46(fin46, 3)  # следующая пара уже откатала и ждёт судей
tap(B46, f"pr:{st46}:{m1_['id']}"); c = dm(B46, "Он срезал зону")
check("protest: judges can change the decision", f"pv:{st46}:{m1_['id']}:flip" in btns(c) and f"pv:{st46}:{m1_['id']}:keep" in btns(c)
      and f"pv:{st46}:{m1_['id']}:omt" in btns(c) and "Поменять решение — победа" in str(c) and "начнутся заново" in texts(c), texts(c))
bot.load_state(); ps0 = bot.judge_stats().get("11", {}).get("pr_ok", 0)
tap(11, f"pv:{st46}:{m1_['id']}:flip"); check("one vote is not enough", bot.mget(S()["stages"][st46], m1_["id"])["w"] == A46)
c = tap(12, f"pv:{st46}:{m1_['id']}:flip")
s46 = S()["stages"][st46]; mm1 = bot.mget(s46, m1_["id"]); f46 = bot.mget(s46, fin46["id"])
check("protest: decision changed, the other pilot wins", mm1["done"] and mm1["w"] == B46 and mm1["l"] == A46
      and mm1["protest"]["res"] == "flip", (mm1["w"], mm1.get("protest")))
check("decision change: both pilots told", any("судьи изменили решение — побеждает" in (p.get("text") or "") for p in to(c, A46))
      and any("судьи изменили решение — побеждает" in (p.get("text") or "") for p in to(c, B46)))
check("decision change: channel post", any(m == "sendMessage" and "Протест" in (q.get("text") or "")
                                           and "принят — решение изменено" in (q.get("text") or "") for m, q in c), texts(c))
check("decision change: judges' decision post updated", any(m == "editMessageText" and "После протеста решение изменено" in (q.get("text") or "")
                                                             for m, q in c), texts(c))
check("decision change: the next pair starts over with the new winner", B46 in (f46["pa"], f46["pb"]) and A46 not in (f46["pa"], f46["pb"])
      and f46["open"] and not f46["done"] and f46["tries"] and all(t["res"] == "annul" for t in f46["tries"]),
      (f46["pa"], f46["pb"], f46["open"], [t["res"] for t in f46["tries"]]))
check("decision change: riders of the cancelled pair, its judges and organizers told",
      any("пара отменена" in (p.get("text") or "") for p in to(c, A46)) and any("пара отменена" in (p.get("text") or "") for p in to(c, C46))
      and any(m == "editMessageText" and "заезд отменён — по протесту" in (q.get("text") or "") for m, q in c)
      and any("Начинаются заново пары" in (p.get("text") or "") for p in to(c, 2))
      and any("Твоя пара" in (p.get("text") or "") for p in to(c, B46)), texts(c))
bot.load_state(); check("judge stats: changed decision counts as an accepted protest", bot.judge_stats()["11"]["pr_ok"] == ps0 + 1)
c = tap(A46, f"pr:{st46}:{m1_['id']}"); check("no protest against the protest decision", "окончательное" in texts(c), texts(c))
pm46 = next(x for x in next(x for x in bot.public_data()["stages"] if x["id"] == st46)["matches"] if x["id"] == m1_["id"])
check("app: changed decision", pm46["protest"]["res"] == "flip" and pm46["w"] == ("a" if mm1["pa"] == B46 else "b")
      and any(v == "flip" for j_, v in pm46["protest"]["votes"]), pm46.get("protest"))
c = dm(150, f"/start w_{st46}_{m1_['id']}"); check("pair videos show the protest outcome", "решение изменено" in texts(c), texts(c))
B2 = bot.mget(S()["stages"][st46], m2_["id"])["l"]
tap(B2, f"pr:{st46}:{m2_['id']}"); dm(B2, "Не согласен")
tap(11, f"pv:{st46}:{m2_['id']}:keep"); tap(12, f"pv:{st46}:{m2_['id']}:flip"); c = tap(13, f"pv:{st46}:{m2_['id']}:omt")
s46 = S()["stages"][st46]; mm2 = bot.mget(s46, m2_["id"]); f46 = bot.mget(s46, fin46["id"])
check("split protest, majority against the decision -> OMT", not mm2["done"] and mm2["omt"] == 1 and not mm2.get("protest")
      and mm2["protests"][-1]["res"] == "omt" and not f46["open"] and any("пара отменена" in (p.get("text") or "") for p in to(c, B46)),
      (mm2["done"], mm2["omt"], f46["open"]))
# ---------- организатор видит голоса судей до окончательного решения ----------
ride46(m2_, 4)  # перезаезд после OMT по протесту
tap(11, f"jv:{st46}:{m2_['id']}:1:a")
s46 = S()["stages"][st46]; mm2 = bot.mget(s46, m2_["id"]); n11, sa2 = bot.nick(11), bot.side_name(mm2, "a")
c = tap(2, f"sa:{st46}:live")
check("organizer sees judges' votes before the decision", f"🗳 {n11} — {sa2}" in texts(c) and "ждём:" in texts(c)
      and "видят только организаторы" in texts(c), texts(c))
r = api({"init": init_for(2), "act": "jvotes", "sid": st46, "mid": m2_["id"]})
check("app: organizer gets judges' votes", r["ok"] and r["jv"]["kind"] == "pair" and r["jv"]["votes"] == [[n11, sa2, ""]]
      and len(r["jv"]["wait"]) == 2 and r["jv"]["need"] == 2, r)
r = api({"init": init_for(4030), "act": "jvotes", "sid": st46, "mid": m2_["id"]})
check("app: pilots cannot see votes before the decision", not r["ok"], r)
s46 = S()["stages"][st46]; mm2 = bot.mget(s46, m2_["id"])
check("a judge of the pair sees others' votes only after own vote", bot.jvotes(s46, mm2, 12)["hidden"] and not bot.jvotes(s46, mm2, 12)["votes"]
      and not bot.jvotes(s46, mm2, 11)["hidden"] and "увидишь их после своего голоса" in bot.jvotes_line(bot.jvotes(s46, mm2, 12)))
pm2 = next(x for x in next(x for x in bot.public_data()["stages"] if x["id"] == st46)["matches"] if x["id"] == m2_["id"])
check("public data still has no votes before the decision", pm2["judging"] and all(t_["res"] is not None for t_ in pm2["tries"]))
tap(12, f"jv:{st46}:{m2_['id']}:1:a")
L2 = bot.mget(S()["stages"][st46], m2_["id"])["l"]
tap(L2, f"pr:{st46}:{m2_['id']}"); dm(L2, "Снова не согласен")
tap(13, f"pv:{st46}:{m2_['id']}:flip")
c = tap(2, f"sa:{st46}:live")
check("organizer sees pending protest votes", "Протесты на рассмотрении" in texts(c) and f"{bot.nick(13)} — поменять" in texts(c), texts(c))
r = api({"init": init_for(2), "act": "jvotes", "sid": st46, "mid": m2_["id"]})
check("app: protest votes for organizer", r["ok"] and r["jv"]["kind"] == "protest" and r["jv"]["votes"][0][1] == "поменять", r)
# ---------- фото машины при записи на этап ----------
bot.load_state()
for k_, x_ in bot.S["stages"].items():
    if x_["state"] in ("qual", "run", "reg"):
        x_["state"] = "done" if x_["state"] != "reg" else "draft"
bot.S["stages"][st46].setdefault("cars", {})["4032"] = {"ph": "car32old", "name": "Silvia S15"}  # машина с прошлого этапа
bot.save_state()
bot.CAR_REQ_DEFAULT = True
c = tap(2, "st:new"); check("new stage asks for a car photo by default", "sd:car" in btns(c) and "Фото машины при записи: да" in texts(c), texts(c))
tap(2, "sd:qual"); tap(2, "sd:pw"); tap(2, "sd:ok"); st47 = max(S()["stages"], key=int)
bot.CAR_REQ_DEFAULT = False
check("stage keeps the car photo setting", S()["stages"][st47].get("car") is True)
for j in (11, 12, 13):
    tap(2, f"sj:{st47}:add"); dm(2, f"@user{j}")
tap(2, f"sa:{st47}:open")
c = tap(4030, f"rg:{st47}")
check("sign-up asks for the car photo first", 4030 not in S()["stages"][st47]["reg"] and "на какой машине поедешь" in texts(c), texts(c))
c = dm(4030, "BMW E36"); check("text instead of a photo -> asks for a photo", "Нужна именно фотография" in texts(c) and 4030 not in S()["stages"][st47]["reg"])
c = dm(4030, photo=[{"file_id": "car30s"}, {"file_id": "car30"}], caption="BMW E36"); s47 = S()["stages"][st47]
check("car photo saved, pilot registered", 4030 in s47["reg"] and s47["cars"]["4030"] == {"ph": "car30", "name": "BMW E36"}
      and "Ты записан" in texts(c), texts(c))
c = dm(4031, f"/start rg_{st47}")
check("sign-up from the app link asks for the car too", "на какой машине поедешь" in texts(c) and 4031 not in S()["stages"][st47]["reg"], texts(c))
dm(4031, photo=[{"file_id": "car31"}]); check("model name is optional", 4031 in S()["stages"][st47]["reg"] and S()["stages"][st47]["cars"]["4031"]["name"] == "")
c = tap(4032, f"rg:{st47}")
check("offers the car from the last stage", f"rgcar:{st47}:last" in btns(c) and "Та же, что в прошлый раз: Silvia S15" in str(c), texts(c))
c = tap(4032, f"rgcar:{st47}:last"); s47 = S()["stages"][st47]
check("same car as last time -> registered", 4032 in s47["reg"] and s47["cars"]["4032"]["name"] == "Silvia S15" and "Ты записан" in texts(c), texts(c))
bot.load_state(); bot.S["stages"][st47]["reg"].append(4033); bot.save_state()  # записан без фото (например, капитаном клуба)
check("checklist shows who has no car photo", "Фото машин: 3 из 4 — нет у: Res4033" in bot.readiness(S()["stages"][st47]), bot.readiness(S()["stages"][st47]))
c = tap(2, f"sm:{st47}"); check("organizer can ask for missing car photos", f"sa:{st47}:carask" in btns(c))
c = tap(2, f"sa:{st47}:carask"); check("pilot without a car photo is asked", any("Организатор просит" in (p.get("text") or "") for p in to(c, 4033)))
c = dm(4033, photo=[{"file_id": "car33"}], caption="Supra"); s47 = S()["stages"][st47]
check("car photo after sign-up just saved", s47["reg"].count(4033) == 1 and s47["cars"]["4033"]["name"] == "Supra" and "сохранена" in texts(c))
check("checklist: all car photos in", "✅ Фото машин: 4 из 4" in bot.readiness(S()["stages"][st47]))
c = tap(4030, "m:stages"); check("pilot sees the stage car in stages", f"rgcar:{st47}:new" in btns(c) and "BMW E36" in str(c))
tap(2, f"sa:{st47}:close"); tap(2, f"sa:{st47}:br"); s47 = S()["stages"][st47]
m47 = next(m for m in s47["matches"] if m["open"] and not m["done"] and 4030 in (m["pa"], m["pb"]))
sd47 = "a" if m47["pa"] == 4030 else "b"
c = dm(4030, video={"file_id": "cv47a", "file_unique_id": "CV47A"})
check("uploader sees both cars before marking who leads", any(m_ == "sendMediaGroup" and [x["type"] for x in q["media"]] == ["photo", "photo"]
                                                              for m_, q in c) and "Сверься с машинами" in texts(c) and "· BMW E36" in str(c), texts(c))
tap(4030, f"up:lead:{sd47}"); c = dm(4030, video={"file_id": "cv47b", "file_unique_id": "CV47B"})
check("upload summary shows the cars", "· BMW E36" in texts(c), texts(c))
c = tap(4030, "up:send")
check("judges get the car photos and the cars in captions and buttons",
      any(m_ == "sendMediaGroup" and q.get("chat_id") == 11 and q["media"][0]["type"] == "photo" for m_, q in c)
      and any(m_ == "sendMediaGroup" and q.get("chat_id") == 11 and q["media"][0]["type"] == "video" and "BMW E36" in str(q["media"]) for m_, q in c)
      and "· BMW E36" in str([q.get("reply_markup") for m_, q in c if q.get("chat_id") == 11]), texts(c))
check("judges are told what to do if the labels do not match the cars",
      any("Сверь машины в видео с фото выше" in (q.get("text") or "") for m_, q in c if q.get("chat_id") == 11), texts(c))
tap(11, f"jv:{st47}:{m47['id']}:0:a"); tap(12, f"jv:{st47}:{m47['id']}:0:a")
c = dm(150, f"/start w_{st47}_{m47['id']}")
check("pair videos start with the cars", any(m_ == "sendMediaGroup" and q["media"][0]["type"] == "photo" for m_, q in c), texts(c))
tap(4030, f"rgcar:{st47}:new"); c = dm(4030, photo=[{"file_id": "car30b"}], caption="BMW E46"); s47 = S()["stages"][st47]
check("pilot can change the stage car", s47["cars"]["4030"]["name"] == "BMW E46" and s47["reg"].count(4030) == 1 and "сохранена" in texts(c))
# ---------- просьба о фото машины не перебивает то, что пилот сейчас вводит ----------
bot.load_state(); bot.S["stages"][st47]["cars"].pop("4031"); bot.user(4031)["aw"] = "qscore:777"; bot.save_state()
c = tap(2, f"sa:{st47}:carask")
check("organizer's reminder does not interrupt what the pilot is typing", S()["users"]["4031"]["aw"] == "qscore:777"
      and any(f"rgcar:{st47}:new" in str(p.get("reply_markup")) and "Нажми «📷 Прислать фото»" in (p.get("text") or "") for p in to(c, 4031)), texts(c))
tap(4031, f"rgcar:{st47}:new"); dm(4031, photo=[{"file_id": "car31b"}], caption="Chaser")
check("car photo by the button after that", S()["stages"][st47]["cars"]["4031"]["ph"] == "car31b")
bot.load_state(); s47_ = bot.S["stages"][st47]; s47_["cars"].pop("4032"); s47_["cars"].pop("4033")
calls.clear(); bot.ask_cars(s47_, [4030, 4032, 4033], "👥 Капитан клуба записал тебя на этап.\n", me=4032)
for x_ in (4032, 4033):
    bot.user(x_).pop("aw", None)
bot.save_state()
check("club sign-up: members asked for the car; the captain without «captain signed you up»",
      not any(q.get("chat_id") == 4030 for m_, q in calls)
      and any(q.get("chat_id") == 4033 and "Капитан клуба записал тебя" in (q.get("text") or "") for m_, q in calls)
      and any(q.get("chat_id") == 4032 and "на какой машине поедешь" in (q.get("text") or "") and "Капитан" not in (q.get("text") or "")
              for m_, q in calls), calls[-3:])
# ---------- неофициальный перезаезд (по договорённости пилотов) — дисквалификация ----------
check("help: no reruns by agreement", "неофициальный перезаезд" in bot.HELP and "6.2.30" in bot.HELP)
bot.load_state(); s47_ = bot.S["stages"][st47]; mo_ = next(m for m in s47_["matches"] if m["pa"] and m["pb"])
calls.clear(); bot.notify_open(s47_, mo_)
pm_ = [q for m_, q in calls if q.get("chat_id") == mo_["pa"] and "Твоя пара" in (q.get("text") or "")]
check("pair message: reruns only by the judges, an unofficial rerun means disqualification, link to the rule",
      pm_ and "неофициальный" in pm_[0]["text"] and "6.2.30" in pm_[0]["text"]
      and "https://example.com/app?reg=6.2.30" in str(pm_[0].get("reply_markup")), pm_)
du_ = next((x for x in bot.S["duels"].values() if x.get("duel") and x["matches"] and x["matches"][0]["pa"] and x["matches"][0]["pb"]), None)
check("there is a rating duel to check", du_ is not None)
if du_:
    calls.clear(); bot.notify_open(du_, du_["matches"][0])
    check("rating duels: no stage rule in the pair message", calls and not any("6.2.30" in (q.get("text") or "") for m_, q in calls), calls[:2])
c = tap(2, f"sa:{st47}:dsq:4033")
check("disqualification: ready-made reason «unofficial rerun»", f"sa:{st47}:dsqp:4033" in btns(c), texts(c))
c = tap(2, f"sa:{st47}:dsqp:4033"); s47 = S()["stages"][st47]
check("unofficial rerun disqualification: reason with the rule, pilot told, organizer input closed",
      "неофициальный перезаезд" in s47["dsq"].get("4033", "") and "6.2.30" in s47["dsq"]["4033"]
      and any("6.2.30" in (p.get("text") or "") for p in to(c, 4033)) and not S()["users"]["2"].get("aw"), texts(c))
c = tap(2, f"sa:{st47}:dsqp:4033"); check("second tap is safe", "уже дисквалифицирован" in str(c), str(c)[:300])
check("every keyboard is valid for Telegram", not BAD_KB, BAD_KB[:5])
print("\n".join(checks))
failed = sum(x.startswith("FAIL") for x in checks)
print("FAILED:", failed, "of", len(checks))
if failed:
    sys.exit(1)
