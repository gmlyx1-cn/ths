"""
A股行情、概念主力资金、819新口径北向盘后数据与涨跌停基因采集模块。
支持 AKShare 实时/盘后抓取（含退避重试与熔断降级），离线或测试时支持 --demo 模式。
"""
from __future__ import annotations

import datetime as dt
import json
import random
import time
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent

# 自选观察/标注池统一限定：同花顺自选列表默认顺序前 100 只（保持文件原始顺序，不排序）
# 源头 15:10 同步 / 前端文件夹导入均只保留前 100，本地/云库/前端/定时任务四处一致
WATCHLIST_LIMIT = 100


def _polite_sleep(min_s: float = 0.8, max_s: float = 1.6) -> None:
    time.sleep(random.uniform(min_s, max_s))


def load_watchlist(limit: int = WATCHLIST_LIMIT) -> List[Dict[str, Any]]:
    wl_path = BASE_DIR / "data" / "watchlist.json"
    if not wl_path.exists():
        return []
    with wl_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    stocks: List[Dict[str, Any]] = data.get("stocks", [])
    return stocks[:limit] if limit and limit > 0 else stocks


def fetch_live_market_data(watchlist: List[Dict[str, Any]], use_demo: bool = False) -> Dict[str, Any]:
    """
    返回统一结构的市场快照：
    - indices & breadth (大盘概览)
    - concept_boards (强势概念 + 主力净流入)
    - northbound (严格遵循 2024-08-19 改革后口径：盘后总成交 + 十大活跃股，绝不伪造盘中净流入)
    - stock_quotes (自选股 + 热门概念股的实时/盘后行情、5日量价、涨跌停基因)
    """
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    if use_demo:
        return _build_fallback_market(watchlist, now_str, mode="demo")

    try:
        import akshare as ak
    except ImportError:
        print("[fetch_market] 未安装 akshare，自动降级为本地快照模式。")
        return _build_fallback_market(watchlist, now_str, mode="fallback_no_akshare")

    result = _build_fallback_market(watchlist, now_str, mode="live")
    failures = 0

    # 1. 大盘主要指数
    try:
        _polite_sleep()
        idx_df = ak.stock_zh_index_spot_em(symbol="沪深重要指数")
        target_names = ["上证指数", "深证成指", "创业板指", "科创50"]
        parsed_indices = []
        for name in target_names:
            row = idx_df[idx_df["名称"] == name]
            if not row.empty:
                r = row.iloc[0]
                pct = float(r["涨跌幅"])
                parsed_indices.append({
                    "name": name,
                    "price": f"{float(r['最新价']):,.2f}",
                    "pct": f"{pct:+.2f}%",
                    "up": pct >= 0,
                })
        if parsed_indices:
            result["market_overview"]["indices"] = parsed_indices
    except Exception as exc:
        failures += 1
        print(f"[fetch_market] 指数接口异常（已降级保留缓存）: {exc}")

    # 2. 涨停池统计（当日或最近交易日）
    try:
        _polite_sleep()
        today_ymd = dt.datetime.now().strftime("%Y%m%d")
        zt_df = ak.stock_zt_pool_em(date=today_ymd)
        if zt_df is not None and not zt_df.empty:
            result["market_overview"]["limitUp"] = int(len(zt_df))
            if "炸板次数" in zt_df.columns:
                fried = int((zt_df["炸板次数"] > 0).sum())
                result["market_overview"]["friedRate"] = f"{(fried / max(len(zt_df), 1)) * 100:.1f}%"
    except Exception as exc:
        failures += 1
        print(f"[fetch_market] 涨停池接口异常（非交易时段正常）: {exc}")

    # 3. 概念板块涨跌与主力资金净流入（熔断保护）
    if failures < 3:
        try:
            _polite_sleep(1.2, 2.0)
            flow_df = ak.stock_sector_fund_flow_rank(indicator="今日", sector_type="概念资金流")
            if flow_df is not None and not flow_df.empty:
                top_in = flow_df.head(5)
                top_out = flow_df.tail(3)
                live_concepts = []
                for idx_i, (_, r) in enumerate(list(top_in.iterrows()) + list(top_out.iterrows())):
                    name = str(r.get("名称", f"概念{idx_i}"))
                    pct = float(r.get("今日涨跌幅", 0.0) or 0.0)
                    net_raw = float(r.get("今日主力净流入-净额", 0.0) or 0.0)
                    net_yi = round(net_raw / 1e8, 2)
                    live_concepts.append({
                        "id": f"live_c_{idx_i}",
                        "parent": "东方财富概念",
                        "name": name,
                        "pct": round(pct, 2),
                        "netInflow": net_yi,
                        "newsScore": 75 if pct > 1.5 else 45,
                        "heatScore": round(min(98.0, max(20.0, 55.0 + pct * 6.0 + net_yi * 0.5)), 1),
                        "limitUpCount": max(0, int(round(max(pct, 0) * 1.8))),
                        "maxBoard": "首板" if pct > 2 else "-",
                        "leader": watchlist[0]["code"] if watchlist else "300386",
                        "leaderName": str(r.get("今日主力净流入最大股", "领涨股")),
                    })
                if live_concepts:
                    result["concepts"] = live_concepts
        except Exception as exc:
            failures += 1
            print(f"[fetch_market] 概念资金流接口受限（东财反爬熔断，使用基准模板）: {exc}")

    # 4. 自选股实时/最新快照更新
    if failures < 4 and watchlist:
        try:
            _polite_sleep(1.2, 2.0)
            spot_df = ak.stock_zh_a_spot_em()
            if spot_df is not None and not spot_df.empty:
                spot_map = spot_df.set_index("代码").to_dict(orient="index")
                for st in result["watchlist_enriched"]:
                    row = spot_map.get(st["code"])
                    if row:
                        st["price"] = float(row.get("最新价") or st["price"])
                        st["pct"] = float(row.get("涨跌幅") or st["pct"])
                        st["turnoverRate"] = f"{float(row.get('换手率') or 0):.2f}%"
                        st["volRatio"] = round(float(row.get("量比") or st["volRatio"]), 2)
                        amt = float(row.get("成交额") or 0)
                        st["turnover"] = f"{amt / 1e8:.2f}亿"
        except Exception as exc:
            print(f"[fetch_market] 全市场个股快照受限，保留自选股基准值: {exc}")

    # 5. 北向资金（严格遵循 2024-08-19 信披新规：仅盘后总成交额与历史统计，绝不伪造盘中净流入）
    try:
        _polite_sleep()
        nb_df = ak.stock_hsgt_hist_em(symbol="北向资金")
        if nb_df is not None and not nb_df.empty:
            recent = nb_df.tail(10)
            dates = [str(x)[5:10] for x in recent["日期"].tolist()]
            if "买入成交额" in recent.columns and "卖出成交额" in recent.columns:
                totals = [round(float(b or 0) + float(s or 0), 1) for b, s in zip(recent["买入成交额"], recent["卖出成交额"])]
                if any(t > 0 for t in totals):
                    result["northbound"]["dates"] = dates
                    result["northbound"]["turnoverBillion"] = totals
    except Exception as exc:
        print(f"[fetch_market] 北向盘后历史接口异常（保留819口径基准）: {exc}")

    return result


