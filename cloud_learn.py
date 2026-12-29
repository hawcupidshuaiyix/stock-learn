#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端每日学习（GitHub Actions 每天 15:40 北京时间自动跑）—— 不需要开电脑、不需要通达信。

做什么（和本地 limitstudy.collect 同一套口径）：
  · 全市场主板（非 ST，universe.json 里 3053 只）取近 320 根日线（腾讯前复权，失败用新浪/东财）
  · 统计当天 涨停（涨幅 ≥9.5%）/ 跌停（≤ −9.5%），记下前一日特征：
      pct1 前日涨幅、vr1 前日量比、pos250 250日位置、r60 60日涨幅、amt1 前日成交额、
      above5 前日收在五线之上、bull 前日多头排列、streak 连板数
  · 「涨停观察池」watch：当天涨幅 ≥5% 且 量比 ≥2 且（五线之上 或 250日位 ≥75%）→ 只观察不买
输出（都写在 data/ 下，提交回仓库）：
  data/limit.jsonl   每天一行（和本地 limitstudy 的格式一样，本地「导入云端学习」可直接并进去）
  data/last.md       当天日报（涨停/跌停/观察池）
  data/market.json   每天的市场概况（涨跌家数）
幂等：limit.jsonl 里已有今天的数据 → 直接退出。
"""
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
LIMIT = os.path.join(DATA, "limit.jsonl")
LASTMD = os.path.join(DATA, "last.md")
SIGS = os.path.join(DATA, "sigs.jsonl")
MARKET = os.path.join(DATA, "market.json")
UNIV = os.path.join(ROOT, "universe.json")

TAIL = 320
WORKERS = int(os.environ.get("CLOUD_WORKERS", "12"))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"


def http_get(url, timeout=10, tries=3):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": "https://finance.qq.com/", "Connection": "close"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace").strip()
        except Exception as e:
            last = e
            time.sleep(0.4 + k * 0.6)
    raise last if last else RuntimeError("http_get failed")


def tencent_kline(m, code, n=TAIL):
    """腾讯：前复权日线。数组 [date, open, close, high, low, volume]。"""
    sym = m + code
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,qfq" % (sym, n))
    try:
        j = json.loads(http_get(url, timeout=10, tries=2))
    except Exception:
        return []
    node = (j.get("data") or {}).get(sym) or {}
    arr = node.get("qfqday") or node.get("day") or []
    out = []
    for it in arr:
        try:
            out.append({"d": int(str(it[0]).replace("-", "")), "o": float(it[1]), "c": float(it[2]),
                        "h": float(it[3]), "l": float(it[4]), "v": float(it[5]) * 100.0})
        except Exception:
            continue
    return out


def sina_kline(m, code, n=TAIL):
    """新浪：未复权日线（兜底）。"""
    sym = m + code
    url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d" % (sym, min(n, 1023)))
    try:
        txt = http_get(url, timeout=8, tries=1)
    except Exception:
        return []
    out = []
    for mm in re.finditer(r'\{"day":"([^"]+)","open":"([\d.]+)","high":"([\d.]+)","low":"([\d.]+)",'
                          r'"close":"([\d.]+)","volume":"?(\d+)', txt):
        d, o, h, l, c, v = mm.groups()
        out.append({"d": int(d[:10].replace("-", "")), "o": float(o), "h": float(h), "l": float(l),
                    "c": float(c), "v": float(v)})
    return out[-n:] if n else out


def em_kline(m, code, n=TAIL):
    """东方财富：前复权日线（含成交额）兜底。"""
    secid = ("1." if m == "sh" else "0.") + code
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%s"
           "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=1&end=20500101&lmt=%d"
           % (secid, n))
    try:
        j = json.loads(http_get(url, timeout=10, tries=1))
    except Exception:
        return []
    out = []
    for k in ((j.get("data") or {}).get("klines") or []):
        p = k.split(",")
        try:
            out.append({"d": int(p[0].replace("-", "")), "o": float(p[1]), "c": float(p[2]),
                        "h": float(p[3]), "l": float(p[4]), "v": float(p[5]) * 100.0, "a": float(p[6])})
        except Exception:
            continue
    return out


def fetch_bars(m, code):
    b = tencent_kline(m, code)
    if len(b) >= 130:
        return b
    b = sina_kline(m, code)
    if len(b) >= 130:
        return b
    return em_kline(m, code)


def _ma(c, i, k):
    if i - k + 1 < 0:
        return None
    return sum(c[i - k + 1:i + 1]) / k


def work(item):
    """取一只票的日线 → 算最后一天的特征。返回 dict 或 None。"""
    m, code, name = item["m"], item["code"], item["name"]
    try:
        bars = fetch_bars(m, code)
        if len(bars) < 130:
            return None
        c = [b["c"] for b in bars]
        h = [b.get("h") or b["c"] for b in bars]
        v = [b.get("v") or 0 for b in bars]
        a = [b.get("a") or 0 for b in bars]
        if not a[-1]:
            a = [v[j] * c[j] for j in range(len(c))]   # 腾讯/新浪没有成交额 → 量×价 近似
        i = len(c) - 1
        d = bars[i]["d"]
        if c[i - 1] <= 0:
            return None
        pct = (c[i] / c[i - 1] - 1) * 100
        is_up = pct >= 9.5
        is_dn = pct <= -9.5
        pct1 = (c[i - 1] / c[i - 2] - 1) * 100 if i >= 2 and c[i - 2] > 0 else 0.0
        v5 = sum(v[i - 6:i - 1]) / 5.0 if i >= 6 else 0.0
        vr1 = (v[i - 1] / v5) if v5 > 0 else 0.0
        w = c[max(0, i - 250):i]
        lo, hi = min(w), max(w)
        pos250 = (c[i - 1] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        r60 = (c[i - 1] / c[i - 61] - 1) * 100 if i >= 61 and c[i - 61] > 0 else 0.0
        m5, m10, m20, m60, m120 = _ma(c, i - 1, 5), _ma(c, i - 1, 10), _ma(c, i - 1, 20), _ma(c, i - 1, 60), _ma(c, i - 1, 120)
        c1 = c[i - 1]
        above5 = 1 if (m5 and m10 and m20 and m60 and m120 and c1 > max(m5, m10, m20, m60, m120)) else 0
        bull = 1 if (m5 and m10 and m20 and m5 > m10 > m20) else 0
        out = {"m": m, "code": code, "name": name, "d": d, "pct": round(pct, 2)}
        if is_up or is_dn:
            k = 0
            j = i
            while j >= 1 and c[j - 1] > 0:
                pj = (c[j] / c[j - 1] - 1) * 100
                if (is_up and pj >= 9.5) or (is_dn and pj <= -9.5):
                    k += 1
                    j -= 1
                else:
                    break
            rec = {"m": m, "code": code, "name": name, "pct": round(pct, 2),
                   "pct1": round(pct1, 2), "vr1": round(vr1, 2), "pos250": round(pos250, 1),
                   "r60": round(r60, 1), "amt1": round(float(a[i - 1]), 0),
                   "above5": above5, "bull": bull, "streak": k, "first": (k == 1)}
            out["rec"] = rec
            out["kind"] = "up" if is_up else "dn"
        else:
            out["kind"] = ""
            h_pct = (h[i] / c[i - 1] - 1) * 100
            if h_pct >= 9.5:          # 炸板：盘中触板但收盘没封住
                out["kind"] = "zb"
                out["rec"] = {"m": m, "code": code, "name": name, "pct": round(pct, 2),
                              "pct1": round(pct1, 2), "vr1": round(vr1, 2), "pos250": round(pos250, 1),
                              "r60": round(r60, 1), "amt1": round(float(a[i - 1]), 0),
                              "above5": above5, "bull": bull, "streak": 0, "first": False,
                              "hpct": round(h_pct, 2)}
        # 观察池（当天收盘算）
        v5n = sum(v[i - 5:i]) / 5.0 if i >= 5 else 0.0
        vr_now = v[i] / v5n if v5n > 0 else 0.0
        m5n, m10n, m20n, m60n, m120n = _ma(c, i, 5), _ma(c, i, 10), _ma(c, i, 20), _ma(c, i, 60), _ma(c, i, 120)
        above5n = bool(m5n and m10n and m20n and m60n and m120n and c[i] > max(m5n, m10n, m20n, m60n, m120n))
        w2 = c[max(0, i - 249):i + 1]
        lo2, hi2 = min(w2), max(w2)
        pos250n = (c[i] - lo2) / (hi2 - lo2) * 100 if hi2 > lo2 else 50.0
        if (not is_up) and pct >= 5.0 and vr_now >= 2.0 and (above5n or pos250n >= 75.0):
            out["watch"] = {"m": m, "code": code, "name": name, "pct": round(pct, 2),
                            "vr": round(vr_now, 2), "pos250": round(pos250n, 1),
                            "above5": 1 if above5n else 0}
        # 2026-12-29 23:30：S 信号「低位缩量中阳」（与本地 boards.sigS 同口径）
        #   当日涨 5~9.5%（未涨停） + 250日位置<50% + 量比<1.5 + 收盘在五线之下
        if (not is_up) and 5.0 <= pct < 9.5 and pos250n < 50.0 and vr_now < 1.5 and not above5n:
            out["sig_s"] = {"m": m, "code": code, "name": name, "price": round(c[i], 2),
                            "pct": round(pct, 2), "pos250": round(pos250n, 1), "vr": round(vr_now, 2)}
        return out
    except Exception:
        return None


def load_days():
    days = set()
    if os.path.isfile(LIMIT):
        for ln in open(LIMIT, encoding="utf-8"):
            ln = ln.strip()
            if not ln:
                continue
            try:
                days.add(int(json.loads(ln).get("d") or 0))
            except Exception:
                pass
    return days


def main():
    if not os.path.isfile(UNIV):
        print("universe.json 不存在")
        return 1
    univ = json.load(open(UNIV, encoding="utf-8"))
    print("universe", len(univ), flush=True)
    t0 = time.time()
    rows = []
    nfail = 0
    with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for r in ex.map(work, univ):
            if r is None:
                nfail += 1
            else:
                rows.append(r)
    print("fetched %d ok, %d fail, %.0fs" % (len(rows), nfail, time.time() - t0), flush=True)
    if not rows:
        return 1
    # 当天 = 多数股票最后一根K线的日期
    cnt = {}
    for r in rows:
        cnt[r["d"]] = cnt.get(r["d"], 0) + 1
    day = max(cnt.items(), key=lambda kv: kv[1])[0]
    rows = [r for r in rows if r["d"] == day]
    if day in load_days():
        print("already has", day, "→ skip")
        return 0
    sigs = [r["sig_s"] for r in rows if r.get("sig_s")]
    sigs.sort(key=lambda x: x.get("pos250") or 0)
    up = [r["rec"] for r in rows if r.get("kind") == "up"]
    dn = [r["rec"] for r in rows if r.get("kind") == "dn"]
    zb = [r["rec"] for r in rows if r.get("kind") == "zb"]
    watch = [r["watch"] for r in rows if r.get("watch")]
    watch.sort(key=lambda x: -x["vr"])
    b_up = sum(1 for r in rows if r["pct"] > 0)
    b_dn = sum(1 for r in rows if r["pct"] < 0)
    rec = {"d": day, "zone": "", "scanned": len(rows), "up_n": len(up), "dn_n": len(dn),
           "zb_n": len(zb), "up": up, "dn": dn, "zb": zb, "watch": watch[:30],
           "breadth_up": b_up, "breadth_dn": b_dn,
           "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 8 * 3600)), "src": "github-actions"}
    os.makedirs(DATA, exist_ok=True)
    with open(LIMIT, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    mk = {"d": day, "scanned": len(rows), "up_n": len(up), "dn_n": len(dn),
          "breadth_up": b_up, "breadth_dn": b_dn, "up_ratio": round(b_up / max(1, len(rows)) * 100, 1)}
    old = []
    if os.path.isfile(MARKET):
        try:
            old = json.load(open(MARKET, encoding="utf-8"))
        except Exception:
            old = []
    # S 信号（每日一行，幂等）
    try:
        have = False
        if os.path.isfile(SIGS):
            for ln in open(SIGS, encoding="utf-8"):
                try:
                    if int(json.loads(ln).get("d") or 0) == day:
                        have = True
                        break
                except Exception:
                    pass
        if not have:
            os.makedirs(DATA, exist_ok=True)
            with open(SIGS, "a", encoding="utf-8") as f:
                f.write(json.dumps({"d": day, "n": len(sigs), "rows": sigs}, ensure_ascii=False) + "\n")
    except Exception:
        pass
    old = [x for x in old if int(x.get("d") or 0) != day] + [mk]
    json.dump(old[-400:], open(MARKET, "w", encoding="utf-8"), ensure_ascii=False)

    L = []
    L.append("# 云端每日学习 · %s" % day)
    L.append("")
    L.append("- 扫描 %d 只｜涨停 %d 只｜跌停 %d 只｜上涨 %d / 下跌 %d" % (len(rows), len(up), len(dn), b_up, b_dn))
    L.append("- 涨停：" + "、".join("%s %s +%.1f%%%s" % (x["name"], x["code"], x["pct"],
                                                      ("（%d板）" % x["streak"]) if x["streak"] > 1 else "") for x in up[:60]))
    L.append("- 跌停：" + "、".join("%s %s %.1f%%" % (x["name"], x["code"], x["pct"]) for x in dn[:40]))
    L.append("- 炸板（盘中触板收盘没封住）：%d 只　%s" % (len(zb), "、".join("%s %s 最高+%.1f%% 收%.1f%%" % (
        x["name"], x["code"], x["hpct"], x["pct"]) for x in zb[:40])))
    L.append("- 涨停观察池（只观察不买）：" + ("、".join("%s %s +%.1f%% 量比%.1f 位%.0f%%" % (
        x["name"], x["code"], x["pct"], x["vr"], x["pos250"]) for x in watch[:20]) or "—"))
    L.append("- S 信号「低位缩量中阳」%d 只（训练池 · 不买）：%s" % (len(sigs), "、".join(
        "%s %s +%.1f%% 位%.0f%% 量比%.1f" % (x["name"], x["code"], x["pct"], x["pos250"], x["vr"]) for x in sigs[:40])))
    open(LASTMD, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print("day", day, "up", len(up), "dn", len(dn), "zb", len(zb), "watch", len(watch), "sigs", len(sigs), "breadth", b_up, b_dn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
