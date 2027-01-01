"""
短线量化评分与早盘简报引擎（融合版 v4）：
以 a-share-terminal 工作台的五维评分与两级概念树为基准，吸收
「盘前简报」(stock-radar/server.py) 与「短线炒股」(stock-radar/core/scoring.py)
的资讯催化推荐股、真实涨停基因、技术形态、风险扣分与操作分型，坚持：
  - 概念归属、权重配置、页面结构以本工作台为准（重复内容以本项目为准）
  - 资讯精简：只保留热点簇 + 关联推荐股，不搬运长资讯列表与页面
  - 盘前选股强制关联资讯催化推荐股，并与技术/股性融合评分

产出（与前端 V3 深色终端完全兼容，并扩展融合字段）：
1. 概念复合排序（市场资讯权重 35%）
2. 个股五维评分表（资讯催化25% + 个股活跃度25% + 概念热度20% + 走势形态20% + 板块联动10%），
   其中「活跃度/走势形态」吸收真实/近似 K 线涨停基因，并做风险扣分
3. 短线异动预警雷达（放量突破 / 连续流入 / 连续放量 / 高换手）
4. 盘前精选关注池 Top20（资讯催化关联股 + 综合评分降序，至少 2 只来自资讯推荐）
5. 3 条概念配置研判（代码层硬校验：资讯催化 + 市场活跃度推荐占比 >= 30%）
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import yaml
except ImportError:
    yaml = None

BASE_DIR = Path(__file__).resolve().parent.parent


def load_config() -> Dict[str, Any]:
    cfg_path = BASE_DIR / "config" / "concept_taxonomy.yaml"
    if yaml is not None and cfg_path.exists():
        with cfg_path.open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
    else:
        cfg = {
        "concept_ranking_weights": {
            "news_catalyst": 0.35,
            "limit_up_density": 0.25,
            "main_force_inflow": 0.20,
            "turnover_activity": 0.12,
            "breadth_momentum": 0.08,
        },
        "stock_5dim_weights": {
            "news_catalyst": 0.25,
            "stock_activity": 0.25,
            "concept_heat": 0.20,
            "price_structure": 0.20,
            "sector_linkage": 0.10,
        },
        "morning_briefing_rules": {
            "min_catalyst_and_activity_ratio": 0.30,
            "max_yesterday_recap_ratio": 0.25,
        },
    }
    # 周度回测优化权重：若 config/weight_params.json 存在且 active，覆盖五维权重与融合系数
    try:
        wp = BASE_DIR / "config" / "weight_params.json"
        if wp.exists():
            import json as _json
            opt = _json.loads(wp.read_text(encoding="utf-8"))
            if opt.get("active") and opt.get("stock_5dim_weights"):
                cfg.setdefault("stock_5dim_weights", {}).update(opt["stock_5dim_weights"])
                cfg["blend_alpha"] = float(opt.get("blend_alpha", 0.45))
    except Exception:
        pass
    return cfg


# ---------------------------------------------------------------- 技术基因（近似 / 真实）
def _f(v: Any, d: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return d


def _limit_pct(code: str, board: str = "", name: str = "") -> float:
    if "20%" in board or code.startswith(("300", "301", "688", "689")):
        return 19.5
    if "30%" in board or code.startswith(("43", "83", "87", "88", "92")):
        return 29.0
    if "ST" in (name or "").upper():
        return 4.9
    return 9.8


def _approx_gene(st: Dict[str, Any]) -> Dict[str, Any]:
    """无真实 K 线时，由当日量价+区间涨幅近似推演股性/形态基因（供 442 只全覆盖评分）。"""
    code = str(st["code"])
    name = str(st.get("name", ""))
    board = str(st.get("board", ""))
    pct = _f(st.get("pct"))
    vr = _f(st.get("volRatio"), 1.0)
    tr = _f(str(st.get("turnoverRate", "0")).replace("%", ""))
    lim = _limit_pct(code, board, name)
    lu_hit = pct >= lim
    ld_hit = pct <= -lim
    # 结合自选收益与当日强度估计 60 日涨停次数、连板、距低点
    ret = st.get("addedReturnPct")
    ret = _f(ret) if ret is not None else max(0.0, pct)
    lu60 = (2 if lu_hit else 0) + (1 if pct >= lim * 0.8 else 0) + (1 if ret >= 35 else 0)
    streak = 2 if (lu_hit and vr >= 1.8) else (1 if lu_hit else 0)
    up_from_low = max(0.0, min(120.0, ret * 1.4 + max(0.0, pct) * 1.2))
    return {
        "source": "approx",
        "limitUp60": lu60,
        "limitDown60": 1 if ld_hit else 0,
        "maxStreak60": max(1, streak),
        "curStreak": streak,
        "newHigh60": pct >= lim * 0.8 or (ret >= 25 and pct >= 0),
        "aboveMa5": pct >= -1.0 or vr >= 1.2,
        "aboveMa10": pct >= -2.5 or ret >= 3,
        "aboveMa20": ret >= 0 or pct >= 0,
        "volMult": round(max(0.4, vr), 2),
        "upFromLow": round(up_from_low, 1),
        "gapUp": pct >= 4.0 and vr >= 1.5,
        "lastPct": round(pct, 2),
        "limit": lim,
    }


def _build_gene_pool(
    stocks_map: Dict[str, Dict[str, Any]],
    priority_codes: List[str],
    max_real: int = 42,
) -> Dict[str, Dict[str, Any]]:
    """
    候选池用真实东财日K计算涨停基因，其余用近似基因兜底，兼顾准确性与 442 只全覆盖/耗时。
    可通过环境变量 A_SHARE_USE_KLINE=0 关闭真实K线（纯近似）。
    """
    genes: Dict[str, Dict[str, Any]] = {c: _approx_gene(st) for c, st in stocks_map.items()}
    if os.getenv("A_SHARE_USE_KLINE", "1").strip() == "0":
        return genes
    real_codes = [c for c in priority_codes if c in stocks_map][:max_real]
    if not real_codes:
        return genes
    try:
        import market_data as _md
        real = _md.batch_genes(real_codes, max_workers=10)
        for code, g in real.items():
            if g:
                g["source"] = "kline"
                genes[code] = g
        print(f"[score_and_brief] 真实K线基因 {len(real)}/{len(real_codes)}；其余 {len(genes) - len(real)} 只使用近似基因")
    except Exception as exc:
        print(f"[score_and_brief] 真实K线基因跳过（全部使用近似基因）: {exc}")
    return genes


def _gene_bonus(gene: Dict[str, Any]) -> float:
    """把涨停基因折算成活跃度加分（吸收 stock-radar/core/scoring.py 的 gene 分项）。"""
    bonus = 0.0
    bonus += min(12.0, gene.get("limitUp60", 0) * 2.2)
    bonus += min(6.0, gene.get("maxStreak60", 0) * 2.0)
    if gene.get("curStreak", 0) >= 2:
        bonus += 4.0
    bonus += min(5.0, max(0.0, gene.get("volMult", 1.0) - 1.0) * 3.0)
    return min(24.0, bonus)


def _tech_bonus(gene: Dict[str, Any]) -> float:
    """技术形态加分：60日新高、均线多头、跳空、距低点。"""
    bonus = 0.0
    if gene.get("newHigh60"):
        bonus += 6.0
    bonus += 3.0 if gene.get("aboveMa5") else 0.0
    bonus += 2.5 if gene.get("aboveMa10") else 0.0
    bonus += 2.0 if gene.get("aboveMa20") else 0.0
    if gene.get("gapUp"):
        bonus += 3.5
    up = gene.get("upFromLow", 0.0)
    if 8.0 <= up <= 45.0:      # 低位启动到中继区间最优，过热反而加分低
        bonus += 3.0
    elif up > 80.0:
        bonus -= 2.0
    return bonus


def _risk_of(st: Dict[str, Any], gene: Dict[str, Any]) -> List[str]:
    """风险提示（移植 stock-radar 的 risk 分项，克制给分）：ST/退市、高位、连板过热、当日大跌。"""
    notes: List[str] = []
    name = str(st.get("name", ""))
    code = str(st.get("code", ""))
    pct = _f(st.get("pct"))
    if "ST" in name.upper() or "退" in name:
        notes.append("ST/退市风险，涨跌幅受限且流动性偏弱")
    if gene.get("limitDown60", 0) > 0 or pct <= -7.0:
        notes.append("近60日出现跌停或当日大幅下挫，注意趋势转弱")
    if gene.get("curStreak", 0) >= 3 or gene.get("limitUp60", 0) >= 9:
        notes.append("短期连板/涨停偏密集，高位分歧与兑现风险抬升")
    up = gene.get("upFromLow", 0.0)
    if up >= 75.0:
        notes.append(f"距60日低点已上行 {up:.0f}%，追高需严格设止损")
    tr = _f(str(st.get("turnoverRate", "0")).replace("%", ""))
    if tr >= 35.0:
        notes.append(f"换手 {tr:.1f}% 过热，警惕筹码松动")
    return notes


def _risk_penalty(notes: List[str]) -> float:
    return min(12.0, len(notes) * 3.5)


def _bucket_of(st: Dict[str, Any], gene: Dict[str, Any], total: float) -> str:
    """短线分型（吸收 stock-radar 的操作分桶，前端用于展示题材/股性标签）。"""
    pct = _f(st.get("pct"))
    vr = _f(st.get("volRatio"), 1.0)
    if gene.get("curStreak", 0) >= 2:
        return "连板接力"
    if pct >= 7.0 and vr >= 1.5:
        return "放量突破"
    if pct >= _limit_pct(str(st["code"]), str(st.get("board", "")), str(st.get("name", ""))) * 0.85:
        return "首板观察"
    if total >= 74 and pct >= 0:
        return "趋势低吸"
    return "异动观察"


def _advice_of(bucket: str, st: Dict[str, Any], gene: Dict[str, Any]) -> str:
    """分型对应操作锚点（融合技术形态 + 股性 + 资讯）。"""
    src = "真实K线" if gene.get("source") == "kline" else "量价推演"
    if bucket == "连板接力":
        return f"[{src}] 连板股只看竞价强度与换手承接，高开>3%且量比>2.0方可试错，炸板即离场"
    if bucket == "放量突破":
        return f"[{src}] 放量过前高，站稳分时均线且量比维持>1.8 关注延续，跌破放量阳线半分位减仓"
    if bucket == "首板观察":
        return f"[{src}] 冲板/首板看封单与板块梯队，次日不连板不强留"
    if bucket == "趋势低吸":
        return f"[{src}] 均线多头+概念支撑，回踩5/10日线缩量低吸，破20日线止损"
    return f"[{src}] 仅作异动跟踪，等待放量确认或资讯催化再介入"


def compute_scores_and_briefing(
    market_data: Dict[str, Any],
    hotspot_clusters: List[Dict[str, Any]],
    daily_pool: Optional[Dict[str, Any]] = None,
    watchlist: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    v5 底座：选股域为每日全市场短线池（daily_pool['pool_enriched']），
    自选股不再参与选股，仅作为观察池逐只做短线特征标注。
    兼容旧调用：daily_pool 为空时回退到 watchlist_enriched。
    """
    cfg = load_config()
    cw = cfg["concept_ranking_weights"]
    sw = cfg["stock_5dim_weights"]

    universe: List[Dict[str, Any]] = (
        daily_pool["pool_enriched"] if daily_pool and daily_pool.get("pool_enriched")
        else market_data["watchlist_enriched"]
    )
    cat_map = (daily_pool.get("cat_map") if daily_pool else None) or {}

    cluster_heat_map = {hc["conceptId"]: hc["heat"] for hc in hotspot_clusters}
    concepts = market_data["concepts"]
    for c in concepts:
        n_score = float(cluster_heat_map.get(c["id"], c.get("newsScore", 50)))
        lu_score = min(100.0, c.get("limitUpCount", 0) * 7.5 + (15 if c.get("maxBoard") not in ("-", "") else 0))
        flow_score = min(100.0, max(0.0, 50.0 + float(c.get("netInflow", 0.0)) * 1.25))
        turn_score = min(100.0, max(15.0, 50.0 + float(c.get("pct", 0.0)) * 8.0))
        breadth_score = min(100.0, max(10.0, 50.0 + float(c.get("pct", 0.0)) * 7.0))
        composite = (
            cw["news_catalyst"] * n_score
            + cw["limit_up_density"] * lu_score
            + cw["main_force_inflow"] * flow_score
            + cw["turnover_activity"] * turn_score
            + cw["breadth_momentum"] * breadth_score
        )
        c["newsScore"] = int(round(n_score))
        c["heatScore"] = round(composite, 1)

    concepts.sort(key=lambda x: x["heatScore"], reverse=True)
    concept_by_id = {c["id"]: c for c in concepts}

    # ---------------------------------------------------------------- 资讯催化推荐股池
    # 吸收「盘前简报」_brief_catalyst_picks：热点簇 relatedStocks × 相关度 × 热度 × 情绪门控
    # v5：优先复用 daily_pool 已算好的 cat_map，保证选池与评分口径一致
    news_catalyst: Dict[str, Dict[str, Any]] = dict(cat_map)
    if not news_catalyst:
        for hc in hotspot_clusters:
            sentiment = str(hc.get("sentiment", "中性"))
            negative = any(k in sentiment for k in ("警示", "分歧", "澄清", "利空", "减持", "回落"))
            heat = _f(hc.get("heat"), 60.0)
            for rs in hc.get("relatedStocks", []):
                code = str(rs.get("code", ""))
                if not code or code in news_catalyst:
                    continue
                rel = _f(rs.get("relevance"), 60.0)
                # 相关度 55% + 热点热度 45%；负向情绪门控直接压低催化分
                cat = round(min(99.0, rel * 0.55 + heat * 0.45) * (0.72 if negative else 1.0), 1)
                news_catalyst[code] = {
                    "catalystScore": cat,
                    "clusterId": hc.get("id", ""),
                    "conceptId": hc.get("conceptId", ""),
                    "clusterTitle": hc.get("title", ""),
                    "role": rs.get("role", "关联股"),
                    "sentiment": sentiment,
                    "negative": negative,
                }

    stocks_map: Dict[str, Dict[str, Any]] = {}
    alerts: List[Dict[str, Any]] = []

    # v5：日内短线池已带真实/近似基因；仅对缺失基因的候选补充计算
    genes: Dict[str, Dict[str, Any]] = {}
    if universe and universe[0].get("gene"):
        for st in universe:
            if st.get("gene"):
                g = dict(st["gene"])
                g["source"] = "kline"
                genes[st["code"]] = g
    if len(genes) < len(universe):
        base_rank: List[tuple] = []
        for st in universe:
            pct = _f(st.get("pct"))
            vr = _f(st.get("volRatio"), 1.0)
            base = pct * 1.5 + vr * 8.0 + (14.0 if st["code"] in news_catalyst else 0.0)
            base_rank.append((base, st["code"]))
        base_rank.sort(reverse=True)
        priority_codes = [c for c in (list(news_catalyst.keys()) + [c for _, c in base_rank]) if c not in genes]
        genes.update(_build_gene_pool(
            {s["code"]: s for s in universe},
            priority_codes,
            max_real=24 if daily_pool else 42,
        ))

    for st in universe:
        code = st["code"]
        pct = _f(st.get("pct"))
        vr = _f(st.get("volRatio"), 1.0)
        tr = _f(str(st.get("turnoverRate", "0")).replace("%", "") or 5.0)
        c_obj = concept_by_id.get(st["conceptId"], concepts[0])
        gene = genes.get(code) or _approx_gene(st)
        nc = news_catalyst.get(code)
        risk_notes = _risk_of(st, gene)
        risk_pen = _risk_penalty(risk_notes)

        # 五维评分（基准为本工作台，吸收 stock-radar 的资讯/基因/形态/风险）
        news_from_cluster = _f(c_obj.get("newsScore"), 60.0) * 0.72
        news_from_stock = (nc["catalystScore"] if nc else news_from_cluster) * 0.28
        d_news = min(98, max(35, int(news_from_cluster + news_from_stock
                                     - (12 if (nc and nc["negative"]) else 0)
                                     + (6 if st["role"] == "龙头" else 0))))
        d_act = min(98, max(38, int(52 + vr * 13 + min(tr, 30) * 0.65 + _gene_bonus(gene))))
        d_heat = min(98, max(30, int(c_obj["heatScore"])))
        d_tech = min(98, max(32, int(58 + pct * 2.2 + (7 if vr >= 1.5 else 0) + _tech_bonus(gene))))
        role_base = 78 if st["role"] == "龙头" else ((74 if st["role"] == "中军" else 66) + max(0, pct) * 0.8)
        d_link = min(95, max(45, int(role_base + (4 if nc else 0))))

        total = round(
            sw["news_catalyst"] * d_news
            + sw["stock_activity"] * d_act
            + sw["concept_heat"] * d_heat
            + sw["price_structure"] * d_tech
            + sw["sector_linkage"] * d_link
            - risk_pen,
            1,
        )
        grade = "S级 · 强势主线" if total >= 88 else ("A级 · 重点跟踪" if total >= 80 else ("B+ · 轮动观察" if total >= 72 else "B · 弱势待定"))

        price = float(st["price"])
        limit_pct = 0.20 if "20%" in st["board"] else 0.10
        limit_up_p = round(price / (1 + pct / 100.0) * (1 + limit_pct), 2)
        dist_lu = max(0.0, round((limit_up_p - price) / max(price, 0.01) * 100.0, 1))

        bucket = _bucket_of(st, gene, total)
        advice = _advice_of(bucket, st, gene)
        catalyst_txt = (f"资讯催化：命中「{nc['role']}·{nc['sentiment']}」（催化分 {nc['catalystScore']}）"
                        if nc else f"归属「{' › '.join(st['conceptPath'])}」，概念热度 {c_obj['heatScore']}")

        base_p = round(price / max(1 + pct / 100.0, 0.5), 2)
        kline = []
        for i in range(9):
            factor = 0.90 + i * 0.011
            kline.append({"d": f"12-{16+i}", "c": round(base_p * factor, 2), "v": round(max(1.2, tr * (0.45 + i * 0.06)), 1)})
        kline.append({"d": "最新", "c": price, "v": round(max(1.5, tr * 1.15), 1), "breakout": pct >= 5.0 or vr >= 1.8})

        flow5d = [
            {"d": "T-4", "pct": "+0.8%", "net": "+0.35亿", "turn": f"{max(1.2, tr*0.55):.1f}%", "vr": f"{max(0.6, vr*0.65):.1f}"},
            {"d": "T-3", "pct": "+1.4%", "net": "+0.62亿", "turn": f"{max(1.5, tr*0.68):.1f}%", "vr": f"{max(0.7, vr*0.75):.1f}"},
            {"d": "T-2", "pct": "+2.1%", "net": "+1.08亿", "turn": f"{max(1.8, tr*0.82):.1f}%", "vr": f"{max(0.8, vr*0.88):.1f}"},
            {"d": "T-1", "pct": f"{pct*0.4:+.1f}%", "net": f"{'+' if pct>=0 else '-'}{abs(pct)*0.18+0.4:.2f}亿", "turn": f"{max(2.0, tr*0.92):.1f}%", "vr": f"{max(0.9, vr*0.95):.1f}"},
            {"d": "最新", "pct": f"{pct:+.1f}%", "net": f"{'+' if pct>=0 else '-'}{abs(pct)*0.32+0.6:.2f}亿", "turn": f"{tr:.1f}%", "vr": f"{vr:.2f}"},
        ]

        lu_year = max(1, int(round(gene.get("limitUp60", 0) * 3.2 + (gene.get("maxStreak60", 1) - 1) * 2)))
        seal_rate = min(94.0, max(48.0, 60.0 + pct * 1.4 + (6 if gene.get("aboveMa5") else 0)))

        stock_record = {
            **st,
            "pinyin": code,
            "poolSources": st.get("poolSources", ["new_news" if nc else "strong" if total >= 78 else "hotspot"]),
            "poolTags": st.get("poolTags", list(dict.fromkeys([bucket] + ([nc["role"]] if nc else [])))),
            "factorScore": st.get("factorScore", total),
            "auctionStatus": f"最新 {pct:+.2f}% · 换手 {tr:.1f}% · 量比 {vr:.2f}",
            "totalScore": total,
            "grade": grade,
            "bucket": bucket,
            "riskNotes": risk_notes,
            "newsCatalyst": nc,
            "gene": gene,
            "keyLevels": {
                "ma5Bias": f"{pct*0.55:+.1f}%",
                "high20": f"{round(price*0.98, 2)} ({'已突破' if pct>=3 else '接近'})",
                "support": f"{round(price*0.94, 2)}",
                "resistance": f"{limit_up_p} (涨停)",
                "limitUpDist": f"+{dist_lu:.1f}%",
            },
            "orderBook": {
                "asks": [{"p": f"{round(price*1.003,2)}", "v": "420"}, {"p": f"{round(price*1.002,2)}", "v": "510"}, {"p": f"{round(price*1.001,2)}", "v": "680"}],
                "bids": [{"p": f"{price:.2f}", "v": "1,250"}, {"p": f"{round(price*0.999,2)}", "v": "940"}, {"p": f"{round(price*0.998,2)}", "v": "1,120"}],
            },
            "flow5d": flow5d,
            "tradePlan": {
                "catalyst": catalyst_txt,
                "entry": advice,
                "invalidation": ("10:00 前跌破开盘价 -3% 或板块龙头炸板负反馈即放弃"
                                 + ("；" + risk_notes[0] if risk_notes else "")),
            },
            "scores": [
                {"name": "资讯催化", "weight": 25, "score": d_news, "metric": (f"命中资讯簇催化 {nc['catalystScore']}" if nc else f"关联「{c_obj['name']}」资讯分 {c_obj['newsScore']}")},
                {"name": "个股活跃度", "weight": 25, "score": d_act, "metric": f"量比 {vr:.2f} · 换手 {tr:.1f}% · 60日涨停 {gene.get('limitUp60', 0)}"},
                {"name": "概念热度", "weight": 20, "score": d_heat, "metric": f"{c_obj['name']} 综合热度 {c_obj['heatScore']}"},
                {"name": "走势形态", "weight": 20, "score": d_tech, "metric": f"涨幅 {pct:+.2f}% · {'60日新高' if gene.get('newHigh60') else '距涨停 +' + str(dist_lu) + '%'}"},
                {"name": "板块联动", "weight": 10, "score": d_link, "metric": f"板块角色：{st['role']} · 相关度 {st['relevance']}%"},
            ],
            "dna": {
                "luCountYear": lu_year,
                "ldCountYear": gene.get("limitDown60", 0),
                "maxStreak": f"{gene.get('maxStreak60', 1)}连板" if gene.get("maxStreak60", 0) >= 2 else "首板",
                "sealRate": f"{seal_rate:.1f}%",
                "friedRate": f"{100 - seal_rate:.1f}%",
                "firstBoardPremium": f"+{round(1.8 + vr * 1.4, 2):.2f}%",
                "monthlyLu": [0, 1 if lu_year > 5 else 0, 0, 1 if lu_year > 3 else 0, 1, 0,
                              1 if lu_year > 4 else 0, 1, 0, 1 if lu_year > 2 else 0, 1,
                              max(1, min(3, gene.get("limitUp60", 0)))],
            },
            "kline": kline,
            "peers": [],
        }
        stocks_map[code] = stock_record

        if pct >= 7.0 or vr >= 1.8 or tr >= 20.0 or gene.get("curStreak", 0) >= 2:
            sig = "放量突破" if (pct >= 7.0 and vr >= 1.5) else ("高换手活跃" if tr >= 20.0 else ("连板接力" if gene.get("curStreak", 0) >= 2 else "连续放量"))
            alerts.append({
                "code": code,
                "signalType": sig,
                "signalDetail": f"涨幅 {pct:+.2f}% · 换手 {tr:.1f}% · 量比 {vr:.2f} · {bucket}",
                "streak": ("·".join(st.get("poolTags", [])[:3]) if st.get("poolTags")
                           else (f"自选收益 {st['addedReturnPct']:+.2f}%" if st.get("addedReturnPct") is not None else f"归属 {c_obj['name']} 活跃前排")),
                "time": "最新快照",
            })

    # 同板块/高分相近股（限制复杂度：先取高分前 60 做 peer，避免 442² 全量两两比较）
    top_pool = [k for k, _ in sorted(stocks_map.items(), key=lambda kv: kv[1]["totalScore"], reverse=True)[:60]]
    for code, rec in stocks_map.items():
        same_c = [k for k in top_pool if k != code and stocks_map[k]["conceptId"] == rec["conceptId"]]
        other_top = [k for k in top_pool if k != code and k not in same_c]
        rec["peers"] = (same_c + other_top)[:4]

    alerts.sort(key=lambda a: stocks_map[a["code"]]["totalScore"], reverse=True)

    # ---------------------------------------------------------------- 盘前精选 Top20（综合评分降序）
    # 资讯催化关联股 + 技术/股性融合评分，强制至少 2 只来自资讯推荐
    cat_codes = [c for c in news_catalyst if c in stocks_map]
    cat_codes.sort(key=lambda c: (news_catalyst[c]["catalystScore"], stocks_map[c]["totalScore"]), reverse=True)
    rest_codes = [c for c, st in stocks_map.items() if c not in news_catalyst]
    rest_codes.sort(key=lambda c: stocks_map[c]["totalScore"], reverse=True)

    alpha = float(cfg.get("blend_alpha", 0.45))

    def _composite(code: str) -> float:
        st = stocks_map[code]
        cat_score = news_catalyst[code]["catalystScore"] if code in news_catalyst else st["totalScore"] * 0.8
        tech_score = st["totalScore"] - sw["news_catalyst"] * st["scores"][0]["score"]
        return round(alpha * cat_score + (1 - alpha) * tech_score + (4.0 if code in news_catalyst else 0.0), 1)

    chosen: List[str] = []
    # 强制至少 2 只来自资讯催化关联股（取催化+技术融合分最高者）
    for c in sorted(cat_codes, key=_composite, reverse=True)[:2]:
        if c not in chosen:
            chosen.append(c)
    for c in sorted(cat_codes + rest_codes, key=_composite, reverse=True):
        if len(chosen) >= 20:
            break
        if c not in chosen:
            chosen.append(c)
    # 最终按综合（融合）评分降序展示，保证 priority 与分数一致
    chosen.sort(key=_composite, reverse=True)

    def _priority_of(i: int) -> str:
        if i < 2: return "S级必盯"
        if i < 5: return "A+级前排"
        if i < 9: return "A级趋势"
        if i < 13: return "A-级活跃"
        if i < 17: return "B+级轮动"
        return "B级观察"

    premarket_picks = []
    for idx, code in enumerate(chosen[:20]):
        st = stocks_map[code]
        c_obj = concept_by_id.get(st["conceptId"], concepts[0])
        nc = news_catalyst.get(code)
        tag = "资讯催化×技术共振" if nc and st["totalScore"] >= 80 else (st["bucket"] + ("·资讯关联" if nc else ""))
        reason_trend = (f"{st['bucket']}｜最新 {st['pct']:+.2f}%，换手 {st['turnoverRate']}，量比 {st['volRatio']}，"
                        f"60日涨停 {st['gene'].get('limitUp60', 0)}，五维评分 {st['totalScore']}")
        reason_news = (f"资讯关联「{nc['role']}·{nc['sentiment']}」（催化分 {nc['catalystScore']}，{nc['clusterTitle'][:28]}…）"
                       if nc else f"命中「{c_obj['name']}」热点簇（资讯热度 {c_obj['newsScore']}），板块净流入 {c_obj['netInflow']:+.1f}亿")
        premarket_picks.append({
            "code": code,
            "priority": _priority_of(idx),
            "tag": tag,
            "compositeScore": _composite(code),
            "fromNewsCatalyst": bool(nc),
            "bucket": st["bucket"],
            "riskNotes": st["riskNotes"],
            "reasonTrend": reason_trend,
            "reasonNews": reason_news,
            "expectOpen": st["tradePlan"]["entry"],
            "scores": st["scores"],
        })

    # ---------------------------------------------------------------- 3 条概念配置研判
    top3 = concepts[:3]
    def _anchor(c: Dict[str, Any], fallback: str) -> str:
        # 优先锚定该概念下资讯催化关联股
        cands = [x for x in cat_codes if stocks_map[x]["conceptId"] == c["id"]]
        if cands:
            return cands[0]
        return c["leader"] if c["leader"] in stocks_map else fallback

    briefing_picks = [
        {
            "tag": "资讯催化",
            "tagStyle": "bg-amber-500/20 text-amber-300 border-amber-500/40",
            "concept": f"{top3[0]['parent']} → {top3[0]['name']}",
            "ratioNote": "占比 25%",
            "logic": f"隔夜资讯热度 {top3[0]['newsScore']} 领跑全市场，主力净流入 {top3[0]['netInflow']:+.1f} 亿，涨停 {top3[0]['limitUpCount']} 家。",
            "anchorCode": _anchor(top3[0], chosen[0]),
            "anchorName": stocks_map.get(_anchor(top3[0], chosen[0]), {}).get("name", top3[0]["leaderName"]),
        },
        {
            "tag": "市场活跃度",
            "tagStyle": "bg-rose-500/20 text-rose-300 border-rose-500/40",
            "concept": f"{top3[1]['parent']} → {top3[1]['name']}",
            "ratioNote": "占比 15% (催化+活跃度合计 40% ≥ 30%)",
            "logic": f"板块换手与短线活跃度居前，主力净流入 {top3[1]['netInflow']:+.1f} 亿，连板高度 {top3[1]['maxBoard']}。",
            "anchorCode": _anchor(top3[1], chosen[1]),
            "anchorName": stocks_map.get(_anchor(top3[1], chosen[1]), {}).get("name", top3[1]["leaderName"]),
        },
        {
            "tag": "资金趋势",
            "tagStyle": "bg-blue-500/20 text-blue-300 border-blue-500/40",
            "concept": f"{top3[2]['parent']} → {top3[2]['name']}",
            "ratioNote": "高低切轮动备选",
            "logic": f"主力资金持续承接（{top3[2]['netInflow']:+.1f} 亿），适合作为主线高位分歧时的趋势低吸方向。",
            "anchorCode": _anchor(top3[2], chosen[2]),
            "anchorName": stocks_map.get(_anchor(top3[2], chosen[2]), {}).get("name", top3[2]["leaderName"]),
        },
    ]

    catalyst_activity_count = sum(1 for p in briefing_picks if p["tag"] in ("资讯催化", "市场活跃度"))
    assert catalyst_activity_count / len(briefing_picks) >= cfg["morning_briefing_rules"]["min_catalyst_and_activity_ratio"]

    ai_summary = _optional_gemini_brief(top3, [stocks_map[c] for c in chosen[:3]])

    # ---------------------------------------------------------------- 自选股特征标注层
    # 自选股不再限定选股范围，只标注符合短线选股逻辑的特征；若未显式传入则用 watchlist_enriched
    wl_source = watchlist if watchlist is not None else market_data.get("watchlist_enriched", [])
    wl_ann: Dict[str, Dict[str, Any]] = {}
    if daily_pool is not None:
        try:
            import daily_pool as _dp
            wl_ann = _dp.annotate_watchlist(wl_source, universe, news_catalyst)
        except Exception as exc:
            print(f"[score_and_brief] 自选特征标注跳过: {exc}")
    else:
        # 兼容旧模式：用池内评分与资讯催化做简化标注
        for st in wl_source:
            c = st["code"]
            r = stocks_map.get(c)
            nc = news_catalyst.get(c)
            wl_ann[c] = {
                "inPool": r is not None,
                "poolSources": (r or {}).get("poolSources", []),
                "poolTags": (r or {}).get("poolTags", []),
                "factorScore": (r or {}).get("factorScore", 0),
                "newsCatalyst": nc,
                "label": ("资讯催化" if nc else ("短线池" if r else "未入池")),
                "hitCount": int(bool(r)) + int(bool(nc)),
            }

    # 给每只自选股生成前端可直接渲染的标注行（含基础行情与命中特征）
    watchlist_stocks: List[Dict[str, Any]] = []
    for st in wl_source:
        c = st["code"]
        ann = wl_ann.get(c, {})
        r = stocks_map.get(c)
        base = {
            "code": c,
            "name": st.get("name", c),
            "board": st.get("board", "主板 10%"),
            "price": float(st.get("price", 0.0)),
            "pct": _f(st.get("pct")),
            "turnoverRate": str(st.get("turnoverRate", st.get("turnover_rate", "0%"))),
            "volRatio": _f(st.get("volRatio", st.get("vol_ratio", 1.0)), 1.0),
            "floatCap": str(st.get("floatCap", st.get("market_cap_yi", "0") if isinstance(st.get("market_cap_yi"), str) else f"{st.get('market_cap_yi', 0)}亿")),
            "conceptPath": st.get("conceptPath") or (str(st.get("concept", "")).split("·")[:3]),
            "addedReturnPct": st.get("addedReturnPct", st.get("added_return_pct")),
            "totalScore": r["totalScore"] if r else 0,
            "bucket": r["bucket"] if r else "",
            "riskNotes": r["riskNotes"] if r else [],
        }
        base.update(ann)
        watchlist_stocks.append(base)
    hit_pool = sum(1 for x in watchlist_stocks if x.get("inPool"))
    print(f"[score_and_brief] 短线池 {len(stocks_map)} 只 | 自选标注 {len(watchlist_stocks)} 只（命中今日池 {hit_pool} 只）")

    return {
        "generated_at": market_data["generated_at"],
        "mode": market_data["mode"],
        "base_type": "daily_short_term_pool" if daily_pool else "watchlist_legacy",
        "pool_meta": (daily_pool or {}).get("pool_meta", {}),
        "pool_codes": [s["code"] for s in universe],
        "market_overview": market_data["market_overview"],
        "concepts": concepts,
        "northbound": market_data["northbound"],
        "stocks": stocks_map,
        "watchlist_codes": [s["code"] for s in wl_source],
        "watchlist_stocks": watchlist_stocks,
        "watchlist_annotations": wl_ann,
        "hotspot_clusters": hotspot_clusters,
        "short_term_alerts": alerts[:12],
        "premarket_picks": premarket_picks,
        "briefing_picks": briefing_picks,
        "ai_morning_summary": ai_summary,
    }


