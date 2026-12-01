#!/usr/bin/env python3
"""
かぶのすけ 市場俯瞰スキャン（シーズン2〜）
全上場銘柄（プライム/スタンダード/グロースの内国株式）を対象に、
価格データだけを一括取得して「全体 → 市場区分 → 業種 → 個別（一次選別）」を集計する。
売買には使わない観測専用。詳細な財務データは取得しない（高速化のため）。
出力: market_overview.json
"""
import datetime
import io
import json
import sys
import time
import urllib.request

import numpy as np
import pandas as pd
import yfinance as yf

JPX_URL = "https://www.jpx.co.jp/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_j.xlsx"
SEGMENTS = {"プライム（内国株式）": "プライム", "スタンダード（内国株式）": "スタンダード", "グロース（内国株式）": "グロース"}
CHUNK = 250


def load_universe():
    """JPXの東証上場銘柄一覧から内国株式の銘柄リストを作る"""
    req = urllib.request.Request(JPX_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read()
    df = pd.read_excel(io.BytesIO(raw), dtype={"コード": str})
    df = df[df["市場・商品区分"].isin(SEGMENTS.keys())].copy()
    df["segment"] = df["市場・商品区分"].map(SEGMENTS)
    df["ticker"] = df["コード"].str.zfill(4) + ".T"
    meta = {}
    for _, row in df.iterrows():
        meta[row["ticker"]] = {
            "code": str(row["コード"]).zfill(4),
            "name": row["銘柄名"],
            "segment": row["segment"],
            "sector33": row["33業種区分"],
            "sector17": row["17業種区分"],
        }
    return meta


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    diff = np.diff(closes)
    gains = np.where(diff > 0, diff, 0.0)
    losses = np.where(diff < 0, -diff, 0.0)
    avg_gain = gains[-period:].mean()
    avg_loss = losses[-period:].mean()
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - 100 / (1 + rs), 1)


def stock_stats(closes, volumes):
    """価格系列からテクニカル指標を計算する（データ不足は None）"""
    if len(closes) < 2:
        return None
    price = float(closes[-1])
    chg1 = (price / float(closes[-2]) - 1) * 100 if closes[-2] else None
    ma25 = float(np.mean(closes[-25:])) if len(closes) >= 25 else None
    dev25 = (price / ma25 - 1) * 100 if ma25 else None
    chg60 = (price / float(closes[-60]) - 1) * 100 if len(closes) >= 60 and closes[-60] else None
    vol_r = None
    if len(volumes) >= 20:
        a5, a20 = np.mean(volumes[-5:]), np.mean(volumes[-20:])
        vol_r = round(float(a5 / a20), 2) if a20 > 0 else None
    turnover = price * float(volumes[-1]) / 1e8 if len(volumes) else None  # 億円
    high60 = float(np.max(closes[-60:])) if len(closes) >= 60 else None
    low60 = float(np.min(closes[-60:])) if len(closes) >= 60 else None
    return {
        "price": round(price, 1),
        "chg1": round(chg1, 2) if chg1 is not None else None,
        "dev25": round(dev25, 1) if dev25 is not None else None,
        "rsi": calc_rsi(closes),
        "chg60": round(chg60, 1) if chg60 is not None else None,
        "vol_r": vol_r,
        "turnover": round(turnover, 1) if turnover is not None else None,
        "is_high60": bool(high60 is not None and price >= high60),
        "is_low60": bool(low60 is not None and price <= low60),
    }


def aggregate(rows):
    """銘柄行のリストから市場概況を集計する"""
    valid = [r for r in rows if r.get("chg1") is not None]
    if not valid:
        return {}
    chgs = np.array([r["chg1"] for r in valid])
    above = [r for r in valid if r.get("dev25") is not None]
    return {
        "count": len(valid),
        "advancers": int((chgs > 0).sum()),
        "decliners": int((chgs < 0).sum()),
        "unchanged": int((chgs == 0).sum()),
        "avg_chg": round(float(chgs.mean()), 2),
        "median_chg": round(float(np.median(chgs)), 2),
        "pct_above_ma25": round(100 * sum(1 for r in above if r["dev25"] > 0) / len(above), 1) if above else None,
        "high60": sum(1 for r in valid if r.get("is_high60")),
        "low60": sum(1 for r in valid if r.get("is_low60")),
    }


