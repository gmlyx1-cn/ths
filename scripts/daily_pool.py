"""
全市场每日短线选股池 + 自选股特征标注（底座重构 v5）。

核心理念转变：
- 旧：以 442 只同花顺自选股为选股域，在其内部评分/精选/预警。
- 新：以「全市场每日更新的短线选股池」为底座，按短线选股逻辑从 4600+ 只 A 股中
  每日筛选「市场热点 + 新资讯催化 + 近期强势」三类候选，叠加真实 K 线股性基因；
  自选股不再限定选股范围，而是作为「观察池」逐只标注命中的短线特征。

产出：
1. build_daily_pool()    -> pool_enriched（与 watchlist_enriched 字段兼容的选股域）+ pool_meta
2. annotate_watchlist()  -> 自选股特征标注（命中池/热点/催化/强势/技术形态标签）
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import market_data as _md
except ImportError:
    _md = None


def _f(v: Any, d: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return d


def _limit_pct(code: str, name: str = "") -> float:
    if code.startswith(("300", "301", "688", "689")):
        return 19.5
    if code.startswith(("43", "83", "87", "88", "92")):
        return 29.0
    if "ST" in (name or "").upper():
        return 4.9
    return 9.8


# ---------------------------------------------------------------- 资讯催化映射
def news_catalyst_map(clusters: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """把热点簇 relatedStocks 折算为 {code: 催化信息}。"""
    out: Dict[str, Dict[str, Any]] = {}
    for hc in clusters:
        sentiment = str(hc.get("sentiment", "中性"))
        negative = any(k in sentiment for k in ("警示", "分歧", "澄清", "利空", "减持", "回落"))
        heat = _f(hc.get("heat"), 60.0)
        for rs in hc.get("relatedStocks", []):
            code = str(rs.get("code", ""))
            if not code or code in out:
                continue
            rel = _f(rs.get("relevance"), 60.0)
            cat = round(min(99.0, rel * 0.55 + heat * 0.45) * (0.72 if negative else 1.0), 1)
            out[code] = {
                "catalystScore": cat,
                "clusterId": hc.get("id", ""),
                "conceptId": hc.get("conceptId", ""),
                "clusterTitle": hc.get("title", ""),
                "role": rs.get("role", "关联股"),
                "sentiment": sentiment,
                "negative": negative,
            }
    return out


# ---------------------------------------------------------------- 候选打分与分类
def _short_term_score(q: Dict[str, Any], cat: Optional[Dict[str, Any]]) -> Tuple[float, List[str], List[str]]:
    """
    对全市场单只个股按短线逻辑打分。
    返回 (因子分, 来源标签, 特征标签)。
    来源：new_news(新资讯催化) / strong(近期强势) / hotspot(市场热点)
    """
    code = str(q["code"])
    name = str(q.get("name", ""))
    pct = _f(q.get("pct"))
    vr = _f(q.get("volRatio"), 1.0)
    tr = _f(q.get("turnover"))
    main_yi = _f(q.get("mainIn")) / 1e8
    amount_yi = _f(q.get("amount")) / 1e8
    d5 = _f(q.get("d5"))
    d20 = _f(q.get("d20"))
    amp = _f(q.get("amp"))
    lim = _limit_pct(code, name)
    is_lu = pct >= lim - 0.3

    sources: List[str] = []
    tags: List[str] = []

    if cat:
        sources.append("new_news")
        tags.append("资讯催化")

    # 近期强势：当日涨停/大涨、5日或20日显著跑赢、放量
    strong_hit = (is_lu or pct >= 7.0 or d5 >= 16.0 or (d20 >= 30.0 and pct >= 2.0))
    if strong_hit:
        sources.append("strong")
    if is_lu:
        tags.append("20cm涨停" if lim >= 19 else "涨停")
    elif pct >= 7.0:
        tags.append("大涨前排")
    if d5 >= 16.0:
        tags.append("5日强势")
    if d20 >= 30.0:
        tags.append("月度趋势")

    # 市场热点：高换手 + 主力抢筹 + 放量（热门交投标的）
    hot_hit = (tr >= 12.0 and amount_yi >= 3.0) or (main_yi >= 1.0 and pct >= 3.0)
    if hot_hit:
        sources.append("hotspot")
    if pct >= 7.0 and vr >= 1.5:
        tags.append("放量突破")
    if tr >= 20.0:
        tags.append("高换手")
    if main_yi >= 1.0 and pct >= 2.0:
        tags.append("主力抢筹")
    if vr >= 2.0:
        tags.append("量能异动")
    if 0.0 <= d20 <= 28.0 and d5 >= 10.0:
        tags.append("低位启动")

    # 综合因子分（用于池内排序与精选；真实 K 线基因在后续覆盖增强）
    score = 0.0
    score += min(28.0, max(0.0, pct) * 2.5)
    score += min(12.0, max(0.0, vr - 0.8) * 5.5)
    score += min(10.0, tr * 0.45)
    score += min(12.0, max(0.0, main_yi) * 3.2)
    score += min(8.0, max(0.0, d5) * 0.55)
    score += min(5.0, max(0.0, d20) * 0.15)
    score += min(8.0, max(0.0, amount_yi) * 0.35)
    if is_lu:
        score += 10.0
    if cat:
        score += cat["catalystScore"] * 0.28 + 8.0
    if negative_cat(cat):
        score -= 10.0

    # 去重并保留顺序
    sources = list(dict.fromkeys(sources)) or ["hotspot"]
    tags = list(dict.fromkeys(tags))[:6]
    return round(score, 2), sources, tags


def negative_cat(cat: Optional[Dict[str, Any]]) -> bool:
    return bool(cat and cat.get("negative"))


def _eligible(q: Dict[str, Any], min_amount: float = 8e7, min_price: float = 2.0, max_price: float = 500.0) -> bool:
    """基础流动性/可交易过滤，剔除 ST、退市、停牌、超低价与僵尸股。"""
    name = str(q.get("name", ""))
    if "ST" in name.upper() or "退" in name or "N" == name[:1] or name.startswith("C"):
        return False
    price = _f(q.get("price"))
    amount = _f(q.get("amount"))
    if not (min_price <= price <= max_price):
        return False
    if amount < min_amount:
        return False
    code = str(q.get("code", ""))
    # 北交所流动性与涨跌幅机制差异大，短线池默认剔除（可在环境变量放开）
    if code.startswith(("43", "83", "87", "88", "92")):
        return False
    return True


def _industry_hot_map(quotes: Dict[str, Dict[str, Any]], ind_map: Dict[str, str]) -> Dict[str, float]:
    """按行业聚合当日强度，用于给「市场热点」来源加权。"""
    agg: Dict[str, List[float]] = {}
    for code, q in quotes.items():
        ind = ind_map.get(code)
        if not ind:
            continue
        agg.setdefault(ind, []).append(max(-5.0, _f(q.get("pct"))))
    return {k: round(sum(v) / len(v), 2) for k, v in agg.items() if len(v) >= 3}


def build_daily_pool(
    quotes: Dict[str, Dict[str, Any]],
    ind_map: Dict[str, str],
    clusters: List[Dict[str, Any]],
    watchlist_codes: Optional[Set[str]] = None,
    max_pool: int = 120,
    with_kline: bool = True,
) -> Dict[str, Any]:
    """
    从全市场行情构建每日短线选股池。

    选入逻辑（按优先级，去重合并）：
      A. 新资讯催化股：热点簇 relatedStocks 全部纳入（负向情绪降权但保留观察）
      B. 近期强势股：涨停 / pct>=7 / d5>=16 / d20>=30 且放量，按因子分取前 60
      C. 市场热点股：高换手 + 主力抢筹 + 所属行业当日领涨，补足到 max_pool
    """
    watchlist_codes = watchlist_codes or set()
    cat_map = news_catalyst_map(clusters)
    ind_hot = _industry_hot_map(quotes, ind_map)

    scored: List[Dict[str, Any]] = []
    for code, q in quotes.items():
        if not _eligible(q):
            continue
        cat = cat_map.get(code)
        factor, sources, tags = _short_term_score(q, cat)
        ind = ind_map.get(code, "")
        ind_heat = ind_hot.get(ind, 0.0)
        # 热点行业加成
        if ind_heat >= 2.0:
            factor += min(6.0, ind_heat * 1.2)
            if "hotspot" not in sources:
                sources.append("hotspot")
                tags.append("热点行业")
        pct = _f(q.get("pct"))
        if pct < -3.0 and not cat:  # 当日大跌且无催化，剔除出短线池
            continue
        scored.append({
            "q": q, "cat": cat, "factor": factor,
            "sources": list(dict.fromkeys(sources)),
            "tags": list(dict.fromkeys(tags))[:7],
            "industry": ind, "ind_heat": ind_heat,
        })

    # 分三类筛选，保证三来源都有代表性
    news_pool = [x for x in scored if "new_news" in x["sources"]]
    strong_pool = [x for x in scored if "strong" in x["sources"] and "new_news" not in x["sources"]]
    hot_pool = [x for x in scored if "hotspot" in x["sources"] and "new_news" not in x["sources"] and "strong" not in x["sources"]]
    news_pool.sort(key=lambda x: (x["factor"], -int(negative_cat(x["cat"]))), reverse=True)
    strong_pool.sort(key=lambda x: x["factor"], reverse=True)
    hot_pool.sort(key=lambda x: x["factor"], reverse=True)

    chosen: Dict[str, Dict[str, Any]] = {}
    for x in news_pool[:35]:
        chosen[x["q"]["code"]] = x
    for x in strong_pool:
        if len(chosen) >= max_pool:
            break
        chosen.setdefault(x["q"]["code"], x)
    for x in hot_pool:
        if len(chosen) >= max_pool:
            break
        chosen.setdefault(x["q"]["code"], x)
    # 若仍不足，按因子分补齐
    for x in sorted(scored, key=lambda x: x["factor"], reverse=True):
        if len(chosen) >= max_pool:
            break
        chosen.setdefault(x["q"]["code"], x)

    # 真实 K 线基因增强：仅对池内前 40 + 资讯催化股并发拉取，兼顾准确性与耗时
    genes: Dict[str, Dict[str, Any]] = {}
    if with_kline and _md is not None and chosen:
        priority = list(dict.fromkeys(
            [c for c, x in chosen.items() if x["cat"]]
            + [c for c, _ in sorted(chosen.items(), key=lambda kv: kv[1]["factor"], reverse=True)][:40]
        ))
        try:
            genes = _md.batch_genes(priority, max_workers=6, time_budget=12.0)
        except Exception as exc:
            print(f"[daily_pool] 真实K线基因跳过: {exc}")

    import datetime as dt
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")

    pool_enriched: List[Dict[str, Any]] = []
    for code, x in chosen.items():
        q = x["q"]
        cat = x["cat"]
        ind = x["industry"]
        name = str(q.get("name", code))
        board = _md.infer_board(code, name) if _md else _infer_board(code, name)
        concept = (_md.concept_of(code, name, ind) if _md else (ind + "·题材" if ind else "市场热点·题材"))
        concept_path = [p for p in concept.split("·") if p][:3] or ["市场热点", "题材"]
        g = genes.get(code)
        tags = list(x["tags"])
        sources = list(x["sources"])
        # 用真实 K 线基因补充强势/连板/新高标签
        if g:
            if g.get("curStreak", 0) >= 2:
                tags.insert(0, f"{g['curStreak']}连板")
                if "strong" not in sources:
                    sources.append("strong")
            elif g.get("limitUp60", 0) >= 3:
                tags.insert(0, f"60日{g['limitUp60']}板")
            if g.get("newHigh60"):
                tags.append("60日新高")
            if g.get("volMult", 0) >= 1.8:
                tags.append("放量")
        factor = x["factor"]
        if g:
            factor = round(factor + min(14.0, g.get("limitUp60", 0) * 1.2 + g.get("maxStreak60", 0) * 2.0)
                           + (4.0 if g.get("newHigh60") else 0.0), 2)
        role = "龙头" if (cat and cat.get("role") == "龙头") or _f(q.get("pct")) >= _limit_pct(code, name) - 0.3 else (
            "中军" if _f(q.get("mainIn")) >= 2e8 else "弹性")
        # 与既有 watchlist_enriched 字段兼容
        pool_enriched.append({
            "code": code,
            "name": name,
            "board": board,
            "price": round(_f(q.get("price")), 2),
            "pct": round(_f(q.get("pct")), 2),
            "turnover": f"{_f(q.get('amount')) / 1e8:.2f}亿",
            "turnoverRate": f"{_f(q.get('turnover')):.2f}%",
            "volRatio": round(_f(q.get("volRatio"), 1.0), 2),
            "floatCap": f"{round(_f(q.get('floatcap')) / 1e8, 2):.2f}亿",
            "marketCapYi": round(_f(q.get("mktcap")) / 1e8, 2),
            "mainInYi": round(_f(q.get("mainIn")) / 1e8, 2),
            "d5": _f(q.get("d5")), "d20": _f(q.get("d20")),
            "conceptPath": concept_path,
            "concept": concept,
            "industry": ind,
            "conceptId": _guess_concept_id(code, concept),
            "role": role,
            "relevance": int(round(cat["catalystScore"])) if cat else (92 if role == "龙头" else 78),
            "alerts": [t for t in tags if t in ("涨停", "20cm涨停", "放量突破", "高换手", "主力抢筹", "量能异动")],
            "addedDate": "", "addedPrice": None, "addedReturnPct": None,
            # v5 新增底座字段
            "poolSources": list(dict.fromkeys(sources)),
            "poolTags": list(dict.fromkeys(tags))[:8],
            "factorScore": round(factor, 2),
            "newsCatalystSeed": cat,
            "gene": g,
        })

    pool_enriched.sort(key=lambda s: s["factorScore"], reverse=True)

    src_count = {"new_news": 0, "strong": 0, "hotspot": 0}
    for s in pool_enriched:
        for src in s["poolSources"]:
            if src in src_count:
                src_count[src] += 1

    pool_meta = {
        "generated_at": now_str,
        "universe": len(quotes),
        "eligible": len(scored),
        "pool_size": len(pool_enriched),
        "news_catalyst": len(cat_map),
        "source_breakdown": src_count,
        "kline_real": sum(1 for s in pool_enriched if s.get("gene")),
        "watchlist_overlap": sum(1 for s in pool_enriched if s["code"] in watchlist_codes),
        "method": "全市场短线逻辑（新资讯催化 + 近期强势 + 市场热点）+ 真实日K股性基因",
    }
    print(f"[daily_pool] 全市场 {len(quotes)} ->  eligible {len(scored)} -> 短线池 {len(pool_enriched)} 只"
          f"（资讯催化{len(cat_map)} / 真实K线{pool_meta['kline_real']} / 与自选重合{pool_meta['watchlist_overlap']}）")
    return {"pool_enriched": pool_enriched, "pool_meta": pool_meta, "cat_map": cat_map}


def _infer_board(code: str, name: str = "") -> str:
    if code.startswith(("300", "301")):
        return "创业板 20%"
    if code.startswith(("688", "689")):
        return "科创板 20%"
    if "ST" in name.upper():
        return "主板 ST 10%"
    return "主板 10%"


def _guess_concept_id(code: str, concept_str: str) -> str:
    if "数字货币" in concept_str or "金融科技" in concept_str:
        return "c_fintech"
    if "机器人" in concept_str or "物理AI" in concept_str or "具身" in concept_str or "灵巧手" in concept_str:
        return "c_phys_ai"
    if "端侧AI" in concept_str or "芯片" in concept_str or "高速连接" in concept_str:
        return "c_edge_chip"
    if "核电" in concept_str or "氢能" in concept_str or "特高压" in concept_str:
        return "c_nuclear_heavy"
    if "固态电池" in concept_str or "钠离子" in concept_str:
        return "c_solid_bat"
    return "c_broad"


# ---------------------------------------------------------------- 自选股特征标注
def annotate_watchlist(
    watchlist: List[Dict[str, Any]],
    pool_enriched: List[Dict[str, Any]],
    cat_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """
    不改动自选股清单本身，为每只自选股标注「符合哪些短线选股逻辑」。
    标注维度：是否入选今日短线池、命中的来源、特征标签、资讯催化、强弱分。
    """
    pool_by_code = {s["code"]: s for s in pool_enriched}
    ann: Dict[str, Dict[str, Any]] = {}
    for st in watchlist:
        code = str(st.get("code", ""))
        if not code:
            continue
        p = pool_by_code.get(code)
        cat = cat_map.get(code)
        q = {
            "code": code, "name": st.get("name", ""), "pct": st.get("pct", 0),
            "volRatio": st.get("vol_ratio", st.get("volRatio", 1.0)),
            "turnover": st.get("turnover_rate", st.get("turnover", 0)),
            "mainIn": st.get("main_in", 0), "amount": st.get("amount", 0),
            "d5": st.get("d5", 0), "d20": st.get("d20", 0), "amp": 0,
        }
        factor, sources, tags = _short_term_score(q, cat)
        in_pool = p is not None
        if p:
            # 入选池则采用池内更完整的标签与真实基因标签
            tags = p["poolTags"]
            sources = p["poolSources"]
            factor = p["factorScore"]
        ann[code] = {
            "inPool": in_pool,
            "poolSources": sources if (in_pool or cat or factor >= 45) else [],
            "poolTags": list(dict.fromkeys(tags))[:8] if (in_pool or cat or factor >= 45) else [],
            "factorScore": round(factor, 1),
            "newsCatalyst": cat,
            "label": _compose_label(in_pool, sources, cat),
            "hitCount": len(set(sources)) + (1 if cat else 0),
        }
    return ann


def _compose_label(in_pool: bool, sources: List[str], cat: Optional[Dict[str, Any]]) -> str:
    if in_pool:
        parts = []
        if "new_news" in sources:
            parts.append("资讯催化")
        if "strong" in sources:
            parts.append("近期强势")
        if "hotspot" in sources:
            parts.append("市场热点")
        return "·".join(parts) if parts else "短线池"
    if cat:
        return "资讯关联"
    return "未入池"


if __name__ == "__main__":
    import json
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    from fetch_market import load_watchlist
    q = _md.fetch_quotes_all(ttl=0, use_cache=False)
    ind = _md.fetch_industry_map()
    wl = load_watchlist()
    from fetch_news import aggregate_hotspots
    clusters = aggregate_hotspots(wl, use_demo=True)
    res = build_daily_pool(q, ind, clusters, {str(s["code"]) for s in wl})
    ann = annotate_watchlist(wl, res["pool_enriched"], res["cat_map"])
    hit = sum(1 for v in ann.values() if v["inPool"])
    print("[SELFTEST] 自选命中今日短线池:", hit, "/", len(wl))
    print("[SELFTEST] 池前8:", [(s["code"], s["name"], s["factorScore"], s["poolTags"][:3]) for s in res["pool_enriched"][:8]])