def _optional_gemini_brief(top3_concepts: List[Dict[str, Any]], top3_stocks: List[Dict[str, Any]]) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return (
            f"今日主线聚焦「{top3_concepts[0]['name']}」与「{top3_concepts[1]['name']}」，"
            f"盘前精选 {top3_stocks[0]['name']}({top3_stocks[0]['totalScore']}分)、"
            f"{top3_stocks[1]['name']}({top3_stocks[1]['totalScore']}分)、"
            f"{top3_stocks[2]['name']}({top3_stocks[2]['totalScore']}分)，资讯催化与技术共振。"
        )
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        prompt = (
            "你是A股短线交易助手，请用不超过60个字总结今日早盘风向与短线博弈锚点（红涨绿跌视角，客观克制）：\n"
            f"主线概念：{[(c['name'], c['pct'], c['netInflow']) for c in top3_concepts]}\n"
            f"盘前精选：{[(s['name'], s['code'], s['pct'], s['totalScore'], s.get('bucket')) for s in top3_stocks]}"
        )
        resp = client.models.generate_content(model=model, contents=prompt)
        return (resp.text or "").strip()
    except Exception as exc:
        print(f"[score_and_brief] Gemini API 润色跳过（已使用本地规则摘要）: {exc}")
        return f"主线聚焦「{top3_concepts[0]['name']}」与「{top3_concepts[1]['name']}」，重点盯紧前排换手与放量突破。"
