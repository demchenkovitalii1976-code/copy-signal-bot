#!/usr/bin/env python3
"""Copy-signal bot v1. Watches chosen Hyperliquid traders every few seconds and
sends a reasoned signal when they open, add to, reduce, flip or close a position.
Keeps a virtual ledger (fees and real delay included). It never places orders.
Python 3.9+, standard library only.   Run: python3 bot.py    Report: python3 bot.py --report
Telegram: set TELEGRAM_TOKEN, start the bot, then send it /start."""
import json, os, sqlite3, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
DB = os.environ.get("BOT_DB", os.path.join(HERE, "bot.db"))
API = "https://api.hyperliquid.xyz/info"
UA = {"Content-Type": "application/json", "User-Agent": "copy-signal-bot/1"}


def http(url, body=None, timeout=10):
    data = None if body is None else json.dumps(body).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data, UA), timeout=timeout) as r:
        return json.load(r)


def log(*a):
    print(datetime.now(timezone.utc).strftime("%m-%d %H:%M:%S"), *a, flush=True)


class Telegram:
    """The first person to send /start becomes the owner; everyone else is ignored."""
    def __init__(self):
        self.token, self.chat, self.offset, self.at, self.db = os.environ.get("TELEGRAM_TOKEN", "").strip(), None, 0, 0, None

    def attach(self, db):
        self.db = db
        db.execute("create table if not exists settings(k text primary key, v text)")
        row = db.execute("select v from settings where k='chat'").fetchone()
        self.chat = os.environ.get("TELEGRAM_CHAT_ID") or (row[0] if row else None)

    def call(self, method, body):
        try:
            return http(f"https://api.telegram.org/bot{self.token}/{method}", body)
        except Exception as e:
            log("telegram error:", type(e).__name__)  # the exception text could hold the token

    def send(self, text):
        if self.token and self.chat: self.call("sendMessage", {"chat_id": self.chat, "text": text})

    def poll(self, report):
        if not self.token or time.time() - self.at < 5: return
        self.at = time.time()
        for u in (self.call("getUpdates", {"offset": self.offset, "timeout": 0}) or {}).get("result", []):
            self.offset = u["update_id"] + 1
            m = u.get("message") or {}; text = (m.get("text") or "").strip(); chat = m.get("chat") or {}
            if not self.chat and text.startswith("/start") and chat.get("type") == "private":
                self.chat = str(chat["id"])
                self.db.execute("insert or replace into settings values('chat',?)", (self.chat,)); self.db.commit()
                self.send("✅ Підключено. Сигнали приходитимуть сюди. Команда /report показує підсумок.")
            elif str(chat.get("id")) == str(self.chat) and text.startswith("/report"):
                self.send(report())


TG = Telegram()


def notify(text):
    log("\n" + text + "\n"); TG.send(text)


def binance_symbol(coin):
    return ("1000" + coin[1:] if coin.startswith("k") and coin[1:].isupper() else coin) + "USDT"


