"""
生成站点根入口 index.html：
- 以 frontend/app.html（V3 深色终端 + 登录门禁）为模板
- 将最新 frontend/data/latest_snapshot.js（442 只融合快照）内联为 window.__DEMO_SNAPSHOT__
- 修正资源路径 src="cloud-layer.js" -> src="frontend/cloud-layer.js"
保证站点根路径 / 直接提供完整应用，OAuth 回调不丢参，且离线兜底数据为最新融合快照。
"""
from __future__ import annotations

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
APP = BASE_DIR / "frontend" / "app.html"
SNAP_JS = BASE_DIR / "frontend" / "data" / "latest_snapshot.js"
OUT = BASE_DIR / "index.html"
MARKER = "window.__DEMO_SNAPSHOT__ = "


def main() -> None:
    app = APP.read_text(encoding="utf-8")
    snap_js = SNAP_JS.read_text(encoding="utf-8").strip()
    prefix = "window.DASHBOARD_SNAPSHOT = "
    if not snap_js.startswith(prefix):
        raise ValueError("latest_snapshot.js 格式异常")
    snap_json = snap_js[len(prefix):].rstrip(";\n ").strip()
    # 校验 JSON 合法性
    snap = json.loads(snap_json)
    print(f"[build_web_app] 快照：{len(snap.get('stocks', {}))} 只，{len(snap.get('premarket_picks', []))} 只盘前精选")

    start = app.find(MARKER)
    if start < 0:
        raise ValueError("app.html 缺少 __DEMO_SNAPSHOT__ 注入点")
    end = app.find(";</script>", start)
    if end < 0:
        raise ValueError("app.html 缺少 __DEMO_SNAPSHOT__ 结束标记")

    rebuilt = app[:start] + MARKER + snap_json + app[end:]
    rebuilt = rebuilt.replace('src="cloud-layer.js"', 'src="frontend/cloud-layer.js"')
    OUT.write_text(rebuilt, encoding="utf-8")
    print(f"[OK] 已生成根入口 {OUT}（{len(rebuilt)} 字节）")


if __name__ == "__main__":
    main()
