"""v2: 24h horizon, multi-timeframe + volatility features, ATR stop/take-profit, one trade at a time.
Usage: python backtest2.py prices.csv   (also writes signal.json for the latest bar)"""
import sys, json
import numpy as np, pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier

P = dict(H=24, PIP=0.0001, SPREAD_PIPS=2, TRAIN=3000, TEST=400, THRESH=0.55, SL=1.5, TP=2.5, MIN_ATR_PCT=0.2)

def load(path):
    return pd.read_csv(path, parse_dates=["time"]).set_index("time").sort_index()

def features(df):
    c = df.close; f = pd.DataFrame(index=df.index)
    for n in (3, 6, 12, 24, 72): f[f"ret{n}"] = c.pct_change(n)
    for n in (10, 20, 50, 100): f[f"ema{n}"] = c / c.ewm(span=n).mean() - 1
    d = c.diff(); up = d.clip(lower=0).rolling(14).mean(); dn = (-d.clip(upper=0)).rolling(14).mean()
    f["rsi"] = 100 - 100 / (1 + up / (dn + 1e-12))
    f["macd"] = (c.ewm(span=12).mean() - c.ewm(span=26).mean()) / c
    tr = pd.concat([df.high - df.low, (df.high - c.shift()).abs(), (df.low - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean(); f["atr"] = atr / c
    f["atr_ratio"] = atr / tr.rolling(120).mean()
    f["atr_pct"] = atr.rolling(500, min_periods=100).rank(pct=True)
    ma, sd = c.rolling(20).mean(), c.rolling(20).std(); f["bb"] = (c - ma) / (2 * sd + 1e-12)
    for n in (24, 120):
        hi, lo = df.high.rolling(n).max(), df.low.rolling(n).min(); f[f"rng{n}"] = (c - lo) / (hi - lo + 1e-12)
    for name, rule in (("h4", "4h"), ("d1", "1D")):  # previous COMPLETED higher-timeframe bar only
        s = c.resample(rule).last().dropna()
        f[f"{name}_trend"] = (s / s.ewm(span=10).mean() - 1).shift(1).reindex(df.index, method="ffill")
        f[f"{name}_mom"] = s.pct_change(5).shift(1).reindex(df.index, method="ffill")
    h = df.index.hour
    f["hour"] = h; f["dow"] = df.index.dayofweek
    f["london"] = ((h >= 7) & (h < 16)).astype(int); f["ny"] = ((h >= 12) & (h < 21)).astype(int)
    return f, atr

def trade(i, pos, atr_i, hi, lo, cl, p):
    entry = cl[i]; sl, tp = p["SL"] * atr_i, p["TP"] * atr_i; n = len(cl); end = min(i + p["H"], n - 1)
    for j in range(i + 1, end + 1):
        if pos == 1:
            if lo[j] <= entry - sl: return j, -sl      # SL checked first (conservative)
            if hi[j] >= entry + tp: return j, tp
        else:
            if hi[j] >= entry + sl: return j, -sl
            if lo[j] <= entry - tp: return j, tp
    return end, pos * (cl[end] - entry)

def make_model(): return HistGradientBoostingClassifier(max_depth=3, max_iter=100, learning_rate=0.05)

def run(path, verbose=True, **over):
    p = {**P, **over}; df = load(path); X, atr = features(df)
    cl, hi, lo, a = df.close.values, df.high.values, df.low.values, atr.values
    y = (df.close.shift(-p["H"]) > df.close).astype(int)
    ok = X.notna().all(axis=1) & df.close.shift(-p["H"]).notna()
    idx = np.where(ok.values)[0]; res = []
    for s in range(0, len(idx) - p["TRAIN"] - p["TEST"] + 1, p["TEST"]):
        tr = idx[s:s + p["TRAIN"] - p["H"]]; te = idx[s + p["TRAIN"]:s + p["TRAIN"] + p["TEST"]]
        m = make_model().fit(X.iloc[tr], y.iloc[tr]); pr = m.predict_proba(X.iloc[te])[:, 1]
        busy = -1
        for i, pi in zip(te, pr):
            if i <= busy or X["atr_pct"].iloc[i] < p["MIN_ATR_PCT"]: continue
            pos = 1 if pi > p["THRESH"] else -1 if pi < 1 - p["THRESH"] else 0
            if not pos: continue
            j, r = trade(i, pos, a[i], hi, lo, cl, p); busy = j
            res.append((r - p["SPREAD_PIPS"] * p["PIP"]) / p["PIP"])
    r = np.array(res)
    if not len(r): print("no trades"); return None
    eq = np.cumsum(r); dd = (np.maximum.accumulate(eq) - eq).max()
    gp, gl = r[r > 0].sum(), -r[r < 0].sum()
    out = dict(trades=len(r), win=float((r > 0).mean()), avg_pips=float(r.mean()), total_pips=float(eq[-1]),
               max_dd_pips=float(dd), profit_factor=float(gp / gl if gl else np.inf))
    if verbose: print({k: round(v, 3) for k, v in out.items()})
    return out

def latest_signal(path, **over):
    p = {**P, **over}; df = load(path); X, atr = features(df)
    y = (df.close.shift(-p["H"]) > df.close).astype(int)
    ok = (X.notna().all(axis=1) & df.close.shift(-p["H"]).notna()).values
    tr = np.where(ok)[0][-(p["TRAIN"] - p["H"]):]
    m = make_model().fit(X.iloc[tr], y.iloc[tr])
    last = X.iloc[[-1]]; prob = float(m.predict_proba(last)[0, 1])
    px, A = float(df.close.iloc[-1]), float(atr.iloc[-1])
    pos = 1 if prob > p["THRESH"] else -1 if prob < 1 - p["THRESH"] else 0
    if last["atr_pct"].iloc[0] < p["MIN_ATR_PCT"]: pos = 0
    sig = dict(asof=str(df.index[-1]), pair="EURUSD", prob_up=round(prob, 3), price=round(px, 5),
               side="BUY" if pos == 1 else "SELL" if pos == -1 else "WAIT")
    if pos:
        sig["sl"] = round(px - pos * p["SL"] * A, 5); sig["tp"] = round(px + pos * p["TP"] * A, 5)
    json.dump(sig, open("signal.json", "w"), indent=1); return sig

if __name__ == "__main__":
    path = sys.argv[1]; pip = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0001
    run(path, PIP=pip); print(latest_signal(path, PIP=pip))