class Binance:
    """Which coins trade on Binance futures, and their price there."""
    def __init__(self):
        self.symbols, self.at = None, 0

    def listed(self, coin):
        if time.time() - self.at > 3600:
            self.at = time.time()
            try:
                info = http("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=20)
                self.symbols = {s["symbol"] for s in info["symbols"] if s["status"] == "TRADING"}
            except Exception as e:
                log("binance list unavailable:", type(e).__name__)
        return None if self.symbols is None else binance_symbol(coin) in self.symbols


def fmt(p):
    return f"{p:.6g}"


def hold(minutes):
    return f"{minutes:.0f} хв" if minutes < 120 else f"{minutes / 60:.0f} год"


class Bot:
    def __init__(self, db=DB):
        self.db = sqlite3.connect(db)
        self.db.executescript("""
        create table if not exists seen(trader text, coin text, szi real, primary key(trader, coin));
        create table if not exists ready(trader text primary key);
        create table if not exists trades(id integer primary key, trader text, coin text, side int,
          t0 real, px0 real, lead_px real, stop real, t1 real, px1 real, ret real, usd real, why text);""")
        TG.attach(self.db)
        self.binance = Binance()
        self.fee = CFG["fee_pct_per_side"] * 2
        self.usd = CFG["position_usd"]

    # ---- ledger
    def open_trades(self, trader=None, coin=None):
        q, a = "select id,trader,coin,side,t0,px0,stop from trades where t1 is null", []
        if trader:
            q += " and trader=? and coin=?"; a = [trader, coin]
        return self.db.execute(q, a).fetchall()

    def record(self, trader):
        r = [x[0] for x in self.db.execute("select ret from trades where trader=? and t1 is not null", (trader,))]
        return len(r), sum(r) / len(r) if r else 0.0, sum(x > 0 for x in r)

    def muted(self, trader):
        n, avg, _ = self.record(trader)
        return n >= CFG["mute_after_trades"] and avg <= 0

    def close(self, row, px, why):
        i, trader, coin, side, t0, px0, _ = row
        ret = side * (px / px0 - 1) * 100 - self.fee
        self.db.execute("update trades set t1=?,px1=?,ret=?,usd=?,why=? where id=?",
                        (time.time(), px, ret, ret / 100 * self.usd, why, i))
        self.db.commit()
        n, avg, w = self.record(trader)
        notify(f"⬜ ЗАКРИТИ {binance_symbol(coin)} {'LONG' if side > 0 else 'SHORT'} · {why}\n"
               f"Ціна {fmt(px)}, тривалість {hold((time.time() - t0) / 60)}\n"
               f"Результат на ${self.usd}: {ret / 100 * self.usd:+.2f} ({ret:+.2f}% після комісії)\n"
               f"Трейдер {self.name(trader)} у боті: {n} угод, {w} у плюсі, середня {avg:+.2f}%")

    def name(self, a):
        return next((t["name"] for t in CFG["traders"] if t["address"] == a), a[:8])

    # ---- signals
    def opened(self, t, coin, side, pos, equity, px):
        a, p = t["address"], t["profile"]
        lead = float(pos["entryPx"]); drift = side * (px / lead - 1) * 100
        c = p.get("coins", {}).get(coin); stop = px * (1 - side * p["stop_pct"] / 100)
        size = float(pos["positionValue"]); share = size / equity * 100 if equity else 0
        skip = None
        if self.binance.listed(coin) is False: skip = "монети немає на ф'ючерсах Binance"
        elif drift > CFG["max_drift_pct"]: skip = f"ціна вже втекла на {drift:.2f}% від входу трейдера"
        elif c and c["n"] >= 15 and c["avg"] < 0: skip = f"на цій монеті він у мінусі ({c['n']} угод, {c['avg']:+.2f}%)"
        elif self.muted(a): skip = "трейдера вимкнено: у боті він у мінусі"
        if skip:
            log(f"skip {t['name']} {coin}: {skip}"); return
        self.db.execute("insert into trades(trader,coin,side,t0,px0,lead_px,stop) values(?,?,?,?,?,?,?)",
                        (a, coin, side, time.time(), px, lead, stop)); self.db.commit()
        hist = f"{c['n']} угод, {c['win']}% у плюсі, середня {c['avg']:+.2f}%" if c else "раніше майже не торгував"
        n, avg, w = self.record(a)
        notify(f"{'🟢 LONG' if side > 0 else '🔴 SHORT'} {binance_symbol(coin)}\n"
               f"Вхід ~{fmt(px)} (трейдер зайшов по {fmt(lead)}, різниця {drift:+.2f}%)\n"
               f"Захист {fmt(stop)} (−{p['stop_pct']}%). Вихід: коли вийде трейдер, бот напише\n\n"
               f"Обґрунтування — {t['name']}:\n"
               f"• загалом {p['n']} угод, {p['win']}% у плюсі, плюс {p['med_win']:+.2f}% / мінус {p['med_loss']:+.2f}%\n"
               f"• на {coin}: {hist}\n"
               f"• тримає зазвичай {hold(p['hold_min'])}, просадка рахунку за місяць {p['dd_month']}%\n"
               f"• ця позиція ${size:,.0f} — {share:.0f}% його рахунку (звично ${p['size_med']:,})\n"
               f"• у боті: {n} угод, середня {avg:+.2f}%" + (f"\n• {p['note']}" if p.get("note") else ""))

    def step(self, states, mids):
        """states: {address: clearinghouseState}; mids: {coin: price}. One polling round."""
        for t in CFG["traders"]:
            a = t["address"]; st = states.get(a)
            if not st: continue
            now = {p["position"]["coin"]: p["position"] for p in st["assetPositions"]}
            old = dict(self.db.execute("select coin,szi from seen where trader=?", (a,)))
            first = self.db.execute("select 1 from ready where trader=?", (a,)).fetchone() is None
            equity = float(st["marginSummary"]["accountValue"])
            for coin in set(now) | set(old):
                n = float(now[coin]["szi"]) if coin in now else 0.0; o = old.get(coin, 0.0)
                if n == o: continue
                px = float(mids[coin]) if coin in mids else None
                if not first and px:
                    flip = n * o < 0
                    if o and (n == 0 or flip):
                        for r in self.open_trades(a, coin): self.close(r, px, "трейдер вийшов")
                    if n and (o == 0 or flip):
                        self.opened(t, coin, 1 if n > 0 else -1, now[coin], equity, px)
                    elif n and self.open_trades(a, coin) and abs(n) > abs(o) * 1.5:
                        notify(f"➕ {t['name']} збільшив {coin} у {abs(n / o):.1f} раза, зараз {fmt(px)}")
                elif not first: continue  # no price yet: retry next round
                if n: self.db.execute("insert or replace into seen values(?,?,?)", (a, coin, n))
                else: self.db.execute("delete from seen where trader=? and coin=?", (a, coin))
            if first:
                self.db.execute("insert into ready values(?)", (a,))
                log(f"watching {t['name']}: {len(now)} positions already open (ignored)")
            self.db.commit()
        for r in self.open_trades():
            _, _, coin, side, _, _, stop = r
            if coin in mids and side * (float(mids[coin]) - stop) <= 0:
                self.close(r, float(mids[coin]), "спрацював захист")

    def report(self):
        L = [f"📊 Підсумок бота (позиція ${self.usd}, після комісій)"]
        for t in CFG["traders"]:
            r = [x[0] for x in self.db.execute("select ret from trades where trader=? and t1 is not null order by t1", (t["address"],))]
            eq = peak = dd = 0.0
            for x in r: eq += x / 100 * self.usd; peak = max(peak, eq); dd = max(dd, peak - eq)
            L.append(f"{t['name']}: {len(r)} угод, у плюсі {sum(x > 0 for x in r)}, разом {eq:+.2f}$, просадка {dd:.2f}$"
                     + (" · ВИМКНЕНО" if self.muted(t["address"]) else ""))
        L.append(f"Відкрито зараз: {len(self.open_trades())}")
        return "\n".join(L)

    def run(self):
        day = datetime.now(timezone.utc).date(); errors = 0
        notify("🤖 Бот запущено. Стежу за: " + ", ".join(t["name"] for t in CFG["traders"]))
        while True:
            t0 = time.time(); states = {}
            for t in CFG["traders"]:  # one failed request must not hide the other traders
                try: states[t["address"]] = http(API, {"type": "clearinghouseState", "user": t["address"]})
                except Exception as e: log(f"no data for {t['name']}:", e)
            try:
                self.step(states, http(API, {"type": "allMids"})); ok = bool(states)
            except Exception as e:
                ok = False; log("round failed:", type(e).__name__, e)
            errors = 0 if ok else errors + 1
            if errors == 20: notify("⚠️ Бот не отримує дані вже 20 спроб поспіль. Відкриті угоди перевір сам.")
            if errors: time.sleep(min(60, 2 * errors))
            TG.poll(self.report)
            if datetime.now(timezone.utc).date() != day:
                day = datetime.now(timezone.utc).date(); notify(self.report())
            time.sleep(max(0.2, CFG["poll_seconds"] - (time.time() - t0)))


if __name__ == "__main__":
    b = Bot()
    print(b.report()) if "--report" in sys.argv else b.run()