def main():
    jst = datetime.timezone(datetime.timedelta(hours=9))
    now = datetime.datetime.now(jst)
    print(f"🛰 市場俯瞰スキャン開始: {now.strftime('%Y/%m/%d %H:%M JST')}")

    meta = load_universe()
    tickers = sorted(meta.keys())
    print(f"   対象: {len(tickers)} 銘柄（内国株式）")

    rows = []
    t0 = time.time()
    for i in range(0, len(tickers), CHUNK):
        chunk = tickers[i:i + CHUNK]
        try:
            data = yf.download(chunk, period="3mo", interval="1d", group_by="ticker",
                               threads=True, progress=False, auto_adjust=False)
        except Exception as e:
            print(f"  ⚠ chunk {i}: {e}", file=sys.stderr)
            continue
        for t in chunk:
            try:
                sub = data[t] if len(chunk) > 1 else data
                closes = sub["Close"].dropna().values
                volumes = sub["Volume"].dropna().values
                if len(closes) < 2:
                    continue
                st = stock_stats(closes, volumes)
                if st is None:
                    continue
                st.update(meta[t])
                rows.append(st)
            except Exception:
                continue
        print(f"   ... {min(i + CHUNK, len(tickers))}/{len(tickers)} 取得済み（有効 {len(rows)}）")

    print(f"   取得完了: {len(rows)} 銘柄 / {time.time() - t0:.0f}秒")

    # 全体・市場区分
    market = aggregate(rows)
    segments = {}
    for seg in ["プライム", "スタンダード", "グロース"]:
        segments[seg] = aggregate([r for r in rows if r["segment"] == seg])

    # 業種（33業種）
    sectors = []
    for sec in sorted({r["sector33"] for r in rows}):
        agg = aggregate([r for r in rows if r["sector33"] == sec])
        if agg:
            agg["sector"] = sec
            sectors.append(agg)
    sectors_by_chg = sorted(sectors, key=lambda x: x["avg_chg"], reverse=True)
    sectors_by_breadth = sorted(sectors, key=lambda x: (x["pct_above_ma25"] or 0), reverse=True)

    # 一次選別（テクニカルのみ。配当・財務は未確認であることを明記する）
    screen = [r for r in rows
              if r.get("rsi") is not None and r["rsi"] <= 35
              and r.get("dev25") is not None and r["dev25"] <= -3
              and (r.get("turnover") or 0) >= 1.0]
    screen.sort(key=lambda x: x["dev25"])
    screen_top = [{k: r[k] for k in ("code", "name", "segment", "sector33", "price", "chg1", "dev25", "rsi", "chg60", "turnover")}
                  for r in screen[:50]]

    by_chg = sorted([r for r in rows if r.get("chg1") is not None], key=lambda x: x["chg1"], reverse=True)
    brief = lambda r: {k: r[k] for k in ("code", "name", "segment", "sector33", "price", "chg1", "rsi")}
    top_gainers = [brief(r) for r in by_chg[:20]]
    top_decliners = [brief(r) for r in by_chg[-20:]][::-1]

    out = {
        "updated_at": now.strftime("%Y/%m/%d %H:%M"),
        "universe": {
            "total": len(rows),
            "プライム": segments["プライム"].get("count", 0),
            "スタンダード": segments["スタンダード"].get("count", 0),
            "グロース": segments["グロース"].get("count", 0),
        },
        "market": market,
        "segments": segments,
        "sectors_by_chg": sectors_by_chg,
        "sectors_by_breadth": sectors_by_breadth,
        "screen": {"criteria": "RSI<=35 かつ 25日線乖離<=-3% かつ 売買代金>=1億円（テクニカル一次選別。配当・財務は未確認）",
                   "count": len(screen), "top": screen_top},
        "top_gainers": top_gainers,
        "top_decliners": top_decliners,
    }
    with open("market_overview.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"📊 全体: 値上がり{market.get('advancers')} / 値下がり{market.get('decliners')}、平均{market.get('avg_chg')}%、25日線超え{market.get('pct_above_ma25')}%")
    print(f"🏭 強い業種: {', '.join(s['sector'] for s in sectors_by_chg[:3])}")
    print(f"🔍 一次選別: {len(screen)} 銘柄")
    print("✅ market_overview.json を出力しました")


if __name__ == "__main__":
    main()
