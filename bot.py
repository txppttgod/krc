# Khinkali Racing Championship — бот чемпионата по дрифту в CarX Drift Racing 3.
# Всё управление — в личке бота кнопками: пилоты, клубы, этапы, судьи, ТЗ, регламент.
# Публичная часть — мини-приложение (index.html): сетки, таблицы, клубы, регламент. Данные оно берёт с /data.
import os
import re
import sys
import json
import base64
import calendar
import time
import hmac
import hashlib
import random
import threading
import requests
from urllib.parse import parse_qsl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(line_buffering=True)

TOKEN = os.environ["BOT_TOKEN"]
API = f"https://api.telegram.org/bot{TOKEN}"
APP_URL = os.environ.get("APP_URL", "")
BOT_USERNAME = os.environ.get("BOT_USERNAME", "").lstrip("@")
OWNER_IDS = {int(x) for x in os.environ.get("OWNER_IDS", "").replace(" ", "").split(",") if x.isdigit()}
SB_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SB_KEY = os.environ.get("SUPABASE_KEY", "")
STATE_ID = os.environ.get("STATE_ID", "krc")  # своя строка в таблице bot_state — клубный бот её не трогает
TITLE = "Khinkali Racing Championship"

CLUB_MAX = 6          # пилотов одного клуба на одном этапе (в самом клубе — без ограничений)
SIZES = [16, 32, 64]  # размеры сетки
# Кто может менять картинку «Регламент авто» в приложении (только один человек)
CAR_ADMIN = int(os.environ.get("CAR_ADMIN", "5607731610") or 0)
REG_MAX = 64          # больше на этап не записываем
OMT_MAX = 2           # сколько OMT подряд можно в одной паре, дальше судьи обязаны выбрать
JUDGE_REMIND_MIN = 15
JUDGE_ESCALATE_MIN = 30  # столько ждём решения, потом пишем организаторам
DL_OPTS = [0, 30, 60, 120]   # дедлайн на пару, мин (0 — без дедлайна), выбирает организатор
PW_OPTS = [0, 10, 30]        # окно для протеста после решения судей, мин (0 — без протестов)
CAR_REQ_DEFAULT = True       # новые этапы просят фото машины при записи (выключается в настройках этапа)
RERUN_RULE = "6.2.30"        # пункт регламента: неофициальный перезаезд (по договорённости пилотов) — дисквалификация
FAN_HOURS = 48               # сколько часов после этапа зрители голосуют за пару этапа
# Очки за итоговое место на этапе (по образцу Formula Drift): [до какого места, очки]
POINTS = [[1, 100], [2, 88], [3, 76], [4, 64], [8, 48], [16, 32], [32, 16], [64, 8]]
# Колёсный регламент (из PDF): [вес от, вес до, макс. ширина мм, макс. диаметр дюймов, макс. профиль %]
CAR_RULES = {"main": [[1000, 1099, 245, 18, 35], [1100, 1199, 265, 18, 35], [1200, 1299, 275, 18, 35],
                      [1300, 1399, 295, 18, 35], [1400, 1499, 295, 19, 35]],
             "alt": [[1300, 1399, 285, 19, 35]]}
CLASSES = {"pro": ("Pro", 30, 30, 40), "proam": ("Pro-Am", 40, 30, 30), "rookie": ("Rookie", 50, 30, 20)}
# Причины решения судьи (по желанию) — видны пилотам и зрителям
REJECT = {"track": "не та трасса", "cfg": "не та конфигурация трассы", "tz": "не по ТЗ (задание, зоны)",
          "video": "видео обрезано или не читается"}
REASONS = {"lead": "лидер сильнее", "chase": "преследование сильнее", "line": "траектория",
           "angle": "угол и стиль", "zero": "крит. ошибка соперника", "contact": "контакт по вине соперника",
           "even": "заезды равны"}

# ---------- База (Supabase, та же таблица bot_state, что у клубного бота, своя строка) ----------
SB_HEADERS = {"apikey": SB_KEY, "Content-Type": "application/json"}
if SB_KEY.startswith("eyJ"):
    SB_HEADERS["Authorization"] = f"Bearer {SB_KEY}"
DB_OK = False
LOCK = threading.RLock()


def fresh():
    return {"users": {}, "pilots": {}, "clubs": {}, "orgs": [], "stages": {}, "points": POINTS, "log": [],
            "content": {"rules": {"text": "", "photos": []}, "about": {"text": "", "photos": []},
                        "car": {"text": "", "photos": []}},
            "seq": {"pid": 0, "club": 0, "stage": 0, "img": 0},
            "news": [], "season": {"n": 1, "name": "Сезон 1"}, "seasons": [], "vids": [], "banned": {},
            "car_rules": json.loads(json.dumps(CAR_RULES)), "channel": None, "warns": {}, "ach": {}, "bk_t": 0,
            "duels": {}, "elo": {}, "djudges": []}


S = fresh()


def db_load():
    if not SB_URL or not SB_KEY:
        print("Не заданы SUPABASE_URL / SUPABASE_KEY — данные не сохраняются!")
        return False, None
    try:
        r = requests.get(f"{SB_URL}/rest/v1/bot_state?id=eq.{STATE_ID}&select=data", headers=SB_HEADERS, timeout=15)
        rows = r.json()
        if not isinstance(rows, list):
            print(f"Ошибка загрузки из базы: HTTP {r.status_code} {str(rows)[:300]}")
            return False, None
        if not rows:  # первый запуск: создаём свою строку
            r2 = requests.post(f"{SB_URL}/rest/v1/bot_state", headers=dict(SB_HEADERS, Prefer="resolution=merge-duplicates"),
                               json={"id": STATE_ID, "data": fresh()}, timeout=15)
            if r2.status_code >= 300:
                print(f"Не смог создать строку {STATE_ID}: HTTP {r2.status_code} {r2.text[:300]}")
                return False, None
            return True, fresh()
        return True, rows[0]["data"] or fresh()
    except Exception as e:
        print("Ошибка загрузки из базы:", e)
        return False, None


def load_state():
    global DB_OK, S
    ok, d = db_load()
    DB_OK = ok
    if ok:
        base = fresh()
        base.update(d)
        S = base
        S["content"].setdefault("car", {"text": "", "photos": []})
        if not S.get("car_rules"):
            S["car_rules"] = json.loads(json.dumps(CAR_RULES))
        for k_, v_ in (("duels", {}), ("elo", {}), ("djudges", []), ("warns", {}), ("ach", {})):
            if S.get(k_) is None:
                S[k_] = v_


def save_state():
    if not DB_OK:
        return
    try:
        r = requests.patch(f"{SB_URL}/rest/v1/bot_state?id=eq.{STATE_ID}", headers=SB_HEADERS, json={"data": S}, timeout=15)
        if r.status_code >= 300:
            print(f"Ошибка сохранения: HTTP {r.status_code} {r.text[:300]}")
    except Exception as e:
        print("Ошибка сохранения:", e)


def next_id(kind):
    S["seq"][kind] = S["seq"].get(kind, 0) + 1
    return S["seq"][kind]


def log(who, text):
    S["log"].append({"t": int(time.time()), "who": nick(who) if who else "бот", "text": text})
    del S["log"][:-200]


# ---------- Телеграм ----------
BOT_BASE = 10 ** 15  # ID ботов-пилотов для тестовых этапов: настоящих пользователей с такими ID нет


def is_bot(uid):
    try:
        return int(uid) >= BOT_BASE
    except (TypeError, ValueError):
        return False


def api(method, payload):
    if is_bot(payload.get("chat_id")):
        return {}  # бот-пилот: писать некому
    try:
        res = requests.post(f"{API}/{method}", json=payload, timeout=15).json()
        if not res.get("ok"):
            print(f"Телеграм отказал ({method}): {res.get('description')}")
        return res
    except Exception as e:
        print("Ошибка API:", e)
        return {}


def kb(rows):
    # пустые кнопки внутри ряда Телеграм не принимает — меню просто не приходит
    rows = [[x for x in r if x] for r in rows if r]
    return {"inline_keyboard": [r for r in rows if r]}


def b(text, data):
    return {"text": text, "callback_data": data}


def app_row():
    return [{"text": "📱 Приложение чемпионата", "web_app": {"url": APP_URL}}] if APP_URL else None


def send(chat, text, markup=None, thread=None):
    p = {"chat_id": chat, "text": text[:4096]}
    if thread and thread != 1:  # тема форума (General — без номера)
        p["message_thread_id"] = thread
    if markup:
        p["reply_markup"] = markup
    res = api("sendMessage", p).get("result")
    return res.get("message_id", 0) if isinstance(res, dict) else 0


def edit(chat, mid, text, markup=None):
    if not mid:
        return send(chat, text, markup)
    api("editMessageText", {"chat_id": chat, "message_id": mid, "text": text[:4096],
                            "reply_markup": markup or {"inline_keyboard": []}})


def answer(cq, text="", alert=False):
    api("answerCallbackQuery", {"callback_query_id": cq["id"], "text": text[:200], "show_alert": alert})


# ---------- Люди, роли ----------
def remember(u):
    if not u or u.get("is_bot"):
        return
    x = S["users"].setdefault(str(u["id"]), {})
    x["name"] = u.get("first_name", "") or x.get("name", "")
    x["un"] = (u.get("username") or "").lower()


def user(uid):
    return S["users"].setdefault(str(uid), {})


def user_by_un(text):
    # @ник в Телеграме; если такого нет — ник пилота в чемпионате или числовой ID (/myid)
    un = (text or "").strip().lstrip("@").lower()
    if not un:
        return None
    x = next((int(k) for k, v in S["users"].items() if v.get("un") == un), None)
    if x is None and un.isdigit() and un in S["users"]:
        x = int(un)
    if x is None:
        x = next((int(k) for k, p in S["pilots"].items() if p["nick"].lower() == un and not p.get("bot")), None)
    return x


def is_owner(uid):
    return uid in OWNER_IDS


def is_org(uid):
    return is_owner(uid) or uid in S["orgs"]


def pilot(uid):
    return S["pilots"].get(str(uid))


def nick(uid):
    p = pilot(uid)
    return p["nick"] if p else (S["users"].get(str(uid), {}).get("name") or "?")


def mention(uid):
    un = S["users"].get(str(uid), {}).get("un")
    return f"{nick(uid)} (@{un})" if un else nick(uid)


def contact(uid):
    # как связаться с пилотом в Телеграме
    un = S["users"].get(str(uid), {}).get("un")
    return f"@{un}" if un else "без @username (попроси его задать юзернейм в настройках Телеграма и открыть бота)"


def dm_button(uid):
    un = S["users"].get(str(uid), {}).get("un")
    return {"text": f"✉️ Написать {nick(uid)}", "url": f"https://t.me/{un}"} if un else None


TIRE_RE = re.compile(r"(\d{3})\s*/\s*(\d{2})\s*[RrРр]?\s*(\d{2})")


def parse_spec(text):
    # «1250 275/35 R18» или «1250 265/35R18 275/35R18» (перед, зад)
    tires = [(int(w), int(pr), int(d)) for w, pr, d in TIRE_RE.findall(text)]
    rest = TIRE_RE.sub(" ", text)
    wm = re.search(r"\b(\d{3,4})\b", rest)
    if not wm or not tires or len(tires) > 2:
        return None
    w = int(wm.group(1))
    if not 500 <= w <= 3000:
        return None
    return {"w": w, "f": list(tires[0]), "r": list(tires[-1])}


def tire_text(t):
    return f"{t[0]}/{t[1]} R{t[2]}"


def spec_text(sp):
    if not sp:
        return ""
    return f"{sp['w']} кг · " + (f"колёса {tire_text(sp['f'])}" if sp["f"] == sp["r"] else
                                 f"перед {tire_text(sp['f'])} · зад {tire_text(sp['r'])}")


def car_check(sp):
    # сверяем машину с колёсным регламентом: ширина, диаметр и профиль не больше максимума для веса
    if not sp:
        return None, "вес и колёса не указаны"
    rules = S.get("car_rules") or CAR_RULES
    w, axles = sp["w"], [sp["f"], sp["r"]]

    def fits(row):
        return all(t[0] <= row[2] and t[2] <= row[3] and t[1] <= row[4] for t in axles)
    main = [r for r in rules.get("main", []) if r[0] <= w <= r[1]]
    alt = [r for r in rules.get("alt", []) if r[0] <= w <= r[1]]
    if not main and not alt:
        return "unknown", f"вес {w} кг вне таблицы регламента"
    if any(fits(r) for r in main):
        return "ok", "по основному регламенту"
    if any(fits(r) for r in alt):
        return "ok", "по альтернативному варианту"
    r = (main or alt)[0]
    bad = []
    for name, t in ((("колёса", sp["f"]),) if sp["f"] == sp["r"] else (("перед", sp["f"]), ("зад", sp["r"]))):
        if t[0] > r[2]:
            bad.append(f"{name}: ширина {t[0]} > {r[2]}")
        if t[2] > r[3]:
            bad.append(f"{name}: диаметр R{t[2]} > R{r[3]}")
        if t[1] > r[4]:
            bad.append(f"{name}: профиль {t[1]} > {r[4]}")
    return "bad", "; ".join(bad)


def car_mark(uid):
    st_, _ = car_check((pilot(uid) or {}).get("spec"))
    return {"ok": "✅", "bad": "❌", "unknown": "❓"}.get(st_, "▫️")


def rules_text(rules):
    lines = [f"{r[0]}-{r[1]} {r[2]} R{r[3]} {r[4]}" for r in rules.get("main", [])]
    lines += [f"альт {r[0]}-{r[1]} {r[2]} R{r[3]} {r[4]}" for r in rules.get("alt", [])]
    return "\n".join(lines)


def parse_rules(text):
    out = {"main": [], "alt": []}
    for line in text.splitlines():
        m = re.match(r"^\s*(альт|alt)?\s*(\d{3,4})\s*[-–—]\s*(\d{3,4})\s+(\d{3})\s+[RrРр]?\s*(\d{2})\s+(\d{2})\s*$",
                     line, re.I)
        if not line.strip():
            continue
        if not m:
            return None
        row = [int(m.group(i)) for i in range(2, 7)]
        if row[0] > row[1]:
            return None
        out["alt" if m.group(1) else "main"].append(row)
    return out if out["main"] else None


# ---------- прогнозы зрителей ----------
def pick_open(st, m):
    return (st["state"] == "run" and m["open"] and not m["done"] and not m["bye"] and m["pa"] and m["pb"]
            and not try_open(m))


def pick(uid, sid, mid, side):
    st = S["stages"].get(str(sid))
    m = mget(st, mid) if st else None
    if not m or side not in ("a", "b"):
        return {"ok": False, "error": "Пары нет"}
    if not pick_open(st, m):
        return {"ok": False, "error": "Прогнозы на эту пару закрыты: заезд уже у судей или решён"}
    if uid in (m["pa"], m["pb"]):
        return {"ok": False, "error": "На свою пару прогноз делать нельзя"}
    if uid in st["judges"]:
        return {"ok": False, "error": "Судьи этапа прогнозы не делают"}
    st.setdefault("picks", {}).setdefault(m["id"], {})[str(uid)] = side
    return {"ok": True}


def pick_name(uid):
    p = pilot(uid)
    return p["nick"] if p else (S["users"].get(str(uid), {}).get("name") or "Зритель")


def pick_table():
    # прогнозисты сезона: сколько пар угадали
    stat = {}
    for st in S["stages"].values():
        if st.get("season", 1) != cur_season():
            continue
        for mid, picks in st.get("picks", {}).items():
            m = mget(st, mid)
            if not m or not m["done"] or m["bye"] or m["w"] is None:
                continue
            ws = "a" if m["w"] == m["pa"] else "b"
            for u, sd in picks.items():
                x = stat.setdefault(u, [0, 0])
                x[1] += 1
                x[0] += sd == ws
    rows = [{"uid": int(u), "name": pick_name(int(u)), "ok": ok, "n": n} for u, (ok, n) in stat.items()]
    rows.sort(key=lambda r: (-r["ok"], r["n"], r["name"].lower()))
    return rows


def url_btn(text, url):
    return {"text": text, "url": url} if url else None


def rule_btn(n, text):
    # пункт регламента в приложении: ссылка открывает регламент сразу на нём — её можно переслать сопернику
    return url_btn(text, f"{APP_URL}?reg={n}") if APP_URL else None


# Темы чата KRC (t.me/Khinkali_Racing_Championship): номер темы = номер сообщения, которым её создали.
# Новости — объявления этапов; Судейское решение — решения по заездам; Клубы — наборы в клубы; General — вход новичков.
TOPICS_DEFAULT = {"khinkali_racing_championship": {"news": 12, "judge": 6, "clubs": 8}}
TOPIC_KINDS = {"news": "Новости — объявления этапов, сетки, итоги", "judge": "Судейское решение — решения по заездам",
               "clubs": "Клубы — объявления о наборе в клубы"}


def topic(kind):
    # номер темы для такого вида сообщений; None — в общий чат (или некуда, для судейских и клубных)
    return ((S.get("channel") or {}).get("topics") or {}).get(kind)


def post_channel(text, rows=None, pin=False, kind="news"):
    ch = S.get("channel")
    if not ch:
        return 0
    if kind != "news" and not topic(kind):
        return 0  # судейские решения и клубные наборы — только в свою тему, общий чат ими не засоряем
    mid = send(ch["id"], text, kb(rows) if rows else None, topic(kind))
    if pin and mid:  # закреп получится, только если у бота есть право закреплять — иначе просто без закрепа
        if ch.get("pin"):
            api("unpinChatMessage", {"chat_id": ch["id"], "message_id": ch["pin"]})
        if api("pinChatMessage", {"chat_id": ch["id"], "message_id": mid, "disable_notification": True}).get("ok"):
            ch["pin"] = mid
    return mid


def links(sid=None):
    # кнопки для поста в канале: записаться в боте и открыть таблицы
    return [[url_btn("✋ Записаться", f"https://t.me/{BOT_USERNAME}?start=rg_{sid}") if sid and BOT_USERNAME else None,
             url_btn("📱 Сетка и таблицы", APP_URL)]]


def chat_check(chat_id, kind):
    # может ли бот писать туда: в канал — только админом с правом публикации, в чат — участником, которому можно писать
    me = int(TOKEN.split(":")[0]) if TOKEN.split(":")[0].isdigit() else 0
    m = api("getChatMember", {"chat_id": chat_id, "user_id": me}).get("result")
    if not isinstance(m, dict):
        return "Бот не видит этот чат — сначала добавь его туда."
    if kind == "channel":
        if m.get("status") not in ("administrator", "creator") or m.get("can_post_messages") is False:
            return "Бот не админ в этом канале. Добавь его в администраторы с правом публиковать сообщения и попробуй ещё раз."
    elif m.get("status") in ("left", "kicked") or (m.get("status") == "restricted" and m.get("can_send_messages") is False):
        return "Бот не может писать в этот чат — добавь его участником (лучше админом, чтобы он мог закреплять регистрацию)."
    return None


def set_channel(uid, chat_id, title, kind="channel", username=None, reply_to=None, thread=None):
    err = chat_check(chat_id, kind)
    if err:
        return send(reply_to or uid, err, thread=thread if reply_to else None)
    S["channel"] = {"id": chat_id, "title": title or str(chat_id), "kind": kind, "un": username or "",
                    "topics": dict(TOPICS_DEFAULT.get((username or "").lower(), {}))}
    user(uid).pop("aw", None)
    where = "Чат" if kind != "channel" else "Канал"
    log(uid, f"подключён {where.lower()} {S['channel']['title']}")
    tp = S["channel"]["topics"]
    send(uid, f"✅ {where} «{S['channel']['title']}» подключён. Бот будет публиковать: открытие регистрации (и закреплять её, "
              "если у него есть право закрепа), старт сетки, картинки сетки после раундов, финал, итоги этапов и новости."
         + ("\n\nТемы чата: " + "; ".join(TOPIC_KINDS[k].split(" — ")[0] + f" (тема {v})" for k, v in tp.items())
            + ". Поменять — /topic в нужной теме." if tp else "")
         + ("\n\nВ чате работают команды: /stages, /live, /top, /app, /help. Новых участников бот приветствует." if kind != "channel" else ""))
    if reply_to and reply_to != uid:
        send(reply_to, f"✅ Этот чат подключён к {TITLE}: сюда будут приходить объявления этапов, сетки и итоги. Команды — /help.",
             thread=thread)
        return None
    return channel_menu(uid)


def channel_menu(uid):
    ch = S.get("channel")
    rows = [[b("🔗 Подключить чат или канал" if not ch else "🔁 Сменить чат или канал", "chn:set")]]
    if ch:
        rows.append([b("🧪 Тестовый пост", "chn:test"), b("✖️ Отключить", "chn:off")])
    rows.append([b("⬅️ Назад", "m:org")])
    kind = "" if not ch else (" (канал)" if ch.get("kind", "channel") == "channel" else " (чат)")
    send(uid, "📣 Чат или канал чемпионата: " + (f"«{ch['title']}»{kind}" if ch else "не подключён")
         + "\n\nБот сам публикует: открытие регистрации, старт сетки, картинки сетки, финал, итоги этапов (тестовые этапы — нет) и новости.", kb(rows))


def backup(uid=None):
    data = json.dumps(S, ensure_ascii=False).encode()
    name = time.strftime("krc-backup-%Y-%m-%d.json", time.gmtime(time.time() + MSK))
    for o in ([uid] if uid else sorted(OWNER_IDS)):
        send_file(o, name, data, "💾 Резервная копия данных чемпионата. Храни у себя — пригодится, если что-то случится с базой.")
    S["bk_t"] = int(time.time())


def top_text():
    tot = season_points()
    pil = sorted(((v, u) for u, v in tot.items() if v and u in S["pilots"] and not is_bot(u)), key=lambda x: -x[0])[:10]
    clubs = sorted(((club_points(cid, tot), c["name"]) for cid, c in S["clubs"].items()), key=lambda x: -x[0])[:5]
    out = f"🏆 {TITLE} · {S['season']['name']}\n\nЛичный зачёт:\n"
    out += "\n".join(f"{i + 1}. {nick(int(u))}" + (f" ({club_of(int(u))['name']})" if club_of(int(u)) else "") + f" — {v}"
                     for i, (v, u) in enumerate(pil)) or "пока пусто"
    if any(v for v, _ in clubs):
        out += "\n\nКлубы:\n" + "\n".join(f"{i + 1}. {n} — {v}" for i, (v, n) in enumerate(clubs) if v)
    return out


# ---------- предупреждения (регламент, п. 5.6.1) ----------
def season_warns(uid):
    return [w for w in S.get("warns", {}).get(str(uid), []) if w.get("season", 1) == cur_season()]


def warn(uid, why, who=None):
    S.setdefault("warns", {}).setdefault(str(uid), []).append({"t": int(time.time()), "why": why[:200], "by": who, "season": cur_season()})
    n = len(season_warns(uid))
    send(uid, f"⚠️ Предупреждение от организаторов {TITLE}: {why[:200]}\n\nВ этом сезоне предупреждений: {n}. "
              "По регламенту (п. 5.6.1) дальше идут замечание, отказ в старте и исключение.")
    if n >= 2:
        orgs_dm(f"⚠️ У {nick(uid)} уже {n} предупреждения в сезоне — по регламенту можно переходить к следующей санкции.")
    log(who, f"предупреждение {nick(uid)}: {why[:80]}")


DUEL_K = 32  # насколько сильно меняется рейтинг за дуэль (Эло)
ACH = {"win1": "Первая победа", "omt": "Победа после OMT", "podium": "Подиум этапа", "stage": "Победа на этапе",
       "top4x3": "Три этапа в топ-4", "fan": "Пара этапа", "clean": "Чистый сезон", "duel3": "Дуэлянт: 3 победы",
       "elo1100": "Рейтинг дуэлей 1100+", "pick10": "Прогнозист: 10 угаданных"}


def achievements(uid):
    u, got = str(uid), []
    stages = [st for st in S["stages"].values() if not st.get("test")]
    wins = [m for st in stages for m in st["matches"] if m["done"] and not m["bye"] and m.get("w") == uid and not m.get("manual")]
    if wins:
        got.append("win1")
    if any(m.get("omt") for m in wins):
        got.append("omt")
    places = [st["places"][u] for st in stages if st["state"] == "done" and u in st.get("places", {})]
    if any(x <= 3 for x in places):
        got.append("podium")
    if 1 in places:
        got.append("stage")
    if sum(1 for x in places if x <= 4) >= 3:
        got.append("top4x3")
    if fan_badges(uid):
        got.append("fan")
    cur = [st for st in stages if st["state"] == "done" and st.get("season", 1) == cur_season() and u in st.get("places", {})]
    if len(cur) >= 3 and not any(u in st.get("dsq", {}) for st in cur) and not season_warns(uid):
        got.append("clean")
    if sum(1 for d in S.get("duels", {}).values() if d["state"] == "done" and d.get("w") == uid) >= 3:
        got.append("duel3")
    if elo(uid) >= 1100:
        got.append("elo1100")
    if next((r["ok"] for r in pick_table() if r["uid"] == uid), 0) >= 10:
        got.append("pick10")
    return got


def check_ach(uid):
    # новые достижения — в личку; при первом запуске старые записываем молча, чтобы никого не завалить сообщениями
    store = S.setdefault("ach", {})
    if not S.get("ach_init"):
        for x in S["pilots"]:
            store[x] = achievements(int(x))
        S["ach_init"] = 1
    if is_bot(uid):
        return False
    have = store.setdefault(str(uid), [])
    new = [a for a in achievements(uid) if a not in have]
    for a in new:
        have.append(a)
        send(uid, f"🏅 Новое достижение: {ACH[a]}! Оно уже в твоём профиле в приложении.")
    return bool(new)


def add_bots(st, n):
    # боты-пилоты в тестовый этап: чтобы один человек мог прогнать пары и судейство
    have = [int(k) for k, p in S["pilots"].items() if p.get("bot")]
    added = 0
    i = 0
    while added < n:
        i += 1
        uid = BOT_BASE + i
        if uid not in have:
            S["pilots"][str(uid)] = {"pid": next_id("pid"), "nick": f"Бот-{i}", "club": None, "t": int(time.time()), "bot": True}
            have.append(uid)
        if uid not in st["reg"]:
            st["reg"].append(uid)
            added += 1
    return added


def ach_sweep(now):
    # раз в час: достижения, которые появляются не сразу (пара этапа от зрителей, прогнозы)
    if now - S.get("ach_t", 0) < 3600:
        return False
    S["ach_t"] = int(now)
    for x in list(S["pilots"]):
        check_ach(int(x))
    return True


def stg(sid):  # этап или дуэль — у них одинаковое устройство пары
    return S["stages"].get(sid) or S.get("duels", {}).get(sid)


def elo(uid):
    return S.get("elo", {}).get(str(uid), 1000)


def duel_of(uid, states=("ask", "run")):
    return next((d for d in S.get("duels", {}).values() if d["state"] in states and uid in (d["a"], d["b"])), None)


def duel_judges(a, bb):
    js = [j for j in (S.get("djudges") or []) if j not in (a, bb)]
    if not js:
        js = [j for j in sorted(OWNER_IDS) + list(S["orgs"]) if j not in (a, bb)]
    return list(dict.fromkeys(js))


def in_stage_now(uid):
    for st in S["stages"].values():
        if st["state"] == "qual" and uid in st["reg"]:
            return True
        if st["state"] == "run" and any(m["open"] and not m["done"] and uid in (m["pa"], m["pb"]) for m in st["matches"]):
            return True
    return False


def duel_new(a, bb):
    did = f"d{next_id('duel')}"
    m = {"id": "D", "name": "Дуэль", "a": {}, "b": {}, "pa": a, "pb": bb, "done": False, "bye": False, "open": 0,
         "tries": [], "omt": 0, "w": None, "l": None}
    d = {"id": did, "title": f"Дуэль {nick(a)} vs {nick(bb)}", "a": a, "b": bb, "state": "ask", "t": int(time.time()),
         "judges": [], "jn": 1, "matches": [m], "dl": 0, "pw": 0, "duel": True, "fans": {}, "qruns": {}, "reg": [a, bb],
         "tz": {}, "dsq": {}}
    S["duels"][did] = d
    return d


def duel_go(d):
    d.update(state="run", go=int(time.time()), judges=duel_judges(d["a"], d["b"]))
    m = d["matches"][0]
    m["open"] = int(time.time())
    for me, opp in ((d["a"], d["b"]), (d["b"], d["a"])):
        send(me, f"⚔️ Дуэль: {nick(me)} vs {nick(opp)} — рейтинг {elo(me)} против {elo(opp)}.\n"
                 f"Связь с соперником: {contact(opp)}\n\nТрассу и задание выбираете сами. Катайте и пришлите боту 2 видео — "
                 "в одном ведёт один, в другом другой. Судья решит по регламенту.", kb([[dm_button(opp)]]))
    if not d["judges"]:
        orgs_dm(f"⚔️ {d['title']}: нет судей для дуэлей — добавь их в «⚔️ Дуэли».")


def duel_done(d, m):
    w, l_ = m["w"], m["l"]
    rw, rl = elo(w), elo(l_)
    k = max(1, round(DUEL_K * (1 - 1 / (1 + 10 ** ((rl - rw) / 400)))))
    S["elo"][str(w)], S["elo"][str(l_)] = rw + k, rl - k
    d.update(state="done", w=w, l=l_, delta=k, done_t=int(time.time()))
    send(w, f"⚔️ Рейтинг дуэлей: {rw + k} (+{k})")
    send(l_, f"⚔️ Рейтинг дуэлей: {rl - k} (−{k})")
    log(None, f"{d['title']}: {nick(w)} > {nick(l_)}, ±{k}")


def duel_menu(uid):
    if not pilot(uid):
        return send(uid, "Сначала стань пилотом: /menu → «Стать пилотом».")
    d = duel_of(uid)
    txt, rows = f"⚔️ Рейтинговые дуэли\nТвой рейтинг: {elo(uid)}\n\n", []
    if d and d["state"] == "ask":
        if d["b"] == uid:
            txt += f"{nick(d['a'])} ({elo(d['a'])}) вызывает тебя на дуэль."
            rows.append([b("✅ Принять", f"dl:ok:{d['id']}"), b("❌ Отказаться", f"dl:no:{d['id']}")])
        else:
            txt += f"Ждём ответа от {nick(d['b'])} — до суток."
            rows.append([b("↩️ Отменить вызов", f"dl:no:{d['id']}")])
    elif d:
        m, opp = d["matches"][0], d["b"] if d["a"] == uid else d["a"]
        txt += f"Идёт дуэль с {nick(opp)}.\nСтатус: {pair_status(d, m)[1]}\nСвязь: {contact(opp)}"
        rows.append([dm_button(opp)])
    else:
        txt += ("Вызови любого пилота: трассу и задание выбираете сами, судья решает по регламенту. "
                "Победа поднимает рейтинг, поражение — опускает; за победу над сильным — больше.")
        rows.append([b("🎯 Вызвать пилота", "dl:new")])
    rows.append([b("⬅️ Меню", "m:home")])
    return send(uid, txt, kb(rows))


def duel_tick(now):
    changed = False
    for d in S.get("duels", {}).values():
        if d["state"] == "ask" and now - d["t"] > 86400:
            d["state"], changed = "off", True
            send(d["a"], f"⌛ {nick(d['b'])} не ответил на вызов — дуэль отменена.")
        elif d["state"] == "run" and not d["matches"][0]["tries"] and now - d.get("go", d["t"]) > 3 * 86400:
            d["state"], changed = "off", True
            for x in (d["a"], d["b"]):
                send(x, "⌛ За трое суток никто не сдал видео — дуэль отменена.")
    return changed


def club_of(uid):
    p = pilot(uid)
    return S["clubs"].get(p["club"]) if p and p.get("club") else None


def uid_by_pid(pid):
    return next((int(k) for k, p in S["pilots"].items() if str(p["pid"]) == str(pid)), None)


def orgs_dm(text, markup=None):
    for uid in OWNER_IDS | set(S["orgs"]):
        send(uid, text, markup)


# ---------- Очки и таблицы ----------
def place_points(place):
    return next((pts for mx, pts in S["points"] if place <= mx), 0)


def cur_season():
    return S["season"]["n"]


def season_points():
    tot = {}
    for st in S["stages"].values():
        if st["state"] == "done" and st.get("season", 1) == cur_season() and not st.get("test"):
            for u, p in st.get("pts", {}).items():
                tot[u] = tot.get(u, 0) + p
    return tot


CLUB_COLORS = ["#e8452c", "#f5b942", "#3fb37f", "#3d8bfd", "#9b6dff", "#ff5fa2", "#22c3d6", "#e6e6ea"]


def club_can_edit(uid, c):
    return uid == c["leader"] or is_org(uid)


def clean_link(u):
    u = str(u or "").strip()
    if u.startswith("@"):
        u = "https://t.me/" + u[1:]
    elif u.startswith(("t.me/", "www.", "youtube.com/", "youtu.be/", "vk.com/")):
        u = "https://" + u
    return u if re.fullmatch(r"https://[^\s<>\"'`]{3,200}", u) else None


def club_save(uid, req):
    c = S["clubs"].get(str(req.get("cid")))
    if not c:
        return {"ok": False, "error": "Клуба нет"}
    if not club_can_edit(uid, c):
        return {"ok": False, "error": "Оформлять страницу может капитан клуба"}
    links = []
    for x in (req.get("links") or [])[:3]:
        if not isinstance(x, dict) or not str(x.get("u") or "").strip():
            continue
        u = clean_link(x.get("u"))
        if not u:
            return {"ok": False, "error": f"«{str(x.get('u'))[:40]}» не похоже на ссылку — нужна вида https://… или @канал"}
        links.append({"t": str(x.get("t") or "").strip()[:24] or u.split("//", 1)[1][:24], "u": u})
    pg = c.setdefault("page", {})
    was_rec = bool(pg.get("recruit"))
    pg.update(tag=re.sub(r"[^0-9A-Za-zА-Яа-яЁё]", "", str(req.get("tag") or ""))[:5].upper(),
              motto=str(req.get("motto") or "").strip()[:80], about=str(req.get("about") or "").strip()[:700],
              color=req.get("color") if req.get("color") in CLUB_COLORS else "", links=links, recruit=bool(req.get("recruit")))
    log(uid, f"оформлена страница клуба {c['name']}")
    if pg["recruit"] and not was_rec:  # открыли набор — объявление в теме «Клубы»
        post_channel(f"📢 Клуб {c['name']}{' [' + pg['tag'] + ']' if pg.get('tag') else ''} набирает пилотов!"
                     + (f"\n«{pg['motto']}»" if pg.get("motto") else "") + f"\nКапитан: {nick(c['leader'])} · пилотов: {len(c['members'])}"
                     + (f"\n\n{pg['about'][:600]}" if pg.get("about") else ""),
                     [[url_btn("📄 Страница клуба", f"{APP_URL}?club={c['id']}") if APP_URL else None,
                       url_btn("📝 Хочу в клуб", f"https://t.me/{BOT_USERNAME}?start=joinc_{c['id']}") if BOT_USERNAME else None]],
                     kind="clubs")
    return {"ok": True}


def club_img_prepare(req):
    # проверка под замком; сама загрузка картинки в Телеграм — без замка
    u = webapp_user(req.get("init"))
    if not u:
        return None, "Открой приложение в Телеграме"
    c = S["clubs"].get(str(req.get("cid")))
    if not c or not club_can_edit(u["id"], c):
        return None, "Оформлять страницу может капитан клуба"
    kind = req.get("kind")
    if kind not in ("logo", "cover"):
        return None, "Непонятная картинка"
    if req.get("clear"):
        return (u["id"], None, None, c["id"], kind), None
    raw = str(req.get("img") or "")
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception:
        return None, "Картинка не прочиталась"
    if not data.startswith(b"\xff\xd8") or len(data) > 3_000_000:
        return None, "Картинка не подходит"
    cap = f"{'🖼 Логотип' if kind == 'logo' else '🖼 Обложка'} клуба {c['name']} обновлены — уже на странице клуба в приложении."
    return (u["id"], data, cap, c["id"], kind), None


def club_img_apply(cid, kind, file_id, who):
    c = S["clubs"].get(cid)
    if not c:
        return
    pg = c.setdefault("page", {})
    if file_id:
        pg[kind] = {"k": f"c{kind[0]}{next_id('img')}", "f": file_id}
    else:
        pg.pop(kind, None)
    log(who, f"клуб {c['name']}: {'логотип' if kind == 'logo' else 'обложка'} {'обновлены' if file_id else 'убраны'}")


def club_hist(cid):
    # по завершённым этапам сезона: очки клуба (не больше 6 лучших), лучшее место, сколько пилотов ехало
    mem = {str(u) for u in S["clubs"][cid]["members"]}
    out = []
    for st in stage_list(["done"]):
        if st.get("season", 1) != cur_season() or st.get("test"):
            continue
        rows = sorted(((st["pts"].get(u, 0), pl) for u, pl in st["places"].items() if u in mem), reverse=True)
        if rows:
            out.append({"title": st["title"], "pts": sum(x[0] for x in rows[:CLUB_MAX]), "best": min(x[1] for x in rows), "n": len(rows)})
    return out


def club_points(cid, tot=None):
    # В клубный зачёт идут очки нынешних пилотов клуба (ушёл пилот — его очки ушли вместе с ним),
    # но с каждого этапа — не больше CLUB_MAX лучших результатов клуба
    mem = {str(u) for u in S["clubs"][cid]["members"]}
    total = 0
    for st in S["stages"].values():
        if st["state"] == "done" and st.get("season", 1) == cur_season() and not st.get("test"):
            pts = sorted((v for u, v in st.get("pts", {}).items() if u in mem), reverse=True)
            total += sum(pts[:CLUB_MAX])
    return total


# ---------- Сетка ----------
def seed_order(size):
    order = [1]
    while len(order) < size:
        m = len(order) * 2 + 1
        order = [x for s in order for x in (s, m - s)]
    return order


def mget(st, mid):
    return next((m for m in st["matches"] if m["id"] == mid), None)


def new_match(st, mid, a, bb, name):
    m = {"id": mid, "name": name, "a": a, "b": bb, "pa": None, "pb": None, "w": None, "l": None,
         "done": False, "bye": False, "open": 0, "tries": [], "omt": 0}
    st["matches"].append(m)
    return m


def round_name(players, de):
    base = "Финал" if players == 2 else "Полуфинал" if players == 4 else f"Топ-{players}"
    return base + (" · верхняя сетка" if de else "")


