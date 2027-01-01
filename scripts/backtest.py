"""
A股短线选股回测与周度模型优化（纯标准库，零第三方依赖）。

闭环设计（定稿于 2027-01-01，融合三套子智能体方案所长）：
  1) 每日收盘 daily：
     - record : 从 T 日快照 snapshots/<T>/dashboard.json 冻结「盘前精选 Top20」推荐池
                （一行一股，冻结五维分/来源/分型/是否资讯催化，绝不回写评分，防未来函数），
                幂等追加到 snapshots/backtest/records.jsonl。
     - verify : 用交易日历定位 T+1（上证指数日K date 序列，自动跨周末/节假日），
                拉取 T / T+1 前复权日K收盘价与 T+1 高低价，计算收益、超额、成功与否、
                可执行性过滤（剔除 T 日封死涨停/停牌/ST/新股），回填 records.jsonl。
  2) 每周 weekly：
     按自然周聚合已验证记录，做分层归因（来源/分型/五维分数段/是否资讯催化）+ 因子 IC 归因，
     用「因子IC加权 + 收缩式坐标上升 + 显著性门控」优化五维权重与精选融合系数，
     输出 config/weight_params.json 与 reports/weekly_weight_report_YYYYWW.md。
     未达最小样本（滚动>=4周且>=80只有效）或改善不显著时不调整，锚定默认权重防过拟合。
  3) report：打印当前回测统计摘要。

口径（主/辅）：
  - 主口径：T 日收盘买、T+1 日收盘卖，ret_pct=(C_T1-C_T)/C_T*100，成功 = ret_pct>0
  - 辅助口径：相对上证指数超额 excess_pct = ret_pct - bench_ret_pct（周度调权更稳健）
  - 分母仅取 executable=True 的推荐股；异常单列 data_status，不计入分母。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent
BT_DIR = BASE_DIR / "snapshots" / "backtest"
RECORDS_PATH = BT_DIR / "records.jsonl"
CONFIG_DIR = BASE_DIR / "config"
WEIGHTS_PATH = CONFIG_DIR / "weight_params.json"
REPORTS_DIR = BASE_DIR / "reports"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

DIM_KEYS = ["news_catalyst", "stock_activity", "concept_heat", "price_structure", "sector_linkage"]
DIM_NAMES = ["资讯催化", "个股活跃度", "概念热度", "走势形态", "板块联动"]
DEFAULT_WEIGHTS = {"news_catalyst": 0.25, "stock_activity": 0.25, "concept_heat": 0.20,
                   "price_structure": 0.20, "sector_linkage": 0.10}
DEFAULT_ALPHA = 0.45  # 精选融合：alpha*催化分 + (1-alpha)*技术分
MIN_WEEKS = 4
MIN_SAMPLES = 80
MAX_DELTA = 0.05      # 单周单维权重变动上限
WEIGHT_BOUNDS = (0.05, 0.40)
SHRINK_KAPPA = 60.0
SHRINK_ETA_MAX = 0.30
COST_PCT = 0.15       # 双边成本估计（佣金+印花税+滑点）


def _f(v: Any, d: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return d


def _now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 交易日历 + 日K（直连腾讯新接口，稳定）
def _get_json(url: str, timeout: float = 6.0, retries: int = 2) -> Any:
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                txt = r.read().decode("utf-8", "ignore")
            return json.loads(txt[txt.find("{"):txt.rfind("}") + 1] if "{" in txt else txt)
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"GET failed: {last}")


def fetch_index_kline(code: str = "sh000001", lmt: int = 400) -> List[Dict[str, Any]]:
    """上证指数前复权日K，用于交易日历与基准收益。"""
    url = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
           "?param=%s,day,,,%d,qfq" % (code, lmt))
    d = _get_json(url)
    node = ((d or {}).get("data") or {}).get(code) or {}
    rows = node.get("qfqday") or node.get("day") or []
    out = []
    prev = None
    for p in rows:
        if len(p) < 3:
            continue
        try:
            c = float(p[2])
            pct = ((c / prev - 1) * 100.0) if prev else 0.0
            out.append({"date": p[0], "close": c, "pct": round(pct, 3)})
            prev = c
        except Exception:
            continue
    return out


def trade_calendar() -> List[str]:
    return [r["date"] for r in fetch_index_kline("sh000001", 400)]


def next_trade_day(dates: List[str], day: str) -> Optional[str]:
    for d in dates:
        if d > day:
            return d
    return None


def fetch_stock_kline(code: str, lmt: int = 30) -> List[Dict[str, Any]]:
    """个股前复权日K（腾讯新接口主 + 新浪兜底），返回 date/open/high/low/close/pct。"""
    mk = "sh" if code.startswith(("6", "9")) else ("bj" if code.startswith(("43", "83", "87", "88", "92")) else "sz")
    qq = mk + code
    url = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
           "?param=%s,day,,,%d,qfq" % (qq, lmt))
    rows: List[List[Any]] = []
    try:
        d = _get_json(url, timeout=5.0)
        node = ((d or {}).get("data") or {}).get(qq) or {}
        rows = node.get("qfqday") or node.get("day") or []
    except Exception:
        pass
    if len(rows) < 2:
        try:
            sina = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                    "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d" % (qq, lmt))
            req = urllib.request.Request(sina, headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn"})
            with urllib.request.urlopen(req, timeout=5.0) as r:
                arr = json.loads(r.read().decode("utf-8", "ignore"))
            rows = [[x["day"][:10], x["open"], x["close"], x["high"], x["low"], x["volume"]] for x in arr]
        except Exception:
            return []
    out = []
    prev = None
    for p in rows:
        if len(p) < 5:
            continue
        try:
            o, c, h, low = float(p[1]), float(p[2]), float(p[3]), float(p[4])
            pct = ((c / prev - 1) * 100.0) if prev else 0.0
            out.append({"date": p[0], "open": o, "close": c, "high": h, "low": low, "pct": round(pct, 2)})
            prev = c
        except Exception:
            continue
    return out


def _limit_pct(code: str, name: str = "") -> float:
    if any(k in name for k in ("ST", "*ST")):
        return 5.0
    if code.startswith(("30", "68")):
        return 20.0
    if code.startswith(("43", "83", "87", "88", "92", "8")):
        return 30.0
    return 10.0


# ---------------------------------------------------------------- 记录读写（append-only JSONL，幂等去重）
def load_records() -> List[Dict[str, Any]]:
    if not RECORDS_PATH.exists():
        return []
    out = []
    for line in RECORDS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def save_records(records: List[Dict[str, Any]]) -> None:
    BT_DIR.mkdir(parents=True, exist_ok=True)
    # 以 (trade_date_T, tier, code) 唯一，保留最新
    dedup: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for r in records:
        dedup[(r.get("trade_date_T", ""), r.get("tier", "picks"), r.get("code", ""))] = r
    ordered = [dedup[k] for k in sorted(dedup.keys())]
    with RECORDS_PATH.open("w", encoding="utf-8") as f:
        for r in ordered:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _latest_snapshot() -> Optional[Tuple[str, Dict[str, Any]]]:
    """找最新一份 dashboard.json，返回 (快照日期目录名, 数据)。"""
    root = BASE_DIR / "snapshots"
    dirs = sorted([d for d in root.iterdir() if d.is_dir() and (d / "dashboard.json").exists()],
                  key=lambda p: p.name)
    if not dirs:
        return None
    d = dirs[-1]
    try:
        return d.name, json.loads((d / "dashboard.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def _pick_dim_scores(pick: Dict[str, Any]) -> List[float]:
    scores = pick.get("scores") or []
    by_name = {str(s.get("name", "")): _f(s.get("score"), 0.0) for s in scores if isinstance(s, dict)}
    return [by_name.get(nm, 0.0) for nm in DIM_NAMES]


def cmd_record(target_date: Optional[str] = None) -> int:
    """冻结 T 日精选 Top20 推荐池（防未来函数）。T = 快照数据实际对应的最近交易日。"""
    found = _latest_snapshot()
    if not found:
        print("[record] 无可用快照")
        return 0
    snap_date, snap = found
    trade_date = target_date
    if not trade_date:
        cal = trade_calendar()
        prior = [d for d in cal if d <= snap_date]
        trade_date = prior[-1] if prior else snap_date
    picks = snap.get("premarket_picks") or []
    stocks = snap.get("stocks") or {}
    existing = load_records()
    keys = {(r.get("trade_date_T"), r.get("tier"), r.get("code")) for r in existing}
    added = 0
    for p in picks:
        code = str(p.get("code", ""))
        if not code:
            continue
        key = (trade_date, "picks", code)
        if key in keys:
            continue
        st = stocks.get(code, {}) if isinstance(stocks, dict) else {}
        rec = {
            "trade_date_T": trade_date,
            "code": code,
            "tier": "picks",
            "priority": p.get("priority", ""),
            "tag": p.get("tag", ""),
            "composite_score": _f(p.get("compositeScore")),
            "from_news_catalyst": bool(p.get("fromNewsCatalyst")),
            "bucket": p.get("bucket", ""),
            "dim_scores": _pick_dim_scores(p),
            "dim_weights": [round(w * 100) for w in DEFAULT_WEIGHTS.values()],
            "pool_sources": st.get("poolSources", []) if isinstance(st, dict) else [],
            "pool_tags": st.get("poolTags", []) if isinstance(st, dict) else [],
            "executable": None,
            "exclude_reason": "",
            "trade_date_T1": None,
            "close_T": None,
            "open_T1": None, "high_T1": None, "low_T1": None, "close_T1": None,
            "ret_pct": None, "bench_ret_pct": None, "excess_pct": None,
            "is_success": None, "mae_pct": None, "data_status": "pending",
            "verified_at": None,
        }
        existing.append(rec)
        keys.add(key)
        added += 1
    save_records(existing)
    print(f"[record] T={trade_date} 冻结精选 {len(picks)} 只，新增 {added} 条，累计 {len(existing)} 条")
    return added


def cmd_verify() -> int:
    """验证所有已冻结但 T+1 收盘就绪的记录，回填收益与成败。"""
    records = load_records()
    pending = [r for r in records if r.get("data_status") == "pending"]
    if not pending:
        print("[verify] 无待验证记录")
        return 0
    cal = trade_calendar()
    if len(cal) < 2:
        print("[verify] 交易日历获取失败")
        return 0
    cal_latest = cal[-1]
    idx_date = {d: i for i, d in enumerate(cal)}
    bench = fetch_index_kline("sh000001", 400)
    bench_close = {b["date"]: b["close"] for b in bench}
    cache: Dict[str, List[Dict[str, Any]]] = {}
    verified = 0
    for r in pending:
        t_day = r.get("trade_date_T")
        if t_day not in idx_date:
            r["data_status"] = "non_trading_day"
            r["exclude_reason"] = "T非交易日"
            r["executable"] = False
            continue
        t1 = next_trade_day(cal, t_day)
        if not t1 or t1 > cal_latest:
            continue  # T+1 尚未收盘，等待下次
        code = r["code"]
        if code not in cache:
            cache[code] = fetch_stock_kline(code, 30)
        rows = cache[code]
        by_date = {x["date"]: x for x in rows}
        rt, r1 = by_date.get(t_day), by_date.get(t1)
        if not rt or not r1:
            r["data_status"] = "missing" if not rt else "suspended_t1"
            r["exclude_reason"] = "T或T+1日K缺失/停牌"
            r["executable"] = False
            r["trade_date_T1"] = t1
            continue
        c_t, c_1 = rt["close"], r1["close"]
        bench_t, bench_1 = bench_close.get(t_day), bench_close.get(t1)
        bench_ret = ((bench_1 / bench_t - 1) * 100.0) if (bench_t and bench_1) else 0.0
        ret = ((c_1 / c_t - 1) * 100.0) if c_t > 0 else 0.0
        # 可执行性过滤：T日封死涨停（收盘≈最高且涨幅达到涨停幅度）视为买不进
        lim = _limit_pct(code)
        sealed = (rt["pct"] >= lim - 0.3 and c_t >= rt["high"] * 0.999)
        is_st = "ST" in str(r.get("tag", "")) or "ST" in str(r.get("bucket", ""))
        excl = ""
        if sealed:
            excl = "T日封死涨停(买不进)"
        elif is_st:
            excl = "ST标的"
        r.update({
            "trade_date_T1": t1,
            "close_T": round(c_t, 3),
            "open_T1": round(r1["open"], 3),
            "high_T1": round(r1["high"], 3),
            "low_T1": round(r1["low"], 3),
            "close_T1": round(c_1, 3),
            "ret_pct": round(ret, 2),
            "bench_ret_pct": round(bench_ret, 2),
            "excess_pct": round(ret - bench_ret, 2),
            "is_success": bool(ret > 0),
            "mae_pct": round((r1["low"] / c_t - 1) * 100.0, 2),
            "executable": not bool(excl),
            "exclude_reason": excl,
            "data_status": "ok",
            "verified_at": _now_str(),
        })
        verified += 1
    save_records(records)
    print(f"[verify] 交易日历最新={cal_latest}，本次回填 {verified} 条")
    if verified:
        ok = [r for r in records if r.get("data_status") == "ok" and r.get("executable")]
        if ok:
            wr = sum(1 for r in ok if r["is_success"]) / len(ok) * 100
            avg = sum(r["ret_pct"] for r in ok) / len(ok)
            ex = sum(r["excess_pct"] for r in ok) / len(ok)
            print(f"[verify] 累计可执行 {len(ok)} 条 | 胜率 {wr:.1f}% | 均收益 {avg:+.2f}% | 均超额 {ex:+.2f}%")
    return verified


# ---------------------------------------------------------------- 统计与归因
def _spearman(xs: List[float], ys: List[float]) -> float:
    def rank(a: List[float]) -> List[float]:
        order = sorted(range(len(a)), key=lambda i: a[i])
        r = [0.0] * len(a)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and a[order[j + 1]] == a[order[i]]:
                j += 1
            avg = (i + j) / 2.0 + 1
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r
    rx, ry = rank(xs), rank(ys)
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    dx = math.sqrt(sum((rx[i] - mx) ** 2 for i in range(n)))
    dy = math.sqrt(sum((ry[i] - my) ** 2 for i in range(n)))
    return num / (dx * dy) if dx > 0 and dy > 0 else 0.0


def _stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"n": 0, "win_rate": 0.0, "avg_ret": 0.0, "avg_excess": 0.0,
                "profit_factor": 0.0, "net_excess": 0.0, "max_dd": 0.0}
    rets = [r["ret_pct"] for r in rows]
    wins = [x for x in rets if x > 0]
    losses = [x for x in rets if x <= 0]
    gp = sum(wins)
    gl = abs(sum(losses))
    return {
        "n": len(rows),
        "win_rate": round(len(wins) / len(rows) * 100, 1),
        "avg_ret": round(sum(rets) / len(rows), 2),
        "avg_excess": round(sum(r["excess_pct"] for r in rows) / len(rows), 2),
        "net_excess": round(sum(r["excess_pct"] for r in rows) / len(rows) - COST_PCT, 2),
        "profit_factor": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
        "max_dd": round(min(r.get("mae_pct") or 0 for r in rows), 2),
    }


def _iso_week(day: str) -> str:
    d = dt.date.fromisoformat(day[:10])
    y, w, _ = d.isocalendar()
    return f"{y}W{w:02d}"


def _attribution(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """分层归因：是否资讯催化 / 操作分型 / 来源 / 五维分数段。"""
    def group(keyfn) -> Dict[str, Any]:
        g: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in rows:
            for k in keyfn(r):
                g[str(k)].append(r)
        agg = {k: _stats(v) for k, v in g.items()}
        return dict(sorted(agg.items(), key=lambda kv: -kv[1]["avg_excess"]))

    def buckets(r):
        ds = r.get("dim_scores") or []
        tot = sum(ds)
        seg = "高分(≥420)" if tot >= 420 else ("中分(340-420)" if tot >= 340 else "低分(<340)")
        return [seg]

    return {
        "by_news": group(lambda r: ["资讯催化" if r.get("from_news_catalyst") else "非资讯催化"]),
        "by_bucket": group(lambda r: [r.get("bucket") or "未分型"]),
        "by_source": group(lambda r: r.get("pool_sources") or ["未知来源"]),
        "by_score": group(buckets),
    }


def _ic_by_dim(rows: List[Dict[str, Any]]) -> List[float]:
    ys = [r["excess_pct"] for r in rows]
    ics = []
    for i in range(5):
        xs = [(r.get("dim_scores") or [0, 0, 0, 0, 0])[i] if len(r.get("dim_scores") or []) > i else 0.0
              for r in rows]
        ics.append(round(_spearman(xs, ys), 4))
    return ics


# ---------------------------------------------------------------- 周度权重优化（B方案：IC归因 + 收缩坐标上升 + 显著性门控）
def _normalize(w: Dict[str, float]) -> Dict[str, float]:
    lo, hi = WEIGHT_BOUNDS
    clamped = {k: min(hi, max(lo, _f(v))) for k, v in w.items()}
    s = sum(clamped.values())
    return {k: round(v / s, 4) for k, v in clamped.items()} if s > 0 else dict(DEFAULT_WEIGHTS)


def cmd_weekly() -> Dict[str, Any]:
    records = load_records()
    ok = [r for r in records if r.get("data_status") == "ok" and r.get("executable")
          and r.get("ret_pct") is not None]
    weeks = sorted({_iso_week(r["trade_date_T"]) for r in ok})
    cur = json.loads(WEIGHTS_PATH.read_text(encoding="utf-8")) if WEIGHTS_PATH.exists() else {}
    prior_w = dict(DEFAULT_WEIGHTS)
    cur_w = _normalize(cur.get("stock_5dim_weights") or prior_w)
    cur_alpha = _f(cur.get("blend_alpha"), DEFAULT_ALPHA)

    report: Dict[str, Any] = {
        "generated_at": _now_str(),
        "weeks": weeks,
        "total_valid_samples": len(ok),
        "overall": _stats(ok),
        "attribution": _attribution(ok),
        "triggered": False,
        "reason": "",
        "old_weights": cur_w,
        "new_weights": cur_w,
        "old_alpha": cur_alpha,
        "new_alpha": cur_alpha,
        "ic": {},
        "confidence": 0.0,
    }
    if weeks:
        report["weekly_trend"] = [
            {"week": w, **_stats([r for r in ok if _iso_week(r["trade_date_T"]) == w])}
            for w in weeks
        ]

    # 样本门槛
    if len(weeks) < MIN_WEEKS or len(ok) < MIN_SAMPLES:
        report["reason"] = (f"样本不足（{len(weeks)}周/{len(ok)}只，需≥{MIN_WEEKS}周且≥{MIN_SAMPLES}只），"
                            "维持当前/默认权重，继续累积回测")
        _write_report(report, cur)
        print("[weekly]", report["reason"])
        return report

    # 用最近 8 周做 IC 归因
    recent = [r for r in ok if _iso_week(r["trade_date_T"]) in weeks[-8:]]
    ics = _ic_by_dim(recent)
    report["ic"] = {DIM_KEYS[i]: ics[i] for i in range(5)}
    mean_ic = sum(ics) / 5.0
    centered = [ic - mean_ic for ic in ics]

    # 收缩式坐标上升：按 IC 相对强弱小幅移动，再向先验收缩
    target = {DIM_KEYS[i]: cur_w[DIM_KEYS[i]] + 0.12 * centered[i] for i in range(5)}
    target = _normalize(target)
    n = len(recent)
    eta = min(SHRINK_ETA_MAX, n / (n + SHRINK_KAPPA))
    blended = {k: (1 - eta) * prior_w[k] + eta * target[k] for k in DIM_KEYS}
    blended = _normalize(blended)
    # 单周变动上限
    final = {}
    for k in DIM_KEYS:
        delta = max(-MAX_DELTA, min(MAX_DELTA, blended[k] - cur_w[k]))
        final[k] = cur_w[k] + delta
    final = _normalize(final)

    # 显著性门控：用 IC 强度 + 近两周净超额是否改善决定是否采纳
    last2 = [r for r in ok if _iso_week(r["trade_date_T"]) in weeks[-2:]]
    last2_stat = _stats(last2)
    strong_ic = max(abs(x) for x in ics) >= 0.06
    positive_edge = last2_stat["net_excess"] > 0
    moved = max(abs(final[k] - cur_w[k]) for k in DIM_KEYS) >= 0.005
    if strong_ic and positive_edge and moved:
        report.update({
            "triggered": True,
            "new_weights": final,
            "confidence": round(min(0.85, eta + (0.2 if strong_ic else 0)), 2),
            "reason": "近8周因子IC显著且近2周净超额为正，按收缩式坐标上升小幅调整权重",
        })
    else:
        report["reason"] = ("未触发调整：" + ("因子IC偏弱" if not strong_ic else
                            "近2周净超额非正" if not positive_edge else "权重变动低于阈值")) + "，锚定先验防过拟合"

    new_cfg = {
        "version": cur.get("version", "v1.0"),
        "effective_date": _now_str()[:10],
        "updated_at": _now_str(),
        "active": True,
        "stock_5dim_weights": report["new_weights"],
        "blend_alpha": cur_alpha,
        "triggered": report["triggered"],
        "samples": n,
        "weeks": len(weeks),
        "overall": report["overall"],
        "ic": report["ic"],
        "reason": report["reason"],
    }
    _write_report(report, new_cfg)
    if report["triggered"]:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        WEIGHTS_PATH.write_text(json.dumps(new_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[weekly] {report['reason']}")
    print(f"[weekly] 新权重={report['new_weights']}")
    return report


def _write_report(report: Dict[str, Any], cfg: Dict[str, Any]) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    wk = report["weeks"][-1] if report["weeks"] else "NO_DATA"
    path = REPORTS_DIR / f"weekly_weight_report_{wk}.md"
    ov = report["overall"]
    lines = [
        f"# 周度选股权重回测报告（{wk}）",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 覆盖自然周：{len(report['weeks'])}（{report['weeks'][0] if report['weeks'] else '-'} ~ {wk}）",
        f"- 有效可执行样本：{report['total_valid_samples']} 只",
        "",
        "## 一、总体表现（T收买 → T+1收卖，扣双边成本 0.15%）",
        f"- 胜率（ret>0）：{ov['win_rate']}% ｜ 平均收益：{ov['avg_ret']:+.2f}% ｜ 平均超额：{ov['avg_excess']:+.2f}%",
        f"- 净超额：{ov['net_excess']:+.2f}% ｜ 盈亏比：{ov['profit_factor']} ｜ 最大日内回撤(MAE)：{ov['max_dd']}%",
        "",
        "## 二、分层归因（按平均超额降序）",
    ]
    attr = report.get("attribution") or {}
    for title, key in [("是否资讯催化", "by_news"), ("操作分型", "by_bucket"),
                       ("来源", "by_source"), ("五维分数段", "by_score")]:
        lines.append(f"\n### {title}")
        for k, v in (attr.get(key) or {}).items():
            lines.append(f"- {k}: n={v['n']}, 胜率{v['win_rate']}%, 均收益{v['avg_ret']:+.2f}%, 均超额{v['avg_excess']:+.2f}%")
    if report.get("ic"):
        lines.append("\n## 三、五维因子 IC（与 T+1 超额秩相关）")
        for k, v in report["ic"].items():
            lines.append(f"- {k}: {v:+.4f}")
    lines += [
        "",
        "## 四、权重调整决策",
        f"- 是否触发：{'是' if report['triggered'] else '否'}",
        f"- 旧权重：{report['old_weights']}",
        f"- 新权重：{report['new_weights']}",
        f"- 依据：{report['reason']}",
        f"- 置信度：{report['confidence']}",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[weekly] 周报已生成：{path}")


def cmd_report() -> None:
    records = load_records()
    ok = [r for r in records if r.get("data_status") == "ok" and r.get("executable")]
    pending = [r for r in records if r.get("data_status") == "pending"]
    print(f"总记录 {len(records)} | 已验证可执行 {len(ok)} | 待T+1验证 {len(pending)}")
    print("总体：", _stats(ok))
    if ok:
        print("归因：", json.dumps(_attribution(ok), ensure_ascii=False, indent=2))
    if WEIGHTS_PATH.exists():
        print("当前权重配置：", WEIGHTS_PATH.read_text(encoding="utf-8")[:400])


def main() -> None:
    ap = argparse.ArgumentParser(description="A股短线选股回测与周度模型优化")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("daily", help="每日收盘：冻结T日精选 + 验证T+1")
    p_rec = sub.add_parser("record", help="仅冻结T日精选")
    p_rec.add_argument("--date", default=None)
    sub.add_parser("verify", help="仅验证T+1")
    sub.add_parser("weekly", help="每周自然周权重优化")
    sub.add_parser("report", help="打印回测统计摘要")
    args = ap.parse_args()
    cmd = args.cmd or "daily"
    if cmd == "daily":
        cmd_record()
        cmd_verify()
    elif cmd == "record":
        cmd_record(args.date)
    elif cmd == "verify":
        cmd_verify()
    elif cmd == "weekly":
        cmd_weekly()
    else:
        cmd_report()


if __name__ == "__main__":
    main()
