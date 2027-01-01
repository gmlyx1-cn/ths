"""
方案 A / B 每日快照构建总控脚本：
1. 读取本地自选股（data/watchlist.json）
2. 抓取市场行情、概念资金流与 819 新口径北向盘后数据
3. 抓取并聚类多渠道资讯与知识星球“超人”收件箱
4. 计算概念 35% 资讯权重排序、个股五维评分、预警雷达、盘前精选池与 >=30% 催化简报
5. 落盘 snapshots/YYYY-MM-DD/dashboard.json、mobile_brief.html 及 frontend/data/latest_snapshot.js
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args, **_kwargs):
        return False

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR / "scripts"))

from fetch_market import fetch_live_market_data, load_watchlist
from fetch_news import aggregate_hotspots
from score_and_brief import compute_scores_and_briefing


def render_mobile_brief_html(snapshot: dict) -> str:
    picks_html = "".join(
        f"<div style='background:#141b27;border:1px solid #263246;border-radius:8px;padding:10px;margin-bottom:8px;'>"
        f"<div style='font-weight:700;color:#fbbf24;'>[{p['tag']}] {p['concept']}</div>"
        f"<div style='font-size:13px;color:#e5e7eb;margin-top:4px;'>{p['logic']}</div>"
        f"<div style='font-size:12px;color:#93c5fd;margin-top:4px;'>锚定龙头：{p['anchorName']} ({p['anchorCode']}) · {p['ratioNote']}</div>"
        f"</div>"
        for p in snapshot["briefing_picks"]
    )
    pm_html = "".join(
        f"<li style='margin-bottom:6px;'><b>{snapshot['stocks'][p['code']]['name']} ({p['code']})</b> [{p['priority']}] — {p['reasonTrend']}；{p['reasonNews']}</li>"
        for p in snapshot["premarket_picks"]
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>A股早盘简报 · {snapshot['generated_at']}</title></head>
<body style="background:#090c11;color:#e5e7eb;font-family:sans-serif;padding:14px;max-width:640px;margin:0 auto;">
  <h2 style="color:#fff;margin:0 0 6px;">A股早盘决策简报</h2>
  <div style="font-size:12px;color:#9ca3af;margin-bottom:12px;">生成时间：{snapshot['generated_at']} · 资讯催化+活跃度占比 ≥ 30%</div>
  <div style="background:#111824;border-left:3px solid #f23645;padding:10px;margin-bottom:12px;font-size:13px;">{snapshot['ai_morning_summary']}</div>
  <h3 style="color:#fbbf24;font-size:15px;">3 条概念配置研判</h3>
  {picks_html}
  <h3 style="color:#60a5fa;font-size:15px;">盘前精选关注池（昨日走势+隔夜资讯）</h3>
  <ul style="font-size:13px;line-height:1.6;padding-left:18px;">{pm_html}</ul>
</body></html>"""


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    parser = argparse.ArgumentParser(description="构建 A 股短线监控终端每日快照")
    parser.add_argument("--demo", action="store_true", help="离线演示模式（不请求外网接口，直接用本地自选股生成快照）")
    args = parser.parse_args()

    watchlist = load_watchlist()
    print(f"[build_snapshot] 已加载自选股 {len(watchlist)} 只。")

    market = fetch_live_market_data(watchlist, use_demo=args.demo)
    clusters = aggregate_hotspots(watchlist, use_demo=args.demo)
    snapshot = compute_scores_and_briefing(market, clusters)

    today_str = dt.date.today().isoformat()
    snap_dir = BASE_DIR / "snapshots" / today_str
    snap_dir.mkdir(parents=True, exist_ok=True)

    json_path = snap_dir / "dashboard.json"
    json_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    mobile_path = snap_dir / "mobile_brief.html"
    mobile_path.write_text(render_mobile_brief_html(snapshot), encoding="utf-8")

    js_path = BASE_DIR / "frontend" / "data" / "latest_snapshot.js"
    js_path.parent.mkdir(parents=True, exist_ok=True)
    js_path.write_text(
        "window.DASHBOARD_SNAPSHOT = " + json.dumps(snapshot, ensure_ascii=False) + ";\n",
        encoding="utf-8",
    )

    print(f"[OK] 快照构建完成：\n  - {json_path}\n  - {mobile_path}\n  - {js_path}")


if __name__ == "__main__":
    main()
