"""Hourly live signal -> Telegram. Runs on GitHub Actions (or any server).
Env: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, PAIRS (default EURUSD, comma separated).
Flags: --test (send a test message), --dry (print only)."""
import os, sys, json, urllib.request, urllib.parse
import numpy as np, pandas as pd
import backtest2 as b

TICKERS = {"EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "USDJPY=X", "USDCHF": "USDCHF=X",
           "USDCAD": "USDCAD=X", "AUDUSD": "AUDUSD=X", "NZDUSD": "NZDUSD=X"}
TESTED = {"EURUSD"}  # only pair run through the walk-forward backtest so far

def fetch(pair):
    import yfinance as yf
    df = yf.download(TICKERS[pair], period="729d", interval="1h", progress=False, auto_adjust=False)
    if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)[["open", "high", "low", "close"]].dropna()
    idx = df.index if df.index.tz is not None else df.index.tz_localize("UTC")
    df.index = idx.tz_convert("Etc/GMT+5").tz_localize(None)   # same clock as the HistData backtest (UTC-5, no DST)
    df.index.name = "time"
    now = pd.Timestamp.now(tz="UTC").tz_convert("Etc/GMT+5").tz_localize(None)
    if df.index[-1] + pd.Timedelta(hours=1) > now: df = df.iloc[:-1]   # drop the unfinished candle
    return df

def compute(df, pair):
    p = b.P; X, atr = b.features(df)
    y = (df.close.shift(-p["H"]) > df.close).astype(int)
    ok = (X.notna().all(axis=1) & df.close.shift(-p["H"]).notna()).values
    tr = np.where(ok)[0][-(p["TRAIN"] - p["H"]):]
    m = b.make_model().fit(X.iloc[tr], y.iloc[tr])
    def side_at(k):
        row = X.iloc[[k]]
        if row.isna().any(axis=1).iloc[0]: return 0, 0.5
        pr = float(m.predict_proba(row)[0, 1])
        s = 1 if pr > p["THRESH"] else -1 if pr < 1 - p["THRESH"] else 0
        if row["atr_pct"].iloc[0] < p["MIN_ATR_PCT"]: s = 0
        return s, pr
    s, pr = side_at(-1); prev, _ = side_at(-2)
    px, A = float(df.close.iloc[-1]), float(atr.iloc[-1]); dec = 3 if "JPY" in pair else 5
    out = dict(pair=pair, asof=str(df.index[-1]), prob_up=round(pr, 3), price=round(px, dec), side=s, new=(s != 0 and s != prev))
    if s: out["sl"] = round(px - s * p["SL"] * A, dec); out["tp"] = round(px + s * p["TP"] * A, dec)
    return out

def message(r):
    name = "BUY" if r["side"] == 1 else "SELL"
    conf = r["prob_up"] if r["side"] == 1 else 1 - r["prob_up"]
    warn = "" if r["pair"] in TESTED else "\n⚠️ This pair has not been backtested."
    return (f"📈 <b>{name} {r['pair']}</b> (H1 signal)\nPrice ~ <code>{r['price']}</code>\n"
            f"SL <code>{r['sl']}</code>\nTP <code>{r['tp']}</code>\nModel confidence {conf:.0%}\n"
            f"Tap a number to copy. Check the price in MT5 first.\n"
            f"⚠️ Model unproven in backtests. Demo account only.{warn}")

def send(text, dry=False):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if dry or not (tok and chat):
        print("[not sent]\n" + text); return
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML"}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=20).read()
    print("sent")

if __name__ == "__main__":
    dry = "--dry" in sys.argv
    if "--test" in sys.argv:
        send("✅ FX signal bot is connected.", dry); sys.exit()
    for pair in [x.strip().upper() for x in os.environ.get("PAIRS", "EURUSD").split(",") if x.strip()]:
        try:
            r = compute(fetch(pair), pair); print(json.dumps(r))
            if r["new"]: send(message(r), dry)
        except Exception as e:
            print(pair, "failed:", e)