def _build_fallback_market(watchlist: List[Dict[str, Any]], now_str: str, mode: str) -> Dict[str, Any]:
    """基于用户 35 只真实自选股构建完整的高密度市场快照基准。"""
    concepts = [
        {"id": "c_fintech", "parent": "金融科技与信创", "name": "数字货币·金融科技", "pct": 4.86, "netInflow": 36.4, "newsScore": 95, "heatScore": 93.8, "limitUpCount": 11, "maxBoard": "3连板", "leader": "300386", "leaderName": "飞天诚信"},
        {"id": "c_phys_ai", "parent": "AI算力与应用", "name": "物理AI·灵巧手", "pct": 3.92, "netInflow": 28.5, "newsScore": 92, "heatScore": 90.4, "limitUpCount": 9, "maxBoard": "4连板", "leader": "003021", "leaderName": "兆威机电"},
        {"id": "c_edge_chip", "parent": "半导体自主可控", "name": "端侧AI芯片", "pct": 2.84, "netInflow": 18.2, "newsScore": 85, "heatScore": 83.1, "limitUpCount": 5, "maxBoard": "2连板", "leader": "603893", "leaderName": "瑞芯微"},
        {"id": "c_nuclear_heavy", "parent": "高端装备与能源", "name": "核电重装·氢能", "pct": 3.15, "netInflow": 14.7, "newsScore": 81, "heatScore": 79.5, "limitUpCount": 6, "maxBoard": "2连板", "leader": "603169", "leaderName": "兰石重装"},
        {"id": "c_solid_bat", "parent": "新能源迭代", "name": "固态电池·储能", "pct": 1.48, "netInflow": 6.2, "newsScore": 72, "heatScore": 69.8, "limitUpCount": 3, "maxBoard": "首板", "leader": "300473", "leaderName": "德尔股份"},
        {"id": "c_liquor", "parent": "大消费防守", "name": "白酒", "pct": -1.42, "netInflow": -20.8, "newsScore": 32, "heatScore": 31.2, "limitUpCount": 0, "maxBoard": "-", "leader": "600519", "leaderName": "贵州茅台"},
        {"id": "c_coal", "parent": "高股息红利", "name": "煤炭开采", "pct": -1.85, "netInflow": -15.9, "newsScore": 28, "heatScore": 27.4, "limitUpCount": 0, "maxBoard": "-", "leader": "601088", "leaderName": "中国神华"},
        {"id": "c_bank", "parent": "大金融权重", "name": "国有大行", "pct": -0.68, "netInflow": -10.5, "newsScore": 30, "heatScore": 29.6, "limitUpCount": 0, "maxBoard": "-", "leader": "601398", "leaderName": "工商银行"},
        # 442 只自选里非 5 大主线的细分行业统一归此中性池，避免蹭主线资讯热度导致评分虚高
        {"id": "c_broad", "parent": "全市场自选", "name": "其他细分行业", "pct": 0.42, "netInflow": 0.0, "newsScore": 52, "heatScore": 52.0, "limitUpCount": 0, "maxBoard": "-", "leader": "", "leaderName": "-"},
    ]

    enriched = []
    for st in watchlist:
        code = st["code"]
        pct = float(st.get("pct", 0.0))
        vr = float(st.get("vol_ratio", 1.0))
        tr = float(st.get("turnover_rate", 5.0))
        mcap = float(st.get("market_cap_yi", 50.0))
        concept_str = st.get("concept", "活跃题材")
        parts = concept_str.split("·") if "·" in concept_str else ["市场热点", concept_str]

        alerts = []
        if pct >= 7.0 and vr >= 1.5:
            alerts.append("放量突破")
        if vr >= 1.8:
            alerts.append("连续放量")
        if tr >= 20.0:
            alerts.append("高换手活跃")
        if pct >= 9.9:
            alerts.append("涨停强势")
        if not alerts and pct >= 3.0:
            alerts.append("连续流入")

        role = "龙头" if pct >= 9.5 or code in ("300386", "603169", "003021") else ("中军" if mcap >= 140 else "弹性")
        enriched.append({
            "code": code,
            "name": st["name"],
            "board": st.get("board", "创业板 20%" if code.startswith(("300", "301")) else "主板 10%"),
            "price": float(st.get("price", 10.0)),
            "pct": pct,
            "turnover": f"{round(mcap * (tr / 100.0), 2):.2f}亿",
            "turnoverRate": f"{tr:.2f}%",
            "volRatio": vr,
            "floatCap": f"{mcap:.2f}亿",
            "conceptPath": parts,
            "conceptId": _guess_concept_id(code, concept_str),
            "role": role,
            "relevance": 92 if role == "龙头" else (85 if role == "中军" else 78),
            "addedDate": st.get("added_date", ""),
            "addedPrice": st.get("added_price"),
            "addedReturnPct": st.get("added_return_pct"),
            "alerts": alerts,
        })

    return {
        "generated_at": now_str,
        "mode": mode,
        "market_overview": {
            "indices": [
                {"name": "上证指数", "price": "3,562.50", "pct": "+0.23%", "up": True},
                {"name": "深证成指", "price": "10,317.01", "pct": "+0.42%", "up": True},
                {"name": "创业板指", "price": "2,199.48", "pct": "+0.23%", "up": True},
                {"name": "北证50", "price": "770.11", "pct": "+0.07%", "up": True},
            ],
            "turnover": "1.16万亿",
            "turnoverDelta": "+8.6%",
            "advancers": 3280,
            "decliners": 1790,
            "limitUp": 84,
            "limitDown": 9,
            "friedRate": "22.8%",
            "mainThemes": ["数字货币·金融科技", "物理AI·灵巧手", "核电重装·氢能", "端侧AI芯片"],
        },
        "concepts": concepts,
        "northbound": {
            "disclosureNote": "2024-08-19信披新规：仅盘后披露总成交额与十大活跃股，季报第5交易日披露持仓",
            "dates": ["12-16", "12-17", "12-18", "12-19", "12-22", "12-23", "12-24", "12-25", "12-26", "12-29"],
            "turnoverBillion": [1385, 1510, 1460, 1620, 1740, 1690, 1810, 1920, 2045, 2110],
            "marketSharePct": [10.9, 11.5, 11.1, 11.8, 12.1, 11.9, 12.4, 12.7, 13.1, 13.3],
            "topActive": [
                {"name": "瑞芯微", "code": "603893", "freq10d": 8, "qoq": "+6.4%"},
                {"name": "兆威机电", "code": "003021", "freq10d": 6, "qoq": "+4.8%"},
                {"name": "赛微电子", "code": "300456", "freq10d": 5, "qoq": "+2.9%"},
            ],
            "proxy": {"a50": "+0.45%", "cnh": "7.2430", "etf300": "+11.2亿"},
        },
        "watchlist_enriched": enriched,
    }


def _guess_concept_id(code: str, concept_str: str) -> str:
    """仅工作台 5 大主线核心股/强匹配归入主线簇，其余细分行业统一归中性 c_broad。"""
    if code in ("300386", "002104", "300674", "603106", "603138", "300520", "600797") or "数字货币" in concept_str or "金融科技" in concept_str:
        return "c_fintech"
    if code in ("003021", "301661", "300488", "000678", "301119", "300278", "300307") or "机器人" in concept_str or "物理AI" in concept_str or "具身" in concept_str or "灵巧手" in concept_str:
        return "c_phys_ai"
    if code in ("603893", "300456", "300991") or "端侧AI芯片" in concept_str or "SoC" in concept_str or "高速连接" in concept_str:
        return "c_edge_chip"
    if code in ("603169", "300215", "603098") or "核电" in concept_str or "氢能" in concept_str or "特高压" in concept_str:
        return "c_nuclear_heavy"
    if code in ("300473", "002245", "600152", "300530") or "固态电池" in concept_str or "钠离子" in concept_str:
        return "c_solid_bat"
    return "c_broad"