def build_bracket(st, seeds):
    n = len(seeds)
    size = 2
    while size < n:
        size *= 2
    k = size.bit_length() - 1
    slots = [seeds[i - 1] if i <= n else None for i in seed_order(size)]
    de = bool(st["de"]) and size >= 4
    st.update(matches=[], seeds=seeds, bsize=size, de_on=de)
    big = [x for x in st.get("days") or [] if x["top"] >= size]
    if big:  # пилотов меньше, чем планировали: такие дни сливаются с первым
        st["days"] = [x for x in st["days"] if x["top"] < size]
        orgs_dm(f"📆 {sname(st)}: сетка вышла на {size} — " + ", ".join(f"день с раунда {top_name(x['top'])}" for x in big)
                + " совпал с началом сетки и объединён с первым днём." + (("\n\n" + days_text(st)) if st["days"] else ""))
    W = lambda m: {"m": m["id"], "t": "w"}
    L = lambda m: {"m": m["id"], "t": "l"}
    up = [[new_match(st, f"U1-{i + 1}", {"p": slots[2 * i]}, {"p": slots[2 * i + 1]}, round_name(size, de))
           for i in range(size // 2)]]
    for r in range(2, k + 1):
        prev = up[-1]
        up.append([new_match(st, f"U{r}-{i + 1}", W(prev[2 * i]), W(prev[2 * i + 1]), round_name(size >> (r - 1), de))
                   for i in range(len(prev) // 2)])
    if de:
        lr = 1
        low = [new_match(st, f"L1-{i + 1}", L(up[0][2 * i]), L(up[0][2 * i + 1]), "Нижняя сетка · раунд 1")
               for i in range(len(up[0]) // 2)]
        for j in range(2, k + 1):
            lr += 1
            uj = up[j - 1]
            low = [new_match(st, f"L{lr}-{i + 1}", W(low[i]), L(uj[len(uj) - 1 - i]), f"Нижняя сетка · раунд {lr}")
                   for i in range(len(low))]
            if j < k:
                lr += 1
                low = [new_match(st, f"L{lr}-{i + 1}", W(low[2 * i]), W(low[2 * i + 1]), f"Нижняя сетка · раунд {lr}")
                       for i in range(len(low) // 2)]
        low[0]["name"] = "Финал нижней сетки (за 3-е место)"
        new_match(st, "GF", W(up[-1][0]), W(low[0]), "Финал")
        st["final"], st["third"] = "GF", low[0]["id"]
    else:
        up[-1][0]["name"] = "Финал"
        st["final"], st["third"] = up[-1][0]["id"], None
        if k >= 2:
            new_match(st, "B3", L(up[-2][0]), L(up[-2][1]), "Заезд за 3-е место")
            st["third"] = "B3"


def match_top(st, m):
    # сколько пилотов осталось в раунде этой пары (топ-32, топ-16, …); нижняя сетка — вместе с соседним раундом верхней
    i = m["id"]
    if i in ("GF", "B3"):
        return 2
    size = st.get("bsize") or st["size"]
    k = size.bit_length() - 1
    r = int(i[1:].split("-")[0])
    u = r if i[0] == "U" else min(k, r // 2 + 2)
    return size >> (u - 1)


def day_of(st, m):
    d = 0
    for i, x in enumerate(st.get("days") or [], 1):
        if match_top(st, m) <= x["top"]:
            d = i
    return d


def top_name(t):
    return "финал" if t == 2 else "полуфинал" if t == 4 else f"топ-{t}"


def days_text(st):
    days = st.get("days") or []
    if not days:
        return ""
    first = f"День 1: с начала сетки" + (f" — {fmt_start(st['start'])}" if st.get("start") else "")
    rest = [f"День {i + 2}: с раунда {top_name(x['top'])}" + (f" — {fmt_start(x['start'])}" if x.get("start") else " — время не задано")
            + (" ✓ идёт" if st["state"] == "run" and i + 1 <= st.get("dayn", 0) else "") for i, x in enumerate(days)]
    return "📆 Дни этапа:\n" + "\n".join([first] + rest)


def alive(st):
    # кто ещё в сетке: на вылет — без поражений, с нижней сеткой — меньше двух
    lim = 2 if st.get("de_on") else 1
    lost = {}
    for m in st["matches"]:
        if m["done"] and not m["bye"] and m.get("l") and m["id"] != "B3":
            lost[m["l"]] = lost.get(m["l"], 0) + 1
    return [u for u in st.get("seeds", []) if lost.get(u, 0) < lim]


def open_day(st, who=None):
    days = st.get("days") or []
    n = st.get("dayn", 0)
    if n >= len(days):
        return False
    st["dayn"] = n + 1
    x = days[n]
    log(who, f"{st['title']}: открыт день {n + 2}")
    if not st.get("test"):
        post_channel(f"📆 {sname(st)} · день {n + 2}: стартует {top_name(x['top'])}!", links(st["id"]))
    orgs_dm(f"📆 {sname(st)}: открыт день {n + 2} ({top_name(x['top'])}). Пары уже у пилотов.")
    advance(st)
    return True


def slot(st, s):
    if "p" in s:
        return True, s["p"]
    m = mget(st, s["m"])
    if not m or not m["done"]:
        return False, None
    return True, m["w"] if s["t"] == "w" else m["l"]


def advance(st):
    opened, changed = [], True
    while changed:
        changed = False
        for m in st["matches"]:
            if m["done"]:
                continue
            ra, pa = slot(st, m["a"])
            rb, pb = slot(st, m["b"])
            m["pa"], m["pb"] = pa, pb
            if ra and rb and (pa is None or pb is None):
                m.update(done=True, w=pa if pb is None else pb, l=None, bye=True)
                changed = True
            elif ra and rb and not m["open"] and day_of(st, m) <= st.get("dayn", 0):
                m["open"] = int(time.time())
                opened.append(m)
    for m in opened:
        notify_open(st, m)
    for m in opened:  # дисквалифицированный в новой паре — сразу тех. поражение
        if not m["done"] and (str(m["pa"]) in st.get("dsq", {}) or str(m["pb"]) in st.get("dsq", {})):
            set_result(st, m, "b" if str(m["pa"]) in st["dsq"] else "a")
            return
    notify_next(st)
    if st["state"] == "run" and st["matches"] and not st.get("duel"):
        round_posts(st)
    if st["state"] == "run" and st["matches"] and all(m["done"] for m in st["matches"]):
        finish_stage(st)


# ---------- Картинка сетки после каждого раунда ----------
FONT = os.path.join(os.path.dirname(os.path.abspath(globals().get("__file__") or sys.argv[0] or ".")), "fonts", "RussoOne-Regular.ttf")


def bracket_jpg(st):
    # верхняя сетка столбцами по раундам, лузер-сетка ниже; победитель — белым с красной полосой
    from PIL import Image, ImageDraw, ImageFont
    f_t, f_n, f_s = (ImageFont.truetype(FONT, z) for z in (34, 19, 15))
    W_BOX, H_BOX, GAP_X, PAD = 250, 58, 56, 40
    up = {}
    low = {}
    for m in st["matches"]:
        if m["id"] in ("GF", "B3"):
            continue
        r = int(m["id"][1:].split("-")[0])
        (up if m["id"][0] == "U" else low).setdefault(r, []).append(m)
    cols = [up[r] for r in sorted(up)]
    extra = [mget(st, x) for x in ("GF", "B3") if mget(st, x)]
    n0 = len(cols[0]) if cols else 1
    h_up = max(n0 * (H_BOX + 16), 3 * (H_BOX + 16))
    lcols = [c for c in ([m for m in low[r] if not m["bye"]] for r in sorted(low)) if c]
    short = lambda nm: ("ЗА 3-Е МЕСТО" if "3-е" in nm else nm.split(" · ")[-1] if nm.startswith("Нижняя") else nm.split(" · ")[0]).upper()
    h_low = (max(len(c) for c in lcols) * (H_BOX + 16) + 90) if lcols else 0
    ncol = len(cols) + (1 if extra else 0)
    W = PAD * 2 + ncol * W_BOX + (ncol - 1) * GAP_X
    W = max(W, PAD * 2 + len(lcols) * (W_BOX + GAP_X))
    H = 150 + h_up + h_low + 70
    img = Image.new("RGB", (W, H), (12, 12, 15))
    d = ImageDraw.Draw(img)
    acc, txt, mut, card = (232, 69, 44), (237, 237, 240), (130, 130, 140), (26, 26, 31)
    for i in range(0, W, 16):  # клетчатая полоса
        for k in range(2):
            d.rectangle([i, k * 8, i + 7, k * 8 + 7] if (i // 16 + k) % 2 == 0 else [i + 8, k * 8, i + 15, k * 8 + 7], fill=(230, 230, 234))
    d.text((PAD, 40), f"{TITLE.upper()}", font=f_s, fill=acc)
    done = sum(1 for m in st["matches"] if m["done"] and not m["bye"])
    ttl, room = sname(st), W - 2 * PAD - d.textlength(f"решено пар {done}", font=f_s) - 24
    while d.textlength(ttl, font=f_t) > room and len(ttl) > 2:
        ttl = ttl[:-2] + "…"
    d.text((PAD, 62), ttl, font=f_t, fill=txt)
    real = sum(1 for m in st["matches"] if not m["bye"] and (m["done"] or m["open"] or not m["bye"]))
    d.text((W - PAD, 76), f"решено пар {done}", font=f_s, fill=mut, anchor="ra")

    def fit(t, w):
        t = t or "—"
        while d.textlength(t, font=f_n) > w and len(t) > 2:
            t = t[:-2] + "…" if not t.endswith("…") else t[:-2] + "…"
        return t

    def box(x, y, m, label=None):
        if m["bye"]:  # автопроход: блёкло, одно имя
            d.rounded_rectangle([x, y, x + W_BOX, y + H_BOX], 6, fill=(18, 18, 22), outline=(34, 34, 40), width=1)
            d.text((x + 14, y + 18), fit(nick(m["w"]) if m["w"] is not None else "—", W_BOX - 90), font=f_n, fill=mut)
            d.text((x + W_BOX - 12, y + 21), "проход", font=f_s, fill=(80, 80, 90), anchor="ra")
            return
        d.rounded_rectangle([x, y, x + W_BOX, y + H_BOX], 6, fill=card,
                            outline=acc if (m["open"] and not m["done"]) else (44, 44, 52), width=2 if (m["open"] and not m["done"]) else 1)
        for k, (u, sd) in enumerate(((m["pa"], "a"), (m["pb"], "b"))):
            yy = y + 6 + k * 25
            win = m["done"] and u is not None and m["w"] == u
            lose = m["done"] and u is not None and m["w"] != u
            if win:
                d.rectangle([x, yy - 2, x + 4, yy + 21], fill=acc)
            name = nick(u) if u is not None else ("BYE" if m["done"] else "")
            d.text((x + 14, yy), fit(name, W_BOX - 30), font=f_n, fill=txt if win or not m["done"] else mut if lose else mut)
        if label:
            d.text((x, y - 20), label, font=f_s, fill=mut)
    xs = []
    for ci, col in enumerate(cols):
        x = PAD + ci * (W_BOX + GAP_X)
        xs.append(x)
        step = h_up / len(col)
        d.text((x, 118), short(col[0]["name"]), font=f_s, fill=acc)
        for i, m in enumerate(col):
            y = 150 + step * i + (step - H_BOX) / 2
            box(x, int(y), m)
            if ci + 1 < len(cols):  # линии к следующему раунду
                ny = 150 + (h_up / len(cols[ci + 1])) * (i // 2) + (h_up / len(cols[ci + 1]) - H_BOX) / 2 + H_BOX / 2
                cy = y + H_BOX / 2
                d.line([(x + W_BOX, cy), (x + W_BOX + GAP_X / 2, cy), (x + W_BOX + GAP_X / 2, ny), (x + W_BOX + GAP_X, ny)], fill=(60, 60, 70), width=2)
    if extra:
        x = PAD + len(cols) * (W_BOX + GAP_X)
        for i, m in enumerate(extra):
            y = 150 + h_up / 2 - H_BOX / 2 + (i * (H_BOX + 50) - (25 if len(extra) > 1 else 0))
            box(x, int(y), m, "ГРАНД-ФИНАЛ" if m["id"] == "GF" else "ЗА 3-Е МЕСТО")
    if lcols:
        y0 = 150 + h_up + 40
        d.text((PAD, y0), "НИЖНЯЯ СЕТКА", font=f_s, fill=acc)
        for ci, col in enumerate(lcols):
            x = PAD + ci * (W_BOX + GAP_X)
            d.text((x, y0 + 26), short(col[0]["name"]), font=f_s, fill=mut)
            for i, m in enumerate(col):
                box(x, y0 + 56 + i * (H_BOX + 16), m)
    d.text((PAD, H - 40), f"@{BOT_USERNAME}" if BOT_USERNAME else TITLE, font=f_s, fill=mut)
    import io
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def round_posts(st):
    # раунд решён целиком — картинка сетки организаторам и в канал (тестовые этапы — только организаторам)
    rp = st.setdefault("rp", [])
    tiers = {}
    for m in st["matches"]:
        tiers.setdefault(match_top(st, m), []).append(m)
    for t in sorted(tiers, reverse=True):
        ms = [m for m in tiers[t] if not m["bye"]]
        if t <= 2 or t in rp or not ms or not all(m["done"] for m in tiers[t]):
            continue
        rp.append(t)
        nxt = max((x for x in tiers if x < t), default=2)
        cap = f"🏎 {sname(st)}: {top_name(t)} решён. Дальше — {top_name(nxt)}."
        try:
            img = bracket_jpg(st)
        except Exception as e:
            print("Картинка сетки не получилась:", repr(e))
            continue
        for o in set(OWNER_IDS) | set(S["orgs"]):
            send_photo(o, img, cap)
        if not st.get("test") and S.get("channel"):
            send_photo(S["channel"]["id"], img, cap + "\n" + "Сетка целиком — в приложении.", topic("news"))


def stage_places(st):
    order = []
    fin = mget(st, st["final"])
    order += [[fin["w"]], [fin["l"]]]
    th = mget(st, st["third"]) if st.get("third") else None
    rnd = lambda m: int(m["id"][1:].split("-")[0])
    if th and st.get("de_on"):
        order.append([th["l"]])
        for r in sorted({rnd(m) for m in st["matches"] if m["id"].startswith("L")}, reverse=True):
            order.append([m["l"] for m in st["matches"] if m["id"].startswith(f"L{r}-") and m["id"] != th["id"]])
    elif th:
        order += [[th["w"]], [th["l"]]]
        for r in sorted({rnd(m) for m in st["matches"] if m["id"].startswith("U")}, reverse=True)[2:]:
            order.append([m["l"] for m in st["matches"] if m["id"].startswith(f"U{r}-")])
    places, n = {}, 0
    for grp in order:
        grp = [u for u in grp if u is not None and str(u) not in places]
        for u in grp:
            places[str(u)] = n + 1
        n += len(grp)
    return places


def finish_stage(st):
    st["state"] = "done"
    st["done_t"] = int(time.time())
    st["places"] = stage_places(st)
    st["pts"] = {u: 0 if u in st.get("dsq", {}) or st.get("test") else place_points(p) for u, p in st["places"].items()}
    top = sorted(st["places"].items(), key=lambda x: x[1])[:3]
    medals = ["🥇", "🥈", "🥉"]
    head = f"🏁 {sname(st)} завершён!\n\n" + "\n".join(f"{medals[i]} {nick(int(u))}" for i, (u, _) in enumerate(top))
    for u, place in st["places"].items():
        send(int(u), head + f"\n\nТвоё место: {place}, очки в сезон: +{st['pts'][u]}")
    orgs_dm(head + ("\n\n🧪 Тестовый этап — очки не начислялись." if st.get("test") else "\n\nОчки начислены, таблицы в приложении обновлены.")
            + f"\nЗрители {FAN_HOURS} ч голосуют в приложении за пару этапа.")
    log(None, f"{st['title']} завершён")
    if not st.get("test"):
        for u in st["places"]:
            check_ach(int(u))
    if not st.get("test"):
        rows = sorted(st["places"].items(), key=lambda x: x[1])[:8]
        post_channel(f"🏁 Итоги · {sname(st)}\n\n" + "\n".join(
            f"{medals[i] if i < 3 else str(p) + '.'} {nick(int(u))} — +{st['pts'][u]}" for i, (u, p) in enumerate(rows))
            + "\n\nТаблицы сезона обновлены.", links())


# ---------- Этапы ----------
def stage_list(states=None):
    return [st for st in sorted(S["stages"].values(), key=lambda x: x["n"]) if not states or st["state"] in states]


def new_stage(d):
    sid = str(next_id("stage"))
    st = {"id": sid, "n": int(sid), "title": d["title"], "date": d.get("date", ""), "size": d["size"], "de": d["de"],
          "qual": d["qual"], "jn": d["jn"], "judges": [], "state": "draft", "reg": [], "qruns": {}, "seeds": [],
          "matches": [], "tz": {}, "places": {}, "pts": {}, "created": int(time.time()), "dl": d.get("dl", 0),
          "pw": d.get("pw", 0), "season": cur_season(), "test": d.get("test", False), "appr": d.get("appr", False), "car": d.get("car", False),
          "pend": [], "dsq": {}, "sched": "", "fans": {}, "start": d.get("start"), "cls": d.get("cls", "proam"), "track": d.get("track") or ""}
    S["stages"][sid] = st
    return st


MSK = 3 * 3600
MONTHS = {"янв": 1, "фев": 2, "мар": 3, "апр": 4, "мая": 5, "май": 5, "июн": 6, "июл": 7, "авг": 8, "сен": 9,
          "окт": 10, "ноя": 11, "дек": 12}
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"]


def parse_start(text, now=None):
    # «25.11 19:00», «25.11.2026 19:00», «25 ноября 19:00» — время по Москве; не понял — None
    now = now or time.time()
    t = text.lower()
    tm = re.findall(r"(?<![\d.])(\d{1,2}):(\d{2})(?!\d)", t)
    if not tm:
        return None
    hh, mi = int(tm[-1][0]), int(tm[-1][1])
    y = time.gmtime(now + MSK).tm_year
    dm = re.search(r"(?<![\d:])(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?![\d:])", t)
    if dm:
        d, mo = int(dm.group(1)), int(dm.group(2))
        if dm.group(3):
            y = int(dm.group(3)) + (2000 if len(dm.group(3)) == 2 else 0)
    else:
        dw = re.search(r"(\d{1,2})\s+(янв|фев|мар|апр|мая|май|июн|июл|авг|сен|окт|ноя|дек)", t)
        if not dw:
            return None
        d, mo = int(dw.group(1)), MONTHS[dw.group(2)]
    if not (1 <= mo <= 12 and 1 <= d <= 31 and hh < 24 and mi < 60):
        return None
    try:
        ts = calendar.timegm((y, mo, d, hh, mi, 0)) - MSK
    except (ValueError, OverflowError):
        return None
    if not dm or not dm.group(3):
        if ts < now - 2 * 86400:  # дата уже прошла — значит, следующий год
            ts = calendar.timegm((y + 1, mo, d, hh, mi, 0)) - MSK
    return ts


def cls_of(st):
    return CLASSES.get(st.get("cls") or "proam", CLASSES["proam"])


def cls_text(c):
    return f"{c[0]} (траектория {c[1]} · угол {c[2]} · стиль {c[3]})"


def fmt_start(ts):
    g = time.gmtime(ts + MSK)
    return f"{g.tm_mday} {MONTHS_GEN[g.tm_mon - 1]}, {g.tm_hour:02d}:{g.tm_min:02d} МСК"


STATE_RU = {"draft": "черновик", "reg": "регистрация", "qual": "квалификация", "run": "идут парные заезды",
            "done": "завершён"}


def sname(st):
    # этап с трассой — так этап называется в сообщениях бота: «Этап 3 (Ebisu Minami)»
    return f"{st['title']} ({st['track']})" if st.get("track") else st["title"]


def trk_line(st):
    return f"\n🛣 Трасса: {st['track']}" if st.get("track") else ""


def track_text(text):
    t = " ".join(text.split())[:60]
    return "" if t in ("-", "—", "–") else t


TRACK_ASK = ("🛣 Трасса этапа — как в игре, можно с конфигурацией (например: Ebisu Minami, конфигурация 2). "
             "Убрать трассу — «-». Отмена — /cancel.")


def reg_post_text(st):
    # пост об открытой регистрации в чате (бот поправит его, если поменяются трасса или дата)
    return (f"🏁 Открыта регистрация: {st['title']}" + (f" · {st['date']}" if st.get("date") and not st.get("start") else "")
            + trk_line(st) + (f"\n📅 Старт: {fmt_start(st['start'])}" if st.get("start") else "")
            + f"\nТоп-{st['size']}, {'с квалификацией' if st['qual'] else 'без квалификации'}. Соло или в составе клуба."
            + ((f"\n🪑 Топ-{st['size']} набран — дальше запись в запас"
                + (f"; наберётся ещё {next_size(st) - st['size']} — поедем топ-{next_size(st)}" if reserve_open(st) else "") + ".")
               if st["state"] == "reg" and not st["qual"] and is_full(st) else ""))


def refresh_reg_post(st):
    # правим закреплённый пост регистрации в чате, если он есть
    ch = S.get("channel")
    if ch and st.get("chmid") and not st.get("test"):
        edit(ch["id"], st["chmid"], reg_post_text(st), kb(links(st["id"])))


def track_changed(uid, st, old):
    # трасса объявленного этапа поменялась: пишем участникам и судьям, правим пост регистрации, коротко — в чат
    new = st.get("track", "")
    log(uid, f"{st['title']}: трасса — {new or 'не указана'}")
    if st["state"] not in ("reg", "qual", "run"):
        return
    txt = (f"🛣 {st['title']}: трасса изменена — {old} → {new}." if old and new else
           f"🛣 {st['title']}: трасса этапа — {new}." if new else f"🛣 {st['title']}: трасса пока не указана — организатор уточнит.")
    for x in stage_people(st) - {uid}:
        send(x, txt)
    if st.get("test"):
        return
    ch = S.get("channel")
    if ch and st.get("chmid"):
        edit(ch["id"], st["chmid"], reg_post_text(st), kb(links(st["id"])))
    post_channel(txt, links(st["id"]) if st["state"] == "reg" else links())


def stage_desc(st):
    fmt = f"Топ-{st['size']} · {'с лузер-сеткой' if st['de'] else 'на вылет'} · " \
          f"{'с квалификацией' if st['qual'] else 'без квалификации'} · судей: {st['jn']}\n" \
          f"Дедлайн на пару: {str(st.get('dl', 0)) + ' мин' if st.get('dl') else 'нет'} · " \
          f"протесты: {'в течение ' + str(st.get('pw', 0)) + ' мин' if st.get('pw') else 'нет'}"
    if st["qual"]:
        fmt += f"\nКвалификация: класс {cls_text(cls_of(st))}"
    return (f"{'🧪' if st.get('test') else '🏁'} {st['title']}" + (" (тест, без очков)" if st.get("test") else "")
            + (f" · {st['date']}" if st.get("date") else "") + trk_line(st) + f"\n{fmt}\nСтатус: {STATE_RU[st['state']]}" + (" (закрыта)" if st["state"] == "reg" and st.get("closed") else "")
            + f"\nЗаписано: {len(st['reg'])}" + (f"\nСудьи: {', '.join(nick(j) for j in st['judges'])}" if st["judges"] else
                                                   "\nСудьи: не назначены"))


def active_for(uid):
    # Этап, в котором пилот сейчас что-то сдаёт: квалификация или открытая пара
    for st in stage_list(["qual", "run"]):
        if st["state"] == "qual" and uid in st["reg"]:
            return st, None
        if st["state"] == "run":
            m = next((m for m in st["matches"] if m["open"] and not m["done"] and uid in (m["pa"], m["pb"])), None)
            if m:
                return st, m
    d = duel_of(uid, ("run",))
    if d and not d["matches"][0]["done"]:
        return d, d["matches"][0]
    return None, None


def pair_status(st, m):
    # короткий статус пары: что сейчас мешает ей решиться
    t = try_open(m)
    if t:
        js = eligible(st, m)
        need = 1 if st["jn"] == 1 else min(2, max(1, len(js)))
        miss = [nick(j) for j in js if str(j) not in t["votes"]]
        return "judge", f"⚖️ у судей · голосов {len(t['votes'])}/{need}" + (f" · ждём: {', '.join(miss)}" if miss else "")
    if m.get("protest") and not m["protest"].get("res"):
        return "protest", "📣 протест на рассмотрении"
    ups = [u for u in (m["pa"], m["pb"]) if (user(u).get("up") or {}).get("mid") == m["id"]
           and (user(u).get("up") or {}).get("sid") == st["id"] and user(u)["up"].get("v")]
    left = ""
    if st.get("dl") and m["open"]:
        sec = dl_until(st, m) - time.time()
        left = (f" · {st['dl'] + m.get('ext', 0)} мин на заезд с {msk_hm(dl_from(st, m))} МСК" if dl_from(st, m) > time.time()
                else f" · осталось {max(0, int(sec // 60))} мин" if sec > 0 else " · ⏰ время вышло")
    if ups:
        return "upload", f"🎥 загружают видео ({len(user(ups[0])['up']['v'])}/2){left}"
    return "wait", f"🎥 ждём 2 видео{left}"


def my_pair(uid):
    # экран «Моя пара» для пилота
    st, m = active_for(uid)
    if not st:
        st_reg = next((x for x in stage_list(["reg"]) if uid in x["reg"]), None)
        if st_reg:
            return send(uid, f"✅ Ты записан на {sname(st_reg)}. Сетки пока нет — бот напишет, когда твоя пара откроется.",
                        kb([[b("⬅️ Меню", "m:home")]]))
        return send(uid, "Сейчас у тебя нет открытой пары.", kb([[b("🏁 Этапы", "m:stages")], [b("⬅️ Меню", "m:home")]]))
    if not m:
        run = st["qruns"].get(str(uid))
        txt = (f"⏱ {st['title']} · квалификация{trk_line(st)}\n\n" +
               ({"wait": f"Сдано: {run['score']:g} очков — у судей.", "ok": f"✅ Засчитано: {run['score']:g} очков.",
                 "no": "❌ Не засчитано — можно сдать заново."}[run["st"]] if run else
                "Ты ещё не сдал квалификацию: пришли боту видео соло-заезда по ТЗ, потом напиши счёт."))
        return send(uid, txt, kb([[b("📋 ТЗ квалификации", f"tz:{st['id']}:q")], [b("⬅️ Меню", "m:home")]]))
    opp = m["pb"] if m["pa"] == uid else m["pa"]
    _, status = pair_status(st, m)
    txt = (f"⚔️ {st['title']} · {m['name']}{trk_line(st)}\nТвоя пара: {nick(uid)} vs {nick(opp)}"
           + (f" · OMT {m['omt']}" if m["omt"] else "") + f"\nСвязь с соперником: {contact(opp)}\n\nСтатус: {status}\n\n"
           + ("Решение за судьями — бот напишет результат." if try_open(m) else
              "Как сдать: пришли боту 2 видео — в одном ведёт один пилот, в другом второй. "
              "Бот спросит, кто ведёт, и отправит пару судьям. Сдать может любой из вас."))
    return send(uid, txt, kb([[dm_button(opp)], [b("📋 ТЗ парных заездов", f"tz:{st['id']}:b")], [b("⬅️ Меню", "m:home")]]))


def stage_people(st):
    # кому сообщить об отмене: записавшиеся, заявки, сетка и судьи (боты-пилоты не в счёт)
    return {x for x in list(st["reg"]) + list(st.get("pend", [])) + list(st.get("wait", [])) + list(st.get("seeds", [])) + list(st["judges"])
            if x is not None and not is_bot(x)}


def stage_delete(uid, st):
    if st["state"] in ("reg", "qual", "run"):
        for x in stage_people(st) - {uid}:
            send(x, f"❌ Этап «{sname(st)}» отменён организатором.")
    ch = S.get("channel") or {}
    if st.get("chmid") and ch.get("pin") == st["chmid"]:  # закреп регистрации этого этапа в чате — снимаем
        api("unpinChatMessage", {"chat_id": ch["id"], "message_id": ch["pin"]})
        ch.pop("pin", None)
    S["stages"].pop(st["id"], None)
    log(uid, f"удалён этап {st['title']}")


def days_menu(uid, st):
    sid, days = st["id"], st.get("days") or []
    rows = [[b(f"🗑 Убрать день {i + 2} ({top_name(x['top'])})", f"sa:{sid}:dayrm:{i}")]
            for i, x in enumerate(days) if not (st["state"] == "run" and i + 1 <= st.get("dayn", 0))]
    rows.append([b("➕ Добавить день", f"sa:{sid}:dayadd")])
    if st["state"] == "run" and st.get("dayn", 0) < len(days):
        rows.append([b(f"▶️ Открыть день {st.get('dayn', 0) + 2} сейчас", f"sa:{sid}:daygo")])
    rows.append([b("⬅️ К этапу", f"sm:{sid}")])
    send(uid, (days_text(st) or "Сейчас этап идёт в один день.") +
         "\n\nЭтап можно растянуть на несколько дней: укажи, с какого раунда начинается каждый новый день и когда. "
         "Пары этого раунда откроются только в своё время — дедлайны в перерыве не идут. Нижняя сетка едет вместе с соседним раундом верхней.",
         kb(rows))


def readiness(st):
    # чек-лист перед стартом этапа
    js = len(st["judges"])
    rows = [("✅" if js >= st["jn"] else "❌") + f" Судьи: {js} из {st['jn']}",
            ("✅" if st["tz"].get("b") else "❌") + " ТЗ парных заездов"]
    rows.insert(0, f"✅ Трасса: {st['track']}" if st.get("track") else "❌ Трасса не указана (⚙️ Настройки → 🛣 Трасса)")
    both = [j for j in st["judges"] if ride_status(st, j) and not solo_of(st, (j,))]
    if both:  # судить и ехать на одном этапе нельзя
        rows.insert(2, "❌ Судья едет пилотом: " + ", ".join(nick(j) for j in both)
                    + " — убери из судей или из участников, либо сделай исключение (👨‍⚖️ Судьи → 🔓, только организатор-судья)")
    exc = [j for j in st["judges"] if ride_status(st, j) and solo_of(st, (j,))]
    if exc:  # исключение: судит и едет, его пары судит соло организатор-судья
        rows.insert(2, "👤 Исключение: " + "; ".join(f"{nick(j)} судит и едет — его пары судит соло {nick(solo_of(st, (j,)))}"
                                                    for j in exc))
    if st["qual"]:
        rows.append(("✅" if st["tz"].get("q") else "❌") + " ТЗ квалификации")
    n = len(st["reg"])
    rows.append(("✅" if n >= 2 else "❌") + f" Записано пилотов: {n}" + (f" (в сетку войдут {st['size']})" if n > st["size"] and not st["qual"] else ""))
    if reserve_open(st):
        rows.append(f"🪑 Топ-{st['size']} набран: {reserve_text(st)}")
    elif not st["qual"] and is_full(st):
        rows.append(f"🪑 Топ-{st['size']} набран: в запасе {len(st.get('wait', []))}")
    if st.get("pend") and not reserve_open(st):
        rows.append(f"⚠️ Заявок ждут решения: {len(st['pend'])}")
    if st.get("start"):
        left = st["start"] - time.time()
        rows.append(f"📅 Старт: {fmt_start(st['start'])}" + (f" · отметились на месте: {len(st.get('ci', []))} из {len(st['reg'])}"
                                                             if left < 3 * 3600 else ""))
    else:
        rows.append("📅 Время старта не задано — без него не будет напоминаний (⚙️ Настройки → 📅 Дата)")
    if st.get("car"):
        nocar = [x for x in st["reg"] if not car_of(st, x) and not is_bot(x)]
        rows.append(("⚠️" if nocar else "✅") + f" Фото машин: {len(st['reg']) - len(nocar)} из {len(st['reg'])}"
                    + (" — нет у: " + ", ".join(nick(x) for x in nocar[:6]) + (f" и ещё {len(nocar) - 6}" if len(nocar) > 6 else "")
                       + " (кнопка «🚗 напомнить» в меню этапа)" if nocar else ""))
    notok = [x for x in st["reg"] if car_check((pilot(x) or {}).get("spec"))[0] != "ok"]
    if notok:
        rows.append(f"⚠️ Машина не проверена или не по регламенту: {len(notok)} (список — «👥 Участники»)")
    return "Готовность:\n" + "\n".join(rows)


def jvotes(st, m, viewer=None):
    # голоса судей до окончательного решения — только организаторам; судье этой пары — после его собственного голоса
    t = try_open(m) if m and not m["done"] else None
    pr = m.get("protest") if m and m["done"] else None
    if t:
        kind, votes, name, why = "pair", t["votes"], (lambda v: choice_name(m, v)), t.get("why", {})
    elif pr and pr.get("res") is None:
        kind, votes, name, why = "protest", pr["votes"], (lambda v: PR_VOTES.get(v, v)), {}
    else:
        return None
    js = eligible(st, m)
    hidden = viewer in js and str(viewer) not in votes
    return {"kind": kind, "hidden": hidden, "n": len(votes), "need": 1 if st["jn"] == 1 else min(2, max(1, len(js))),
            "votes": [] if hidden else [[nick(int(j)), name(v), REASONS.get(why.get(j), "")] for j, v in votes.items()],
            "wait": [nick(j) for j in js if str(j) not in votes]}


def jvotes_line(jv):
    if not jv:
        return ""
    if jv["hidden"]:
        return f"🗳 голосов {jv['n']} — увидишь их после своего голоса"
    return ("🗳 " + " · ".join(f"{j} — {v}" + (f" ({w})" if w else "") for j, v, w in jv["votes"])) if jv["votes"] else ""


def live_panel(uid, st):
    # организатору: где сейчас застрял этап
    open_m = [m for m in st["matches"] if m["open"] and not m["done"]]
    done = sum(1 for m in st["matches"] if m["done"] and not m["bye"])
    total = sum(1 for m in st["matches"] if not m["bye"])
    lines, rows, plines = [], [], []
    for m in open_m[:20]:
        kind, status = pair_status(st, m)
        jl = jvotes_line(jvotes(st, m, uid)) if kind == "judge" else ""
        lines.append(f"• {m['name']}: {nick(m['pa'])} vs {nick(m['pb'])}\n  {status}" + (f"\n  {jl}" if jl else ""))
        rows.append([b(f"🔔 {m['name']}", f"nd:{st['id']}:{m['id']}"),
                     b("🛠 Итог вручную", f"sa:{st['id']}:man")])
    for m in [x for x in st["matches"] if x["done"] and x.get("protest") and x["protest"].get("res") is None][:10]:
        jv = jvotes(st, m, uid)
        jl = jvotes_line(jv)
        plines.append(f"• {m['name']}: {nick(m['pa'])} vs {nick(m['pb'])} · протест {nick(m['protest']['by'])}\n"
                      f"  голосов {jv['n']}/{jv['need']}" + (f" · ждём: {', '.join(jv['wait'])}" if jv["wait"] else "")
                      + (f"\n  {jl}" if jl else ""))
    head = f"📡 {sname(st)} · сейчас\nРешено пар: {done} из {total}\n\n"
    txt = head + ("\n".join(lines) if lines else "Открытых пар нет.") + \
        (("\n\n📣 Протесты на рассмотрении:\n" + "\n".join(plines)) if plines else "") + \
        ("\n\n🔔 — напомнить: пилотам, если ждём видео; судьям, если пара у них (пришлю им её ещё раз)." if lines else "") + \
        ("\n🗳 — голоса судей до решения: их видят только организаторы." if "🗳" in "".join(lines + plines) else "")
    send(uid, txt[:4000], kb(rows[:20] + [[b("🔄 Обновить", f"sa:{st['id']}:live"), b("⬅️ К этапу", f"sm:{st['id']}")]]))


def nudge(uid, st, m):
    kind, _ = pair_status(st, m)
    if kind == "judge":
        t = try_open(m)
        miss = [j for j in eligible(st, m) if str(j) not in t["votes"]]
        for j in miss:
            send(j, f"🔔 {sname(st)} · {m['name']}: организатор просит решить пару.")
            send_pair(st, m, t, j)
        return f"Напомнил судьям: {len(miss)}"
    for x in (m["pa"], m["pb"]):
        send(x, f"🔔 Организатор напоминает: {sname(st)} · {m['name']} — ждём ваши 2 видео.",
             kb([[b("⚔️ Моя пара", "m:pair")]]))
    return "Напомнил обоим пилотам"


def send_tz(uid, st, kind):
    tz = st["tz"].get(kind)
    what = "квалификации" if kind == "q" else "парных заездов"
    if not tz:
        send(uid, f"ТЗ {what} для «{sname(st)}» пока нет.")
        return
    head = f"📋 ТЗ {what} · {st['title']}{trk_line(st)}\n\n"
    if tz.get("video"):
        api("sendVideo", {"chat_id": uid, "video": tz["video"], "caption": (head + tz.get("text", ""))[:1024]})
        if len(head + tz.get("text", "")) > 1024:
            send(uid, tz.get("text", ""))
    else:
        send(uid, head + tz.get("text", ""))


def notify_open(st, m):
    if m["id"] == st.get("final") and not st.get("test") and not st.get("duel"):
        post_channel(f"🔥 Финал · {sname(st)}: {nick(m['pa'])} vs {nick(m['pb'])}", links())
    for me, opp in ((m["pa"], m["pb"]), (m["pb"], m["pa"])):
        send(me, f"⚔️ {st['title']} · {m['name']}{trk_line(st)}\nТвоя пара: {nick(me)} vs {nick(opp)}\nСвязь с соперником: {contact(opp)}\n\n"
                 "Катайте по ТЗ и пришлите боту 2 видео: одно, где ведёт один пилот, и второе, где ведёт другой. "
                 "Сдать может любой из вас — второй раз сдавать не нужно."
                 + ((f"\n\n⏳ На заезд {st['dl']} мин"
                     + (f" — отсчёт со старта этапа: {fmt_start(dl_from(st, m))}." if dl_from(st, m) > time.time() else "."))
                    if st.get("dl") else "")
                 + ("" if st.get("duel") else
                    f"\n\n🔁 Перезаезд назначают только судьи (OMT). Ошибся соперник — не переезжайте: кто даёт сопернику неофициальный "
                    f"перезаезд, дисквалифицируется с этапа (п. {RERUN_RULE} регламента)."),
             kb([[b("📋 ТЗ парных заездов", f"tz:{st['id']}:b"), b("⚔️ Моя пара", "m:pair")],
                 [dm_button(opp), None if st.get("duel") else rule_btn(RERUN_RULE, "📖 Правило о перезаездах")]]))


# ---------- Квалификация по видео ----------
def qual_submit(uid, st, file_id, score):
    run = {"f": file_id, "score": score, "st": "wait", "t": int(time.time()), "jm": {}}
    st["qruns"][str(uid)] = run
    judges = qual_judges(st, uid)
    if not judges:
        orgs_dm(f"⚠️ {sname(st)}: {nick(uid)} сдал квалификацию, а судей нет. Назначь судей в меню этапа.")
    for j in judges:
        send_qual(st, uid, run, j)
    send(uid, f"✅ Квалификация отправлена судьям: {score:g} очков. Бот напишет, когда её проверят.")


def qual_close_msgs(st, uid, text):
    run = st["qruns"][str(uid)]
    for j, mid in run.get("jm", {}).items():
        edit(int(j), mid, text)


def qual_post(st, text):
    if not st.get("test"):
        post_channel(f"⏱ {sname(st)} · квалификация\n{text}", kind="judge")


def qual_judge(cq, sid, uid, act):
    j = cq["from"]["id"]
    st = S["stages"].get(sid)
    run = st["qruns"].get(str(uid)) if st else None
    if not st or j not in st["judges"] or j == uid:
        return answer(cq, "Ты не судья этого этапа.", True)
    if j not in qual_judges(st, uid):
        return answer(cq, f"Квалификацию {nick(uid)} проверяет соло {nick(qual_judges(st, uid)[0])}.", True)
    if not run or run["st"] != "wait" or st["state"] != "qual":
        return answer(cq, "Эта квалификация уже проверена.", True)
    if act == "ok":
        run.update(st="ok", judge=j)
        qual_close_msgs(st, uid, f"✅ Квалификация {nick(uid)}: {run['score']:g} — засчитал {nick(j)}")
        qual_post(st, f"✅ {nick(uid)}: {run['score']:g} — засчитано ({nick(j)})")
        send(uid, f"✅ Квалификация засчитана: {run['score']:g} очков.")
    elif act == "no":
        run.update(st="no", judge=j)
        qual_close_msgs(st, uid, f"❌ Квалификация {nick(uid)} отклонена ({nick(j)})")
        qual_post(st, f"❌ {nick(uid)}: заезд не по ТЗ ({nick(j)}) — можно прислать новый")
        send(uid, "❌ Судья отклонил квалификацию: заезд не по ТЗ. Можешь прислать новое видео, пока квалификация открыта.")
    elif act == "fix":
        user(j)["aw"] = f"qfix:{sid}:{uid}"
        send(j, f"Напиши правильный счёт для {nick(uid)} (число):")
    elif act == "crit":
        c = cls_of(st)
        user(j)["aw"] = f"qcrit:{sid}:{uid}"
        send(j, f"📐 Оценки {nick(uid)} по регламенту ({c[0]}) — три числа через пробел:\n"
                f"траектория (из {c[1]}), угол (из {c[2]}), стиль (из {c[3]}).\nНапример: {c[1] - 6} {c[2] - 4} {c[3] - 5}")
    answer(cq)


# ---------- Парные заезды: сдача видео и судейство ----------
def side_name(m, s):
    return nick(m["pa"] if s == "a" else m["pb"])


def try_open(m):
    t = m["tries"][-1] if m["tries"] else None
    return t if t and t["res"] is None else None


def upload_video(uid, st, m, file_id, vu=None):
    if try_open(m):
        send(uid, "Этот заезд уже у судей — ждём решения. Второй раз сдавать не нужно.")
        return
    up = user(uid).get("up")
    if not up or up.get("mid") != m["id"] or up.get("sid") != st["id"]:
        up = user(uid)["up"] = {"sid": st["id"], "mid": m["id"], "v": []}
    if len(up["v"]) >= 2:
        send(uid, "Два видео уже есть. Отправь их судьям или начни заново.", up_kb(up))
        return
    if any(v.get("u") == (vu or file_id) for v in up["v"]):
        send(uid, "Это то же самое видео. Пришли второй заезд — где ведёт другой пилот.")
        return
    up["v"].append({"f": file_id, "lead": None, "u": vu or file_id})
    if len(up["v"]) == 1:
        cars = send_cars(uid, st, m)
        send(uid, "🎥 Видео 1 получено. Кто в нём ведёт?" + (" Сверься с машинами выше." if cars else ""),
             kb([[b(f"Ведёт {side_name(m, 'a')}{car_label(st, m['pa'])}", "up:lead:a")],
                 [b(f"Ведёт {side_name(m, 'b')}{car_label(st, m['pb'])}", "up:lead:b")]]))
    elif up["v"][0]["lead"]:
        up["v"][1]["lead"] = "b" if up["v"][0]["lead"] == "a" else "a"
        send(uid, up_text(m, up, st), up_kb(up))


def up_text(m, up, st=None):
    return ("Готово к отправке:\n" + "\n".join(f"Видео {i + 1} — ведёт {side_name(m, v['lead'])}"
                                                + car_label(st, m["pa"] if v["lead"] == "a" else m["pb"]) for i, v in enumerate(up["v"]))
            + "\n\nОтправить судьям?")


def up_kb(up):
    return kb([[b("✅ Отправить судьям", "up:send"), b("🔁 Заново", "up:redo")]])


def upload_cb(cq, act, arg):
    uid = cq["from"]["id"]
    up = user(uid).get("up")
    st = stg(up["sid"]) if up else None
    m = mget(st, up["mid"]) if st else None
    if not m or m["done"] or st["state"] != "run":
        user(uid).pop("up", None)
        return answer(cq, "Эта пара уже не ждёт видео.", True)
    if act == "lead":
        up["v"][0]["lead"] = arg
        if len(up["v"]) == 2:
            up["v"][1]["lead"] = "b" if arg == "a" else "a"
            send(uid, up_text(m, up, st), up_kb(up))
        else:
            other = "b" if arg == "a" else "a"
            send(uid, f"Принято. Теперь пришли второе видео — где ведёт {side_name(m, other)}"
                      f"{car_label(st, m['pa'] if other == 'a' else m['pb'])}.")
        return answer(cq)
    if act == "redo":
        user(uid).pop("up", None)
        send(uid, "Начнём заново: пришли первое видео.")
        return answer(cq)
    if act == "send":
        if try_open(m):
            user(uid).pop("up", None)
            return answer(cq, "Соперник уже сдал этот заезд — он у судей.", True)
        if len(up["v"]) < 2 or not all(v["lead"] for v in up["v"]):
            return answer(cq, "Нужно два видео и отметка, кто где ведёт.", True)
        if any(used_video(v.get("u")) for v in up["v"]):
            user(uid).pop("up", None)
            return answer(cq, "Одно из видео уже сдавали в чемпионате — нужен новый заезд.", True)
        if not st.get("test"):
            mark_videos(*(v.get("u") for v in up["v"]))
        vids = {v["lead"]: v["f"] for v in up["v"]}
        t = {"by": uid, "v": [vids["a"], vids["b"]], "votes": {}, "res": None, "t": int(time.time()), "jm": {}, "rem": 0}
        user(uid).pop("as", None)
        m["tries"].append(t)
        user(uid).pop("up", None)
        to_judges(st, m, t)
        for opp in [x for x in (m["pa"], m["pb"]) if x != uid]:
            send(opp, f"🎥 {nick(uid)} сдал ваш заезд ({m['name']}) — он у судей.")
        send(uid, "✅ Заезд у судей. Пока никто не проголосовал, его можно отозвать.",
             kb([[b("↩️ Отозвать", f"wd:{st['id']}:{m['id']}:{len(m['tries']) - 1}")]]))
        return answer(cq, "Отправлено")


def solo_of(st, uids):
    # исключение: судья этапа едет на нём пилотом — его заезды судит соло организатор-судья, который это разрешил
    for x in uids:
        o = (st.get("solo") or {}).get(str(x))
        if o and o in st.get("judges", []) and o not in uids and is_org(o):
            return o
    return None


def eligible(st, m):
    o = solo_of(st, (m["pa"], m["pb"]))
    return [o] if o else [j for j in st["judges"] if j not in (m["pa"], m["pb"])]


def qual_judges(st, uid):
    o = solo_of(st, (uid,))
    return [o] if o else [j for j in st["judges"] if j != uid]


def to_judges(st, m, t):
    ti = len(m["tries"]) - 1
    js = eligible(st, m)
    if not js:
        orgs_dm(f"⚠️ {sname(st)} · {m['name']}: заезд сдан, а судей нет (или они сами в этой паре). "
                "Назначь судей или поставь результат вручную.")
    for j in js:
        send_pair(st, m, t, j)


def send_pair(st, m, t, j):
    ti = m["tries"].index(t)
    cars = send_cars(j, st, m)
    api("sendMediaGroup", {"chat_id": j, "media": [
        {"type": "video", "media": t["v"][0], "caption": f"Заезд 1 — ведёт {side_name(m, 'a')}{car_label(st, m['pa'])}"},
        {"type": "video", "media": t["v"][1], "caption": f"Заезд 2 — ведёт {side_name(m, 'b')}{car_label(st, m['pb'])}"}]})
    t["jm"][str(j)] = send(j, vote_text(st, m, ti) + (f"\n\nТвой голос: {choice_name(m, t['votes'][str(j)])} ✔"
                                                       if str(j) in t["votes"] else
                                                       "\n\n🚗 Сверь машины в видео с фото выше. Если подписи перепутаны — «🚫 Не принять заезд»."
                                                       if cars else ""),
                           None if str(j) in t["votes"] else vote_kb(st, m, ti))


def send_qual(st, uid, run, j):
    api("sendVideo", {"chat_id": j, "video": run["f"],
                      "caption": f"⏱ Квалификация · {st['title']}{trk_line(st)}\nПилот: {nick(uid)}\nЗаявлено очков: {run['score']:g}"})
    run["jm"][str(j)] = send(j, f"Квалификация {nick(uid)}: {run['score']:g} очков. Проверь видео по ТЗ.",
                             kb([[b("✅ Засчитать", f"jq:{st['id']}:{uid}:ok"), b("✏️ Исправить счёт", f"jq:{st['id']}:{uid}:fix")],
                                 [b("📐 По критериям", f"jq:{st['id']}:{uid}:crit"), b("❌ Не по ТЗ", f"jq:{st['id']}:{uid}:no")]]))


def judge_queue(j, sid=None):
    # всё, что сейчас ждёт решения и что этот судья может судить
    out = []
    for st in stage_list(["qual", "run"]):
        if j not in st["judges"] or (sid and st["id"] != sid):
            continue
        if st["state"] == "qual":
            out += [("q", st, int(u), r) for u, r in st["qruns"].items() if r["st"] == "wait" and j in qual_judges(st, int(u))]
        else:
            out += [("b", st, m, try_open(m)) for m in st["matches"]
                    if not m["done"] and try_open(m) and j in eligible(st, m) and str(j) not in try_open(m)["votes"]]
    for d in S.get("duels", {}).values():
        m = d["matches"][0]
        if d["state"] == "run" and j in d["judges"] and (not sid or d["id"] == sid) and not m["done"] and try_open(m) \
                and j in eligible(d, m) and str(j) not in try_open(m)["votes"]:
            out.append(("b", d, m, try_open(m)))
    return out


def judge_stats(all_time=False):
    # по этапам текущего сезона (без тестовых): сколько рассудил, как быстро, сколько раз голос разошёлся с решением
    out = {}
    for st in S["stages"].values():
        if st.get("test") or (not all_time and st.get("season", 1) != cur_season()):
            continue
        for m in st["matches"]:
            for t in m["tries"]:
                for j, v in t["votes"].items():
                    r = out.setdefault(j, {"n": 0, "dif": 0, "rej": 0, "miss": 0, "dt": [], "omt": 0, "pr": 0, "pr_ok": 0})
                    r["n"] += 1
                    r["omt"] += v == "omt"
                    if t["res"] in ("a", "b", "omt") and v != t["res"]:
                        r["dif"] += 1
                    if t.get("vt", {}).get(j):
                        r["dt"].append(t["vt"][j] - t["t"])
                if t.get("rej"):
                    out.setdefault(str(t["rej"]["by"]), {"n": 0, "dif": 0, "rej": 0, "miss": 0, "dt": [], "omt": 0, "pr": 0, "pr_ok": 0})["rej"] += 1
                if t["res"] in ("a", "b", "omt") and not st.get("duel"):
                    for j in eligible(st, m):
                        if str(j) not in t["votes"]:
                            out.setdefault(str(j), {"n": 0, "dif": 0, "rej": 0, "miss": 0, "dt": [], "omt": 0, "pr": 0, "pr_ok": 0})["miss"] += 1
            for pr in ([m["protest"]] if m.get("protest") else []) + m.get("protests", []):
                last = next((t for t in reversed(m["tries"]) if t["res"] in ("a", "b", "reset")), None)
                for j in (last or {}).get("votes", {}):
                    r = out.setdefault(j, {"n": 0, "dif": 0, "rej": 0, "miss": 0, "dt": [], "omt": 0, "pr": 0, "pr_ok": 0})
                    r["pr"] += 1
                    r["pr_ok"] += pr.get("res") in ("omt", "flip")
    return out


def judge_stats_text():
    rows, when = sorted(judge_stats().items(), key=lambda x: -x[1]["n"]), S["season"]["name"]
    if not rows:
        rows, when = sorted(judge_stats(True).items(), key=lambda x: -x[1]["n"]), "все сезоны (в текущем голосов ещё нет)"
    if not rows:
        return "📊 Судьи ещё ничего не судили."
    lines = []
    for j, r in rows:
        avg = f"{round(sum(r['dt']) / len(r['dt']) / 60)} мин" if r["dt"] else "—"
        lines.append(f"• {nick(int(j))}: голосов {r['n']} · в среднем за {avg} · не совпал с решением {r['dif']}"
                     + (f" · OMT {r['omt']} ({round(r['omt'] / r['n'] * 100)}%)" if r["n"] and r["omt"] else "")
                     + (f" · протестов по его парам {r['pr']}, принято {r['pr_ok']}" if r["pr"] else "")
                     + (f" · не принял заездов {r['rej']}" if r["rej"] else "") + (f" · пропустил {r['miss']}" if r["miss"] else ""))
    return (f"📊 Судьи · {when} (тестовые этапы не считаются)\n\n" + "\n".join(lines)
            + "\n\n«Не совпал» — голос отличался от итогового решения пары. «Пропустил» — пару решили без его голоса.")


def judge_resend(j, sid=None, quiet=False):
    q = judge_queue(j, sid)
    if not q:
        if not quiet:
            send(j, "⚖️ Сейчас нет заездов, которые ждут решения судей.")
        return 0
    send(j, f"⚖️ Заездов ждут решения: {len(q)}. Присылаю ещё раз.")
    for kind, st, x, y in q[:15]:
        if kind == "q":
            send_qual(st, x, y, j)
        else:
            send_pair(st, x, y, j)
    return len(q)


def vote_text(st, m, ti):
    o = solo_of(st, (m["pa"], m["pb"]))
    return (f"⚖️ {st['title']} · {m['name']}\n{side_name(m, 'a')} vs {side_name(m, 'b')}"
            + (f" · попытка {ti + 1} (было OMT: {m['omt']})" if m["omt"] else "") + trk_line(st)
            + (f"\n👤 Соло: в паре судья этапа — пару решает один {nick(o)}" if o else "") + "\n\nКто выиграл пару?")


def vote_kb(st, m, ti):
    row = [b(f"🏁 {side_name(m, 'a')}{car_label(st, m['pa'])}", f"jv:{st['id']}:{m['id']}:{ti}:a"),
           b(f"🏁 {side_name(m, 'b')}{car_label(st, m['pb'])}", f"jv:{st['id']}:{m['id']}:{ti}:b")]
    return kb([row, [b("🔁 OMT — перезаезд", f"jv:{st['id']}:{m['id']}:{ti}:omt")] if m["omt"] < OMT_MAX else None,
               [b("🚫 Не принять заезд", f"jx:{st['id']}:{m['id']}:{ti}")]])


def reason_kb(st, m, ti):
    codes = list(REASONS)
    return kb([[b(REASONS[c], f"jw:{st['id']}:{m['id']}:{ti}:{c}") for c in codes[i:i + 2]] for i in range(0, len(codes), 2)])


def judge_reason(cq, sid, mid, ti, code):
    j = cq["from"]["id"]
    st = stg(sid)
    m = mget(st, mid) if st else None
    t = m["tries"][int(ti)] if m and int(ti) < len(m["tries"]) else None
    if not t or str(j) not in t["votes"] or code not in REASONS:
        return answer(cq, "Причину можно указать только к своему голосу.", True)
    t.setdefault("why", {})[str(j)] = code
    edit(j, (cq.get("message") or {}).get("message_id"), f"📝 {m['name']}: причина записана — {REASONS[code]}.")
    ch = S.get("channel")
    if t.get("cmid") and ch and t["res"] in ("a", "b", "omt"):  # дописываем причину в уже опубликованный пост
        rows = runs_rows(st, m)
        edit(ch["id"], t["cmid"], judge_post_text(st, m, t), kb(rows) if rows else None)
    return answer(cq, "Записал")


def runs_rows(st, m):
    # кнопка под постом в «Судейском решении»: бот пришлёт видео этой пары с решением и голосами судей
    if not BOT_USERNAME or not any(t["res"] in ("a", "b", "omt") for t in m["tries"]):
        return None
    return [[url_btn("▶️ Видео заездов", f"https://t.me/{BOT_USERNAME}?start=w_{st['id']}_{m['id']}")]]


def judge_post_text(st, m, t):
    # пост в теме «Судейское решение»: результат, голоса и причины (причины дописываются, когда судьи их выбирают)
    why = t.get("why", {})
    votes = "\n".join(f"• {nick(int(x))}: {choice_name(m, v)}" + (f" — {REASONS[why[x]]}" if why.get(x) in REASONS else "")
                      for x, v in t["votes"].items())
    n = 0  # какой это OMT по счёту в паре
    for x in m["tries"]:
        n += x.get("res") == "omt"
        if x is t:
            break
    res = f"🔁 OMT — перезаезд (было OMT: {n})" if t["res"] == "omt" else f"🏁 Побеждает {choice_name(m, t['res'])}"
    solo = "\n👤 Соло: в паре судья этапа — такие пары решает один организатор-судья" if solo_of(st, (m["pa"], m["pb"])) else ""
    pr = m.get("protest") or {}
    flip = (f"\n\n📣 После протеста решение изменено: побеждает {nick(m['w'])}" if pr.get("res") == "flip"
            and t is next((x for x in reversed(m["tries"]) if x["res"] in ("a", "b")), None) else "")
    return f"⚖️ {sname(st)} · {m['name']}\n{side_name(m, 'a')} vs {side_name(m, 'b')}\n{res}\n{votes}{solo}{flip}"


def choice_name(m, c):
    return "OMT" if c == "omt" else side_name(m, c)


def decide(st, m, t):
    js = eligible(st, m)
    need = 1 if st["jn"] == 1 else min(2, max(1, len(js)))
    votes = [t["votes"].get(str(j)) for j in js if t["votes"].get(str(j))]
    for c in ("a", "b", "omt"):
        if votes.count(c) >= need:
            return c
    if len(votes) >= min(len(js), max(st["jn"], need)) and votes:
        return "omt"  # голоса разошлись — перезаезд
    return None


def judge_vote(cq, sid, mid, ti, c):
    j = cq["from"]["id"]
    st = stg(sid)
    m = mget(st, mid) if st else None
    if not m or j not in st["judges"]:
        return answer(cq, "Ты не судья этого этапа.", True)
    if j in (m["pa"], m["pb"]):
        return answer(cq, "Свою пару судить нельзя.", True)
    if j not in eligible(st, m):
        return answer(cq, f"Эту пару судит соло {nick(eligible(st, m)[0])}.", True)
    t = m["tries"][int(ti)] if int(ti) < len(m["tries"]) else None
    if not t or t["res"] is not None or m["done"]:
        return answer(cq, "По этой паре решение уже есть.", True)
    if str(j) in t["votes"]:
        return answer(cq, "Ты уже проголосовал.", True)
    if c == "omt" and m["omt"] >= OMT_MAX:
        return answer(cq, "Лимит OMT исчерпан — выбери победителя.", True)
    t["votes"][str(j)] = c
    t.setdefault("vt", {})[str(j)] = int(time.time())
    res = decide(st, m, t)
    answer(cq, f"Голос: {choice_name(m, c)}")
    send(j, f"Почему {choice_name(m, c)}? По желанию — причину увидят пилоты и зрители в приложении.",
         reason_kb(st, m, int(ti)))
    if not res:
        edit(j, cq["message"]["message_id"], vote_text(st, m, int(ti)) + f"\n\nТвой голос: {choice_name(m, c)} ✔ Ждём остальных судей.")
        return
    t["res"] = res
    votes_txt = "\n".join(f"• {nick(int(x))}: {choice_name(m, v)}" for x, v in t["votes"].items())
    if not st.get("test") and not st.get("duel"):
        t["cmid"] = post_channel(judge_post_text(st, m, t), runs_rows(st, m), kind="judge")
    for jj, mmid in t["jm"].items():
        edit(int(jj), mmid, vote_text(st, m, int(ti)) + f"\n\nРешение: {choice_name(m, res)}\n{votes_txt}")
    if res == "omt":
        m["omt"] += 1
        restart_deadline(m)
        for p in (m["pa"], m["pb"]):
            send(p, f"🔁 OMT! {m['name']}: судьи назначили перезаезд.\n{votes_txt}\n\nКатайте снова и пришлите новые 2 видео.")
        return
    win, lose = (m["pa"], m["pb"]) if res == "a" else (m["pb"], m["pa"])
    m.update(done=True, w=win, l=lose, dec_t=int(time.time()))
    for p in (win, lose):
        pw = st.get("pw") if p == lose else 0
        send(p, f"{'🏆 Победа' if p == win else '❌ Поражение'} · {sname(st)} · {m['name']}\n"
                f"{nick(win)} побеждает {nick(lose)}\n{votes_txt}"
             + (f"\n\nНе согласен? Протест можно подать в течение {pw} мин." if pw else ""),
             kb([[b("📣 Подать протест", f"pr:{st['id']}:{m['id']}")]]) if pw else None)
    log(None, f"{st['title']} · {m['name']}: {nick(win)} > {nick(lose)}")
    if st.get("duel"):
        duel_done(st, m)
        return check_ach(win)
    if not st.get("test"):
        check_ach(win)
    advance(st)
    notify_next(st)


def reject_cb(cq, sid, mid, ti, code=None):
    # судья не принимает заезд: не та трасса/конфигурация и т. п. — пилоты перекатывают, OMT не тратится
    j = cq["from"]["id"]
    st = stg(sid)
    m = mget(st, mid) if st else None
    if not m or j not in st["judges"]:
        return answer(cq, "Ты не судья этого этапа.", True)
    if j in (m["pa"], m["pb"]):
        return answer(cq, "Свою пару судить нельзя.", True)
    if j not in eligible(st, m):
        return answer(cq, f"Эту пару судит соло {nick(eligible(st, m)[0])}.", True)
    t = m["tries"][int(ti)] if int(ti) < len(m["tries"]) else None
    if not t or t["res"] is not None or m["done"]:
        return answer(cq, "По этому заезду решение уже есть.", True)
    answer(cq)
    if not code:
        return send(j, f"🚫 {m['name']}: почему заезд не принят? Причину увидят пилоты.",
                    kb([[b(REJECT[c][0].upper() + REJECT[c][1:], f"jx:{sid}:{mid}:{ti}:{c}")] for c in REJECT]
                       + [[b("✏️ Своя причина", f"jx:{sid}:{mid}:{ti}:own")]]))
    msg_id = (cq.get("message") or {}).get("message_id")
    if code == "own":
        edit(j, msg_id, f"🚫 {m['name']}: жду причину текстом.")
        user(j)["aw"] = f"rejwhy:{sid}:{mid}:{ti}"
        return send(j, "Напиши причину одним сообщением (например: «нужна Ebisu Minami, а заезд на Ebisu South»):")
    if code not in REJECT:
        return
    edit(j, msg_id, f"🚫 {m['name']}: заезд не принят — {REJECT[code]}.")
    reject_try(st, m, t, j, REJECT[code])


def reject_try(st, m, t, j, why):
    t["res"] = "rej"
    t["rej"] = {"by": j, "why": why[:300]}
    for jj, mmid in t["jm"].items():
        edit(int(jj), mmid, vote_text(st, m, m["tries"].index(t)).replace("\n\nКто выиграл пару?", "")
             + f"\n\n🚫 Заезд не принят ({nick(j)}): {why}. Ждём новые видео.")
    restart_deadline(m)
    if not st.get("test") and not st.get("duel"):
        post_channel(f"🚫 {sname(st)} · {m['name']}\n{side_name(m, 'a')} vs {side_name(m, 'b')}\nЗаезд не принят ({nick(j)}): {why}. "
                     "Пилоты перекатывают, OMT не тратится.", kind="judge")
    has_tz = bool(st.get("tz", {}).get("b"))
    for x in (m["pa"], m["pb"]):
        send(x, f"🚫 {sname(st)} · {m['name']}: судья не принял заезд — {why}.\n\n"
                "Перекатайте по ТЗ и пришлите 2 новых видео. Это не OMT — попытки не сгорают.",
             kb([[b("📋 ТЗ парных заездов", f"tz:{st['id']}:b")]]) if has_tz else None)
    log(j, f"{st['title']} · {m['name']}: заезд не принят — {why}")


def withdraw(cq, sid, mid, ti):
    uid = cq["from"]["id"]
    st = stg(sid)
    m = mget(st, mid) if st else None
    t = m["tries"][int(ti)] if m and int(ti) < len(m["tries"]) else None
    if not t or t["by"] != uid or t["res"] is not None or m["done"]:
        return answer(cq, "Отозвать уже нельзя.", True)
    if t["votes"]:
        return answer(cq, "Судьи уже голосуют — отозвать нельзя.", True)
    m["tries"].pop(int(ti))
    for jj, mmid in t["jm"].items():
        edit(int(jj), mmid, f"↩️ {m['name']}: пилот отозвал видео, ждите новые.")
    send(uid, "Отозвано. Пришли видео заново.")
    answer(cq)


# ---------- Дедлайн на пару ----------
def dl_from(st, m):
    # время на заезд идёт с момента, когда пара открылась, но не раньше старта этапа:
    # сетку можно построить заранее — отсчёт всё равно начнётся со старта
    return max(m["open"] or 0, st.get("start") or 0)


def dl_until(st, m):
    return dl_from(st, m) + (st["dl"] + m.get("ext", 0)) * 60


def msk_hm(ts):
    g = time.gmtime(ts + MSK)
    return f"{g.tm_hour:02d}:{g.tm_min:02d}"


def dl_changed(st):
    # время на заезд поменяли посреди этапа: у открытых пар новый срок, пилотам, которые ещё катают, — сообщение
    now, n = time.time(), 0
    for m in st["matches"]:
        if not m["open"] or m["done"] or m["pa"] is None or m["pb"] is None:
            continue
        m.pop("dlw", None)
        if st.get("dl") and now - dl_from(st, m) > (st["dl"] + m.get("ext", 0)) * 60 / 2:
            m["dlh"] = int(now)  # о новом сроке пилоты узнают из сообщения ниже — второе «осталось» не нужно
        else:
            m.pop("dlh", None)
        if try_open(m):
            continue  # заезд уже у судей
        n += 1
        total = (st.get("dl") or 0) + m.get("ext", 0)
        if not st.get("dl"):
            txt = "время на заезд больше не ограничено."
        elif dl_from(st, m) > now:
            txt = f"время на заезд теперь {total} мин, отсчёт со старта: {msk_hm(dl_from(st, m))} МСК."
        elif dl_until(st, m) > now:
            txt = f"время на заезд теперь {total} мин — успейте до {msk_hm(dl_until(st, m))} МСК."
        else:
            txt = f"время на заезд теперь {total} мин — срок уже прошёл, пришлите видео как можно скорее."
        for x in (m["pa"], m["pb"]):
            send(x, f"⏳ {sname(st)} · {m['name']}: {txt}")
    return n


def live_row(st):
    return [b(f"⏳ На заезд: {st['dl']} мин" if st.get("dl") else "⏳ На заезд: без лимита", f"sa:{st['id']}:dlm"),
            b(f"📣 Протест: {st['pw']} мин" if st.get("pw") else "📣 Протесты: нет", f"sa:{st['id']}:pwm")]


def live_settings(uid, st):
    # посреди этапа меняем только то, что не ломает сетку
    send(uid, f"⚙️ {sname(st)} · этап идёт\nСетку и формат посреди этапа не меняем. Можно поменять время на заезд "
              "(сразу и для пар, которые сейчас катают) и окно для протеста после решения судей.",
         kb([live_row(st), [b("⬅️ К этапу", f"sm:{st['id']}")]]))


def restart_deadline(m):
    m["open"] = int(time.time())
    m["ext"] = 0
    m.pop("dlh", None)
    m.pop("dlw", None)


def deadlines(now):
    changed = False
    for st in stage_list(["run"]):
        if not st.get("dl"):
            continue
        for m in st["matches"]:
            if not m["open"] or m["done"] or try_open(m):
                continue
            base, limit = dl_from(st, m), (st["dl"] + m.get("ext", 0)) * 60
            # отметки — время отправки: что ушло раньше начала отсчёта (сетку строили до старта), не считается
            if m.get("dlh", 0) < base and now - base > limit / 2:
                m["dlh"] = int(now)
                changed = True
                left = max(1, int((base + limit - now) // 60))
                for x in (m["pa"], m["pb"]):
                    send(x, f"⏳ {sname(st)} · {m['name']}: на заезд осталось ~{left} мин. Пришлите 2 видео боту.")
            if m.get("dlw", 0) < base and now - base > limit:
                m["dlw"] = int(now)
                changed = True
                orgs_dm(f"⌛ {sname(st)} · {m['name']}: {nick(m['pa'])} vs {nick(m['pb'])} — время на заезд вышло, видео нет.",
                        kb([[b(f"Тех. победа {nick(m['pa'])}", f"mr:{st['id']}:{m['id']}:a"),
                             b(f"Тех. победа {nick(m['pb'])}", f"mr:{st['id']}:{m['id']}:b")],
                            [b("➕ Продлить на 30 мин", f"mx:{st['id']}:{m['id']}")]]))
    return changed


# ---------- Протесты: решают те же судьи, все голоса равны ----------
PR_VOTES = {"keep": "оставить", "flip": "поменять", "omt": "OMT"}


def protest_start(cq, sid, mid):
    uid = cq["from"]["id"]
    st = S["stages"].get(sid)
    m = mget(st, mid) if st else None
    if not m or not m["done"] or m["l"] != uid:
        return answer(cq, "Протест может подать только проигравший в этой паре.", True)
    if m.get("manual"):
        return answer(cq, "Результат поставил организатор (техническое решение) — протест по нему не подаётся.", True)
    if m.get("protest") and m["protest"].get("res"):
        return answer(cq, "Протест по этой паре уже рассмотрен — решение окончательное.", True)
    if not st.get("pw") or time.time() - m.get("dec_t", 0) > st["pw"] * 60:
        return answer(cq, "Время на протест вышло.", True)
    if m.get("protest"):
        return answer(cq, "Протест по этой паре уже подан.", True)
    user(uid)["aw"] = f"protest:{sid}:{mid}"
    answer(cq)
    send(uid, "Опиши коротко, с чем не согласен — судьи пересмотрят пару:")


def protest_submit(uid, st, m, why):
    if not m["done"] or m["l"] != uid or m.get("protest"):
        return send(uid, "Протест по этой паре уже нельзя подать.")
    pr = m["protest"] = {"by": uid, "why": why[:500], "t": int(time.time()), "votes": {}, "res": None, "jm": {}}
    js = eligible(st, m)
    if not js:
        orgs_dm(f"📣 Протест {nick(uid)} · {sname(st)} · {m['name']}: «{pr['why']}». Судей нет — реши вручную.")
    cas = touched_by(st, m)
    warn = ("\n\n⚠️ Дальше по сетке уже открыты пары: " + "; ".join(f"{x['name']} ({nick(x['pa'])} vs {nick(x['pb'])})" for x in cas[:5])
            + (f" и ещё {len(cas) - 5}" if len(cas) > 5 else "") + ". Если поменять решение или назначить OMT, они начнутся заново.") if cas else ""
    for j in js:
        pr["jm"][str(j)] = send(j, f"📣 Протест · {sname(st)} · {m['name']}\n{nick(uid)}: «{pr['why']}»\n"
                                   f"Решение было: победил {nick(m['w'])}. Видео: /start w_{st['id']}_{m['id']}{warn}",
                                protest_kb(st, m))
    send(uid, "📣 Протест отправлен судьям. Бот напишет решение.")
    send(m["w"], f"📣 {nick(uid)} подал протест по паре {m['name']}. Судьи пересмотрят её.")


def protest_kb(st, m):
    # три исхода: оставить решение, поменять его (победа второму пилоту), перезаезд
    pv = f"pv:{st['id']}:{m['id']}"
    return kb([[b(f"✅ Оставить решение — победа {nick(m['w'])}", f"{pv}:keep")],
               [b(f"🔄 Поменять решение — победа {nick(m['l'])}", f"{pv}:flip")],
               [b("🔁 OMT — перезаезд", f"{pv}:omt")]])


def protest_result(st, m, pr):
    # решает большинство; голоса разошлись: если большинство против прежнего решения — перезаезд, иначе решение остаётся
    js = eligible(st, m)
    need = 1 if st["jn"] == 1 else min(2, max(1, len(js)))
    votes = list(pr["votes"].values())
    for c in ("flip", "omt", "keep"):
        if votes.count(c) >= need:
            return c
    if len(votes) >= len(js):
        return "omt" if votes.count("flip") + votes.count("omt") >= need else "keep"
    return None


def protest_vote(cq, sid, mid, c):
    j = cq["from"]["id"]
    st = S["stages"].get(sid)
    m = mget(st, mid) if st else None
    pr = m.get("protest") if m else None
    if not pr or j not in eligible(st, m):
        return answer(cq, "Ты не судья этой пары.", True)
    if pr["res"] or str(j) in pr["votes"]:
        return answer(cq, "Голос уже учтён или протест решён.", True)
    if c not in PR_VOTES:
        return answer(cq, "Непонятный голос.", True)
    pr["votes"][str(j)] = c
    res = protest_result(st, m, pr)
    answer(cq, f"Голос учтён: {PR_VOTES[c]}")
    if not res:
        return
    pr["res"] = res
    txt = "\n".join(f"• {nick(int(x))}: {PR_VOTES.get(v, v)}" for x, v in pr["votes"].items())
    head = {"keep": "отклонён — решение остаётся", "omt": "принят — перезаезд",
            "flip": f"принят — решение изменено, побеждает {nick(m['l'])}"}[res]
    if not st.get("test"):
        post_channel(f"📣 {sname(st)} · {m['name']}\nПротест {nick(pr.get('by')) if pr.get('by') else ''} {head}\n{txt}",
                     runs_rows(st, m), kind="judge")
    for jj, mmid in pr["jm"].items():
        edit(int(jj), mmid, f"📣 Протест · {m['name']}: {head}\n{txt}")
    if res == "keep":
        for x in (m["pa"], m["pb"]):
            send(x, f"📣 Протест по паре {m['name']} отклонён — решение остаётся.\n{txt}")
        return
    protest_apply(st, m, res, txt)


def protest_apply(st, m, res, txt):
    # протест принят: flip — победа второму пилоту, omt — перезаезд. Пары дальше по сетке, куда ушёл прежний
    # результат, начинаются заново — так же, как при отмене решения организатором
    old_w, old_l = m["w"], m["l"]
    cascade = touched_by(st, m)
    what = f"решение изменено, победа {nick(old_l)}" if res == "flip" else "перезаезд"
    if res == "flip":
        m.update(w=old_l, l=old_w, dec_t=int(time.time()))
        for p in (old_l, old_w):
            send(p, f"📣 Протест принят · {sname(st)} · {m['name']}: судьи изменили решение — побеждает {nick(old_l)}.\n{txt}")
        t = next((x for x in reversed(m["tries"]) if x["res"] in ("a", "b")), None)
        ch = S.get("channel")
        if t and t.get("cmid") and ch:  # в посте с решением судей — строка о том, что решение изменено
            rows = runs_rows(st, m)
            edit(ch["id"], t["cmid"], judge_post_text(st, m, t), kb(rows) if rows else None)
    else:
        if m["tries"] and m["tries"][-1]["res"] in ("a", "b"):
            m["tries"][-1]["res"] = "reset"
        m.update(done=False, w=None, l=None, dec_t=None)
        m["omt"] += 1
        m.setdefault("protests", []).append(m.pop("protest"))  # после перезаезда можно будет подать новый протест
        restart_deadline(m)
        for p in (m["pa"], m["pb"]):
            send(p, f"📣 Протест принят: {m['name']} — OMT, перезаезд. Пришлите новые 2 видео.\n{txt}")
    told = set()
    for x in cascade:
        tx = try_open(x)
        if tx:  # заезд следующей пары висел у судей — гасим кнопки голосования
            for jj, mmid in tx["jm"].items():
                edit(int(jj), mmid, f"↩️ {sname(st)} · {x['name']}: заезд отменён — по протесту изменился результат пары {m['name']}. "
                                    "Голосовать не нужно.")
        for pl in (x["pa"], x["pb"]):
            if pl is not None and pl not in told:
                told.add(pl)
                send(pl, f"⚠️ {sname(st)} · {x['name']}: пара отменена — по протесту изменился результат пары {m['name']}. "
                         "Если ты по-прежнему в сетке, новая пара придёт отдельным сообщением.")
    if cascade:
        orgs_dm(f"📣 {sname(st)} · {m['name']}: протест принят ({what}). Начинаются заново пары, которые уже были открыты: "
                + "; ".join(f"{x['name']} ({nick(x['pa'])} vs {nick(x['pb'])})" for x in cascade[:8])
                + (f" и ещё {len(cascade) - 8}" if len(cascade) > 8 else "") + ". Их пилотам бот уже написал.")
    for d in dependents(st, m["id"]):
        void_match(mget(st, d))
    if st["state"] == "done":
        st.update(state="run", places={}, pts={})
    log(None, f"{st['title']} · {m['name']}: протест принят — {what}" + (f", сброшено следующих пар: {len(cascade)}" if cascade else ""))
    if res == "flip" and not st.get("test"):
        check_ach(old_l)
    advance(st)


# ---------- Новости, очки, сезоны ----------
def post_news(uid, text):
    S["news"].insert(0, {"t": int(time.time()), "text": text[:2000]})
    del S["news"][30:]
    for x in list(S["pilots"]):
        send(int(x), f"📰 {TITLE}\n\n{text[:2000]}", kb([app_row()]))
    post_channel(f"📰 {text[:2000]}", links())
    log(uid, "новость опубликована")


def recompute_points():
    for st in S["stages"].values():
        if st["state"] == "done" and st.get("season", 1) == cur_season():
            st["pts"] = {u: place_points(pl) for u, pl in st["places"].items()}


def points_text():
    prev, rows = 0, []
    for mx, pts in S["points"]:
        rows.append(f"{prev + 1}{'–' + str(mx) if mx > prev + 1 else ''} место — {pts}")
        prev = mx
    return "\n".join(rows)


def mvp_open():
    v = S.get("mvp") or {}
    return v.get("season") == cur_season() and time.time() < v.get("until", 0)


def season_riders():
    # кто ехал в этапах текущего сезона (без тестовых)
    out = []
    for st in S["stages"].values():
        if st["state"] == "done" and not st.get("test") and st.get("season", 1) == cur_season():
            out += [int(u) for u in st["places"] if int(u) not in out and not is_bot(u)]
    return out


def mvp_vote(uid, pid):
    if not mvp_open():
        return {"ok": False, "error": "Голосование за пилота сезона закрыто"}
    x = uid_by_pid(pid)
    if not x or x not in season_riders():
        return {"ok": False, "error": "За этого пилота голосовать нельзя"}
    if x == uid:
        return {"ok": False, "error": "За себя голосовать нельзя"}
    S["mvp"]["votes"][str(uid)] = x
    return {"ok": True}


def season_awards():
    tot = season_points()
    cur = [st for st in S["stages"].values() if st["state"] == "done" and not st.get("test") and st.get("season", 1) == cur_season()]
    out = []
    if tot:
        u, v = max(tot.items(), key=lambda x: x[1])
        if v:
            out.append(["🏆", "Чемпион сезона", nick(int(u)), f"{v} очк."])
    clubs = sorted(((club_points(cid, tot), c["name"]) for cid, c in S["clubs"].items()), reverse=True)
    if clubs and clubs[0][0]:
        out.append(["👥", "Лучший клуб", clubs[0][1], f"{clubs[0][0]} очк."])
    first = {}
    for st in S["stages"].values():
        if st["state"] == "done" and not st.get("test"):
            for u in st["places"]:
                first[u] = min(first.get(u, 10 ** 6), st.get("season", 1))
    champ = max(tot.items(), key=lambda x: x[1])[0] if tot else None
    rook = [(tot.get(u, 0), u) for u, sn in first.items() if sn == cur_season() and tot.get(u, 0) and u != champ]
    if rook and cur_season() > 1:  # в первом сезоне новички все
        v, u = max(rook)
        out.append(["🌱", "Новичок сезона", nick(int(u)), f"{v} очк. в первом сезоне"])
    wins, omtw = {}, {}
    for st in cur:
        for m in st["matches"]:
            if m["done"] and not m["bye"] and m["w"] is not None and m["l"] is not None:
                wins[m["w"]] = wins.get(m["w"], 0) + 1
                if m["omt"]:
                    omtw[m["w"]] = omtw.get(m["w"], 0) + 1
    if wins:
        u, v = max(wins.items(), key=lambda x: x[1])
        out.append(["⚔️", "Больше всего побед в парах", nick(u), f"{v}"])
    if omtw:
        u, v = max(omtw.items(), key=lambda x: x[1])
        out.append(["🔁", "Король OMT", nick(u), f"побед после OMT: {v}"])
    el = [(elo(int(u)), int(u)) for u in S.get("elo", {}) if not is_bot(u)]
    if el and max(el)[0] > 1000:
        v, u = max(el)
        out.append(["🎯", "Лучший дуэлянт", nick(u), f"рейтинг {v}"])
    votes = (S.get("mvp") or {}).get("votes", {}) if (S.get("mvp") or {}).get("season") == cur_season() else {}
    if votes:
        cnt = {}
        for x in votes.values():
            cnt[x] = cnt.get(x, 0) + 1
        u, v = max(cnt.items(), key=lambda x: x[1])
        out.append(["⭐", "Пилот сезона по голосу зрителей", nick(u), f"голосов: {v}"])
    return out


def awards_text(aw):
    return "\n".join(f"{a[0]} {a[1]}: {a[2]} — {a[3]}" for a in aw) or "Наград пока нет — в сезоне не было завершённых этапов."


def finish_season(uid):
    tot = season_points()
    top = sorted(((nick(int(u)), (club_of(int(u)) or {}).get("name", ""), p) for u, p in tot.items()), key=lambda x: -x[2])[:10]
    clubs = sorted(((c["name"], club_points(cid, tot)) for cid, c in S["clubs"].items()), key=lambda x: -x[1])[:5]
    aw = season_awards()
    S["seasons"].append({"n": cur_season(), "name": S["season"]["name"], "pilots": [list(x) for x in top],
                         "clubs": [list(x) for x in clubs], "end": int(time.time()), "awards": aw})
    post_channel(f"🏆 Награды · {S['season']['name']}\n\n" + awards_text(aw), links())
    n = cur_season() + 1
    S["season"] = {"n": n, "name": f"Сезон {n}"}
    log(uid, f"завершён сезон, начался «Сезон {n}»")
    champ = f"\n🏆 Чемпион: {top[0][0]} — {top[0][2]} очк." if top else ""
    club = f"\n👥 Лучший клуб: {clubs[0][0]} — {clubs[0][1]} очк." if clubs and clubs[0][1] else ""
    for x in list(S["pilots"]):
        send(int(x), f"🏁 {S['seasons'][-1]['name']} завершён!{champ}{club}\n\n🏅 Награды сезона:\n{awards_text(S['seasons'][-1]['awards'])}"
                     f"\n\nНачинается {S['season']['name']} — очки с нуля.")


# ---------- Следующая пара, дисквалификация, отстранение ----------
def notify_next(st):
    queue = [m for m in st["matches"] if m["open"] and not m["done"] and not m["tries"]]
    if len(queue) > 1 and not queue[1].get("nx"):
        m = queue[1]
        m["nx"] = 1
        for x in (m["pa"], m["pb"]):
            send(x, f"🔜 {sname(st)}: ваша пара следующая — {m['name']}, {nick(m['pa'])} vs {nick(m['pb'])}. Готовьтесь!")


def disqualify(st, uid, why, who=None):
    st.setdefault("dsq", {})[str(uid)] = why[:200]
    log(who, f"{st['title']}: дисквалифицирован {nick(uid)} — {why}")
    send(uid, f"⛔ Ты дисквалифицирован с этапа {sname(st)}. Причина: {why}")
    if uid in st.get("pend", []):
        st["pend"].remove(uid)
    if uid in st.get("wait", []):
        st["wait"].remove(uid)
    if st["state"] in ("reg", "qual"):
        if uid in st["reg"]:
            st["reg"].remove(uid)
            vacancy(st, uid, who)
        st["qruns"].pop(str(uid), None)
        return
    if st["state"] == "run":
        m = next((m for m in st["matches"] if m["open"] and not m["done"] and uid in (m["pa"], m["pb"])), None)
        if m:
            set_result(st, m, "b" if m["pa"] == uid else "a", who)
    if st["state"] == "done" and str(uid) in st["pts"]:
        st["pts"][str(uid)] = 0


def find_pilot_uid(text):
    t = (text or "").strip()
    uid = user_by_un(t) if t.startswith("@") else None
    if uid and pilot(uid):
        return uid
    return next((int(k) for k, p in S["pilots"].items() if p["nick"].lower() == t.lstrip("@").lower() and not p.get("bot")), None)


def ban(uid, why, who=None):
    S["banned"][str(uid)] = why[:200]
    log(who, f"отстранён {nick(uid)} — {why}")
    send(uid, f"⛔ Ты отстранён от {TITLE}. Причина: {why}")
    for st in stage_list(["reg", "qual", "run"]):
        if uid in st["reg"] or uid in st.get("pend", []) or uid in st.get("seeds", []):
            disqualify(st, uid, why, who)


# ---------- Статистика судей, выгрузка, зрительский приз ----------
def stage_csv(st):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow([st["title"] + (" (тест)" if st.get("test") else ""), st.get("date", ""), st.get("track", "")])
    w.writerow([])
    w.writerow(["Место", "Пилот", "Номер", "Клуб", "Очки", "Отметка"])
    for u, place in sorted(st.get("places", {}).items(), key=lambda x: x[1]):
        p = pilot(int(u)) or {}
        w.writerow([place, nick(int(u)), p.get("num", ""), (club_of(int(u)) or {}).get("name", "соло"), st["pts"].get(u, 0),
                    "DSQ: " + st["dsq"][u] if u in st.get("dsq", {}) else ""])
    w.writerow([])
    w.writerow(["Пара", "Раунд", "Пилот A", "Пилот B", "Победитель", "OMT", "Голоса судей"])
    for m in st["matches"]:
        if m["bye"]:
            continue
        votes = " | ".join(", ".join(f"{nick(int(j))}: {choice_name(m, v)}" for j, v in t["votes"].items())
                           for t in m["tries"] if t["res"])
        w.writerow([m["id"], m["name"], nick(m["pa"]) if m["pa"] else "", nick(m["pb"]) if m["pb"] else "",
                    nick(m["w"]) if m["w"] else "", m["omt"], votes + (" (вручную)" if m.get("manual") else "")])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def send_file(chat, name, data, caption=""):
    try:
        requests.post(f"{API}/sendDocument", data={"chat_id": chat, "caption": caption}, files={"document": (name, data)}, timeout=30)
    except Exception as e:
        print("Ошибка отправки файла:", e)


_card_t = {}


def card_prepare(req):
    u = webapp_user(req.get("init"))
    if not u:
        return None, "Открой приложение в Телеграме"
    uid = u["id"]
    if time.time() - _card_t.get(uid, 0) < 20:
        return None, "Подожди немного — картинку можно присылать раз в 20 секунд"
    if req.get("kind") == "pilot":  # карточка пилота
        pu = uid_by_pid(req.get("pid"))
        if not pu:
            return None, "Пилота нет"
        cap = f"🏎 {nick(pu)} · карточка пилота\n{TITLE}"
    else:
        st = S["stages"].get(str(req.get("sid")))
        if not st or st["state"] != "done":
            return None, "Этап ещё не завершён"
        cap = f"🏁 Итоги · {sname(st)}\n{TITLE}"
    cap += f"\n@{BOT_USERNAME}" if BOT_USERNAME else ""
    raw = str(req.get("img") or "")
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception:
        return None, "Картинка не прочиталась"
    if not data.startswith(b"\xff\xd8") or len(data) > 5_000_000:
        return None, "Картинка не подходит"
    _card_t[uid] = time.time()
    if req.get("to") == "channel":
        if not is_org(uid) or not S.get("channel"):
            return None, "Публиковать в канал может организатор, и канал должен быть подключён"
        return (S["channel"]["id"], data, cap), None
    return (uid, data, cap), None


def upload_photo(chat, data, caption=""):
    # отправляет фото и возвращает file_id — так картинка хранится в Телеграме, а не на сервере
    try:
        r = requests.post(f"{API}/sendPhoto", data={"chat_id": chat, "caption": caption[:1024]},
                          files={"photo": ("krc.jpg", data, "image/jpeg")}, timeout=60).json()
        if r.get("ok") and isinstance(r.get("result"), dict) and r["result"].get("photo"):
            return r["result"]["photo"][-1]["file_id"]
        print(f"Телеграм отказал (sendPhoto): {r.get('description')}")
    except Exception as e:
        print("Ошибка отправки фото:", e)
    return None


def send_photo(chat, data, caption="", thread=None):
    try:
        r = requests.post(f"{API}/sendPhoto", data=dict({"chat_id": chat, "caption": caption[:1024]},
                                                       **({"message_thread_id": thread} if thread and thread != 1 else {})),
                          files={"photo": ("krc.jpg", data, "image/jpeg")}, timeout=60).json()
        if not r.get("ok"):
            print(f"Телеграм отказал (sendPhoto): {r.get('description')}")
        return bool(r.get("ok"))
    except Exception as e:
        print("Ошибка отправки фото:", e)
        return False


def fan_open(st):
    return st["state"] == "done" and not st.get("test") and time.time() - st.get("done_t", 0) < FAN_HOURS * 3600


def fan_best(st):
    cnt = {}
    for mid in st.get("fans", {}).values():
        cnt[mid] = cnt.get(mid, 0) + 1
    return max(cnt, key=lambda k: (cnt[k], -[m["id"] for m in st["matches"]].index(k))) if cnt else None


def fan_vote(uid, sid, mid):
    st = S["stages"].get(str(sid))
    if not st or not fan_open(st):
        return {"ok": False, "error": "Голосование за пару этапа закрыто"}
    m = mget(st, mid)
    if not m or m["bye"] or not m["done"] or m["pa"] is None or m["pb"] is None:
        return {"ok": False, "error": "За эту пару голосовать нельзя"}
    st.setdefault("fans", {})[str(uid)] = mid
    return {"ok": True}


# ---------- Ручные правки организатора ----------
def can_reset(st, m):
    deps = [x for x in st["matches"] if (x["a"].get("m") == m["id"] or x["b"].get("m") == m["id"])]
    return all(not x["done"] or x["bye"] for x in deps) and all(not x["tries"] for x in deps)


def set_result(st, m, side, who=None):
    if m["done"] or not m["open"] or m["pa"] is None or m["pb"] is None:
        return "Эта пара ещё не началась или уже решена."
    win, lose = (m["pa"], m["pb"]) if side == "a" else (m["pb"], m["pa"])
    m.update(done=True, w=win, l=lose, manual=True, dec_t=int(time.time()))
    log(who, f"{st['title']} · {m['name']}: вручную {nick(win)} > {nick(lose)}")
    if not st.get("test"):
        post_channel(f"🛠 {sname(st)} · {m['name']}\n{nick(win)} vs {nick(lose)}\nТехническая победа {nick(win)} — решение организатора.",
                     kind="judge")
    for p in (win, lose):
        send(p, f"⚖️ Организатор поставил результат · {m['name']}: побеждает {nick(win)}.")
    advance(st)
    return "ok"


def reset_result(st, m, who=None):
    if not m["done"] or m["bye"]:
        return "Сбрасывать нечего."
    if not can_reset(st, m):
        return "Следующая пара уже ехала — сначала сбрось её."
    for x in st["matches"]:  # следующие пары, где были автопроходы из-за этого результата, тоже откатываем
        if (x["a"].get("m") == m["id"] or x["b"].get("m") == m["id"]) and x["done"] and x["bye"]:
            x.update(done=False, w=None, l=None, bye=False, open=0)
    m.update(done=False, w=None, l=None, manual=False)
    if m["tries"] and m["tries"][-1]["res"] in ("a", "b"):
        m["tries"][-1]["res"] = "reset"
    if st["state"] == "done":
        st.update(state="run", places={}, pts={})
    log(who, f"{st['title']} · {m['name']}: результат сброшен")
    advance(st)
    return "ok"


def dependents(st, mid):
    # все пары, куда по цепочке уходит результат этой пары (победитель или проигравший)
    out, todo = [], [mid]
    while todo:
        cur = todo.pop()
        for x in st["matches"]:
            if x["id"] not in out and (x["a"].get("m") == cur or x["b"].get("m") == cur):
                out.append(x["id"])
                todo.append(x["id"])
    return out


def touched_by(st, m):
    # зависимые пары, которые уже ехали, решены или открыты — их придётся сбросить
    return [x for x in (mget(st, d) for d in dependents(st, m["id"])) if not x["bye"] and (x["done"] or x["open"] or x["tries"])]


def void_match(m):
    for t in m["tries"]:
        if t["res"] in (None, "a", "b"):
            t["res"] = "annul"
    pr = m.get("protest")
    if pr and pr.get("res") is None:
        pr["res"] = "annul"
    m.update(done=False, w=None, l=None, bye=False, open=0, manual=False, dec_t=None, omt=0)
    for k in ("ext", "dlh", "dlw", "ovr"):
        m.pop(k, None)


def annul_result(st, m, mode, who=None):
    # mode: "rerun" — отменить решение и назначить перезаезд; "a"/"b" — отдать победу этому пилоту
    if st["state"] not in ("run", "done") or m["bye"] or m["pa"] is None or m["pb"] is None:
        return "Эту пару отменить нельзя."
    t_open = try_open(m)
    if mode not in ("rerun", "a", "b"):
        return "Непонятное действие."
    if not m["done"] and not t_open and (mode == "rerun" or not m["open"]):
        return "По этой паре ещё нет решения и заезд не у судей." if mode == "rerun" else "Эта пара ещё не началась."
    old_w = m["w"]
    new_w = None if mode == "rerun" else (m["pa"] if mode == "a" else m["pb"])
    if m["done"] and new_w is not None and new_w == old_w and m.get("manual"):
        return "Победа и так у этого пилота."
    now = int(time.time())
    voters = {int(j) for t in m["tries"] if t["res"] in (None, "a", "b") for j in t["votes"]}
    if m["done"] and new_w == old_w:
        cascade = []  # победитель тот же — дальше по сетке ничего не меняется
    else:
        cascade = touched_by(st, m)
    told = set()
    for x in cascade:
        for pl in (x["pa"], x["pb"]):
            if pl is not None and pl not in told and x["open"]:
                told.add(pl)
                send(pl, f"⚠️ {sname(st)} · {x['name']}: пара отменена — организатор изменил результат предыдущей пары. "
                         "Если ты по-прежнему в сетке, новая пара придёт отдельным сообщением.")
    if cascade or (m["done"] and new_w != old_w):
        for d in dependents(st, m["id"]):
            void_match(mget(st, d))
    if t_open:  # у судей висел заезд — гасим кнопки голосования у всех судей
        for jj, mmid in t_open["jm"].items():
            edit(int(jj), mmid, f"↩️ {sname(st)} · {m['name']}: этот заезд отменён организатором, голосовать не нужно.")
    for t in m["tries"]:
        if t["res"] in (None, "a", "b"):
            t["res"] = "annul"
    pr = m.get("protest")
    if pr and pr.get("res") is None:
        pr["res"] = "annul"
    m["ovr"] = {"by": who, "t": now, "mode": mode, "was": old_w}
    if mode == "rerun":
        m.update(done=False, w=None, l=None, manual=False, dec_t=None)
        restart_deadline(m)
        for pl in (m["pa"], m["pb"]):
            send(pl, f"⚖️ {sname(st)} · {m['name']}: организатор отменил решение судей — перезаезд. "
                     "Катайте снова и пришлите 2 новых видео.")
        what = "перезаезд"
    else:
        lose = m["pb"] if new_w == m["pa"] else m["pa"]
        m.update(done=True, w=new_w, l=lose, manual=True, dec_t=now)
        for pl in (new_w, lose):
            send(pl, f"⚖️ {sname(st)} · {m['name']}: организатор изменил решение — побеждает {nick(new_w)}.")
        what = f"победа {nick(new_w)}"
    for j in voters - {m["pa"], m["pb"], who}:
        send(j, f"ℹ️ {sname(st)} · {m['name']}: организатор отменил решение судей ({what}).")
    if not st.get("test"):
        post_channel(f"↩️ {sname(st)} · {m['name']}\n{nick(m['pa'])} vs {nick(m['pb'])}\nОрганизатор отменил решение судей: {what}.",
                     kind="judge")
    if st["state"] == "done":
        st.update(state="run", places={}, pts={})
    log(who, f"{st['title']} · {m['name']}: решение отменено — {what}" + (f", сброшено следующих пар: {len(cascade)}" if cascade else ""))
    advance(st)
    return "ok"


def undo_text(st, m):
    pa, pb = nick(m["pa"]), nick(m["pb"])
    t = next((t for t in reversed(m["tries"]) if t["res"] in (None, "a", "b")), None)
    votes = ", ".join(f"{nick(int(j))} — {choice_name(m, v)}" for j, v in (t or {}).get("votes", {}).items())
    if m["done"]:
        now = f"побеждает {nick(m['w'])}" + (" (решение организатора)" if m.get("manual") else f" (судьи: {votes})" if votes else "")
    else:
        now = "заезд у судей" + (f", голоса: {votes}" if votes else ", голосов пока нет")
    cas = touched_by(st, m)
    warn = ("\n\n⚠️ Если победитель поменяется или будет перезаезд, сбросятся и эти пары (они уже открыты или ехали): "
            + "; ".join(f"{x['name']} ({nick(x['pa'])} vs {nick(x['pb'])})" for x in cas[:8])
            + (f" и ещё {len(cas) - 8}" if len(cas) > 8 else "") + ". Их пилоты получат новые пары.") if cas else ""
    fin = "\n\nЭтап уже завершён — он откроется снова, места и очки пересчитаются после новых решений." if st["state"] == "done" else ""
    return (f"↩️ {sname(st)} · {m['name']}\n{pa} vs {pb}\nСейчас: {now}.{warn}{fin}\n\n"
            "Что сделать? Решение организатора важнее решения судей.")


def swap_seeds(st, a, bb, who=None):
    if st["state"] != "run" or any(m["tries"] or (m["done"] and not m["bye"]) for m in st["matches"]):
        return "Менять пилотов можно только до первого заезда."
    seeds = st["seeds"]
    if a not in seeds or bb not in seeds:
        return "Этих пилотов нет в сетке."
    i, k = seeds.index(a), seeds.index(bb)
    seeds[i], seeds[k] = seeds[k], seeds[i]
    build_bracket(st, seeds)
    advance(st)
    log(who, f"{st['title']}: поменял местами {nick(a)} и {nick(bb)}")
    return "ok"


def start_bracket(st, seeds, who=None):
    if len(seeds) < 2:
        return "Для сетки нужно хотя бы 2 пилота."
    st["state"] = "run"
    build_bracket(st, seeds[:st["size"]])
    out = [u for u in st["reg"] if u not in st["seeds"]]
    for u in out:
        send(u, f"{sname(st)}: в сетку топ-{st['size']} ты не прошёл. Спасибо за участие!")
    for u in st.get("pend", []):  # заявки, которые так и не приняли
        send(u, f"📝 {sname(st)}: сетка собрана, твоя заявка не прошла. Спасибо — ждём на следующем этапе!")
    for u in st.get("wait", []):  # запас: место так и не освободилось
        send(u, f"🪑 {sname(st)}: сетка собрана, а место из запаса так и не освободилось. Спасибо — ждём на следующем этапе!")
    st["pend"], st["wait"] = [], []
    log(who, f"{st['title']}: построена сетка на {len(st['seeds'])}")
    if not st.get("test"):
        post_channel(f"🏎 {sname(st)}: сетка готова — {len(st['seeds'])} пилотов. Пары уже едут!", links())
    advance(st)
    return "ok"


# ---------- Публичные данные для приложения ----------
def pub_pilot(uid):
    if uid is None:
        return None
    p = pilot(uid) or {}
    c = club_of(uid)
    return {"id": p.get("pid"), "nick": nick(uid), "club": c["name"] if c else "", "num": p.get("num")}


def fan_badges(uid):
    out = []
    for st in stage_list(["done"]):
        best = fan_best(st) if not fan_open(st) else None
        m = mget(st, best) if best else None
        if m and uid in (m["pa"], m["pb"]):
            out.append(st["title"])
    return out


def public_data():
    tot = season_points()
    stages = []
    for st in stage_list():
        seeds = {u: i + 1 for i, u in enumerate(st.get("seeds", []))}
        matches = []
        for m in st["matches"]:
            tries = [{"res": t["res"], "rej": (t.get("rej") or {}).get("why"), "rby": nick(t["rej"]["by"]) if t.get("rej") else None,
                      "votes": [[nick(int(j)), v, REASONS.get(t.get("why", {}).get(j), "")]
                                for j, v in t["votes"].items()]} for t in m["tries"]
                     if t["res"] is not None]
            pk = st.get("picks", {}).get(m["id"], {})
            matches.append({"id": m["id"], "name": m["name"], "a": pub_pilot(m["pa"]), "b": pub_pilot(m["pb"]),
                            "sa": seeds.get(m["pa"]), "sb": seeds.get(m["pb"]),
                            "w": "a" if m["w"] is not None and m["w"] == m["pa"] else "b" if m["w"] is not None else None,
                            "done": m["done"], "bye": m["bye"], "live": bool(m["open"] and not m["done"]), "dt": m.get("dec_t"),
                            "ovr": {"mode": m["ovr"]["mode"], "by": nick(m["ovr"]["by"]) if m["ovr"].get("by") else "организатор"} if m.get("ovr") else None, "day": day_of(st, m) if st.get("days") else 0,
                            "judging": bool(try_open(m)) and not m["done"], "omt": m["omt"], "tries": tries, "manual": m.get("manual", False),
                            "picks": [sum(1 for v in pk.values() if v == "a"), sum(1 for v in pk.values() if v == "b")],
                            "pick_open": bool(pick_open(st, m)),
                            "until": dl_until(st, m) if st.get("dl") and m["open"] and not m["done"] else None,
                            "from": dl_from(st, m) if st.get("dl") and m["open"] and not m["done"] else None,
                            "protest": {"by": nick(m["protest"]["by"]), "why": m["protest"]["why"], "res": m["protest"]["res"],
                                        "votes": [[nick(int(j)), v] for j, v in m["protest"]["votes"].items()] if m["protest"]["res"] else []}
                            if m.get("protest") else None})
        qual = sorted(([nick(int(u)), r["score"], r["st"], r.get("crit")] for u, r in st["qruns"].items()), key=lambda x: (x[2] != "ok", -x[1]))
        stages.append({"id": st["id"], "n": st["n"], "title": st["title"], "date": st.get("date", ""), "track": st.get("track", ""), "state": st["state"],
                       "size": st["size"], "de": st["de"], "qual": st["qual"], "jn": st["jn"], "dl": st.get("dl", 0),
                       "pw": st.get("pw", 0), "season": st.get("season", 1), "test": st.get("test", False),
                       "appr": st.get("appr", False), "closed": bool(st.get("closed")), "car": bool(st.get("car")),
                       "pend_n": len(st.get("pend", [])), "grow": next_size(st) if reserve_open(st) else 0,
                       "wait": [pub_pilot(u) for u in st.get("wait", [])],
                       "days": [{"top": x["top"], "start": x.get("start"), "open": st["state"] == "run" and i + 1 <= st.get("dayn", 0)}
                                for i, x in enumerate(st.get("days") or [])], "dayn": st.get("dayn", 0),
                       "start": st.get("start"), "ci": len(st.get("ci", [])), "cls": st.get("cls", "proam"), "w": list(cls_of(st)), "sched": st.get("sched", ""),
                       "dsq": [[nick(int(u)), why] for u, why in st.get("dsq", {}).items()],
                       "fans": {mid: sum(1 for v in st.get("fans", {}).values() if v == mid) for mid in set(st.get("fans", {}).values())},
                       "fan_open": fan_open(st), "fan_until": st.get("done_t", 0) + FAN_HOURS * 3600 if st.get("done_t") else None,
                       "fan_best": fan_best(st) if st["state"] == "done" and not fan_open(st) else None,
                       "judges": [nick(j) for j in st["judges"]], "reg": [pub_pilot(u) for u in st["reg"]],
                       "qruns": qual, "matches": matches, "final": st.get("final"), "third": st.get("third"),
                       "bsize": st.get("bsize"),
                       "places": sorted(([pub_pilot(int(u)), p, st["pts"].get(u, 0)] for u, p in st["places"].items()),
                                        key=lambda x: x[1]),
                       "tz": {k: {"text": v.get("text", ""), "video": bool(v.get("video"))} for k, v in st["tz"].items()}})
    pilots = []
    cur_done = [st for st in stage_list(["done"]) if st.get("season", 1) == cur_season() and not st.get("test")]
    for u, p in S["pilots"].items():
        if p.get("bot"):
            continue
        c = club_of(int(u))
        per = {st["id"]: st["pts"].get(u, 0) for st in cur_done if u in st["pts"]}
        w = l = 0
        for st in S["stages"].values():
            if st.get("season", 1) != cur_season() or st.get("test"):
                continue
            for m in st["matches"]:
                if m["done"] and not m["bye"]:
                    w += m["w"] == int(u)
                    l += m["l"] == int(u)
        hist = [[st["title"], st["places"][u], st["pts"].get(u, 0)] for st in cur_done if u in st["places"]]
        pilots.append({"id": p["pid"], "nick": p["nick"], "club": c["name"] if c else "", "pts": tot.get(u, 0), "stages": per,
                       "best": min((h[1] for h in hist), default=None), "w": w, "l": l, "hist": hist, "num": p.get("num"),
                       "car": p.get("car", ""), "photo": p.get("photo", {}).get("k"), "fan": fan_badges(int(u)),
                       "spec": spec_text(p.get("spec")), "carok": car_check(p.get("spec"))[0], "carwhy": car_check(p.get("spec"))[1],
                       "warns": [w["why"] for w in season_warns(int(u))], "elo": elo(int(u)), "ach": achievements(int(u)),
                       "dw": sum(1 for d in S.get("duels", {}).values() if d["state"] == "done" and d["w"] == int(u)),
                       "dl": sum(1 for d in S.get("duels", {}).values() if d["state"] == "done" and d["l"] == int(u)),
                       "banned": S["banned"].get(u)})
    pilots.sort(key=lambda x: (-x["pts"], x["best"] or 999, x["nick"].lower()))
    seas = [st for st in stage_list(["done"]) if st.get("season", 1) == cur_season() and not st.get("test")]

    def club_pub(cid, c):
        mem = set(c["members"])
        pg = c.get("page") or {}
        wins = sum(1 for st in seas for m in st["matches"] if m["done"] and not m["bye"] and m["w"] in mem)
        pods = sum(1 for st in seas for u, pl in st["places"].items() if int(u) in mem and pl <= 3)
        return {"id": c["id"], "name": c["name"], "leader": nick(c["leader"]), "lid": (pilot(c["leader"]) or {}).get("pid"),
                "members": [pub_pilot(u) for u in c["members"]], "pts": club_points(cid, tot), "wins": wins, "pods": pods,
                "hist": club_hist(cid),
                "page": {"tag": pg.get("tag", ""), "motto": pg.get("motto", ""), "about": pg.get("about", ""), "color": pg.get("color", ""),
                         "links": pg.get("links", []), "recruit": bool(pg.get("recruit")),
                         "logo": (pg.get("logo") or {}).get("k"), "cover": (pg.get("cover") or {}).get("k")}}
    clubs = [club_pub(cid, c) for cid, c in S["clubs"].items()]
    clubs.sort(key=lambda x: (-x["pts"], x["name"].lower()))
    content = {k: {"text": v.get("text", ""), "photos": [ph["k"] for ph in v.get("photos", [])]} for k, v in S["content"].items()}
    return {"title": TITLE, "bot": BOT_USERNAME, "stages": stages, "pilots": pilots, "clubs": clubs, "content": content,
            "points": S["points"], "club_max": CLUB_MAX, "season": S["season"], "seasons": S["seasons"][::-1],
            "snap": SNAP_URL, "ts": int(time.time()), "club_colors": CLUB_COLORS,
            "chat": {"title": S["channel"]["title"], "url": f"https://t.me/{S['channel']['un']}", "kind": S["channel"].get("kind", "channel")}
            if (S.get("channel") or {}).get("un") else None,
            "mvp": {"open": mvp_open(), "until": (S.get("mvp") or {}).get("until"), "n": len((S.get("mvp") or {}).get("votes", {})) if mvp_open() else 0,
                    "riders": [pilot(x)["pid"] for x in season_riders() if pilot(x)] if mvp_open() else []},
            "news": S["news"][:10], "car_rules": S.get("car_rules") or CAR_RULES,
            "pickers": [{k: v for k, v in r.items() if k != "uid"} for r in pick_table()[:20]],
            "channel": bool(S.get("channel")),
            "duels": [{"id": d["id"], "a": pub_pilot(d["a"]), "b": pub_pilot(d["b"]), "state": d["state"], "t": d.get("done_t") or d["t"],
                       "w": ("a" if d["w"] == d["a"] else "b") if d.get("w") else None, "delta": d.get("delta"),
                       "judging": bool(try_open(d["matches"][0])) and not d["matches"][0]["done"]}
                      for d in sorted(S.get("duels", {}).values(), key=lambda x: -x["t"]) if d["state"] in ("run", "done")][:25]}


# ---------- Меню ----------
HELP = ("🏁 Khinkali Racing Championship — чемпионат по дрифту в CarX Drift Racing 3.\n\n"
        "• Стань пилотом (укажи ник в игре) и записывайся на этапы.\n"
        "• Капитан создаёт клуб и добавляет пилотов без ограничений. На этап от одного клуба — не больше 6 пилотов. Очки идут и в личный, и в клубный зачёт.\n"
        "• Квалификация — видео соло-заезда по ТЗ и твой счёт; судьи проверяют.\n"
        "• Парные заезды — 2 видео (ведёт один, потом другой). Сдаёт любой из пары. Судьи решают: победа или OMT. "
        f"Переезжать по договорённости нельзя: за неофициальный перезаезд — дисквалификация (п. {RERUN_RULE} регламента).\n"
        "• Сетки, таблицы, регламент и прогнозы на пары — в приложении.\n"
        "• В анкете укажи вес и колёса — бот сам сверит машину с колёсным регламентом.\n"
        "• Перед стартом бот напомнит за сутки и за час — отметься «Я на месте».\n"
        "• Этап может идти несколько дней: пары каждого раунда открываются в свой день, бот напомнит заранее.\n"
        "• Между этапами — рейтинговые дуэли: вызови любого пилота, судья решит, рейтинг пересчитается.\n\n"
        "/menu — главное меню · /stages — этапы · /club — клуб · /duel — дуэли · /top — таблица сезона · "
        "/cancel — отменить ввод · /myid — твой ID")


def reg_button(uid, st, short=False):
    t = "" if short else ": " + st["title"]
    if uid in st["reg"]:
        return b("🚪 Выйти" + t, f"ul:{st['id']}")
    if uid in st.get("wait", []):
        return b(f"🪑 Запас №{st['wait'].index(uid) + 1} — выйти" + t, f"ul:{st['id']}")
    if uid in st.get("pend", []):
        return b("⏳ Заявка у организаторов — отозвать" + t, f"ul:{st['id']}")
    if st.get("closed") or (uid in st["judges"] and not solo_of(st, (uid,))):  # судья этапа на нём не едет, кроме исключения
        return None
    full = st["state"] == "reg" and is_full(st)
    return b(("✋ Заявка в запас" if full and st.get("appr") else "✋ Записаться в запас" if full else
              "✋ Подать заявку" if st.get("appr") else "✋ Участвую") + t, f"rg:{st['id']}")


def home(uid, chat=None, mid=None):
    p = pilot(uid)
    c = club_of(uid)
    open_st = stage_list(["reg", "qual", "run"])
    text = (f"🏁 {TITLE}\n\n" + (f"Пилот: {p['nick']} · {('клуб ' + c['name']) if c else 'соло'}" if p else "Ты ещё не пилот.")
            + ("\n\nСейчас: " + "; ".join(f"{sname(s)} — {STATE_RU[s['state']]}" for s in open_st) if open_st else ""))
    rows = [[x] for x in (reg_button(uid, s_) for s_ in open_st if s_["state"] == "reg") if x][:2] if p else []
    for s_ in open_st:
        if p and s_.get("start") and uid in s_["reg"] and uid not in s_.get("ci", []) and 0 < s_["start"] - time.time() < 7200:
            rows.insert(0, [b(f"✅ Я на месте — {s_['title']}", f"ci:{s_['id']}")])
    a_st, a_m = active_for(uid) if p else (None, None)
    if a_st:
        rows.insert(0, [b(f"⚔️ Моя пара: vs {nick(a_m['pb'] if a_m['pa'] == uid else a_m['pa'])}" if a_m else "⏱ Моя квалификация", "m:pair")])
    rows += [[b("✏️ Мой ник" if p else "🏎 Стать пилотом", "m:pilot"), b("🏁 Этапы", "m:stages")],
            [b("🪪 Анкета: номер, машина, фото", "m:card")] if p else None,
            [b("👥 Клуб", "m:club"), b("❓ Как это работает", "m:help")], app_row(),
            [b(f"⚖️ Судейство: ждут решения {len(judge_queue(uid))}", "jr")]
            if any(uid in s_["judges"] for s_ in open_st) or judge_queue(uid) else None,
            [b(f"⚔️ Дуэли · рейтинг {elo(uid)}", "m:duel")] if p else None,
            [b("⚙️ Организатор", "m:org")] if is_org(uid) else None]
    if mid:
        edit(chat, mid, text, kb(rows))
    else:
        send(uid, text, kb(rows))


def stages_menu(uid):
    sts = stage_list(["reg", "qual", "run", "done"])
    if not sts:
        send(uid, "Этапов пока нет — организаторы скоро их объявят.", kb([app_row()]))
        return
    rows = []
    for st in sts[-8:]:
        if st["state"] == "reg" and reg_button(uid, st):
            rows.append([reg_button(uid, st)])
        if st.get("car") and st["state"] in ("reg", "qual", "run") and (uid in st["reg"] or uid in st.get("wait", []) or uid in st.get("pend", [])):
            c_ = car_of(st, uid)
            rows.append([b(f"🚗 Машина · {st['title']}: " + ((c_.get("name") or "фото есть") if c_ else "пришли фото"), f"rgcar:{st['id']}:new")])
        if st["tz"]:
            rows.append([b(f"📋 ТЗ · {st['title']}", f"tzm:{st['id']}")])
    c = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
    if c:
        rows += [[b(f"👥 Записать весь клуб: {st['title']}", f"rgc:{st['id']}")] for st in sts
                 if st["state"] == "reg" and not st.get("closed")]
    send(uid, "🏁 Этапы:\n\n" + "\n\n".join(stage_desc(st) for st in sts[-4:]), kb(rows + [app_row()]))


def club_on_stage(st, cid, but=None):
    # пилоты клуба, записанные на этап или ждущие одобрения заявки
    return [u for u in st["reg"] + st.get("pend", []) + st.get("wait", []) if u != but and (club_of(u) or {}).get("id") == cid]


def club_pick(uid, sid, mid=None):
    # капитан выбирает, кого из клуба записать на этап (если в клубе больше 6)
    st = S["stages"].get(sid)
    c = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
    if not st or not c:
        return
    sel = user(uid).setdefault("rgsel", {}).setdefault(sid, [u for u in c["members"] if u in st["reg"] or u in st.get("pend", [])])
    sel[:] = [u for u in sel if u in c["members"]]
    rows = [[b(f"{'✅' if u in sel else '▫️'} {nick(u)}" + (" · записан" if u in st["reg"] else " · заявка" if u in st.get("pend", [])
                                         else " · судья этапа" if u in st["judges"] and not solo_of(st, (u,)) else ""), f"rgs:{sid}:{u}")] for u in c["members"]]
    rows.append([b(f"📝 Записать выбранных ({len(sel)}/{CLUB_MAX})", f"rgs:{sid}:go")])
    text = (f"👥 {c['name']} → {sname(st)}\nОт клуба на этап — не больше {CLUB_MAX} пилотов. "
            f"Отметь, кого записать (уже записанные отмечены).")
    return edit(uid, mid, text, kb(rows)) if mid else send(uid, text, kb(rows))


def cap_of(st):
    # сколько мест в списке этапа: без квалификации — размер сетки, с квалификацией — общий предел записи
    return REG_MAX if st["qual"] else st["size"]


def is_full(st):
    return len(st["reg"]) >= cap_of(st)


def next_size(st):
    # следующий размер сетки, до которого можно расшириться (None — уже максимум)
    return next((x for x in SIZES if x > st["size"]), None)


def reserve_open(st):
    # сетка набрана, а заявки ещё принимаем — с расчётом на расширение
    # (только этапы без квалификации и с заявками на одобрение организатора)
    return bool(st.get("appr") and not st["qual"] and st["state"] == "reg" and len(st["reg"]) >= st["size"]
                and next_size(st))


def reserve_text(st):
    # «в запасе 2, заявок 5 · до топ-32 не хватает 9»
    nx, w, n = next_size(st), len(st.get("wait", [])), len(st.get("pend", []))
    need = max(0, nx - len(st["reg"]) - w - n)
    return f"в запасе {w}" + (f", заявок {n}" if n else "") + " · " + (f"до топ-{nx} не хватает {need}" if need else f"хватает на топ-{nx}")


def reserve_check(st):
    # желающих набралось на следующий размер сетки — один раз зовём организаторов расширить
    nx = next_size(st)
    w, n = len(st.get("wait", [])), len(st.get("pend", []))
    if nx and len(st["reg"]) + w + n >= nx and st.get("grow_ping") != nx:
        st["grow_ping"] = nx
        orgs_dm(f"🔥 {sname(st)}: желающих хватает на топ-{nx} — записано {len(st['reg'])}, в запасе {w}, заявок {n}. Расширить сетку?",
                kb([[b(f"⤴️ Расширить до топ-{nx}", f"sa:{st['id']}:grow")], [b("📝 Заявки", f"sa:{st['id']}:pend")]]))


def car_warn(uid):
    cs, _ = car_check((pilot(uid) or {}).get("spec"))
    return {"bad": "\n⚠️ Машина не по регламенту — проверь анкету.", None: "\n⚠️ Заполни в анкете вес и колёса.",
            "unknown": "\n⚠️ Вес вне таблицы регламента — уточни у организаторов."}.get(cs, "")


def fill_from_wait(st, who=None, why="освободилось место"):
    # в сетке есть места, а в запасе ждут — поднимаем по очереди, пока места не кончатся
    w, took = st.setdefault("wait", []), []
    while w and st["state"] == "reg" and len(st["reg"]) < cap_of(st):
        x = w.pop(0)
        if str(x) in S["banned"] or not pilot(x):
            continue
        st["reg"].append(x)
        took.append(x)
        send(x, f"🎉 {sname(st)}: {why} — ты в сетке из запаса!" + car_warn(x))
        for kind in ("q", "b"):
            if st["tz"].get(kind):
                send_tz(x, st, kind)
    if took:
        log(who, f"{st['title']}: из запаса в сетку — {', '.join(nick(x) for x in took)}")
    return took


def vacancy(st, gone, who=None):
    # из списка ушёл пилот: место занимает первый из запаса; запаса нет — организаторам про заявки
    if st["state"] != "reg":
        return
    was_full = len(st["reg"]) + 1 >= cap_of(st)
    took = fill_from_wait(st, who)
    if took:
        orgs_dm(f"🔁 {sname(st)}: {nick(gone)} выбыл — место занял {nick(took[0])} из запаса. "
                + (f"В запасе осталось {len(st['wait'])}." if st.get("wait") else "Запас пуст."))
    elif was_full and st.get("pend"):
        orgs_dm(f"🔓 {sname(st)}: {nick(gone)} выбыл — освободилось место. Запас пуст, а заявок {len(st['pend'])}: "
                "можно принять кого-то.", kb([[b("📝 Заявки", f"sa:{st['id']}:pend")]]))
    if was_full:
        refresh_reg_post(st)


def ride_status(st, uid):
    # пилот ли этого этапа и в каком виде; судить этап, на котором едешь, нельзя — на других этапах сезона можно
    for k, w in (("reg", "записан"), ("seeds", "в сетке"), ("wait", "в запасе"), ("pend", "подал заявку")):
        if uid in st.get(k, []):
            return w
    return None


def skipped_judges(res):
    # капитан записывает клуб: судей этого этапа бот пропускает
    n = sum(r.startswith("👨‍⚖️") for r in res)
    return f", судьи этапа не записаны: {n}" if n else ""


def car_of(st, uid):
    return (st.get("cars") or {}).get(str(uid)) if st else None


def car_label(st, uid):
    c = car_of(st, uid)
    return f" · {c['name']}" if c and c.get("name") else ""


def last_car(uid, st=None):
    # машина с последнего этапа, на который пилот её присылал
    for x in sorted(S["stages"].values(), key=lambda x: -x["n"]):
        if x is not st and (x.get("cars") or {}).get(str(uid)):
            return x["cars"][str(uid)]
    return None


def send_cars(chat, st, m):
    # фото машин обоих пилотов на этот этап — чтобы не перепутать, кто ведёт в каком видео
    media = [{"type": "photo", "media": c["ph"], "caption": f"🚗 {nick(x)}" + (f" — {c['name']}" if c.get("name") else "")}
             for x in (m["pa"], m["pb"]) for c in [car_of(st, x)] if c and c.get("ph")]
    if len(media) == 2:
        api("sendMediaGroup", {"chat_id": chat, "media": media})
    elif media:
        api("sendPhoto", {"chat_id": chat, "photo": media[0]["media"], "caption": media[0]["caption"]})
    return len(media)


def ask_car(uid, st, head="", grab=True):
    # grab=False — просят другие (организатор, капитан клуба): если пилот сейчас что-то вводит (причину протеста,
    # очки квалификации…), не перебиваем — фото он пришлёт по кнопке
    u = user(uid)
    later = not grab and u.get("aw") and not u["aw"].startswith("car:")
    if not later:
        u["aw"] = f"car:{st['id']}"
    last = last_car(uid, st)
    rows = ([[b("📷 Прислать фото", f"rgcar:{st['id']}:new")]] if later else []) + \
        ([[b("🚗 Та же, что в прошлый раз" + (f": {last['name']}" if last.get("name") else ""), f"rgcar:{st['id']}:last")]] if last else [])
    send(uid, head + f"🚗 {sname(st)}: на какой машине поедешь?\n" + ("Нажми «📷 Прислать фото» и пришли фото машины" if later else "Пришли фото машины")
         + " — судьи увидят его рядом с видео и не перепутают, кто ведёт в каком заезде. Модель можно написать в подписи к фото, "
         "например «BMW E36»." + ("" if later else " Отмена — /cancel."), kb(rows) if rows else None)


def ask_cars(st, uids, head="", me=None):
    # записали другие (капитан клуба, организатор) — просим фото машины, если этап его требует; me — тот, кто записывал
    if not st or not st.get("car"):
        return
    for x in uids:
        if not car_of(st, x) and not is_bot(x) and (x in st["reg"] or x in st.get("wait", [])):
            ask_car(x, st, "" if x == me else head, grab=x == me)


def stage_car_set(uid, st, car):
    st.setdefault("cars", {})[str(uid)] = car
    done = f"🚗 Машина на {sname(st)} сохранена" + (f": {car['name']}" if car.get("name") else "") + "."
    if uid in st["reg"] or uid in st.get("wait", []) or uid in st.get("pend", []):
        return send(uid, done + " Её увидят судьи рядом с видео.")
    return send(uid, done + "\n" + register(uid, st["id"]))


def reg_start(uid, sid, cq=None):
    # «Участвую»: если этап просит фото машины — сначала оно, потом запись
    st = S["stages"].get(sid)
    if st and st.get("car") and not car_of(st, uid) and uid not in st.get("pend", []) and not reg_refusal(uid, st):
        if cq:
            answer(cq)
        return ask_car(uid, st)
    res = register(uid, sid)
    return answer(cq, res, True) if cq else send(uid, res)


def reg_refusal(uid, st, quiet=False):
    # почему записаться нельзя; None — можно
    if not pilot(uid):
        return "Сначала стань пилотом: /menu → «Стать пилотом»."
    if not st or st["state"] != "reg" or (st.get("closed") and quiet != "approved"):
        return "Регистрация на этот этап закрыта."
    if str(uid) in S["banned"]:
        return f"Ты отстранён от чемпионата: {S['banned'][str(uid)]}"
    if uid in st["judges"] and not solo_of(st, (uid,)):
        return ("👨‍⚖️ Ты судья этого этапа: судить и ехать на одном этапе нельзя. Ехать можно по исключению от организатора-судьи "
                "(твои пары он судит соло) или если тебя снимут с судейства.")
    if uid in st["reg"]:
        return "Ты уже записан."
    if uid in st.get("wait", []):
        return f"Ты уже в запасе — №{st['wait'].index(uid) + 1}. Если кто-то выйдет, бот сам запишет тебя в сетку."
    c = club_of(uid)
    if c and len(club_on_stage(st, c["id"], uid)) >= CLUB_MAX:
        return (f"От клуба {c['name']} на {sname(st)} уже записано {CLUB_MAX} пилотов — это максимум для клуба на этапе. "
                "Место освободится, если кто-то из них выйдет.")
    return None


def register(uid, sid, quiet=False):
    st = S["stages"].get(sid)
    why = reg_refusal(uid, st, quiet)
    if why:
        return why
    full = is_full(st)
    if st.get("appr") and not quiet == "approved":
        if uid in st["pend"]:
            return "Заявка уже у организаторов."
        st["pend"].append(uid)
        who = mention(uid) + (f" · клуб {club_of(uid)['name']}" if club_of(uid) else " · соло")
        if full:  # сетка набрана — организатор может взять в запас или в расширенную сетку
            nx = next_size(st) if reserve_open(st) else None
            orgs_dm(f"📝 Заявка на {sname(st)}: {who}\nСетка набрана ({len(st['reg'])}/{cap_of(st)}) — «✅ В запас» поставит в очередь: "
                    "займёт место, если кто-то выйдет." + (f"\nИли расширь сетку до топ-{nx}: {reserve_text(st)}." if nx else ""),
                    kb([[b("✅ В запас", f"ap:{st['id']}:{uid}:ok"), b("❌ Отклонить", f"ap:{st['id']}:{uid}:no")]]
                       + ([[b(f"⤴️ Расширить до топ-{nx}", f"sa:{st['id']}:grow")]] if nx else [])))
            if nx:
                reserve_check(st)
            return (f"📝 Топ-{st['size']} уже набран — заявка у организаторов. Её могут принять в запас: займёшь место, "
                    "если кто-то выйдет" + (f", или в сетку топ-{nx}, если её расширят" if nx else "") + ". Бот напишет.")
        orgs_dm(f"📝 Заявка на {sname(st)}: {who}",
                kb([[b("✅ Принять", f"ap:{st['id']}:{uid}:ok"), b("❌ Отклонить", f"ap:{st['id']}:{uid}:no")]]))
        return "📝 Заявка отправлена организаторам — бот напишет, когда её рассмотрят."
    if full:  # мест нет — в запас, по очереди
        w = st.setdefault("wait", [])
        w.append(uid)
        return f"🪑 Мест в сетке нет — ты в запасе №{len(w)}. Если кто-то выйдет, бот сам запишет тебя в сетку и напишет."
    st["reg"].append(uid)
    if not st["qual"] and is_full(st) and st.get("full_post") != st["size"] and not st.get("test"):  # сетка набрана
        st["full_post"] = st["size"]
        nx = next_size(st) if reserve_open(st) else None
        post_channel(f"🔥 {sname(st)}: топ-{st['size']} набран! Дальше — запись в запас: если кто-то выйдет, место займёт "
                     "следующий по очереди." + (f" А наберётся ещё {nx - st['size']} — поедем топ-{nx}." if nx else ""), links(st["id"]))
        refresh_reg_post(st)
    if not quiet:
        for k in ("q", "b"):
            if st["tz"].get(k):
                send_tz(uid, st, k)
    return f"✅ Ты записан на {sname(st)}.{car_warn(uid)}"


def card_menu(uid):
    p = pilot(uid)
    if not p:
        return send(uid, "Сначала стань пилотом.")
    cs, why = car_check(p.get("spec"))
    send(uid, f"🪪 Анкета пилота {p['nick']}\nНомер: {('#' + str(p['num'])) if p.get('num') else '—'}\n"
              f"Машина: {p.get('car') or '—'}\nФото: {'есть' if p.get('photo') else 'нет'}\n"
              f"Вес и колёса: {spec_text(p.get('spec')) or '—'}\n"
              f"Регламент: {car_mark(uid)} {why}\n\nВсё это видно в приложении.",
         kb([[b("🔢 Номер", "m:num"), b("🚗 Машина", "m:car")], [b("📸 Фото машины", "m:pphoto"), b("📏 Вес и колёса", "m:spec")]]))


CAP_TTL = 259200  # сколько ждёт ответа предложение стать капитаном


def club_transfer(c, to, who, by_org=False):
    # передаёт клуб новому капитану; у пилота может быть только один клуб, где он капитан
    old = c["leader"]
    if to == old:
        return "Он и так капитан."
    if not pilot(to):
        return "Это не пилот чемпионата."
    other = next((x for x in S["clubs"].values() if x["leader"] == to and x["id"] != c["id"]), None)
    if other:
        return f"{nick(to)} уже капитан клуба {other['name']} — капитаном можно быть только в одном клубе."
    if to not in c["members"]:
        old_club = S["clubs"].get(pilot(to).get("club"))
        if old_club:
            old_club["members"] = [u for u in old_club["members"] if u != to]
        c["members"].append(to)
        pilot(to)["club"] = c["id"]
    c["leader"] = to
    c.pop("cap", None)
    log(who, f"клуб {c['name']}: капитан {nick(old)} → {nick(to)}" + (" (решение организатора)" if by_org else ""))
    send(to, f"👑 Теперь ты капитан клуба {c['name']}." + (" Так решил организатор." if by_org else f" Права передал {nick(old)}.")
         + " Управление клубом — /club.")
    send(old, f"👑 Капитан клуба {c['name']} теперь {nick(to)}." + (" Так решил организатор." if by_org else "")
         + (" Ты остаёшься в составе обычным пилотом." if old in c["members"] else ""))
    return "ok"


def club_page_btn(c, text):
    # кнопка открывает страницу клуба в приложении (без адреса приложения — не показываем)
    return {"text": text, "web_app": {"url": f"{APP_URL}?club={c['id']}"}} if APP_URL else None


def club_menu(uid):
    c = club_of(uid)
    own = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
    if own:
        tot = season_points()
        lines = [f"• {nick(u)} — {tot.get(str(u), 0)} очк." for u in own["members"]]
        rows = [[b("➕ Добавить пилота", "cl:add"), b("✏️ Название", "cl:ren")]]
        rows += [[b(f"✖️ {nick(x)}", f"cl:rm:{x}") for x in own["members"][i:i + 2]] for i in range(0, len(own["members"]), 2)]
        if uid not in own["members"]:
            rows.append([b("➕ Добавить себя", "cl:me")])
        rows.append([club_page_btn(own, "🎨 Страница клуба: оформить")])
        cap = own.get("cap")
        if cap and time.time() - cap["t"] < CAP_TTL:
            rows.append([b(f"↩️ Отменить передачу клуба ({nick(cap['to'])})", "cl:capc")])
        elif any(x != uid for x in own["members"]):
            rows.append([b("👑 Передать капитанство", "cl:cap")])
        send(uid, f"👥 Клуб {own['name']} (ты капитан) · пилотов: {len(own['members'])}\n" + ("\n".join(lines) or "Пока пусто")
             + f"\n\nОчки клуба: {club_points(own['id'], tot)}", kb(rows))
        return
    if c:
        mv = S.get("moves", {}).get(str(uid))
        to = S["clubs"].get(mv["to"]) if mv and time.time() - mv["t"] < MOVE_TTL else None
        send(uid, f"👥 Ты в клубе {c['name']} (капитан {nick(c['leader'])})."
             + (f"\n⏳ Переход в {to['name']} ждёт решения капитана." if to else ""),
             kb([[club_page_btn(c, "📄 Страница клуба")]] + ([[b(f"↩️ Отменить переход в {to['name']}", "cl:mvx")]] if to else [])
                + [[b("🚪 Выйти из клуба", "cl:leave")]]))
        return
    send(uid, "Ты не в клубе — выступаешь соло. Клуб создаёт капитан и сам добавляет пилотов (сколько угодно; на этап — до 6 от клуба).",
         kb([[b("➕ Создать клуб", "cl:new")]]))


MOVE_TTL = 72 * 3600  # сколько ждёт решения капитана переход пилота в другой клуб


def move_finish(uid, cid, by):
    # все согласны; переход с очками посреди сезона, как и раньше, одобряют организаторы
    c = S["clubs"].get(cid)
    if not c:
        return "Клуба уже нет."
    pts = season_points().get(str(uid), 0)
    if club_of(uid) and pts:
        orgs_dm(f"🔁 Переход: {nick(uid)} из {club_of(uid)['name']} в {c['name']}. Его {pts} очк. уйдут в {c['name']}.",
                kb([[b("✅ Разрешить", f"tr:{uid}:{c['id']}:ok"), b("❌ Отказать", f"tr:{uid}:{c['id']}:no")]]))
        return "Переход посреди сезона — на одобрении у организаторов."
    return join_club(uid, cid, by)


def move_start(uid, cid, by):
    # пилот согласен перейти в клуб cid. Если он сейчас в другом клубе — переход согласует капитан того клуба:
    # отобрать пилота без согласия его капитана нельзя (организаторы могут перевести напрямую)
    c, cur = S["clubs"].get(cid), club_of(uid)
    if not c:
        return "Клуба уже нет."
    if cur and cur["id"] == cid:
        return "Ты уже в этом клубе."
    led = next((x for x in S["clubs"].values() if x["leader"] == uid and x["id"] != cid), None)
    if led:
        return f"{nick(uid)} — капитан клуба {led['name']}: сначала нужно передать капитанство (/club), потом переходить."
    if not cur or cur["leader"] == uid:
        return move_finish(uid, cid, by)
    S.setdefault("moves", {})[str(uid)] = {"to": cid, "from": cur["id"], "t": int(time.time())}
    pts = season_points().get(str(uid), 0)
    send(cur["leader"], f"🔁 {nick(uid)} хочет перейти из {cur['name']} в {c['name']}."
                        + (f" Его {pts} очк. сезона уйдут вместе с ним." if pts else "") + "\n\nОтпустить?",
         kb([[b("✅ Отпустить", f"cl:mvok:{uid}"), b("❌ Не отпускать", f"cl:mvno:{uid}")]]))
    log(by, f"{nick(uid)}: переход {cur['name']} → {c['name']} ждёт капитана")
    return f"⏳ Переход в {c['name']} ждёт решения капитана клуба {cur['name']} ({nick(cur['leader'])}). Передумал — /club → «Отменить переход»."


def join_club(uid, cid, by=None):
    c = S["clubs"].get(cid)
    p = pilot(uid)
    if not c or not p:
        return "Клуба уже нет."
    if uid in c["members"]:
        return "Ты уже в этом клубе."
    old = S["clubs"].get(p.get("club"))
    if old:
        old["members"] = [u for u in old["members"] if u != uid]
        send(old["leader"], f"👥 {nick(uid)} ушёл из клуба {old['name']} в {c['name']}.")
    c["members"].append(uid)
    p["club"] = cid
    log(by, f"{nick(uid)} → клуб {c['name']}" + (f" (из {old['name']})" if old else ""))
    send(c["leader"], f"👥 {nick(uid)} теперь в клубе {c['name']}.")
    return f"✅ Ты в клубе {c['name']}."


def org_menu(uid):
    sts = stage_list()
    rows = [[b(f"{'📝' if st['state'] == 'draft' else '🧪' if st.get('test') else '🏁'} {st['title']} · {STATE_RU[st['state']]}", f"sm:{st['id']}")]
            for st in sts[-10:]]
    if len(sts) > 10:
        rows.append([b(f"📚 Все этапы ({len(sts)})", "stl:0")])
    n_test = sum(1 for st in sts if st.get("test"))
    if n_test:
        rows.append([b(f"🧹 Удалить тестовые этапы ({n_test})", "tst")])
    rows += [[b("➕ Новый этап", "st:new"), b("👥 Клубы", "oc:list")], [b("📜 Регламент", "ct:rules"), b("ℹ️ О чемпионате", "ct:about")],
             [b("📰 Новости", "nw"), b("🔢 Очки", "pt")], [b("⛔ Отстранения", "bn"), b("⚠️ Предупреждения", "wn")],
             [b("📊 Судьи", "js"), b("⚔️ Дуэли", "du")],
             [b("👔 Организаторы", "og:list"), b("🏆 Сезон", "ss")] if is_owner(uid) else None,
             [b("📣 Чат / канал", "chn"), b("💾 Бэкап", "bk")] if is_owner(uid) else None,
             [b("🚗 Фото регламента авто", "rc")] if uid == CAR_ADMIN else None, app_row()]
    send(uid, f"⚙️ Организатор · {S['season']['name']}: этапы, регламент, судьи.", kb(rows))


def draft_text(d):
    return (("Изменение этапа" if d.get("edit") else "Новый этап") + f"\n\nНазвание: {d['title']}\nДата: {d.get('date') or '—'}\nТрасса: {d.get('track') or '—'}"
            + f"\nСетка: топ-{d['size']}\nЛузер-сетка: {'да' if d['de'] else 'нет'}\nКвалификация: {'да' if d['qual'] else 'нет'}"
            + f"\nСудей: {d['jn']}\nДедлайн на пару: {str(d.get('dl', 0)) + ' мин' if d.get('dl') else 'нет'}"
            + f"\nПротесты: {'в течение ' + str(d.get('pw', 0)) + ' мин после решения' if d.get('pw') else 'нет'}"
            + f"\nЗаявки: {'одобряет организатор' if d.get('appr') else 'сразу в списке'}"
            + f"\nФото машины при записи: {'да — судьи увидят машины рядом с видео' if d.get('car') else 'нет'}"
            + (f"\nКласс для квалификации: {cls_text(CLASSES.get(d.get('cls') or 'proam'))}" if d.get("qual") else "")
            + ("\n🧪 Тестовый этап — очки не начисляются." if d.get("test") else "") + "\nЗаезд за 3-е место есть всегда.")


def draft_kb(d):
    return kb([[b(f"Сетка: топ-{d['size']}", "sd:size"), b(f"Лузер-сетка: {'да' if d['de'] else 'нет'}", "sd:de")],
               [b(f"Квалификация: {'да' if d['qual'] else 'нет'}", "sd:qual"), b(f"Судей: {d['jn']}", "sd:jn")],
               [b(f"Дедлайн: {str(d.get('dl', 0)) + ' мин' if d.get('dl') else 'нет'}", "sd:dl"),
                b(f"Протесты: {str(d.get('pw', 0)) + ' мин' if d.get('pw') else 'нет'}", "sd:pw")],
               [b(f"Заявки: {'с одобрением' if d.get('appr') else 'сразу'}", "sd:appr"),
                b(f"Тест: {'да' if d.get('test') else 'нет'}", "sd:test")],
               [b(f"🚗 Фото машины при записи: {'да' if d.get('car') else 'нет'}", "sd:car")],
               [b(f"Класс: {CLASSES.get(d.get('cls') or 'proam')[0]}", "sd:cls")] if d.get("qual") else None,
               [b("✏️ Название", "sd:title"), b("📅 Дата", "sd:date"), b("🛣 Трасса", "sd:track")],
               [b("✅ Сохранить" if d.get("edit") else "✅ Создать", "sd:ok"), b("✖️ Отмена", "sd:no")]])


def stage_menu(uid, st):
    s, sid = st["state"], st["id"]
    rows = []
    if s in ("draft", "reg"):
        rows.append([b("⚙️ Настройки", f"sa:{sid}:edit"), b("👨‍⚖️ Судьи", f"sj:{sid}")])
        rows.append([b("📋 ТЗ квалификации", f"tze:{sid}:q") if st["qual"] else None, b("📋 ТЗ парных", f"tze:{sid}:b")])
        if not st["tz"] and any(x["tz"] for x in S["stages"].values() if x["id"] != sid):
            rows.append([b("📋 Взять ТЗ из прошлого этапа", f"sa:{sid}:tzcopy")])
    if s in ("draft", "reg", "qual", "run"):
        rows.append([b(f"📆 Дни этапа ({len(st.get('days') or []) + 1})", f"sa:{sid}:days")])
    if s in ("qual", "run"):  # в черновике и на регистрации трасса — в «⚙️ Настройки»
        rows.append([b(f"🛣 Трасса: {st['track']}" if st.get("track") else "🛣 Указать трассу", f"sa:{sid}:track")])
    if s == "draft":
        rows.append([b("▶️ Открыть регистрацию", f"sa:{sid}:open"), b("🗑 Удалить", f"sa:{sid}:del")])
    if s == "reg":
        rows.append([b(f"👥 Участники ({len(st['reg'])}" + (f" + запас {len(st['wait'])}" if st.get("wait") else "") + ")", f"sa:{sid}:list"),
                     b("🔓 Открыть регистрацию снова", f"sa:{sid}:reopen") if st.get("closed") else
                     b("🔒 Закрыть регистрацию", f"sa:{sid}:close")])
        if reserve_open(st):
            rows.append([b(f"⤴️ Расширить до топ-{next_size(st)}", f"sa:{sid}:grow")])
        rows.append([b("⏱ Начать квалификацию", f"sa:{sid}:qual")] if st["qual"] else
                    [b("🏗 Сетка по очкам сезона", f"sa:{sid}:bp"), b("🎲 Сетка жребием", f"sa:{sid}:br")])
    if s == "qual":
        ok = sum(1 for r in st["qruns"].values() if r["st"] == "ok")
        rows.append([b("👨‍⚖️ Судьи", f"sj:{sid}"), b(f"⏱ Сдали {len(st['qruns'])}, засчитано {ok}", f"sm:{sid}")])
        rows.append([b("🏗 Закрыть квалификацию и построить сетку", f"sa:{sid}:qbuild")])
    if st.get("test") and s == "reg":
        rows.append([b("🤖 Добавить ботов-пилотов", f"sa:{sid}:bots")])
    if st.get("test") and s == "run" and any(is_bot(x) for x in st.get("seeds", [])):
        rows.append([b("🤖 Сдать заезд за ботов", f"sa:{sid}:botup")])
    if s == "run":
        rows.insert(0, [b("📡 Пары сейчас", f"sa:{sid}:live")])
        rows.append([b("👨‍⚖️ Судьи", f"sj:{sid}"), b("🛠 Результат вручную", f"sa:{sid}:man")])
    if s in ("qual", "run"):  # посреди этапа — время на заезд и окно протестов
        rows.append(live_row(st))
    if st.get("pend"):
        rows.append([b(f"📝 Заявки ({len(st['pend'])})", f"sa:{sid}:pend")])
    nocar = [x for x in st["reg"] if not car_of(st, x) and not is_bot(x)] if st.get("car") and s in ("reg", "qual", "run") else []
    if nocar:
        rows.append([b(f"🚗 Нет фото машины: {len(nocar)} — напомнить", f"sa:{sid}:carask")])
    if s in ("draft", "reg", "qual", "run"):
        rows.append([b("🕒 Расписание", f"sa:{sid}:sched"), b("⛔ Дисквалификация", f"sa:{sid}:dsql")] if s != "draft" else
                    [b("🕒 Расписание", f"sa:{sid}:sched")])
    if s in ("run", "done") and any((m["done"] and not m["bye"]) or try_open(m) for m in st["matches"]):
        rows.append([b("↩️ Отменить решение", f"sa:{sid}:undo")])
    if s in ("run", "done"):
        rows.append([b("⬇️ Итоги таблицей", f"sa:{sid}:csv")])
    if s != "draft":
        rows.append([b("🗑 Удалить этап", f"sa:{sid}:del")])
    rows.append([b("⬅️ Назад", "m:org")])
    extra = ("\n\n" + readiness(st)) if s in ("draft", "reg") else ""
    if st.get("days"):
        extra += "\n\n" + days_text(st)
    if s == "reg" and st.get("closed"):
        extra += "\n\n🔒 Регистрация закрыта — можно строить сетку" + (" (сначала квалификация)." if st["qual"] else ".")
    if s == "run":
        busy = [pair_status(st, m)[0] for m in st["matches"] if m["open"] and not m["done"]]
        extra += f"\n\nСейчас: у судей {busy.count('judge')}, ждём видео {busy.count('wait') + busy.count('upload')}" + \
                 (f", протестов {busy.count('protest')}" if busy.count("protest") else "") + ". Подробно — «📡 Пары сейчас»."
    send(uid, stage_desc(st) + extra + "\n\nВ приложении сетку можно править: поставить или сбросить результат, поменять пилотов.",
         kb(rows))


# ---------- Ввод текста ----------
def on_text(msg, uid, aw, text):
    u = user(uid)
    u.pop("aw", None)
    if aw == "num" and pilot(uid):
        t = text.strip().lstrip("#")
        if not t.isdigit() or not 1 <= int(t) <= 999:
            u["aw"] = aw
            return send(uid, "Номер — число от 1 до 999:")
        if any(x.get("num") == int(t) and k != str(uid) for k, x in S["pilots"].items()):
            u["aw"] = aw
            return send(uid, f"Номер #{t} уже занят. Выбери другой:")
        pilot(uid)["num"] = int(t)
        return card_menu(uid)
    if aw == "car" and pilot(uid):
        pilot(uid)["car"] = text.strip()[:40]
        return card_menu(uid)
    if aw == "spec" and pilot(uid):
        sp = parse_spec(text)
        if not sp:
            u["aw"] = aw
            return send(uid, "Не понял. Пример: 1250 275/35 R18 — вес в кг и колёса (ширина/профиль R диаметр). "
                             "Разные оси: 1250 265/35 R18 275/35 R18. Отмена — /cancel.")
        pilot(uid)["spec"] = sp
        cs, why = car_check(sp)
        send(uid, {"ok": "✅ По регламенту", "bad": "❌ Не по регламенту", "unknown": "❓ Не получилось проверить"}[cs] + f": {why}.")
        return card_menu(uid)
    if aw == "car_rules" and uid == CAR_ADMIN:
        rules = parse_rules(text)
        if not rules:
            u["aw"] = aw
            return send(uid, "Не понял таблицу. Каждая строка: «1000-1099 245 R18 35» (вес, ширина, диаметр, профиль). "
                             "Строки альтернативного варианта начинаются со слова «альт». Отмена — /cancel.")
        S["car_rules"] = rules
        send(uid, "✅ Таблица автопроверки обновлена — пилоты сразу проверяются по ней.")
        return car_menu(uid)
    if aw.startswith("st_track:") and is_org(uid):
        st = S["stages"].get(aw.split(":")[1])
        if not st or st["state"] == "done":
            return send(uid, "Этап уже завершён — трассу не меняю.")
        old = st.get("track", "")
        st["track"] = track_text(text)
        if st["track"] != old:
            track_changed(uid, st, old)
        return stage_menu(uid, st)
    if aw.startswith("dsq:") and is_org(uid):
        _, sid, x = aw.split(":")
        st = S["stages"].get(sid)
        if st:
            disqualify(st, int(x), text.strip(), uid)
            return send(uid, f"⛔ {nick(int(x))} дисквалифицирован с {sname(st)}.")
        return
    if aw == "duel_who" and pilot(uid):
        x = find_pilot_uid(text)
        if not x or x == uid:
            u["aw"] = aw
            return send(uid, "Не нашёл такого пилота. Напиши ник в игре или @ник (отмена — /cancel):")
        if str(x) in S["banned"] or str(uid) in S["banned"]:
            return send(uid, "Отстранённые от чемпионата пилоты в дуэлях не участвуют.")
        if duel_of(uid) or duel_of(x):
            return send(uid, f"У {'тебя' if duel_of(uid) else nick(x)} уже есть незавершённая дуэль.")
        if in_stage_now(uid) or in_stage_now(x):
            return send(uid, "Сейчас у кого-то из вас идёт этап — вызови после него.")
        d = duel_new(uid, x)
        send(x, f"⚔️ {nick(uid)} (рейтинг {elo(uid)}) вызывает тебя на дуэль! Твой рейтинг: {elo(x)}.",
             kb([[b("✅ Принять", f"dl:ok:{d['id']}"), b("❌ Отказаться", f"dl:no:{d['id']}")]]))
        return send(uid, f"Вызов отправлен {nick(x)}. Если не ответит за сутки — дуэль отменится.")
    if aw == "dj_add" and is_org(uid):
        x = user_by_un(text)
        if not x:
            u["aw"] = aw
            return send(uid, "Не нашёл. Судья должен сначала открыть бота. Напиши @ник, ник пилота или ID:")
        if x not in S["djudges"]:
            S["djudges"].append(x)
            send(x, "⚔️ Тебя назначили судьёй рейтинговых дуэлей. Заезды будут приходить сюда.")
        return send(uid, f"✅ {nick(x)} — судья дуэлей.")
    if aw == "warn" and is_org(uid):
        x = find_pilot_uid(text)
        if not x:
            u["aw"] = aw
            return send(uid, "Не нашёл пилота. Напиши его ник в игре или @ник:")
        u["aw"] = f"warnwhy:{x}"
        return send(uid, f"За что предупреждение {nick(x)}?")
    if aw.startswith("warnwhy:") and is_org(uid):
        x = int(aw.split(":")[1])
        warn(x, text.strip(), uid)
        return send(uid, f"⚠️ {nick(x)} получил предупреждение.")
    if aw == "chn_set":
        u["aw"] = aw
        return send(uid, "Пришли @адрес чата или канала (или ссылку t.me/…), либо напиши /setchat прямо в чате. Отмена — /cancel.")
    if aw == "ban" and is_org(uid):
        x = find_pilot_uid(text)
        if not x:
            u["aw"] = aw
            return send(uid, "Не нашёл пилота. Напиши его ник в игре или @ник:")
        u["aw"] = f"banwhy:{x}"
        return send(uid, f"Причина отстранения {nick(x)}:")
    if aw.startswith("banwhy:") and is_org(uid):
        x = int(aw.split(":")[1])
        ban(x, text.strip(), uid)
        return send(uid, f"⛔ {nick(x)} отстранён от чемпионата.")
    if aw.startswith("sched:") and is_org(uid):
        st = S["stages"].get(aw.split(":")[1])
        if st:
            st["sched"] = text.strip()[:1500]
            return send(uid, "🕒 Расписание сохранено — оно в приложении на странице этапа.")
        return
    if aw.startswith("protest:"):
        _, sid, mid = aw.split(":")
        st = S["stages"].get(sid)
        m = mget(st, mid) if st else None
        return protest_submit(uid, st, m, text.strip()) if m else None
    if aw == "news" and is_org(uid):
        post_news(uid, text.strip())
        return send(uid, "✅ Новость опубликована.")
    if aw == "points" and is_org(uid):
        try:
            vals = [int(x) for x in text.replace(",", " ").split()]
        except ValueError:
            vals = []
        if len(vals) != 8 or any(v < 0 for v in vals):
            u["aw"] = aw
            return send(uid, "Нужно ровно 8 целых чисел через пробел. Ещё раз:")
        S["points"] = [[mx, v] for mx, v in zip([1, 2, 3, 4, 8, 16, 32, 64], vals)]
        recompute_points()
        log(uid, "изменена таблица очков")
        return send(uid, "✅ Очки обновлены, таблицы сезона пересчитаны:\n" + points_text())
    if aw == "season_name" and is_owner(uid):
        S["season"]["name"] = text.strip()[:40]
        return send(uid, f"✅ Сезон: {S['season']['name']}")
    if aw == "nick":
        t = text.strip()
        if not 2 <= len(t) <= 24:
            u["aw"] = aw
            return send(uid, "Ник — от 2 до 24 символов. Напиши ещё раз:")
        if any(p["nick"].lower() == t.lower() and k != str(uid) for k, p in S["pilots"].items()):
            u["aw"] = aw
            return send(uid, "Такой ник уже занят. Напиши другой:")
        p = S["pilots"].get(str(uid))
        if p:
            p["nick"] = t
        else:
            S["pilots"][str(uid)] = {"pid": next_id("pid"), "nick": t, "club": None, "t": int(time.time())}
        send(uid, f"✅ Ник: {t}")
        if not p:
            for st in stage_list(["reg"]):
                if reg_button(uid, st, short=True):
                    send(uid, f"🏁 Сейчас идёт регистрация: {sname(st)}. Можно ехать соло или в составе клуба.",
                         kb([[reg_button(uid, st, short=True)]]))
        return home(uid)
    if aw in ("club_name", "club_rename"):
        t = text.strip()
        if not 2 <= len(t) <= 30 or any(c["name"].lower() == t.lower() for c in S["clubs"].values()):
            u["aw"] = aw
            return send(uid, "Название — от 2 до 30 символов и не занятое. Напиши ещё раз:")
        if aw == "club_rename":
            own = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
            if own:
                own["name"] = t
        else:
            cid = str(next_id("club"))
            S["clubs"][cid] = {"id": cid, "name": t, "leader": uid, "members": [], "t": int(time.time())}
            log(uid, f"создан клуб {t}")
        send(uid, f"✅ Клуб: {t}")
        return club_menu(uid)
    if aw == "club_add":
        own = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
        target = user_by_un(text)
        if not own:
            return
        if not target or not pilot(target):
            return send(uid, "Не нашёл такого пилота. Пусть он откроет бота, нажмёт Start и укажет ник — потом добавь его снова.")
        send(target, f"👥 Клуб {own['name']} (капитан {nick(uid)}) зовёт тебя в состав. Вступить?"
             + (f"\nТы сейчас в клубе {club_of(target)['name']} — переход должен одобрить его капитан." if club_of(target) else ""),
             kb([[b("✅ Вступить", f"cl:ok:{own['id']}"), b("❌ Нет", f"cl:no:{own['id']}")]]))
        return send(uid, f"Приглашение отправлено {nick(target)}.")
    if aw in ("draft_title", "draft_date", "draft_track"):
        d = u.get("draft")
        if d:
            if aw == "draft_title":
                d["title"] = text.strip()[:60]
            elif aw == "draft_track":
                d["track"] = track_text(text)
            else:
                ts = parse_start(text)
                d["start"] = ts
                d["date"] = fmt_start(ts) if ts else text.strip()[:60]
                send(uid, f"📅 Старт: {fmt_start(ts)}. Напомню записавшимся за сутки и за час, судьям — за 15 минут." if ts else
                     "Сохранил как текст. Чтобы бот напоминал перед стартом, напиши дату так: 25.11 19:00 (время московское).")
            return send(uid, draft_text(d), draft_kb(d))
    if aw.startswith("judge_add:"):
        st = S["stages"].get(aw.split(":")[1])
        target = user_by_un(text)
        if not st:
            return
        if not target:
            return send(uid, "Не нашёл. Судья должен сначала открыть бота и нажать Start. Подойдёт @ник в Телеграме, ник пилота или ID из /myid.")
        w = ride_status(st, target)
        if w and target not in st["judges"]:
            oj = uid in st["judges"] and is_org(uid) and uid != target
            send(uid, f"⚠️ {nick(target)} — пилот этого этапа ({w}): судить и ехать на одном этапе нельзя.\n"
                      + ("В виде исключения можно: его пары будешь судить ты один, соло, а остальные пары — все судьи."
                         if oj else "Выбери другого судью или сначала убери пилота из участников. Исключение (судит и едет, "
                                    "а его пары судит соло) может сделать только организатор, который сам судья этого этапа."),
                 kb([[b("🔓 В виде исключения — его пары сужу соло я", f"sj:{st['id']}:solo:{target}")]]) if oj else None)
            return judges_menu(uid, st)
        if target not in st["judges"]:
            st["judges"].append(target)
            send(target, f"👨‍⚖️ Тебя назначили судьёй: {sname(st)}. Заезды будут приходить сюда, в личку."
                         "\nЕсли что-то потерялось — /judge пришлёт всё, что ждёт решения.")
            log(uid, f"{st['title']}: судья {nick(target)}")
            judge_resend(target, st["id"], quiet=True)
        return judges_menu(uid, st)
    if aw == "org_add" and is_owner(uid):
        target = user_by_un(text)
        if not target:
            return send(uid, "Не нашёл. Пусть сначала откроет бота и нажмёт Start.")
        if target not in S["orgs"]:
            S["orgs"].append(target)
            send(target, f"⚙️ Тебя назначили организатором {TITLE}. Меню: /menu → «Организатор».")
        return send(uid, f"✅ {mention(target)} — организатор.")
    if aw.startswith("tz_text:"):
        _, sid, k = aw.split(":")
        st = S["stages"].get(sid)
        if st:
            st["tz"].setdefault(k, {})["text"] = text.strip()[:3500]
            u["aw"] = f"tz_video:{sid}:{k}"
            return send(uid, "Текст сохранён. Теперь пришли видео ТЗ одним сообщением (или /skip — без видео).")
    if aw.startswith("tz_video:") and text.strip() == "/skip":
        return send(uid, "✅ ТЗ сохранено без видео.")
    if aw.startswith("ct_text:"):
        page = aw.split(":")[1]
        S["content"][page]["text"] = text.strip()[:6000]
        send(uid, "✅ Текст сохранён — он уже в приложении.")
        return content_menu(uid, page)
    if aw == "car_photo":
        u["aw"] = aw
        return send(uid, "Жду фото регламента авто (картинкой или файлом). Передумал — /cancel.")
    if aw == "car_rules":
        return send(uid, "Таблицу может менять только владелец.")
    if aw.startswith("ct_photo:"):
        if text.strip() in ("/done", "/skip"):
            return content_menu(uid, aw.split(":")[1])
        u["aw"] = aw
        return send(uid, "Жду фото. Когда закончишь — /done.")
    if aw.startswith("qscore:"):
        st = S["stages"].get(aw.split(":")[1])
        up = u.pop("qf", None)
        try:
            score = float(text.replace(",", ".").strip())
        except ValueError:
            u["aw"], u["qf"] = aw, up
            return send(uid, "Напиши число — сколько очков в этом заезде:")
        if st and up and st["state"] == "qual":
            qfu = u.pop("qfu", None) or up
            if not st.get("test"):
                mark_videos(qfu)
            return qual_submit(uid, st, up, score)
        return send(uid, "Квалификация уже закрыта.")
    if aw.startswith(("oc_ren:", "oc_add:")) and is_org(uid):
        u.pop("aw", None)
        kind, cid = aw.split(":")
        c = S["clubs"].get(cid)
        if not c:
            return send(uid, "Клуба уже нет.")
        if kind == "oc_ren":
            t = text.strip()
            if not 2 <= len(t) <= 30 or any(x["name"].lower() == t.lower() and x["id"] != cid for x in S["clubs"].values()):
                u["aw"] = aw
                return send(uid, "Название — от 2 до 30 символов и не занятое. Напиши ещё раз:")
            old, c["name"] = c["name"], t
            send(c["leader"], f"👥 Организатор переименовал клуб {old} → {t}.")
            log(uid, f"клуб {old} переименован в {t}")
            send(uid, f"✅ Клуб теперь называется {t}.")
            return org_club_card(uid, c)
        x = user_by_un(text)
        if not x or not pilot(x):
            u["aw"] = aw
            return send(uid, "Не нашёл такого пилота. Напиши @ник, ник пилота или ID (пилот должен уже быть в боте):")
        if x in c["members"]:
            send(uid, f"{nick(x)} уже в клубе {c['name']}.")
            return org_club_card(uid, c)
        res = join_club(x, cid, uid)
        send(x, f"👥 Организатор добавил тебя в клуб {c['name']}.")
        send(uid, f"✅ {nick(x)} в клубе {c['name']}." if res.startswith("✅") else res)
        return org_club_card(uid, c)
    if aw.startswith("cl_cap:"):
        u.pop("aw", None)
        _, cid, x = aw.split(":")
        c, x = S["clubs"].get(cid), int(x)
        if not c or c["leader"] != uid or x not in c["members"]:
            return send(uid, "Передача уже не актуальна.")
        if text.strip().lower() != c["name"].lower():
            return send(uid, "Название не совпало — передача отменена, ты остаёшься капитаном.")
        other = next((y for y in S["clubs"].values() if y["leader"] == x), None)
        if other:
            return send(uid, f"{nick(x)} уже капитан клуба {other['name']} — передать ему клуб нельзя.")
        c["cap"] = {"to": x, "from": uid, "t": int(time.time())}
        send(x, f"👑 {nick(uid)} передаёт тебе капитанство клуба {c['name']}.\n\nКапитан управляет составом, записывает клуб на этапы, "
                "оформляет страницу клуба и принимает заявки. Предложение действует 3 дня. Принять?",
             kb([[b("✅ Принять", f"cl:capa:{cid}"), b("❌ Отказаться", f"cl:capd:{cid}")]]))
        log(uid, f"клуб {c['name']}: предложил капитанство {nick(x)}")
        return send(uid, f"📨 Предложение отправлено {nick(x)}. Клуб перейдёт, когда он примет. Передумал — /club → «Отменить передачу».")
    if aw.startswith("rejwhy:"):
        u.pop("aw", None)
        _, sid, mid, ti = aw.split(":")
        st = stg(sid)
        m = mget(st, mid) if st else None
        t = m["tries"][int(ti)] if m and int(ti) < len(m["tries"]) else None
        if not t or t["res"] is not None or m["done"] or uid not in st["judges"]:
            return send(uid, "По этому заезду решение уже есть.")
        reject_try(st, m, t, uid, text.strip() or "без причины")
        return send(uid, "🚫 Заезд не принят, пилоты знают причину.")
    if aw.startswith("daytime:") and is_org(uid):
        _, sid, top = aw.split(":")
        st = S["stages"].get(sid)
        ts = parse_start(text)
        if not st:
            return
        if not ts:
            u["aw"] = aw
            return send(uid, "Не понял дату. Напиши так: 30.11 19:00 (время московское).")
        u.pop("aw", None)
        days = [x for x in st.setdefault("days", []) if x["top"] != int(top)]
        days.append({"top": int(top), "start": ts})
        st["days"] = sorted(days, key=lambda x: -x["top"])
        send(uid, f"📆 День с раунда {top_name(int(top))}: {fmt_start(ts)}.")
        return days_menu(uid, st)
    if aw.startswith("qcrit:"):
        _, sid, pu = aw.split(":")
        st = S["stages"].get(sid)
        run = st["qruns"].get(pu) if st else None
        c = cls_of(st) if st else CLASSES["proam"]
        try:
            vals = [float(x) for x in text.replace(",", ".").split()]
        except ValueError:
            vals = []
        if len(vals) != 3 or any(v < 0 for v in vals) or vals[0] > c[1] or vals[1] > c[2] or vals[2] > c[3]:
            u["aw"] = aw
            return send(uid, f"Нужно три числа: траектория до {c[1]}, угол до {c[2]}, стиль до {c[3]}. Например: {c[1] - 6} {c[2] - 4} {c[3] - 5}")
        if run and run["st"] == "wait" and st["state"] == "qual":
            total = round(sum(vals), 1)
            run.update(score=total, st="ok", judge=uid, fixed=True, crit=vals)
            br = f"траектория {vals[0]:g}/{c[1]} · угол {vals[1]:g}/{c[2]} · стиль {vals[2]:g}/{c[3]} = {total:g}"
            qual_close_msgs(st, int(pu), f"📐 Квалификация {nick(int(pu))}: {br} ({nick(uid)})")
            send(int(pu), f"✅ Квалификация засчитана по критериям: {br}.")
            return send(uid, f"Записал: {br}.")
        return send(uid, "Эта квалификация уже проверена.")
    if aw.startswith("qfix:"):
        _, sid, pu = aw.split(":")
        st = S["stages"].get(sid)
        run = st["qruns"].get(pu) if st else None
        try:
            score = float(text.replace(",", ".").strip())
        except ValueError:
            u["aw"] = aw
            return send(uid, "Нужно число:")
        if run and run["st"] == "wait":
            run.update(score=score, st="ok", judge=uid, fixed=True)
            qual_close_msgs(st, int(pu), f"✏️ Квалификация {nick(int(pu))}: исправлено на {score:g} ({nick(uid)})")
            qual_post(st, f"✅ {nick(int(pu))}: {score:g} — засчитано, судья исправил счёт ({nick(uid)})")
            send(int(pu), f"✅ Квалификация засчитана, судья исправил счёт: {score:g}.")
        return
    send(uid, "Не понял. /menu — главное меню.")


def judge_note(st, j):
    # пометка в списке судей: едет ли он пилотом и есть ли исключение
    o, w = solo_of(st, (j,)), ride_status(st, j)
    if o:
        return f" — {'едет пилотом' if w else 'может и ехать'} в виде исключения: его пары судит соло {nick(o)}"
    return f" — ⚠️ ещё и пилот этапа ({w}): судить и ехать на одном этапе нельзя" if w else ""


def solo_candidates(uid, st):
    # кому организатор-судья может разрешить и судить, и ехать: пары такого судьи он судит соло
    if uid not in st["judges"] or not is_org(uid):
        return []
    return [j for j in st["judges"] if j != uid and not solo_of(st, (j,))]


def judges_menu(uid, st):
    rows = [[b(f"✖️ {nick(j)}", f"sj:{st['id']}:rm:{j}")] for j in st["judges"]]
    if solo_candidates(uid, st):
        rows.append([b("🔓 Судья едет пилотом — исключение", f"sj:{st['id']}:sol")])
    rows += [[b("➕ Добавить судью", f"sj:{st['id']}:add")], [b("⬅️ К этапу", f"sm:{st['id']}")]]
    send(uid, f"👨‍⚖️ Судьи · {sname(st)} · нужно: {st['jn']}\n"
              + ("\n".join(f"• {mention(j)}" + judge_note(st, j) for j in st["judges"]) or "Пока никого."), kb(rows))


def car_menu(uid):
    has = bool(S["content"]["car"]["photos"])
    rows = [[b("📤 Заменить фото", "rc:new")], [b("📐 Таблица автопроверки", "rc:tbl")]]
    if has:
        rows.append([b("↩️ Вернуть картинку из PDF", "rc:reset")])
    rows.append([b("⬅️ Назад", "m:org")])
    send(uid, "🚗 Регламент авто — главная картинка на странице «Регламент» в приложении.\n\n"
              + ("Сейчас стоит фото, которое ты прислал." if has else "Сейчас стоит картинка из PDF регламента.")
              + "\n\nЛучше присылать файлом (без сжатия) — так таблица будет чётче.", kb(rows))


def car_photo_id(msg):
    if msg.get("photo"):
        return msg["photo"][-1]["file_id"]
    d = msg.get("document") or {}
    if (d.get("mime_type") or "").startswith("image/"):
        return d.get("file_id")
    return None


def content_menu(uid, page):
    c = S["content"][page]
    name = "Регламент" if page == "rules" else "О чемпионате"
    rows = [[b("✏️ Текст", f"ct:{page}:text"), b("🖼 Добавить фото", f"ct:{page}:photo")]]
    rows += [[b(f"🗑 Фото {i + 1}", f"ct:{page}:rm:{i}") for i in range(len(c["photos"]))][:8]]
    rows.append([b("⬅️ Назад", "m:org")])
    send(uid, f"📜 {name}\n\n{(c['text'] or 'Текста пока нет.')[:1500]}\n\nФото: {len(c['photos'])}", kb(rows))


# ---------- Сообщения ----------
def video_of(msg):
    v = msg.get("video") or {}
    d = msg.get("document") or {}
    if not v and (d.get("mime_type") or "").startswith("video/"):
        v = d
    return v.get("file_id"), v.get("file_unique_id") or v.get("file_id")


def used_video(vu):
    return vu in S["vids"]


def mark_videos(*vus):
    S["vids"].extend(x for x in vus if x and x not in S["vids"])
    del S["vids"][:-3000]


_greet = {"t": 0}


def group_links():
    return [[url_btn("🤖 Бот чемпионата", f"https://t.me/{BOT_USERNAME}") if BOT_USERNAME else None, url_btn("📱 Приложение", APP_URL)]]


def group_msg(msg, chat, frm):
    # бот в чате или группе: команды для всех, подключение чата владельцем и приветствие новичков
    cid = chat.get("id")
    th = msg.get("message_thread_id") if msg.get("is_topic_message") else None

    def gsend(c_, t_, m_=None):  # ответы — в ту же тему, где спросили
        return send(c_, t_, m_, th)
    gtext = (msg.get("text") or "").strip()
    cmd = gtext.split(" ")[0].lower()
    if "@" in cmd:  # /top@другой_бот — не нам
        cmd, to_ = cmd.split("@", 1)
        if BOT_USERNAME and to_ != BOT_USERNAME.lower():
            return
    joined = [m for m in msg.get("new_chat_members", []) if not m.get("is_bot")]
    ch = S.get("channel") or {}
    if joined and ch.get("id") == cid:
        if time.time() - _greet["t"] > 120:  # не чаще раза в 2 минуты — без спама при массовом входе
            _greet["t"] = time.time()
            names = ", ".join(m.get("first_name") or m.get("username") or "пилот" for m in joined[:5])
            tp = ch.get("topics") or {}
            gsend(cid, f"👋 {names}, добро пожаловать в чат {TITLE}!\n"
                      + ("Объявления этапов — в теме «Новости», решения судей — в «Судейское решение», наборы в клубы — в «Клубы», "
                         "болтать — в «Общение». " if tp else "Здесь объявления этапов, сетки и итоги. ")
                      + "Стать пилотом и записаться на этап — в боте, сетки и таблицы — в приложении. Команды: /stages, /live, /top.",
                 kb(group_links()))
        return
    if not frm or not cmd.startswith("/"):
        return
    if cmd == "/setchat":
        if not is_owner(frm["id"]):
            return gsend(cid, "Подключить чат может только владелец чемпионата.")
        return set_channel(frm["id"], cid, chat.get("title"), "channel" if chat.get("type") == "channel" else "chat",
                           chat.get("username"), reply_to=cid, thread=th)
    if cmd == "/topic":
        if not is_owner(frm["id"]):
            return gsend(cid, "Настраивать темы может только владелец чемпионата.")
        if ch.get("id") != cid:
            return gsend(cid, "Сначала подключи этот чат: /setchat.")
        arg = gtext.split(" ", 1)[1].strip().lower() if " " in gtext else ""
        tps = ch.setdefault("topics", {})
        if arg in TOPIC_KINDS:
            if th:
                tps[arg] = th
            else:
                tps.pop(arg, None)
            log(frm["id"], f"тема чата для «{arg}»: {th or 'общий чат'}")
        return gsend(cid, "🧵 Темы для сообщений бота:\n" + "\n".join(
            f"• {k} — {v}: " + (f"тема {tps[k]}" if tps.get(k) else ("общий чат" if k == "news" else "не публикуется")) for k, v in TOPIC_KINDS.items())
            + "\n\nЧтобы назначить — напиши в нужной теме /topic news, /topic judge или /topic clubs.")
    if cmd == "/top":
        return gsend(cid, top_text(), kb([[url_btn("📱 Все таблицы", APP_URL)]]))
    if cmd in ("/stages", "/stage"):
        sts = stage_list(["reg", "qual", "run"]) or stage_list(["done"])[-1:]
        if not sts:
            return gsend(cid, "Этапов пока нет — следите за объявлениями.", kb(group_links()))
        st = sts[0]
        rows = links(st["id"] if st["state"] == "reg" and not st.get("closed") else None)
        return gsend(cid, stage_desc(st) + (f"\n\n{days_text(st)}" if st.get("days") else ""), kb(rows))
    if cmd in ("/live", "/pairs"):
        st = next(iter(stage_list(["run"])), None)
        if not st:
            return gsend(cid, "Сейчас пары не едут. Ближайший этап — /stages.")
        open_m = [m for m in st["matches"] if m["open"] and not m["done"] and not m["bye"]]
        done = sum(1 for m in st["matches"] if m["done"] and not m["bye"])
        total = sum(1 for m in st["matches"] if not m["bye"])
        lines = [f"• {m['name']}: {nick(m['pa'])} vs {nick(m['pb'])} — {'у судей' if try_open(m) else 'катают'}" for m in open_m[:15]]
        return gsend(cid, f"📡 {sname(st)} · решено пар {done} из {total}\n\n" + ("\n".join(lines) or "Открытых пар нет — ждём следующий раунд."),
                    kb([[url_btn("📱 Сетка в приложении", APP_URL)]]))
    if cmd == "/app":
        return gsend(cid, "📱 Сетки, таблицы, страницы клубов и регламент — в приложении чемпионата.", kb(group_links()))
    if cmd in ("/help", "/start"):
        tp = (S.get("channel") or {}).get("topics") or {}
        return gsend(cid, f"🏁 {TITLE}\n\n/stages — текущий этап и регистрация\n/live — какие пары едут сейчас\n/top — таблица сезона\n"
                         "/app — приложение\n\nСтать пилотом, записаться, сдать заезд — в личке бота."
                         + ("\nОбъявления — в теме «Новости», решения судей — в «Судейское решение», наборы в клубы — в «Клубы»." if tp else ""),
                    kb(group_links()))
    if BOT_USERNAME and BOT_USERNAME.lower() in gtext.lower():
        gsend(cid, f"Всё про чемпионат — в личке: https://t.me/{BOT_USERNAME}")


def handle(msg):
    chat = msg.get("chat", {})
    frm = msg.get("from")
    if not frm or chat.get("type") != "private":
        return group_msg(msg, chat, frm)
    uid = frm["id"]
    remember(frm)
    u = user(uid)
    text = msg.get("text") or ""
    vid, vuid = video_of(msg)
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower() if text.startswith("/") else ""
    if cmd == "/cancel":
        u.pop("aw", None)
        u.pop("as", None)
        u.pop("up", None)
        u.pop("qf", None)
        return send(uid, "Отменено.")
    aw = u.get("aw", "")
    # фото и видео, которых ждём от организатора
    if aw.startswith("car:"):  # фото машины на этап
        st_ = S["stages"].get(aw.split(":")[1])
        if not st_:
            u.pop("aw", None)
        elif msg.get("photo"):
            u.pop("aw", None)
            return stage_car_set(uid, st_, {"ph": msg["photo"][-1]["file_id"], "name": (msg.get("caption") or "").strip()[:40]})
        elif ((msg.get("document") or {}).get("mime_type") or "").startswith("image/"):
            return send(uid, "Пришли картинкой, а не файлом — так судьи увидят фото рядом с видео.")
        elif text and not text.startswith("/"):
            return send(uid, "Нужна именно фотография машины. Модель можно написать в подписи к фото. Отмена — /cancel.")
    if aw == "pphoto" and msg.get("photo") and pilot(uid):
        u.pop("aw", None)
        pilot(uid)["photo"] = {"k": f"p{next_id('img')}", "f": msg["photo"][-1]["file_id"]}
        send(uid, "📸 Фото машины сохранено — оно в твоём профиле в приложении.")
        return card_menu(uid)
    if aw == "chn_set" and is_owner(uid):
        ch = msg.get("forward_from_chat") or (msg.get("forward_origin") or {}).get("chat")
        t_ = text.strip()
        if not ch and (t_.startswith("@") or "t.me/" in t_):
            ref = "@" + t_.split("t.me/")[-1].split("/")[0].split("?")[0].lstrip("@") if "t.me/" in t_ else t_.split()[0]
            ch = api("getChat", {"chat_id": ref}).get("result")
        if isinstance(ch, dict) and ch.get("type") in ("channel", "group", "supergroup"):
            return set_channel(uid, ch["id"], ch.get("title"), "channel" if ch["type"] == "channel" else "chat", ch.get("username"))
        if ch or t_.startswith("@") or "t.me/" in t_:
            return send(uid, "Бот не видит этот чат или канал. Сначала добавь бота туда, потом пришли адрес ещё раз — или напиши /setchat прямо в чате.")
    if aw == "car_photo" and uid == CAR_ADMIN and car_photo_id(msg):
        u.pop("aw", None)
        S["content"]["car"]["photos"] = [{"k": f"c{next_id('img')}", "f": car_photo_id(msg)}]
        send(uid, "✅ Фото регламента авто обновлено — в приложении уже новое.\n\n"
                  "Если цифры в таблице поменялись — обнови и таблицу автопроверки, по ней бот проверяет машины пилотов.",
             kb([[b("📐 Таблица автопроверки", "rc:tbl")]]))
        return car_menu(uid)
    if aw.startswith("ct_photo:") and msg.get("photo"):
        page = aw.split(":")[1]
        S["content"][page]["photos"].append({"k": str(next_id("img")), "f": msg["photo"][-1]["file_id"]})
        return send(uid, "🖼 Фото добавлено. Можно ещё, или /done.")
    if aw.startswith("tz_video:") and vid:
        _, sid, k = aw.split(":")
        u.pop("aw", None)
        st = S["stages"].get(sid)
        if st:
            st["tz"].setdefault(k, {})["video"] = vid
        return send(uid, "✅ ТЗ сохранено с видео.")
    if vid and u.get("as"):
        st = S["stages"].get(u["as"]["sid"])
        m = mget(st, u["as"]["mid"]) if st else None
        if st and m and st.get("test") and st["state"] == "run" and not m["done"] and is_org(uid):
            return upload_video(uid, st, m, vid, vuid)
        u.pop("as", None)
    if vid:
        st, m = active_for(uid)
        if st and used_video(vuid):
            return send(uid, "⚠️ Это видео уже сдавали в чемпионате. Нужен новый заезд.")
        if not st:
            return send(uid, "Сейчас видео некуда сдать: нет открытой квалификации или пары с тобой.")
        if m is None:  # квалификация
            run = st["qruns"].get(str(uid))
            if run and run["st"] in ("ok", "wait"):
                return send(uid, "Твоя квалификация уже " + ("засчитана." if run["st"] == "ok" else "у судей."))
            u["qf"], u["qfu"], u["aw"] = vid, vuid, f"qscore:{st['id']}"
            return send(uid, "🎥 Видео квалификации получено. Сколько очков в этом заезде? Напиши число:")
        return upload_video(uid, st, m, vid, vuid)
    if cmd == "/start" and arg:
        return deep_start(uid, arg.strip())
    if cmd in ("/start", "/menu"):
        if cmd == "/start" and not pilot(uid):
            send(uid, HELP)
        return home(uid)
    if cmd == "/help":
        return send(uid, HELP)
    if cmd == "/top":
        return send(uid, top_text(), kb([app_row()]))
    if cmd == "/myid":
        return send(uid, f"Твой Telegram ID: {uid}")
    if cmd == "/club":
        return club_menu(uid)
    if cmd == "/stages":
        return stages_menu(uid)
    if cmd == "/duel":
        return duel_menu(uid)
    if cmd == "/judge":
        if not any(uid in st["judges"] for st in stage_list(["reg", "qual", "run"])) and \
                not any(uid in d["judges"] for d in S.get("duels", {}).values() if d["state"] == "run"):
            return send(uid, "Ты не судья ни одного идущего этапа.")
        return judge_resend(uid)
    if cmd == "/carphoto" and uid == CAR_ADMIN:
        return car_menu(uid)
    if cmd == "/admin" and is_org(uid):
        return org_menu(uid)
    if aw and text:
        return on_text(msg, uid, aw, text)
    send(uid, "Меню — /menu, помощь — /help.")


def deep_start(uid, arg):
    parts = arg.split("_")
    if parts[0] == "joinc" and len(parts) == 2:
        c = S["clubs"].get(parts[1])
        if not c:
            return send(uid, "Такого клуба уже нет.")
        if not pilot(uid):
            return send(uid, "Сначала стань пилотом: /menu → «Стать пилотом», потом снова нажми «Хочу в клуб».")
        if uid in c["members"]:
            return send(uid, f"Ты уже в клубе {c['name']}.")
        if not (c.get("page") or {}).get("recruit"):
            return send(uid, f"Клуб {c['name']} сейчас не набирает пилотов.")
        return send(uid, f"Отправить заявку в клуб {c['name']}? Капитан {nick(c['leader'])} получит её и решит."
                         + (f"\n\nСейчас ты в клубе {club_of(uid)['name']} — если примут, перейдёшь, очки уйдут с тобой." if club_of(uid) else ""),
                    kb([[b("📝 Отправить заявку", f"cl:req:{c['id']}")]]))
    if parts[0] == "tz" and len(parts) == 3 and parts[1] in S["stages"]:
        return send_tz(uid, S["stages"][parts[1]], parts[2])
    if parts[0] == "rg" and len(parts) == 2:
        return reg_start(uid, parts[1])
    if parts[0] == "w" and len(parts) == 3 and parts[1] in S["stages"]:
        st = S["stages"][parts[1]]
        m = mget(st, parts[2])
        done = [t for t in (m["tries"] if m else []) if t["res"] in ("a", "b", "omt")]
        if not done:
            return send(uid, "Видео этой пары пока нет.")
        send_cars(uid, st, m)
        for i, t in enumerate(done):
            api("sendMediaGroup", {"chat_id": uid, "media": [
                {"type": "video", "media": t["v"][0], "caption": f"{m['name']} · попытка {i + 1}: ведёт {side_name(m, 'a')}"},
                {"type": "video", "media": t["v"][1], "caption": f"ведёт {side_name(m, 'b')}"}]})
            send(uid, f"Решение: {choice_name(m, t['res'])}\n" + "\n".join(f"• {nick(int(j))}: {choice_name(m, v)}"
                                                                          for j, v in t["votes"].items()))
        pr = m.get("protest")
        if pr and pr.get("res") in ("keep", "flip"):
            send(uid, f"📣 Протест {nick(pr['by'])}: " + (f"принят — решение изменено, побеждает {nick(m['w'])}" if pr["res"] == "flip"
                                                          else "отклонён — решение осталось") + "\n"
                 + "\n".join(f"• {nick(int(j))}: {PR_VOTES.get(v, v)}" for j, v in pr["votes"].items()))
        return
    if parts[0] == "club":
        return club_menu(uid)
    if parts[0] == "pair":
        return my_pair(uid)
    if parts[0] == "judge":
        return judge_resend(uid)
    if parts[0] == "duel":
        return duel_menu(uid)
    if parts[0] == "org" and is_org(uid):
        return org_menu(uid)
    home(uid)


# ---------- Кнопки ----------
def handle_cb(cq):
    uid = cq["from"]["id"]
    remember(cq["from"])
    data = cq.get("data", "")
    p = data.split(":")
    msg = cq.get("message") or {}
    k = p[0]
    if k == "m":
        answer(cq)
        if p[1] == "pilot":
            user(uid)["aw"] = "nick"
            return send(uid, "Напиши свой ник в игре (как в CarX):")
        if p[1] == "card":
            return card_menu(uid)
        if p[1] == "spec" and pilot(uid):
            user(uid)["aw"] = "spec"
            return send(uid, "📏 Напиши вес машины и колёса одной строкой, как в игре.\n\n"
                             "Одинаковые колёса: 1250 275/35 R18\nРазные: 1250 265/35 R18 275/35 R18 (сначала перед, потом зад)\n\n"
                             "Бот сразу сверит с колёсным регламентом.")
        if p[1] in ("num", "car", "pphoto") and pilot(uid):
            user(uid)["aw"] = p[1]
            return send(uid, {"num": "Напиши свой гоночный номер (1–999):", "car": "Какая у тебя машина? (до 40 символов)",
                              "pphoto": "Пришли фото своей машины (лучше в ливрее) одним фото."}[p[1]])
        if p[1] == "pair":
            return my_pair(uid)
        if p[1] == "duel":
            return duel_menu(uid)
        return {"stages": stages_menu, "club": club_menu, "help": lambda x: send(x, HELP),
                "org": lambda x: org_menu(x) if is_org(x) else None}.get(p[1], home)(uid)
    if k == "rgcar":  # машина на этап: та же, что в прошлый раз, или новое фото
        st = S["stages"].get(p[1])
        if not st or st["state"] not in ("reg", "qual", "run"):
            return answer(cq, "Этот этап уже закончился.", True)
        if len(p) > 2 and p[2] == "last":
            last = last_car(uid, st)
            if not last:
                return answer(cq, "Прошлой машины нет — пришли фото.", True)
            user(uid).pop("aw", None)
            answer(cq)
            return stage_car_set(uid, st, dict(last))
        answer(cq)
        return ask_car(uid, st)
    if k in ("rg", "ul"):
        st = S["stages"].get(p[1])
        if k == "rg":
            return reg_start(uid, p[1], cq)
        if st and st["state"] == "reg" and uid in st.get("wait", []):
            st["wait"].remove(uid)
            return answer(cq, "Ты вышел из запаса.", True)
        if st and st["state"] == "reg" and uid in st.get("pend", []):
            st["pend"].remove(uid)
            return answer(cq, "Заявка отозвана.", True)
        if st and st["state"] == "reg" and uid in st["reg"]:
            st["reg"].remove(uid)
            vacancy(st, uid)
            return answer(cq, "Ты выписан с этапа.", True)
        return answer(cq, "Выписаться уже нельзя.", True)
    if k == "rgc":
        c = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
        if not c:
            return answer(cq, "Ты не капитан клуба.", True)
        if len(c["members"]) > CLUB_MAX:  # больше шести — капитан выбирает состав на этап
            answer(cq)
            user(uid).setdefault("rgsel", {}).pop(p[1], None)
            return club_pick(uid, p[1])
        res = [register(u, p[1], quiet=False) for u in c["members"]]
        ask_cars(S["stages"].get(p[1]), c["members"], "👥 Капитан клуба записал тебя на этап.\n", me=uid)
        n_ok, n_pend = sum(r.startswith('✅') for r in res), sum(r.startswith('📝') for r in res)
        return answer(cq, f"Записано из клуба: {n_ok}" + (f", заявок организаторам: {n_pend}" if n_pend else "") + skipped_judges(res), True)
    if k == "rgs":
        c = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
        st = S["stages"].get(p[1])
        if not c or not st:
            return answer(cq, "Ты не капитан клуба.", True)
        sel = user(uid).setdefault("rgsel", {}).setdefault(p[1], [u for u in c["members"] if u in st["reg"] or u in st.get("pend", [])])
        mid = (cq.get("message") or {}).get("message_id")
        if p[2] == "go":
            res = [register(u, p[1], quiet=False) for u in sel if u not in st["reg"] and u not in st.get("pend", [])]
            ask_cars(st, sel, "👥 Капитан клуба записал тебя на этап.\n", me=uid)
            user(uid)["rgsel"].pop(p[1], None)
            n_ok, n_pend = sum(r.startswith('✅') for r in res), sum(r.startswith('📝') for r in res)
            answer(cq, f"Записано: {n_ok}" + (f", заявок организаторам: {n_pend}" if n_pend else "") + skipped_judges(res), True)
            return club_pick(uid, p[1], mid)
        x = int(p[2])
        if x in st["reg"] or x in st.get("pend", []):
            return answer(cq, f"{nick(x)} уже записан — выйти с этапа он может сам в меню.", True)
        if x in st["judges"] and not solo_of(st, (x,)) and x not in sel:
            return answer(cq, f"{nick(x)} — судья этого этапа: судить и ехать на одном этапе нельзя.", True)
        if x in sel:
            sel.remove(x)
        elif len(sel) >= CLUB_MAX:
            return answer(cq, f"Уже выбрано {CLUB_MAX} — сними кого-то.", True)
        elif x in c["members"]:
            sel.append(x)
        answer(cq)
        return club_pick(uid, p[1], mid)
    if k == "tz":
        st = S["stages"].get(p[1])
        answer(cq)
        return send_tz(uid, st, p[2]) if st else None
    if k == "tzm":
        st = S["stages"].get(p[1])
        answer(cq)
        for kind in ("q", "b"):
            if st and st["tz"].get(kind):
                send_tz(uid, st, kind)
        return
    if k == "cl":
        return club_cb(cq, uid, p)
    if k == "up":
        return upload_cb(cq, p[1], p[2] if len(p) > 2 else "")
    if k == "wd":
        return withdraw(cq, p[1], p[2], p[3])
    if k == "jv":
        return judge_vote(cq, p[1], p[2], p[3], p[4])
    if k == "jw":
        return judge_reason(cq, p[1], p[2], p[3], p[4])
    if k == "jx":
        return reject_cb(cq, p[1], p[2], p[3], p[4] if len(p) > 4 else None)
    if k == "dl":
        answer(cq)
        if len(p) > 1 and p[1] == "new":
            if duel_of(uid):
                return duel_menu(uid)
            user(uid)["aw"] = "duel_who"
            return send(uid, "Кого вызываешь? Ник в игре или @ник:")
        d = S.get("duels", {}).get(p[2]) if len(p) > 2 else None
        if not d or d["state"] != "ask" or uid not in (d["a"], d["b"]):
            return send(uid, "Этот вызов уже не актуален.")
        if p[1] == "ok" and uid == d["b"]:
            if in_stage_now(d["a"]) or in_stage_now(d["b"]):
                return send(uid, "Сейчас у кого-то из вас идёт этап — примите дуэль после него.")
            duel_go(d)
            return
        if p[1] == "no":
            d["state"] = "off"
            other = d["a"] if uid == d["b"] else d["b"]
            send(other, f"⚔️ {nick(uid)} " + ("отказался от дуэли." if uid == d["b"] else "отменил вызов."))
            return send(uid, "Дуэль отменена.")
        return
    if k == "ci":
        st = S["stages"].get(p[1])
        if not st or uid not in st["reg"] or st["state"] not in ("reg", "qual", "run"):
            return answer(cq, "Ты не в списке этого этапа.", True)
        if uid not in st.setdefault("ci", []):
            st["ci"].append(uid)
        return answer(cq, "✅ Отметил: ты на месте. Удачи на трассе!", True)
    if k == "jq":
        return qual_judge(cq, p[1], int(p[2]), p[3])
    if k == "pr":
        return protest_start(cq, p[1], p[2])
    if k == "pv":
        return protest_vote(cq, p[1], p[2], p[3])
    if k == "jr":
        answer(cq)
        return judge_resend(uid)
    if k == "rc":
        if uid != CAR_ADMIN:
            return answer(cq, "Менять это фото может только владелец.", True)
        answer(cq)
        if len(p) > 1 and p[1] == "new":
            user(uid)["aw"] = "car_photo"
            return send(uid, "Пришли новое фото регламента авто — картинкой или файлом. Отмена — /cancel.")
        if len(p) > 1 and p[1] == "reset":
            S["content"]["car"]["photos"] = []
            send(uid, "↩️ Вернул картинку из PDF регламента.")
        if len(p) > 1 and p[1] == "tbl":
            return send(uid, "📐 Таблица автопроверки (вес · ширина · диаметр · профиль):\n\n" + rules_text(S["car_rules"]),
                        kb([[b("✏️ Изменить", "rc:tbledit"), b("↩️ Как в PDF", "rc:tbldef")], [b("⬅️ Назад", "rc")]]))
        if len(p) > 1 and p[1] == "tbledit":
            user(uid)["aw"] = "car_rules"
            return send(uid, "Пришли таблицу целиком, по строке на вес. Сейчас так (можно скопировать и поправить):\n\n"
                        + rules_text(S["car_rules"]))
        if len(p) > 1 and p[1] == "tbldef":
            S["car_rules"] = json.loads(json.dumps(CAR_RULES))
            send(uid, "↩️ Таблица как в PDF.")
        return car_menu(uid)
    if not is_org(uid):
        return answer(cq, "Это для организаторов.", True)
    return org_cb(cq, uid, p)


def club_cb(cq, uid, p):
    own = next((x for x in S["clubs"].values() if x["leader"] == uid), None)
    act = p[1]
    if act == "new":
        if own:
            return answer(cq, "У тебя уже есть клуб.", True)
        user(uid)["aw"] = "club_name"
        answer(cq)
        return send(uid, "Название клуба:")
    if act in ("add", "ren", "rm", "me", "cap", "cap1", "cap2", "capc") and not own:
        return answer(cq, "Ты не капитан клуба.", True)
    if act == "add":
        user(uid)["aw"] = "club_add"
        answer(cq)
        return send(uid, "Напиши @ник пилота в Телеграме (он должен уже быть пилотом в боте):")
    if act == "ren":
        user(uid)["aw"] = "club_rename"
        answer(cq)
        return send(uid, "Новое название клуба:")
    if act == "me":
        if not pilot(uid):
            return answer(cq, "Сначала стань пилотом.", True)
        res = move_start(uid, own["id"], uid)
        answer(cq, res, True)
        return club_menu(uid)
    if act == "rm":
        x = int(p[2])
        if x in own["members"]:
            own["members"].remove(x)
            if pilot(x):
                pilot(x)["club"] = None
            send(x, f"👥 Капитан убрал тебя из клуба {own['name']}. Твои очки остаются у тебя.")
            log(uid, f"{nick(x)} убран из клуба {own['name']}")
        answer(cq)
        return club_menu(uid)
    if act == "leave":
        c = club_of(uid)
        if c:
            c["members"] = [x for x in c["members"] if x != uid]
            pilot(uid)["club"] = None
            send(c["leader"], f"👥 {nick(uid)} вышел из клуба {c['name']}.")
            log(uid, f"вышел из клуба {c['name']}")
        return answer(cq, "Ты вышел из клуба. Очки остаются у тебя, у клуба они пропадают.", True)
    if act == "cap":
        answer(cq)
        rows = [[b(f"👑 {nick(x)}", f"cl:cap1:{x}")] for x in own["members"] if x != uid]
        return send(uid, f"👑 Кому передать капитанство клуба {own['name']}? Можно выбрать только пилота из состава.",
                    kb(rows + [[b("✖️ Отмена", "cl:capx")]]))
    if act == "cap1":
        x = int(p[2])
        if x not in own["members"] or x == uid:
            return answer(cq, "Этого пилота нет в составе.", True)
        answer(cq)
        return send(uid, f"⚠️ Предупреждение 1 из 2\n\nТы передаёшь клуб {own['name']} пилоту {nick(x)}. После этого ты:\n"
                         "• перестанешь быть капитаном;\n• не сможешь добавлять и убирать пилотов, записывать клуб на этапы, "
                         "оформлять страницу клуба и принимать заявки;\n"
                         + ("• останешься в составе обычным пилотом.\n" if uid in own["members"] else "• не будешь в составе клуба.\n")
                         + "\nВернуть права сможет только новый капитан или организатор. Продолжить?",
                    kb([[b("⚠️ Да, продолжить", f"cl:cap2:{x}"), b("✖️ Отмена", "cl:capx")]]))
    if act == "cap2":
        x = int(p[2])
        if x not in own["members"] or x == uid:
            return answer(cq, "Этого пилота нет в составе.", True)
        answer(cq)
        user(uid)["aw"] = f"cl_cap:{own['id']}:{x}"
        return send(uid, f"⚠️ Предупреждение 2 из 2 — последнее\n\nЧтобы подтвердить передачу клуба пилоту {nick(x)}, "
                         f"напиши название клуба точно так: {own['name']}\n\nПотом {nick(x)} должен сам принять капитанство. Отмена — /cancel.")
    if act == "capx":
        user(uid).pop("aw", None)
        return answer(cq, "Передача отменена — ты остаёшься капитаном.", True)
    if act == "capc":
        cap = own.pop("cap", None)
        if cap:
            send(cap["to"], f"👑 {nick(uid)} отменил передачу капитанства клуба {own['name']}.")
        answer(cq, "Передача отменена.", True)
        return club_menu(uid)
    if act in ("capa", "capd"):
        c = S["clubs"].get(p[2])
        cap = (c or {}).get("cap")
        if not c or not cap or cap["to"] != uid or c["leader"] != cap["from"] or time.time() - cap["t"] > CAP_TTL:
            return answer(cq, "Это предложение уже не действует.", True)
        edit(uid, (cq.get("message") or {}).get("message_id"),
             f"{'✅ Ты принял' if act == 'capa' else '❌ Ты отказался от'} капитанства клуба {c['name']}.")
        if act == "capd":
            c.pop("cap", None)
            send(cap["from"], f"👑 {nick(uid)} отказался стать капитаном клуба {c['name']}. Ты остаёшься капитаном.")
            return answer(cq)
        res = club_transfer(c, uid, uid)
        return answer(cq, "Ты капитан!" if res == "ok" else res, True)
    if act in ("mvok", "mvno"):
        x = int(p[2])
        mv = S.get("moves", {}).get(str(x))
        frm = S["clubs"].get(mv["from"]) if mv else None
        if not mv or not frm or time.time() - mv["t"] > MOVE_TTL or x not in frm["members"]:
            return answer(cq, "Этот переход уже не актуален.", True)
        if uid != frm["leader"]:
            return answer(cq, "Решает капитан клуба, в котором сейчас пилот.", True)
        S["moves"].pop(str(x), None)
        to = S["clubs"].get(mv["to"])
        edit(uid, (cq.get("message") or {}).get("message_id"),
             f"{'✅ Отпустил' if act == 'mvok' else '❌ Не отпустил'}: {nick(x)} → {to['name'] if to else 'клуб'}")
        if act == "mvno":
            send(x, f"❌ Капитан клуба {frm['name']} не отпустил тебя в {to['name'] if to else 'другой клуб'}.")
            if to:
                send(to["leader"], f"🔁 Капитан клуба {frm['name']} не отпустил {nick(x)}.")
            log(uid, f"не отпустил {nick(x)} из {frm['name']}")
            return answer(cq)
        res = move_finish(x, mv["to"], uid) if to else "Клуба уже нет."
        send(x, res if res.startswith("✅") else f"Капитан клуба {frm['name']} тебя отпустил. {res}")
        if to:
            send(to["leader"], f"🔁 Капитан клуба {frm['name']} отпустил {nick(x)}." + ("" if res.startswith("✅") else f" {res}"))
        log(uid, f"отпустил {nick(x)} из {frm['name']}")
        return answer(cq)
    if act == "mvx":
        mv = S.get("moves", {}).pop(str(uid), None)
        if mv:
            for cid_ in (mv["from"], mv["to"]):
                c_ = S["clubs"].get(cid_)
                if c_:
                    send(c_["leader"], f"🔁 {nick(uid)} передумал переходить.")
        answer(cq, "Переход отменён.", True)
        return club_menu(uid)
    if act == "req":
        c = S["clubs"].get(p[2])
        if not c or not pilot(uid):
            return answer(cq, "Клуба нет или ты ещё не пилот.", True)
        if uid in c["members"]:
            return answer(cq, "Ты уже в этом клубе.", True)
        if not (c.get("page") or {}).get("recruit"):
            return answer(cq, "Клуб сейчас не набирает пилотов.", True)
        req_ = c.setdefault("req", [])
        if uid in req_:
            return answer(cq, "Заявка уже у капитана.", True)
        req_.append(uid)
        p_ = pilot(uid)
        tot = season_points()
        send(c["leader"], f"📝 {mention(uid)} хочет в клуб {c['name']}.\n"
                          f"Номер: {('#' + str(p_['num'])) if p_.get('num') else '—'} · машина: {p_.get('car') or '—'} · очки сезона: {tot.get(str(uid), 0)}"
                          + (f"\nСейчас в клубе {club_of(uid)['name']}." if club_of(uid) else ""),
             kb([[b("✅ Принять", f"cl:acc:{c['id']}:{uid}"), b("❌ Отклонить", f"cl:dec:{c['id']}:{uid}")]]))
        log(uid, f"заявка в клуб {c['name']}")
        return answer(cq, "Заявка отправлена капитану.", True)
    if act in ("acc", "dec"):
        c = S["clubs"].get(p[2])
        x = int(p[3]) if len(p) > 3 else 0
        if not c or uid != c["leader"]:
            return answer(cq, "Решает капитан клуба.", True)
        if x not in c.get("req", []):
            return answer(cq, "Эту заявку уже рассмотрели.", True)
        c["req"].remove(x)
        if act == "acc":
            res = move_start(x, c["id"], uid)
            send(x, res if res.startswith(("✅", "⏳")) else f"Капитан клуба {c['name']} принял заявку. {res}")
        else:
            send(x, f"Капитан клуба {c['name']} отклонил заявку.")
        edit(uid, (cq.get("message") or {}).get("message_id"), f"{'✅ Принят' if act == 'acc' else '❌ Отклонён'}: {nick(x)} · клуб {c['name']}")
        return answer(cq)
    if act in ("ok", "no"):
        c = S["clubs"].get(p[2])
        if not c:
            return answer(cq, "Клуба уже нет.", True)
        if act == "no":
            send(c["leader"], f"👥 {nick(uid)} отказался вступать в {c['name']}.")
            return answer(cq, "Отказано.")
        return answer(cq, move_start(uid, p[2], uid), True)
    answer(cq)


def org_club_card(uid, c):
    cap = c.get("cap")
    tot = season_points()
    send(uid, f"👥 {c['name']}\nКапитан: {nick(c['leader'])}" + ("" if c["leader"] in c["members"] else " (не в составе)")
         + f"\nПилотов: {len(c['members'])} · очки клуба: {club_points(c['id'], tot)}\n"
         + ("\n".join(f"• {nick(x)}{' 👑' if x == c['leader'] else ''} — {tot.get(str(x), 0)} очк." for x in c["members"]) or "Состав пуст")
         + (f"\n\n⏳ Капитан предложил передать клуб {nick(cap['to'])} — ждём ответа." if cap and time.time() - cap["t"] < CAP_TTL else ""),
         kb([[b("👑 Передать капитанство", f"oc:cap:{c['id']}")],
             [b("✏️ Переименовать", f"oc:ren:{c['id']}"), b("➕ Добавить пилота", f"oc:add:{c['id']}")],
             [b("➖ Убрать пилота", f"oc:rmm:{c['id']}"), club_page_btn(c, "🎨 Страница")],
             [b("🗑 Удалить клуб", f"oc:ask:{c['id']}")], [b("⬅️ К клубам", "oc:list")]]))


def org_cb(cq, uid, p):
    k = p[0]
    u = user(uid)
    if k == "stl":  # все этапы, по 15 на страницу, новые сверху
        answer(cq)
        sts, pg = stage_list()[::-1], int(p[1]) if len(p) > 1 else 0
        part = sts[pg * 15:(pg + 1) * 15]
        rows = [[b(f"{'📝' if st['state'] == 'draft' else '🧪' if st.get('test') else '🏁'} {st['title']} · {STATE_RU[st['state']]}", f"sm:{st['id']}")]
                for st in part]
        nav = [b("⬅️ Новее", f"stl:{pg - 1}") if pg > 0 else None, b("Старше ➡️", f"stl:{pg + 1}") if len(sts) > (pg + 1) * 15 else None]
        return send(uid, f"📚 Все этапы: {len(sts)} · страница {pg + 1}. Нажми на этап — там же его можно удалить.",
                    kb(rows + [nav, [b("⬅️ Назад", "m:org")]]))
    if k == "tst":  # удалить все тестовые этапы разом
        answer(cq)
        tests = [st for st in stage_list() if st.get("test")]
        if len(p) > 1 and p[1] == "ok":
            for st in tests:
                stage_delete(uid, st)
            send(uid, f"🧹 Удалено тестовых этапов: {len(tests)}.")
            return org_menu(uid)
        if not tests:
            return send(uid, "Тестовых этапов нет.", kb([[b("⬅️ Назад", "m:org")]]))
        return send(uid, f"🧹 Удалить все тестовые этапы ({len(tests)})?\n" + "\n".join(f"• {st['title']} · {STATE_RU[st['state']]}" for st in tests)
                    + "\n\nОчков в них нет. Если какой-то идёт, его участникам придёт сообщение об отмене. Вернуть будет нельзя.",
                    kb([[b("🗑 Да, удалить все", "tst:ok"), b("✖️ Нет", "m:org")]]))
    if k == "tr":
        x, cid = int(p[1]), p[2]
        if p[3] == "ok":
            res = join_club(x, cid, uid)
            send(x, res)
            return answer(cq, res, True)
        send(x, "❌ Организатор не разрешил переход в другой клуб посреди сезона.")
        return answer(cq, "Отказано.")
    if k == "st":
        u["draft"] = {"title": f"Этап {S['seq'].get('stage', 0) + 1}", "date": "", "size": 32, "de": False, "qual": True, "jn": 3, "dl": 0, "pw": 0,
                      "test": False, "appr": False, "cls": "proam", "track": "", "car": CAR_REQ_DEFAULT}
        answer(cq)
        return send(uid, draft_text(u["draft"]), draft_kb(u["draft"]))
    if k == "sd":
        d = u.get("draft")
        if not d:
            return answer(cq, "Черновик потерялся — начни заново.", True)
        act = p[1]
        if act == "size":
            d["size"] = SIZES[(SIZES.index(d["size"]) + 1) % len(SIZES)]
        elif act in ("de", "qual"):
            d[act] = not d[act]
        elif act == "jn":
            d["jn"] = 1 if d["jn"] == 3 else 3
        elif act == "dl":
            d["dl"] = DL_OPTS[(DL_OPTS.index(d.get("dl", 0)) + 1) % len(DL_OPTS)]
        elif act == "pw":
            d["pw"] = PW_OPTS[(PW_OPTS.index(d.get("pw", 0)) + 1) % len(PW_OPTS)]
        elif act in ("test", "appr", "car"):
            d[act] = not d.get(act)
        elif act == "cls":
            order = list(CLASSES)
            d["cls"] = order[(order.index(d.get("cls") or "proam") + 1) % len(order)]
        elif act in ("title", "date", "track"):
            u["aw"] = f"draft_{act}"
            answer(cq)
            return send(uid, "Название этапа:" if act == "title" else TRACK_ASK if act == "track" else
                        "Дата и время старта по Москве, например: 25.11 19:00 или 25 ноября 19:00")
        elif act == "no":
            u.pop("draft", None)
            answer(cq)
            return org_menu(uid)
        elif act == "ok":
            u.pop("draft", None)
            if d.get("edit"):
                st = S["stages"].get(d["edit"])
                if not st or st["state"] not in ("draft", "reg"):
                    return answer(cq, "Этап уже начался — время на заезд и протесты меняются в меню этапа: кнопки ⏳ и 📣.", True)
                if d.get("start") != st.get("start"):
                    st["rem"] = {}  # время старта поменялось — напоминания пойдут заново
                st.update({x: d.get(x) for x in ("title", "date", "size", "de", "qual", "jn", "dl", "pw", "test", "appr", "start", "cls", "car")})
                old_track, st["track"] = st.get("track", ""), d.get("track") or ""
                log(uid, f"{st['title']}: изменены настройки")
                if st["state"] == "reg":
                    fill_from_wait(st, uid, f"сетку увеличили до топ-{st['size']}")
                if st["track"] != old_track:
                    track_changed(uid, st, old_track)
                elif st["state"] == "reg" and st.get("chmid") and S.get("channel") and not st.get("test"):
                    edit(S["channel"]["id"], st["chmid"], reg_post_text(st), kb(links(st["id"])))  # дата или формат в посте регистрации
            else:
                st = new_stage(d)
                log(uid, f"создан {st['title']}")
            answer(cq, "Сохранено")
            return stage_menu(uid, st)
        answer(cq)
        return edit(uid, cq["message"]["message_id"], draft_text(d), draft_kb(d))
    if k == "sm":
        st = S["stages"].get(p[1])
        answer(cq)
        return stage_menu(uid, st) if st else None
    if k == "sj":
        st = S["stages"].get(p[1])
        if not st:
            return answer(cq, "Этапа нет.", True)
        if len(p) > 2 and p[2] == "add":
            u["aw"] = f"judge_add:{st['id']}"
            answer(cq)
            return send(uid, "Напиши @ник судьи в Телеграме — или его ник пилота, или ID из /myid (он должен уже открыть бота):")
        if len(p) > 3 and p[2] == "rm":
            j = int(p[3])
            if j in st["judges"]:
                st["judges"].remove(j)
                for k_ in [k_ for k_, o_ in st.get("solo", {}).items() if k_ == str(j) or o_ == j]:
                    st["solo"].pop(k_)  # исключение держится на обоих: судье-пилоте и организаторе, который судит его пары
                send(j, f"👨‍⚖️ Ты больше не судья: {sname(st)}.")
                log(uid, f"{st['title']}: снят судья {nick(j)}")
        if len(p) > 2 and p[2] == "sol":  # кому разрешить и судить, и ехать
            answer(cq)
            cand = solo_candidates(uid, st)
            if not cand:
                return send(uid, "Исключение делает организатор, который сам судья этого этапа: пары судьи-пилота он судит соло.")
            return send(uid, f"🔓 {sname(st)}: кому разрешить и судить, и ехать?\n"
                             "Его пары будешь судить ты один, соло; остальные пары — все судьи.",
                        kb([[b(f"🔓 {nick(j)}", f"sj:{st['id']}:solo:{j}")] for j in cand] + [[b("⬅️ К судьям", f"sj:{st['id']}")]]))
        if len(p) > 3 and p[2] == "solo":  # исключение: судья едет пилотом, его пары судит соло этот организатор-судья
            x = int(p[3])
            if uid not in st["judges"] or x == uid:
                return answer(cq, "Судить соло пары судьи-пилота может только организатор, который сам судья этого этапа.", True)
            st.setdefault("solo", {})[str(x)] = uid
            if x not in st["judges"]:
                st["judges"].append(x)
                send(x, f"👨‍⚖️ Тебя назначили судьёй: {sname(st)}. В виде исключения ты ещё и едешь: твои пары судит соло {nick(uid)}, "
                        "остальные пары — все судьи. Заезды будут приходить сюда, в личку.")
                judge_resend(x, st["id"], quiet=True)
            else:
                send(x, f"🔓 {sname(st)}: в виде исключения ты можешь и судить, и ехать — твои пары судит соло {nick(uid)}.")
            log(uid, f"{st['title']}: исключение — {nick(x)} судит и едет, его пары судит соло {nick(uid)}")
        answer(cq)
        return judges_menu(uid, st)
    if k == "tze":
        u["aw"] = f"tz_text:{p[1]}:{p[2]}"
        answer(cq)
        return send(uid, f"Пришли текст ТЗ {'квалификации' if p[2] == 'q' else 'парных заездов'} (потом попрошу видео):")
    if k == "ct":
        page = p[1]
        answer(cq)
        if page not in ("rules", "about"):
            return
        if len(p) == 2:
            return content_menu(uid, page)
        if p[2] == "text":
            u["aw"] = f"ct_text:{page}"
            return send(uid, "Пришли новый текст одним сообщением:")
        if p[2] == "photo":
            u["aw"] = f"ct_photo:{page}"
            return send(uid, "Пришли фото (можно несколько). Когда закончишь — /done.")
        if p[2] == "rm":
            ph = S["content"][page]["photos"]
            if int(p[3]) < len(ph):
                ph.pop(int(p[3]))
            return content_menu(uid, page)
    if k == "og" and is_owner(uid):
        answer(cq)
        if p[1] == "add":
            u["aw"] = "org_add"
            return send(uid, "Напиши @ник нового организатора — или его ник пилота, или ID из /myid (он должен уже открыть бота):")
        if p[1] == "rm":
            x = int(p[2])
            if x in S["orgs"]:
                S["orgs"].remove(x)
                send(x, "⚙️ Ты больше не организатор.")
        rows = [[b(f"✖️ {nick(x)}", f"og:rm:{x}")] for x in S["orgs"]] + [[b("➕ Добавить", "og:add")]]
        return send(uid, "👔 Организаторы (владельцы — всегда):\n" + ("\n".join(f"• {mention(x)}" for x in S["orgs"]) or "Пока никого."),
                    kb(rows))
    if k == "ap":
        st = S["stages"].get(p[1])
        x = int(p[2])
        if not st or x not in st.get("pend", []):
            return answer(cq, "Заявка уже рассмотрена.", True)
        if p[3] == "ok":
            res = register(x, st["id"], quiet="approved")
            st["pend"].remove(x)
            send(x, ("✅ Заявка принята! " if res.startswith("✅") else "✅ Заявка принята. " if res.startswith("🪑") else "") + res)
            ask_cars(st, [x])
            if res.startswith("🪑"):
                return answer(cq, f"{nick(x)} — в запасе №{st['wait'].index(x) + 1}: займёт место, если кто-то выйдет.", True)
            if res.startswith("✅"):
                for kind in ("q", "b"):
                    if st["tz"].get(kind):
                        send_tz(x, st, kind)
            return answer(cq, res, True)
        st["pend"].remove(x)
        send(x, f"❌ Заявку на {sname(st)} отклонили.")
        return answer(cq, "Отклонено", True)
    if k == "bn":
        answer(cq)
        if len(p) > 1 and p[1] == "add":
            u["aw"] = "ban"
            return send(uid, "Кого отстранить? Ник в игре или @ник:")
        if len(p) > 2 and p[1] == "rm":
            if S["banned"].pop(p[2], None) is not None:
                send(int(p[2]), f"✅ Тебя вернули в {TITLE}.")
                log(uid, f"возвращён {nick(int(p[2]))}")
        rows = [[b(f"✅ Вернуть {nick(int(x))}", f"bn:rm:{x}")] for x in S["banned"]]
        return send(uid, "⛔ Отстранены от чемпионата:\n" + ("\n".join(f"• {nick(int(x))} — {w}" for x, w in S["banned"].items()) or "никого"),
                    kb(rows + [[b("➕ Отстранить пилота", "bn:add")], [b("⬅️ Назад", "m:org")]]))
    if k == "js":
        answer(cq)
        return send(uid, judge_stats_text(), kb([[b("⬅️ Назад", "m:org")]]))
    if k == "du":
        answer(cq)
        if len(p) > 2 and p[1] == "x":
            d = S["duels"].get(p[2])
            if d and d["state"] in ("ask", "run"):
                d["state"] = "off"
                for x in (d["a"], d["b"]):
                    send(x, f"⚔️ Организаторы отменили {d['title']}.")
        if len(p) > 1 and p[1] == "add":
            u["aw"] = "dj_add"
            return send(uid, "Напиши @ник судьи дуэлей — или его ник пилота, или ID из /myid (он должен уже открыть бота):")
        if len(p) > 2 and p[1] == "rm" and int(p[2]) in S["djudges"]:
            S["djudges"].remove(int(p[2]))
        act = [d for d in S["duels"].values() if d["state"] in ("ask", "run")]
        rows = [[b(f"✖️ {d['title']}", f"du:x:{d['id']}")] for d in act[:15]]
        rows += [[b(f"✖️ судья {nick(j)}", f"du:rm:{j}")] for j in S["djudges"]]
        js = ", ".join(nick(j) for j in S["djudges"]) or "не назначены — решают организаторы"
        return send(uid, f"⚔️ Дуэли: идут {sum(d['state'] == 'run' for d in act)}, ждут ответа {sum(d['state'] == 'ask' for d in act)}.\n"
                         f"Судьи дуэлей: {js}", kb(rows + [[b("➕ Судья дуэлей", "du:add")], [b("⬅️ Назад", "m:org")]]))
    if k == "chn" and is_owner(uid):
        answer(cq)
        if len(p) > 1 and p[1] == "set":
            u["aw"] = "chn_set"
            return send(uid, "Чат: добавь бота в чат (лучше админом — тогда он сможет закреплять регистрацию) и напиши в чате /setchat. "
                             "Или пришли сюда @адрес чата.\n\n"
                             "Канал: добавь бота администратором с правом публиковать и перешли сюда любой пост из канала или его @адрес.\n\nОтмена — /cancel.")
        if len(p) > 1 and p[1] == "off":
            S["channel"] = None
            send(uid, "Отключено — бот больше ничего туда не публикует.")
        if len(p) > 1 and p[1] == "test":
            ok = post_channel(f"🏁 {TITLE}: бот на связи. Здесь будут регистрация, сетки и итоги этапов.", links())
            send(uid, "✅ Тестовый пост опубликован." if ok else "Не получилось опубликовать — проверь, что бот есть в чате (или админ в канале).")
        return channel_menu(uid)
    if k == "bk" and is_owner(uid):
        answer(cq, "Отправляю…")
        return backup(uid)
    if k == "wn":
        answer(cq)
        if len(p) > 1 and p[1] == "add":
            u["aw"] = "warn"
            return send(uid, "Кому предупреждение? Ник в игре или @ник:")
        if len(p) > 2 and p[1] == "rm":
            ws = S.get("warns", {}).get(p[2], [])
            cur = [w for w in ws if w.get("season", 1) == cur_season()]
            if cur:
                ws.remove(cur[-1])
                send(int(p[2]), "✅ Организаторы сняли с тебя последнее предупреждение.")
        rows, lines = [], []
        for x, ws in S.get("warns", {}).items():
            cur = [w for w in ws if w.get("season", 1) == cur_season()]
            if cur:
                lines.append(f"• {nick(int(x))}: {len(cur)} — " + "; ".join(w["why"] for w in cur))
                rows.append([b(f"↩️ Снять у {nick(int(x))}", f"wn:rm:{x}")])
        return send(uid, "⚠️ Предупреждения в этом сезоне:\n" + ("\n".join(lines) or "ни у кого"),
                    kb(rows[:20] + [[b("➕ Выдать предупреждение", "wn:add")], [b("⬅️ Назад", "m:org")]]))
    if k == "nd":
        st = S["stages"].get(p[1])
        m = mget(st, p[2]) if st else None
        if not m or m["done"] or not m["open"]:
            return answer(cq, "Пара уже решена.", True)
        return answer(cq, nudge(uid, st, m), True)
    if k == "mx":
        st = S["stages"].get(p[1])
        m = mget(st, p[2]) if st else None
        if not m or m["done"]:
            return answer(cq, "Пара уже решена.", True)
        m["ext"] = m.get("ext", 0) + 30
        m.pop("dlw", None)
        for x in (m["pa"], m["pb"]):
            send(x, f"⏳ {m['name']}: организатор продлил время на заезд на 30 мин.")
        return answer(cq, "Продлено на 30 мин", True)
    if k == "nw":
        answer(cq)
        if len(p) > 2 and p[1] == "rm" and int(p[2]) < len(S["news"]):
            S["news"].pop(int(p[2]))
        if len(p) > 1 and p[1] == "add":
            u["aw"] = "news"
            return send(uid, "Напиши новость одним сообщением — она появится в приложении и придёт в личку всем пилотам:")
        rows = [[b(f"🗑 {n['text'][:30]}", f"nw:rm:{i}")] for i, n in enumerate(S["news"][:8])]
        return send(uid, "📰 Новости", kb([[b("✍️ Написать новость", "nw:add")]] + rows + [[b("⬅️ Назад", "m:org")]]))
    if k == "pt":
        answer(cq)
        if len(p) > 1 and p[1] == "edit":
            u["aw"] = "points"
            return send(uid, "Напиши 8 чисел через пробел — очки за места: 1, 2, 3, 4, 5–8, 9–16, 17–32, 33–64.\n"
                             "Например: 100 88 76 64 48 32 16 8")
        return send(uid, "🔢 Очки за место на этапе:\n" + points_text(), kb([[b("✏️ Изменить", "pt:edit")], [b("⬅️ Назад", "m:org")]]))
    if k == "ss" and is_owner(uid):
        answer(cq)
        if len(p) > 1 and p[1] == "name":
            u["aw"] = "season_name"
            return send(uid, "Название сезона:")
        if len(p) > 1 and p[1] == "end":
            if stage_list(["reg", "qual", "run"]):
                return send(uid, "Сначала заверши все идущие этапы.")
            return send(uid, f"Завершить «{S['season']['name']}»? Итоги уйдут в архив, новый сезон начнётся с нуля.",
                        kb([[b("🏁 Да, завершить", "ss:yes"), b("✖️ Нет", "ss")]]))
        if len(p) > 1 and p[1] == "yes":
            if stage_list(["reg", "qual", "run"]):
                return send(uid, "Сначала заверши все идущие этапы.")
            finish_season(uid)
        if len(p) > 1 and p[1] == "aw":
            return send(uid, f"🏅 Награды, если завершить «{S['season']['name']}» сейчас:\n\n" + awards_text(season_awards()),
                        kb([[b("⬅️ Сезон", "ss")]]))
        if len(p) > 1 and p[1] == "mvp":
            if mvp_open():
                S["mvp"]["until"] = int(time.time())
                send(uid, f"🗳 Голосование закрыто. Голосов: {len(S['mvp']['votes'])}. Итог войдёт в награды сезона.")
            else:
                riders = season_riders()
                if len(riders) < 2:
                    return send(uid, "Голосовать пока не за кого — нужны завершённые этапы сезона.")
                old = (S.get("mvp") or {}).get("votes", {}) if (S.get("mvp") or {}).get("season") == cur_season() else {}
                S["mvp"] = {"season": cur_season(), "until": int(time.time()) + 48 * 3600, "votes": old}
                post_channel(f"🗳 Кто пилот сезона? Голосование в приложении открыто на 48 часов.", links())
                send(uid, "🗳 Голосование «Пилот сезона» открыто на 48 часов — в приложении, вкладка «Пилоты». Итог войдёт в награды.")
        mv = (f"\n🗳 Голосование за пилота сезона идёт, голосов: {len(S['mvp']['votes'])}." if mvp_open() else "")
        return send(uid, f"🏆 Сейчас: {S['season']['name']}. Прошлых сезонов: {len(S['seasons'])}.{mv}",
                    kb([[b("✏️ Название", "ss:name"), b("🏁 Завершить сезон", "ss:end")],
                        [b("🗳 Закрыть голосование" if mvp_open() else "🗳 Голосование «Пилот сезона»", "ss:mvp"),
                         b("🏅 Награды сезона", "ss:aw")], [b("⬅️ Назад", "m:org")]]))
    if k == "oc":
        answer(cq)
        c = S["clubs"].get(p[2]) if len(p) > 2 else None
        if p[1] == "card" and c:
            return org_club_card(uid, c)
        if p[1] == "cap" and c:
            rows = [[b(f"👑 {nick(x)}", f"oc:capp:{c['id']}:{x}")] for x in c["members"] if x != c["leader"]]
            if not rows:
                return send(uid, "В составе нет других пилотов — сначала добавь пилота в клуб.", kb([[b("⬅️ К клубу", f"oc:card:{c['id']}")]]))
            return send(uid, f"👑 Кому передать клуб {c['name']}? Сейчас капитан {nick(c['leader'])}.",
                        kb(rows + [[b("⬅️ К клубу", f"oc:card:{c['id']}")]]))
        if p[1] == "capp" and c:
            x = int(p[3])
            return send(uid, f"👑 Передать клуб {c['name']} пилоту {nick(x)}?\nСейчас капитан {nick(c['leader'])}.\n\n"
                             "Это решение организатора: новый капитан получит права сразу, без подтверждения, прежний станет обычным пилотом. "
                             "Оба получат сообщение.",
                        kb([[b("👑 Да, передать", f"oc:capok:{c['id']}:{x}"), b("✖️ Нет", f"oc:card:{c['id']}")]]))
        if p[1] == "capok" and c:
            res = club_transfer(c, int(p[3]), uid, by_org=True)
            send(uid, "✅ Капитан клуба сменён." if res == "ok" else res)
            return org_club_card(uid, c)
        if p[1] == "ren" and c:
            user(uid)["aw"] = f"oc_ren:{c['id']}"
            return send(uid, f"Новое название клуба {c['name']}:")
        if p[1] == "add" and c:
            user(uid)["aw"] = f"oc_add:{c['id']}"
            return send(uid, f"Кого добавить в клуб {c['name']}? Напиши @ник в Телеграме, ник пилота или ID. "
                             "Если пилот в другом клубе — он перейдёт, его очки уйдут с ним.")
        if p[1] == "rmm" and c:
            rows = [[b(f"➖ {nick(x)}", f"oc:rmp:{c['id']}:{x}")] for x in c["members"] if x != c["leader"]]
            return send(uid, f"Кого убрать из клуба {c['name']}? Капитана убрать нельзя — сначала передай капитанство.",
                        kb(rows + [[b("⬅️ К клубу", f"oc:card:{c['id']}")]]))
        if p[1] == "rmp" and c:
            x = int(p[3])
            if x in c["members"] and x != c["leader"]:
                c["members"].remove(x)
                if pilot(x):
                    pilot(x)["club"] = None
                send(x, f"👥 Организатор убрал тебя из клуба {c['name']}. Твои очки остаются у тебя.")
                send(c["leader"], f"👥 Организатор убрал {nick(x)} из клуба {c['name']}.")
                log(uid, f"{nick(x)} убран из клуба {c['name']} организатором")
            return org_club_card(uid, c)
        if p[1] == "ask" and c:
            return send(uid, f"Удалить клуб {c['name']}? Пилоты станут соло, их очки останутся у них.",
                        kb([[b("🗑 Да, удалить", f"oc:del:{c['id']}"), b("✖️ Нет", "oc:list")]]))
        if p[1] == "del" and c:
            S["clubs"].pop(c["id"], None)
            for x in c["members"]:
                if pilot(x):
                    pilot(x)["club"] = None
                send(x, f"👥 Организатор удалил клуб {c['name']}. Ты теперь выступаешь соло, твои очки остаются у тебя.")
            if c["leader"] not in c["members"]:
                send(c["leader"], f"👥 Организатор удалил твой клуб {c['name']}.")
            log(uid, f"удалён клуб {c['name']}")
            send(uid, f"✅ Клуб {c['name']} удалён.")
        rows = [[b(f"👥 {x['name']} ({len(x['members'])})", f"oc:card:{x['id']}")] for x in S["clubs"].values()]
        return send(uid, "👥 Клубы — выбери клуб, чтобы управлять им:" if rows else "Клубов пока нет.", kb(rows + [[b("⬅️ Назад", "m:org")]]))
    if k == "sa":
        return stage_action(cq, uid, S["stages"].get(p[1]), p[2], p[3:] if len(p) > 3 else [])
    if k == "mr":
        st = S["stages"].get(p[1])
        m = mget(st, p[2]) if st else None
        if not m:
            return answer(cq, "Пары нет.", True)
        res = reset_result(st, m, uid) if p[3] == "reset" else set_result(st, m, p[3], uid)
        return answer(cq, "Готово" if res == "ok" else res, True)
    answer(cq)


def stage_action(cq, uid, st, act, extra):
    if not st:
        return answer(cq, "Этапа нет.", True)
    s = st["state"]
    if act == "edit":
        if s in ("qual", "run"):
            answer(cq)
            return live_settings(uid, st)
        if s not in ("draft", "reg"):
            return answer(cq, "Этап уже завершён.", True)
        user(uid)["draft"] = {x: st.get(x, 0) for x in ("title", "date", "size", "de", "qual", "jn", "dl", "pw", "test", "appr", "car")} | \
            {"edit": st["id"], "start": st.get("start"), "cls": st.get("cls", "proam"), "track": st.get("track", "")}
        answer(cq)
        return send(uid, draft_text(user(uid)["draft"]), draft_kb(user(uid)["draft"]))
    if act == "carask" and s in ("reg", "qual", "run"):
        nocar = [x for x in st["reg"] if not car_of(st, x) and not is_bot(x)]
        for x in nocar:
            ask_car(x, st, "🔔 Организатор просит: ", grab=False)
        answer(cq, f"Попросил прислать фото машины: {len(nocar)}", True)
        return stage_menu(uid, st)
    if act == "dlm" and s != "done":
        answer(cq)
        opts = [15, 20, 30, 45, 60, 90, 120, 0]
        rows = [[b(("✅ " if st.get("dl", 0) == v else "") + (f"{v} мин" if v else "без лимита"), f"sa:{st['id']}:dlset:{v}")
                 for v in opts[i:i + 4]] for i in range(0, len(opts), 4)]
        return send(uid, f"⏳ {sname(st)}: сколько минут даём паре на заезд?\nНовое время сразу действует и для пар, которые сейчас катают: "
                         "отсчёт с того же момента, пилотам придёт новый срок.", kb(rows + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "dlset" and extra and s != "done":
        st["dl"] = max(0, min(600, int(extra[0])))
        n = dl_changed(st)
        log(uid, f"{st['title']}: время на заезд — {str(st['dl']) + ' мин' if st['dl'] else 'без лимита'}")
        answer(cq, f"Время на заезд: {str(st['dl']) + ' мин' if st['dl'] else 'без лимита'}" + (f". Новый срок ушёл пилотам пар: {n}" if n else ""), True)
        return stage_menu(uid, st)
    if act == "pwm" and s != "done":
        answer(cq)
        opts = [5, 10, 15, 30, 0]
        rows = [[b(("✅ " if st.get("pw", 0) == v else "") + (f"{v} мин" if v else "без протестов"), f"sa:{st['id']}:pwset:{v}")
                 for v in opts[i:i + 4]] for i in range(0, len(opts), 4)]
        return send(uid, f"📣 {sname(st)}: сколько минут после решения судей можно подать протест?",
                    kb(rows + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "pwset" and extra and s != "done":
        st["pw"] = max(0, min(120, int(extra[0])))
        log(uid, f"{st['title']}: протест после решения — {str(st['pw']) + ' мин' if st['pw'] else 'нет'}")
        answer(cq, f"Протест после решения: {str(st['pw']) + ' мин' if st['pw'] else 'нет'}", True)
        return stage_menu(uid, st)
    if act == "track" and s != "done":
        user(uid)["aw"] = f"st_track:{st['id']}"
        answer(cq)
        return send(uid, TRACK_ASK + (f"\nСейчас: {st['track']}" if st.get("track") else ""))
    if act == "del" and s != "draft":
        answer(cq)
        real_done = s == "done" and not st.get("test")
        who = len(stage_people(st) - {uid})
        old = st.get("season", 1) != cur_season()
        txt = {"reg": f"Записавшимся ({who}) придёт сообщение, что этап отменён." if who else "Записавшихся пока нет.",
               "qual": f"Этап идёт: квалификация остановится, участникам и судьям ({who}) придёт сообщение об отмене.",
               "run": f"Этап идёт: пары остановятся, участникам и судьям ({who}) придёт сообщение об отмене.",
               "done": "Тестовый этап — очков в нём нет." if st.get("test") else
               "⚠️ Этап прошлого сезона: архив того сезона не изменится, но этап пропадёт из истории и статистики пилотов." if old else
               "⚠️ Этап завершён, и в нём есть очки: они пропадут из личного и клубного зачёта, места и история пилотов тоже."}[s]
        return send(uid, f"🗑 Удалить «{st['title']}» совсем?\n\n{txt}\n\nВернуть будет нельзя.",
                    kb([[b("⚠️ Да, удалить вместе с очками" if real_done else "🗑 Да, удалить", f"sa:{st['id']}:{'delok2' if real_done else 'delok'}"),
                         b("✖️ Нет", f"sm:{st['id']}")]]))
    if act == "delok2" and s == "done" and not st.get("test"):
        answer(cq)
        user(uid)["delst"] = [st["id"], int(time.time())]  # второе подтверждение действует 10 минут
        tot, n = sum(st.get("pts", {}).values()), len(st.get("places", {}))
        what = (f"из истории {n} пилотов исчезнут их места на «{st['title']}»" if st.get("season", 1) != cur_season() else
                f"из таблиц сезона исчезнут {tot} очк., которые пилоты получили на «{st['title']}», и места {n} пилотов")
        return send(uid, f"⚠️ Последнее предупреждение: {what}. Удалить навсегда?",
                    kb([[b("🗑 Удалить навсегда", f"sa:{st['id']}:delok"), b("✖️ Нет", f"sm:{st['id']}")]]))
    if act == "delok" and s != "draft":
        d = user(uid).get("delst") or ["", 0]
        if s == "done" and not st.get("test") and (d[0] != st["id"] or time.time() - d[1] > 600):
            return answer(cq, "Сначала подтверди удаление ещё раз.", True)
        user(uid).pop("delst", None)
        stage_delete(uid, st)
        answer(cq, "Этап удалён", True)
        return org_menu(uid)
    if act == "del" and s == "draft":
        S["stages"].pop(st["id"], None)
        log(uid, f"удалён {st['title']}")
        answer(cq, "Удалено")
        return org_menu(uid)
    if act == "open" and s == "draft":
        st["state"] = "reg"
        log(uid, f"{st['title']}: открыта регистрация")
        for x in ([] if st.get("test") else list(S["pilots"])):
            send(int(x), f"🏁 Открыта регистрация: {st['title']}" + (f" · {st['date']}" if st.get("date") else "") + trk_line(st)
                 + f"\nТоп-{st['size']}, {'с квалификацией' if st['qual'] else 'без квалификации'}.",
                 kb([[b("✋ Участвую", f"rg:{st['id']}")]]))
        if not st.get("test"):
            st["chmid"] = post_channel(reg_post_text(st), links(st["id"]), pin=True)
        answer(cq, "Регистрация открыта")
        return stage_menu(uid, st)
    if act == "close" and s == "reg":
        st["closed"] = True
        log(uid, f"{st['title']}: регистрация закрыта досрочно")
        for x in st["reg"]:
            send(x, f"🔒 Регистрация на {sname(st)} закрыта. Ты в списке — жди сетку.")
        answer(cq, "Регистрация закрыта")
        nxt = [b("⏱ Начать квалификацию", f"sa:{st['id']}:qual")] if st["qual"] else \
            [b("🎲 Сетка жребием", f"sa:{st['id']}:br"), b("🏗 По очкам сезона", f"sa:{st['id']}:bp")]
        return send(uid, f"🔒 Регистрация на {sname(st)} закрыта.\n\n{readiness(st)}\n\nЧто дальше?" +
                    ("\n⚠️ Сначала назначь судей — иначе заезды некому будет решать." if not st["judges"] else ""),
                    kb([nxt, [b("👨‍⚖️ Судьи", f"sj:{st['id']}"), b("🔓 Открыть снова", f"sa:{st['id']}:reopen")],
                        [b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "tzcopy" and s in ("draft", "reg"):
        src = next((x for x in sorted(S["stages"].values(), key=lambda x: -x["n"]) if x["tz"] and x["id"] != st["id"]), None)
        if not src:
            return answer(cq, "ТЗ ещё нет ни в одном этапе.", True)
        st["tz"] = json.loads(json.dumps(src["tz"]))
        answer(cq, f"Скопировал ТЗ из «{src['title']}»", True)
        return stage_menu(uid, st)
    if act == "bots" and st.get("test") and s == "reg":
        answer(cq)
        return send(uid, "🤖 Боты-пилоты — для проверки в одиночку: они записываются в тестовый этап, им ничего не приходит, "
                         "а видео за их пары сдаёшь ты («🤖 Сдать заезд за ботов» после сетки). Судишь сам или назначь судью.\n\nСколько добавить?",
                    kb([[b(str(k), f"sa:{st['id']}:botsn:{k}") for k in (1, 3, 7, 15)], [b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "botsn" and st.get("test") and s == "reg":
        k = add_bots(st, min(31, int(extra[0])))
        log(uid, f"{st['title']}: добавлено ботов {k}")
        answer(cq, f"Добавлено ботов: {k}")
        return stage_menu(uid, st)
    if act == "botup" and st.get("test") and s == "run":
        answer(cq)
        ms = [m for m in st["matches"] if m["open"] and not m["done"] and not try_open(m) and (is_bot(m["pa"]) or is_bot(m["pb"]))]
        if not ms:
            return send(uid, "Сейчас нет открытых пар с ботами, которые ждут видео.", kb([[b("⬅️ К этапу", f"sm:{st['id']}")]]))
        return send(uid, "🤖 За какую пару сдать заезд?",
                    kb([[b(f"{m['name']}: {nick(m['pa'])} vs {nick(m['pb'])}", f"sa:{st['id']}:botm:{m['id']}")] for m in ms[:30]]
                       + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "botm" and st.get("test") and s == "run":
        m = mget(st, extra[0])
        if not m or m["done"] or not m["open"] or try_open(m):
            return answer(cq, "Эта пара уже не ждёт видео.", True)
        answer(cq)
        user(uid)["as"] = {"sid": st["id"], "mid": m["id"]}
        user(uid).pop("up", None)
        return send(uid, f"🎥 {m['name']}: {nick(m['pa'])} vs {nick(m['pb'])}.\nПришли 2 видео заезда (в тестовом этапе подойдут любые) — "
                         "дальше как у пилотов: кто ведёт, «Отправить судьям». Отмена — /cancel.")
    if act == "undo" and s in ("run", "done"):
        sid = st["id"]
        if not extra:
            answer(cq)
            ms = [m for m in st["matches"] if not m["bye"] and m["pa"] is not None and m["pb"] is not None
                  and (m["done"] or try_open(m))]
            ms.sort(key=lambda m: (not try_open(m), -(m.get("dec_t") or 0)))
            if not ms:
                return send(uid, "Решений пока нет.", kb([[b("⬅️ К этапу", f"sm:{sid}")]]))
            lbl = lambda m: (f"{m['name']}: " + (f"{nick(m['pa'])}{' ✓' if m['w'] == m['pa'] else ''} vs {nick(m['pb'])}{' ✓' if m['w'] == m['pb'] else ''}"
                                                if m["done"] else f"{nick(m['pa'])} vs {nick(m['pb'])} · у судей"))
            return send(uid, "↩️ Какое решение отменить? Сверху — заезды у судей, ниже — последние решения (✓ — победитель).",
                        kb([[b(lbl(m)[:60], f"sa:{sid}:undo:{m['id']}")] for m in ms[:30]] + [[b("⬅️ К этапу", f"sm:{sid}")]]))
        m = mget(st, extra[0])
        if not m:
            return answer(cq, "Пары нет.", True)
        if len(extra) == 1:
            answer(cq)
            return send(uid, undo_text(st, m), kb([
                [b("🔁 Отменить и назначить перезаезд", f"sa:{sid}:undo:{m['id']}:rerun")],
                [b(f"🏁 Победа {nick(m['pa'])}", f"sa:{sid}:undo:{m['id']}:a"), b(f"🏁 Победа {nick(m['pb'])}", f"sa:{sid}:undo:{m['id']}:b")],
                [b("⬅️ К списку", f"sa:{sid}:undo")]]))
        res = annul_result(st, m, extra[1], uid)
        answer(cq, "Готово — решение отменено" if res == "ok" else res, True)
        return stage_menu(uid, st) if res == "ok" else None
    if act == "days":
        answer(cq)
        return days_menu(uid, st)
    if act == "dayadd" and s in ("draft", "reg", "qual", "run"):
        answer(cq)
        used = {x["top"] for x in st.get("days") or []}
        tops = [t for t in (64, 32, 16, 8, 4, 2) if t < (st.get("bsize") or st["size"]) and t not in used]
        if not tops:
            return send(uid, "Больше делить некуда — каждый раунд уже в своём дне.")
        return send(uid, "С какого раунда начинается новый день?",
                    kb([[b(top_name(t).capitalize(), f"sa:{st['id']}:daytop:{t}") for t in tops[i:i + 3]] for i in range(0, len(tops), 3)]
                       + [[b("⬅️ К дням", f"sa:{st['id']}:days")]]))
    if act == "daytop":
        answer(cq)
        user(uid)["aw"] = f"daytime:{st['id']}:{extra[0]}"
        return send(uid, f"Когда день с раунда {top_name(int(extra[0]))}? Дата и время по Москве, например: 30.11 19:00")
    if act == "dayrm":
        answer(cq)
        days = st.get("days") or []
        i = int(extra[0])
        if i < len(days) and not (s == "run" and i + 1 <= st.get("dayn", 0)):
            days.pop(i)
        return days_menu(uid, st)
    if act == "daygo" and s == "run":
        answer(cq, "Открываю следующий день" if open_day(st, uid) else "Все дни уже открыты", True)
        return stage_menu(uid, st)
    if act == "live" and s == "run":
        answer(cq)
        return live_panel(uid, st)
    if act == "reopen" and s == "reg":
        st["closed"] = False
        log(uid, f"{st['title']}: регистрация открыта снова")
        answer(cq, "Регистрация снова открыта")
        return stage_menu(uid, st)
    if act in ("grow", "growok") and s == "reg":
        nx = next_size(st)
        if not nx or st["qual"]:
            return answer(cq, "Расширять некуда." if not nx else "С квалификацией сетку собирают по её итогам.", True)
        pend, wait = st.get("pend", []), st.get("wait", [])
        room = max(0, nx - len(st["reg"]))
        take_w = wait[:room]
        take = pend[:room - len(take_w)]
        if act == "grow":
            answer(cq)
            return send(uid, f"⤴️ Расширить {sname(st)} до топ-{nx}?\n\nЗаписано: {len(st['reg'])}. В запасе: {len(wait)}. Заявок: {len(pend)}."
                             + (f"\n\nИз запаса по очереди ({len(take_w)}):\n" + "\n".join(f"{i + 1}. {nick(x)}" for i, x in enumerate(take_w))
                                if take_w else "")
                             + (f"\n\nИз заявок по порядку ({len(take)}):\n" + "\n".join(f"{i + 1}. {nick(x)}" for i, x in enumerate(take))
                                if take else "")
                             + (f"\n\nОстальные останутся ждать: в запасе {len(wait) - len(take_w)}, заявок {len(pend) - len(take)}."
                                if len(wait) > len(take_w) or len(pend) > len(take) else "")
                             + ("\n\nКого не хочешь брать — сначала отклони в «📝 Заявки»." if take else "")
                             + (f"\nПилотов будет меньше {nx} — часть пар пройдёт без соперника." if len(st["reg"]) + len(take_w) + len(take) < nx else ""),
                        kb([[b(f"⤴️ Да, топ-{nx}", f"sa:{st['id']}:growok"), b("✖️ Нет", f"sm:{st['id']}")],
                            [b("📝 Заявки", f"sa:{st['id']}:pend")]]))
        st["size"], st["full_post"] = nx, nx  # отдельный пост «топ набран» не нужен — про расширение напишем сами
        took, stuck = fill_from_wait(st, uid, f"сетку расширили до топ-{nx}"), []
        for x in list(pend):
            if is_full(st):
                break  # места кончились — остальные заявки ждут
            res = register(x, st["id"], quiet="approved")
            if not res.startswith("✅"):
                stuck.append(x)  # лимит клуба и т. п. — заявка остаётся, решит организатор
                continue
            st["pend"].remove(x)
            took.append(x)
            send(x, f"⤴️ Сетку расширили до топ-{nx} — заявка принята! {res}")
            ask_cars(st, [x])
            for kind in ("q", "b"):
                if st["tz"].get(kind):
                    send_tz(x, st, kind)
        log(uid, f"{st['title']}: сетка расширена до топ-{nx}, добавлено {len(took)}")
        if not st.get("test"):
            post_channel(f"⤴️ {sname(st)}: сетку расширили до топ-{nx}!" + (f" Из запаса и заявок добавили {len(took)}." if took else "")
                         + (f" Топ-{nx} набран — дальше запись в запас." if is_full(st) else f" Свободно мест: {nx - len(st['reg'])}."),
                         links(st["id"]))
            refresh_reg_post(st)
        answer(cq, f"Сетка — топ-{nx}. Добавили: {len(took)}" + (f", не прошли по лимиту клуба и т. п.: {len(stuck)}" if stuck else ""), True)
        return stage_menu(uid, st)
    if act == "pend":
        answer(cq)
        rows = [[b(f"✅ {nick(x)}", f"ap:{st['id']}:{x}:ok"), b("❌", f"ap:{st['id']}:{x}:no")] for x in st.get("pend", [])[:30]]
        if reserve_open(st):
            rows.append([b(f"⤴️ Расширить до топ-{next_size(st)}", f"sa:{st['id']}:grow")])
        return send(uid, f"📝 Заявки · {st['title']}: {len(st.get('pend', []))}"
                    + (f"\nТоп-{st['size']} набран: «✅» ставит в запас — займёт место, если кто-то выйдет. {reserve_text(st)}."
                       if st["state"] == "reg" and not st["qual"] and is_full(st) and st.get("appr") and next_size(st) else
                       f"\nТоп-{st['size']} набран: «✅» ставит в запас — займёт место, если кто-то выйдет."
                       if st["state"] == "reg" and not st["qual"] and is_full(st) else ""),
                    kb(rows + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "sched":
        user(uid)["aw"] = f"sched:{st['id']}"
        answer(cq)
        return send(uid, "Напиши расписание этапа одним сообщением, например:\n19:00 — квалификация\n20:00 — топ-16\n21:00 — финалы")
    if act == "dsql":
        answer(cq)
        who = st["seeds"] if s == "run" else st["reg"]
        rows = [[b(f"⛔ {nick(x)}", f"sa:{st['id']}:dsq:{x}")] for x in who if str(x) not in st.get("dsq", {})][:40]
        return send(uid, "⛔ Кого дисквалифицировать с этапа?", kb(rows + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "dsq":
        user(uid)["aw"] = f"dsq:{st['id']}:{extra[0]}"
        answer(cq)
        return send(uid, f"Причина дисквалификации {nick(int(extra[0]))}: напиши одним сообщением или выбери готовую.",
                    kb([[b(f"🔁 Неофициальный перезаезд, п. {RERUN_RULE}", f"sa:{st['id']}:dsqp:{extra[0]}")]]))
    if act == "dsqp" and extra and s != "draft":  # готовая причина: неофициальный перезаезд
        x = int(extra[0])
        user(uid).pop("aw", None)
        if str(x) in st.get("dsq", {}):
            return answer(cq, f"{nick(x)} уже дисквалифицирован.", True)
        answer(cq)
        disqualify(st, x, f"предоставил сопернику неофициальный перезаезд — п. {RERUN_RULE} регламента", uid)
        return send(uid, f"⛔ {nick(x)} дисквалифицирован с {sname(st)}.")
    if act == "csv":
        answer(cq)
        return send_file(uid, f"KRC_{st['title']}.csv".replace(" ", "_"), stage_csv(st), f"Итоги: {sname(st)}")
    if act == "list":
        answer(cq)
        rows = [[b(f"✖️ {nick(x)}", f"sa:{st['id']}:kick:{x}") for x in st["reg"][i:i + 2]] for i in range(0, len(st["reg"]), 2)]
        w = st.get("wait", [])
        rows = rows[:30] + [[b(f"✖️ запас №{i + 1} {nick(x)}", f"sa:{st['id']}:wkick:{x}")] for i, x in enumerate(w[:9])]
        return send(uid, f"👥 {st['title']}: {len(st['reg'])}\n" + "\n".join(f"{i + 1}. {car_mark(x)} {nick(x)}" + (" · на месте" if x in st.get("ci", []) else "") for i, x in enumerate(st["reg"]))
                    + (f"\n\n🪑 Запас ({len(w)}) — займут места по очереди, если кто-то выйдет:\n"
                       + "\n".join(f"{i + 1}. {car_mark(x)} {nick(x)}" for i, x in enumerate(w)) if w else "")
                    + "\n\n✅ машина по регламенту · ❌ нет · ❓ вес вне таблицы · ▫️ не заполнил анкету",
                    kb(rows + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    if act == "kick" and s in ("reg", "qual"):
        x = int(extra[0])
        if x in st["reg"]:
            st["reg"].remove(x)
            st["qruns"].pop(str(x), None)
            send(x, f"Организатор снял тебя с этапа {sname(st)}.")
            log(uid, f"{st['title']}: снят {nick(x)}")
            vacancy(st, x, uid)
        return answer(cq, "Снят", True)
    if act == "wkick" and s == "reg":
        x = int(extra[0])
        if x in st.get("wait", []):
            st["wait"].remove(x)
            send(x, f"Организатор убрал тебя из запаса на {sname(st)}.")
            log(uid, f"{st['title']}: убран из запаса {nick(x)}")
        return answer(cq, "Убран из запаса", True)
    busy = [x for x in stage_list(["qual", "run"]) if x["id"] != st["id"]]
    if act in ("qual", "bp", "br") and busy:  # видео пилота бот привязывает к идущему этапу — двух сразу быть не должно
        return answer(cq, f"Сначала заверши «{busy[0]['title']}»: два этапа одновременно идти не могут.", True)
    if act == "qual" and s == "reg":
        st["state"] = "qual"
        log(uid, f"{st['title']}: квалификация")
        for x in st["reg"]:
            send(x, f"⏱ {st['title']}: квалификация открыта!{trk_line(st)}\nПришли сюда видео соло-заезда по ТЗ, потом бот спросит счёт.")
            if st["tz"].get("q"):
                send_tz(x, st, "q")
        if not st["judges"]:
            send(uid, "⚠️ Судей пока нет — назначь, иначе квалификацию некому проверять.")
        answer(cq, "Квалификация открыта")
        return stage_menu(uid, st)
    if act in ("bp", "br", "qbuild"):
        if act == "qbuild" and s == "qual":
            ok = sorted(((u, r) for u, r in st["qruns"].items() if r["st"] == "ok"), key=lambda x: (-x[1]["score"], x[1]["t"]))
            seeds = [int(u) for u, _ in ok]
        elif act in ("bp", "br") and s == "reg":
            tot = season_points()
            seeds = st["reg"][:]
            random.shuffle(seeds)
            if act == "bp":
                seeds.sort(key=lambda x: -tot.get(str(x), 0))
        else:
            return answer(cq, "Сейчас так нельзя.", True)
        res = start_bracket(st, seeds, uid)
        answer(cq, "Сетка построена" if res == "ok" else res, True)
        return stage_menu(uid, st)
    if act == "man" and s == "run":
        rows = []
        for m in st["matches"]:
            if m["open"] and not m["done"]:
                rows.append([b(f"{m['name']}: {nick(m['pa'])}", f"mr:{st['id']}:{m['id']}:a"),
                             b(f"{nick(m['pb'])}", f"mr:{st['id']}:{m['id']}:b")])
        answer(cq)
        return send(uid, "🛠 Тех. победа: нажми на победителя пары." if rows else "Сейчас нет открытых пар.",
                    kb(rows[:30] + [[b("⬅️ К этапу", f"sm:{st['id']}")]]))
    answer(cq, "Сейчас так нельзя.", True)


# ---------- Мини-приложение: проверка подписи и правки сетки ----------
def webapp_user(init):
    try:
        pairs = dict(parse_qsl(init or "", keep_blank_values=True))
        got = pairs.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        if not got or not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
            return None
        if time.time() - int(pairs.get("auth_date", 0)) > 7 * 86400:
            return None
        return json.loads(pairs.get("user", "{}")) or None
    except Exception:
        return None


def app_api(req):
    u = webapp_user(req.get("init"))
    if not u:
        return {"ok": False, "error": "Открой приложение в Телеграме"}
    uid = u["id"]
    if req.get("act") == "me":
        p = pilot(uid)
        mine = {sid: st["fans"][str(uid)] for sid, st in S["stages"].items() if str(uid) in st.get("fans", {})}
        regs = {sid: "in" if uid in st["reg"] else "wait" if uid in st.get("wait", []) else "pend" for sid, st in S["stages"].items()
                if uid in st["reg"] or uid in st.get("pend", []) or uid in st.get("wait", [])}
        a_st, a_m = active_for(uid)
        judge = any(uid in st["judges"] for st in stage_list(["reg", "qual", "run"]))
        my_picks = {sid: {mid: pk[str(uid)] for mid, pk in st.get("picks", {}).items() if str(uid) in pk}
                    for sid, st in S["stages"].items() if any(str(uid) in pk for pk in st.get("picks", {}).values())}
        my_stat = next(([r["ok"], r["n"]] for r in pick_table() if r["uid"] == uid), [0, 0])
        mv = (S.get("mvp") or {}).get("votes", {}).get(str(uid)) if mvp_open() else None
        lead = next((c["id"] for c in S["clubs"].values() if c["leader"] == uid), None)
        return {"ok": True, "org": is_org(uid), "pid": p["pid"] if p else None, "fans": mine, "reg": regs,
                "lead": lead, "club": (club_of(uid) or {}).get("id"),
                "mvp": pilot(mv)["pid"] if mv and pilot(mv) else None,
                "picks": my_picks, "pstat": my_stat,
                "judge": judge, "jq": len(judge_queue(uid)) if judge else 0,
                "jst": [s_["id"] for s_ in stage_list(["reg"]) if uid in s_["judges"] and not solo_of(s_, (uid,))],
                "pair": {"sid": a_st["id"], "mid": a_m["id"] if a_m else None,
                         "status": pair_status(a_st, a_m)[1] if a_m else None,
                         "opp_un": S["users"].get(str(a_m["pb"] if a_m["pa"] == uid else a_m["pa"]), {}).get("un") if a_m else None}
                if a_st else None}
    if req.get("act") == "fan":
        return fan_vote(uid, req.get("sid"), req.get("mid"))
    if req.get("act") == "mvp":
        return mvp_vote(uid, req.get("pid"))
    if req.get("act") == "club_save":
        return club_save(uid, req)
    if req.get("act") == "pick":
        remember(u)  # имя для таблицы прогнозистов
        return pick(uid, req.get("sid"), req.get("mid"), req.get("side"))
    if req.get("act") == "jvotes":  # голоса судей до решения — только организаторам
        if not is_org(uid):
            return {"ok": False, "error": "Голоса судей до решения видят только организаторы"}
        st = S["stages"].get(str(req.get("sid")))
        m = mget(st, req.get("mid")) if st else None
        if not m:
            return {"ok": False, "error": "Пары нет"}
        return {"ok": True, "jv": jvotes(st, m, uid)}
    if not is_org(uid):
        return {"ok": False, "error": "Править сетку могут только организаторы"}
    st = S["stages"].get(str(req.get("sid")))
    if not st:
        return {"ok": False, "error": "Этапа нет"}
    act = req.get("act")
    if act in ("win", "reset"):
        m = mget(st, req.get("mid"))
        if not m:
            return {"ok": False, "error": "Пары нет"}
        res = set_result(st, m, req.get("side"), uid) if act == "win" else annul_result(st, m, "rerun", uid)
    elif act == "override":
        m = mget(st, req.get("mid"))
        if not m:
            return {"ok": False, "error": "Пары нет"}
        res = annul_result(st, m, req.get("side"), uid)
    elif act == "swap":
        res = swap_seeds(st, uid_by_pid(req.get("a")), uid_by_pid(req.get("b")), uid)
    else:
        res = "неизвестное действие"
    return {"ok": res == "ok", "error": None if res == "ok" else res}


# ---------- Копия данных для приложения и расписание пробуждений ----------
# Бесплатный Render засыпает через 15 минут без запросов. Чтобы приложение открывалось сразу, бот кладёт копию
# публичных данных в Supabase Storage (не засыпает), а GitHub Actions по этой копии будит бота только когда нужно:
# пока идут пары и перед запланированными событиями. Остальное время бот спит и не тратит бесплатные часы.
SNAP_BUCKET, SNAP_FILE = "krc-public", "data.json"
SNAP_URL = f"{SB_URL}/storage/v1/object/public/{SNAP_BUCKET}/{SNAP_FILE}" if SB_URL else ""
QUIET = (2, 9)  # с 02:00 до 09:00 МСК не держим бота бодрствующим ради идущих пар
_snap = {"h": None, "t": 0}


def wake_plan(now):
    # окна [с, до], когда бот должен не спать, и «занят ли» он сейчас
    win = []
    for st in stage_list(["reg", "qual", "run"]):
        times = [st.get("start")] + [x.get("start") for x in st.get("days") or []]
        for t0 in times:
            if t0 and t0 > now - 3600:
                win.append([int(t0 - 86400), int(t0 - 82800)])  # напоминание «завтра старт»
                win.append([int(t0 - 4200), int(t0 + 1200)])    # за час до старта и сам старт
    busy = False
    for st in stage_list(["qual", "run"]):
        if st["state"] == "qual" and any(r["st"] == "wait" for r in st["qruns"].values()):
            busy = True
        if st["state"] == "run" and any(m["open"] and not m["done"] and not m["bye"] for m in st["matches"]):
            busy = True
    return {"windows": sorted(win), "busy": busy, "quiet": list(QUIET)}


def snap_payload(now, force=False):
    # готовит копию (под замком), если данные поменялись или прошло 30 минут; иначе None
    if not (DB_OK and SNAP_URL):
        return None
    data = public_data()
    data.pop("ts", None)
    h = hashlib.sha1(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if not force and h == _snap["h"] and now - _snap["t"] < 1800:
        return None
    data["ts"], data["wake"] = int(now), wake_plan(now)
    return h, json.dumps(data, ensure_ascii=False).encode()


def snap_upload(pay, now):
    # выкладывает копию в Supabase Storage (без замка — бот в это время отвечает)
    h, raw = pay
    url = f"{SB_URL}/storage/v1/object/{SNAP_BUCKET}/{SNAP_FILE}"
    hd = {"apikey": SB_KEY, "Content-Type": "application/json", "x-upsert": "true", "cache-control": "max-age=10"}
    if SB_KEY.startswith("eyJ"):  # старый формат ключа (JWT) хранилище ждёт ещё и в Authorization
        hd["Authorization"] = f"Bearer {SB_KEY}"
    try:
        r = requests.post(url, headers=hd, data=raw, timeout=20)
        if r.status_code in (400, 404) and "not found" in r.text.lower():  # корзины ещё нет — создаём (публичную)
            requests.post(f"{SB_URL}/storage/v1/bucket", headers={k: v for k, v in hd.items() if k != "x-upsert"},
                          json={"id": SNAP_BUCKET, "name": SNAP_BUCKET, "public": True}, timeout=20)
            r = requests.post(url, headers=hd, data=raw, timeout=20)
        if r.status_code >= 300:
            print(f"Копия данных не выложена: HTTP {r.status_code} {r.text[:200]}")
            return False
    except Exception as e:
        print("Копия данных не выложена:", e)
        return False
    _snap.update(h=h, t=now)
    return True


def snap_push(now, force=False):
    pay = snap_payload(now, force)
    return snap_upload(pay, now) if pay else False


# ---------- Напоминания судьям и самопинг ----------
_auto = {"ping": 0}


def remind_judges(now):
    changed = False
    for st in stage_list(["run"]):
        for m in st["matches"]:
            t = try_open(m)
            if not t:
                continue
            silent = [j for j in eligible(st, m) if str(j) not in t["votes"]]
            if not t.get("rem") and now - t["t"] > JUDGE_REMIND_MIN * 60:
                t["rem"] = 1
                changed = True
                for j in silent:
                    send(j, f"⏰ Ждём твой голос: {sname(st)} · {m['name']} ({side_name(m, 'a')} vs {side_name(m, 'b')}). "
                            f"Заезд ждёт уже {int((now - t['t']) // 60)} мин.", kb([[b("📨 Прислать заезд снова", "jr")]]))
            elif t.get("rem") == 1 and now - t["t"] > JUDGE_ESCALATE_MIN * 60:
                t["rem"] = 2
                changed = True
                orgs_dm(f"⚠️ {sname(st)} · {m['name']} ({side_name(m, 'a')} vs {side_name(m, 'b')}): заезд ждёт решения "
                        f"{int((now - t['t']) // 60)} мин. Не проголосовали: {', '.join(nick(j) for j in silent) or 'судей нет'}.\n"
                        "Можно добавить судью или поставить результат вручную.",
                        kb([[b("👨‍⚖️ Судьи", f"sj:{st['id']}"), b("🛠 Результат вручную", f"sa:{st['id']}:man")]]))
    return changed


def stage_days(st, now):
    changed, rem = False, st.setdefault("rem", {})
    for i, x in enumerate(st.get("days") or [], 1):
        if not x.get("start") or i <= st.get("dayn", 0):
            continue
        lx, who = x["start"] - now, alive(st)
        if 3600 < lx <= 86400 and not rem.get(f"D{i}d"):
            rem[f"D{i}d"], changed = 1, True
            for y in who:
                send(y, f"⏰ Завтра {sname(st)} продолжается: день {i + 1}, {top_name(x['top'])} — {fmt_start(x['start'])}.")
        if 0 < lx <= 3600 and not rem.get(f"D{i}h"):
            rem[f"D{i}h"] = rem[f"D{i}d"] = 1
            changed = True
            for y in who:
                send(y, f"⏰ Через час день {i + 1} этапа {sname(st)}: {top_name(x['top'])}. Пары откроются в {fmt_start(x['start'])}.")
        if 0 < lx <= 900 and not rem.get(f"D{i}j"):
            rem[f"D{i}j"], changed = 1, True
            for j in st["judges"]:
                send(j, f"⚖️ Через 15 минут день {i + 1} этапа {sname(st)}.")
        if lx <= 0 and i == st.get("dayn", 0) + 1:
            open_day(st)
            changed = True
    return changed


def stage_reminders(now):
    changed = False
    for st in stage_list(["reg", "qual", "run"]):
        if st["state"] == "run" and st.get("days"):
            changed = stage_days(st, now) or changed
        t0 = st.get("start")
        if not t0:
            continue
        rem, left = st.setdefault("rem", {}), t0 - now
        if 3600 < left <= 86400 and not rem.get("d"):
            rem["d"] = 1
            changed = True
            for x in st["reg"]:
                send(x, f"⏰ Завтра — {sname(st)}, старт {fmt_start(t0)}. Ты в списке участников.")
        if 0 < left <= 3600 and not rem.get("h"):
            rem["h"] = rem["d"] = 1
            changed = True
            for x in st["reg"]:
                send(x, f"⏰ Через час старт: {sname(st)}, {fmt_start(t0)}. Подтверди, что ты на месте:",
                     kb([[b("✅ Я на месте", f"ci:{st['id']}")]]))
        if 0 < left <= 900 and not rem.get("j"):
            rem["j"] = 1
            changed = True
            for j in st["judges"]:
                send(j, f"⚖️ Через 15 минут старт {sname(st)} — ты судья этапа. /judge пришлёт всё, что ждёт решения.")
        if left <= 0 and not rem.get("s"):
            rem.update(s=1, h=1, d=1, j=1)
            changed = True
            orgs_dm(f"🏁 Время старта: {sname(st)}. Отметились «на месте»: {len(st.get('ci', []))} из {len(st['reg'])}.",
                    kb([[b("⚙️ К этапу", f"sm:{st['id']}")]]))
    return changed


def scheduler_loop():
    while True:
        try:
            # Самопинг (чтобы бесплатный Render не засыпал) включается только явно: SELF_PING=1.
            # Бесплатные часы Render общие на все сервисы — второй неспящий бот съест их у клубного.
            url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/") if os.environ.get("SELF_PING") == "1" else ""
            if url and time.time() - _auto["ping"] > 600:
                _auto["ping"] = time.time()
                try:
                    requests.get(url + "/", timeout=20)
                except Exception:
                    pass
            with LOCK:
                load_state()
                now = time.time()
                if DB_OK and OWNER_IDS and now - S.get("bk_t", 0) > 86400:
                    backup()
                    save_state()
                if DB_OK and (remind_judges(now) | deadlines(now) | stage_reminders(now) | duel_tick(now) | ach_sweep(now)):
                    save_state()
                pay = snap_payload(now)
            if pay:
                snap_upload(pay, now)
        except Exception as e:
            print("Ошибка планировщика:", repr(e))
        time.sleep(60)


# ---------- Картинки регламента для приложения ----------
_img = {}


def image_file(key):
    return next((ph["f"] for c in S["content"].values() for ph in c.get("photos", []) if ph["k"] == key), None) or \
        next((p["photo"]["f"] for p in S["pilots"].values() if p.get("photo", {}).get("k") == key), None) or \
        next((c["page"][k]["f"] for c in S["clubs"].values() for k in ("logo", "cover")
              if (c.get("page") or {}).get(k, {}).get("k") == key), None)


def fetch_image(key, f):
    # Телеграм с Render иногда отвечает долго — пробуем несколько раз
    if key in _img:
        return _img[key]
    for _ in range(3):
        try:
            path = requests.post(f"{API}/getFile", json={"file_id": f}, timeout=20).json().get("result", {}).get("file_path")
            if path:
                r = requests.get(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=30)
                if r.status_code == 200:
                    _img[key] = r.content
                    return r.content
        except Exception as e:
            print("Ошибка картинки:", repr(e))
    return None


def warm_images():
    # после пробуждения сразу подтягиваем картинку регламента авто, чтобы сайт открыл её без ожидания
    with LOCK:
        load_state()
        keys = [(ph["k"], ph["f"]) for ph in S["content"].get("car", {}).get("photos", [])]
    for k, f in keys:
        fetch_image(k, f)


def image_bytes(key):
    if key in _img:
        return _img[key]
    f = image_file(key)
    return fetch_image(key, f) if f else None


# ---------- Сервер ----------
class Handler(BaseHTTPRequestHandler):
    def reply_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path.startswith("/api") and b'"club_img"' in body:
            try:
                req = json.loads(body or b"{}")
            except Exception:
                req = {}
            with LOCK:
                load_state()
                job, err = club_img_prepare(req)
            if not job:
                return self.reply_json({"ok": False, "error": err})
            who, data, cap, cid, kind = job
            fid = upload_photo(who, data, cap) if data else None
            if data and not fid:
                return self.reply_json({"ok": False, "error": "Телеграм не принял картинку — открой бота и нажми Start"})
            with LOCK:
                load_state()
                club_img_apply(cid, kind, fid, who)
                save_state()
            return self.reply_json({"ok": True})
        if self.path.startswith("/api") and b'"card"' in body:
            try:
                req = json.loads(body or b"{}")
            except Exception:
                req = {}
            if req.get("act") == "card":
                with LOCK:  # под замком только проверка, отправка картинки — без него
                    load_state()
                    job, err = card_prepare(req)
                ok = bool(job) and send_photo(*job)
                return self.reply_json({"ok": ok, "error": None if ok else err or
                                        "Телеграм не принял картинку — открой бота и нажми Start"})
        if self.path.startswith("/api"):
            with LOCK:
                try:
                    load_state()
                    res = app_api(json.loads(body or b"{}"))
                    if res.get("ok"):
                        save_state()
                except Exception as e:
                    print("Ошибка /api:", repr(e))
                    res = {"ok": False, "error": "ошибка бота"}
            return self.reply_json(res)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
        with LOCK:
            try:
                update = json.loads(body or b"{}")
                load_state()
                if "message" in update:
                    handle(update["message"])
                elif "callback_query" in update:
                    handle_cb(update["callback_query"])
            except Exception as e:
                print("Ошибка:", repr(e))
            save_state()

    def do_GET(self):
        if self.path.startswith("/ping"):
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if self.path.startswith("/data"):
            with LOCK:
                load_state()
                data = public_data()
            return self.reply_json(data)
        if self.path.startswith("/img/"):
            key = self.path.split("/")[2].split("?")[0]
            data = _img.get(key)
            if data is None:
                with LOCK:  # под замком только ищем файл, качаем без замка — бот не подвисает
                    load_state()
                    f = image_file(key)
                data = fetch_image(key, f) if f else None
            self.send_response(200 if data else 404)
            self.send_header("Access-Control-Allow-Origin", "*")
            if data:
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            if data:
                self.wfile.write(data)
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"KRC bot is running")

    def log_message(self, *args):
        pass


MENU = [("menu", "Главное меню"), ("stages", "Этапы и регистрация"), ("club", "Мой клуб"),
        ("help", "Как это работает"), ("cancel", "Отменить ввод"), ("judge", "Судьям: прислать заезды ещё раз"), ("top", "Таблица сезона"),
         ("duel", "Рейтинговая дуэль"), ("myid", "Мой Telegram ID")]


def setup():
    global BOT_USERNAME
    if not BOT_USERNAME:
        BOT_USERNAME = api("getMe", {}).get("result", {}).get("username", "")
    url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if url:
        res = api("setWebhook", {"url": url + "/", "allowed_updates": ["message", "callback_query"]})
        print("Вебхук:", "настроен" if res.get("ok") else res)
    api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in MENU]})
    api("setMyCommands", {"scope": {"type": "all_group_chats"}, "commands": [
        {"command": "stages", "description": "Текущий этап и регистрация"}, {"command": "live", "description": "Какие пары едут сейчас"},
        {"command": "top", "description": "Таблица сезона"}, {"command": "app", "description": "Приложение чемпионата"},
        {"command": "help", "description": "Что умеет бот"}]})
    if APP_URL:  # кнопка «Чемпионат» слева от поля ввода — открывает приложение
        api("setChatMenuButton", {"menu_button": {"type": "web_app", "text": "Чемпионат", "web_app": {"url": APP_URL}}})
    if not OWNER_IDS:
        print("Внимание: не задан OWNER_IDS — владельцев нет, меню организатора никому не доступно.")
    print("База:", "подключена" if DB_OK else "НЕ подключена")


if __name__ == "__main__":
    load_state()
    setup()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    threading.Thread(target=warm_images, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), Handler).serve_forever()
