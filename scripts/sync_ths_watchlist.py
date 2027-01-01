"""
方案 B 核心脚本：自动读取本地同花顺自选股文件并生成云端同步载荷。
适用场景：
- 配合 WorkBuddy「本地定时任务（每个交易日 15:10）」自动执行
- 支持自动扫描常见同花顺安装目录与用户目录（如 C:\同花顺软件\同花顺、D:\同花顺软件\同花顺、%APPDATA%、%LOCALAPPDATA%）
- 支持读取 SelfStockInfo.json、StockBlock.ini、*.sel 及通达信 ZXG.blk
- 自动与 data/watchlist.json 对比计算新增/剔除清单，并输出 data/watchlist_sync_payload.json 供 WorkBuddy 写入云数据库
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False

BASE_DIR = Path(__file__).resolve().parent.parent
WATCHLIST_JSON = BASE_DIR / "data" / "watchlist.json"
WATCHLIST_CSV = BASE_DIR / "data" / "watchlist.csv"
SYNC_PAYLOAD_JSON = BASE_DIR / "data" / "watchlist_sync_payload.json"

A_SHARE_RE = re.compile(r"(?<!\d)(00\d{4}|30\d{4}|60\d{4}|688\d{3}|8[2378]\d{4}|920\d{3})(?!\d)")
TARGET_FILENAMES = ("SelfStockInfo.json", "StockBlock.ini", "ZXG.blk")


def load_existing_watchlist() -> Dict[str, Dict[str, Any]]:
    if not WATCHLIST_JSON.exists():
        return {}
    data = json.loads(WATCHLIST_JSON.read_text(encoding="utf-8"))
    return {s["code"]: s for s in data.get("stocks", [])}


def _candidate_search_roots() -> List[Path]:
    roots: List[Path] = []
    env_path = os.getenv("THS_WATCHLIST_PATH", "").strip()
    if env_path:
        roots.append(Path(env_path))

    user_profile = Path(os.environ.get("USERPROFILE", "C:/Users/Public"))
    appdata = Path(os.environ.get("APPDATA", ""))
    local_appdata = Path(os.environ.get("LOCALAPPDATA", ""))

    common_dirs = [
        Path(r"C:\同花顺软件\同花顺"),
        Path(r"D:\同花顺软件\同花顺"),
        Path(r"E:\同花顺软件\同花顺"),
        Path(r"C:\Program Files (x86)\同花顺软件\同花顺"),
        Path(r"C:\Program Files\同花顺软件\同花顺"),
        Path(r"C:\Program Files (x86)\同花顺"),
        Path(r"C:\Program Files\同花顺"),
        appdata / "Hexin",
        appdata / "10jqka",
        local_appdata / "Hexin",
        local_appdata / "10jqka",
        user_profile / "Documents" / "同花顺",
    ]
    for d in common_dirs:
        if d and d.exists():
            roots.append(d)

    tdx_path = os.getenv("TDX_ZXG_PATH", "").strip()
    if tdx_path and Path(tdx_path).exists():
        roots.append(Path(tdx_path))
    return roots


def discover_ths_watchlist_file(explicit_path: Optional[str] = None) -> Optional[Path]:
    """定位最近修改的同花顺（或通达信）本地自选股文件。"""
    if explicit_path:
        p = Path(explicit_path)
        if p.is_file():
            return p
        if p.is_dir():
            candidates = _scan_dir_for_watchlist(p)
            if candidates:
                return candidates[0]
        return None

    all_candidates: List[Path] = []
    for root in _candidate_search_roots():
        if root.is_file():
            all_candidates.append(root)
        elif root.is_dir():
            all_candidates.extend(_scan_dir_for_watchlist(root))

    if not all_candidates:
        return None
    # 优先 SelfStockInfo.json > StockBlock.ini > *.sel > ZXG.blk，同类按最新修改时间排序
    priority = {"selfstockinfo.json": 0, "stockblock.ini": 1, "zxg.blk": 3}
    all_candidates.sort(
        key=lambda f: (priority.get(f.name.lower(), 2), -f.stat().st_mtime)
    )
    return all_candidates[0]


def _scan_dir_for_watchlist(directory: Path) -> List[Path]:
    found: List[Path] = []
    try:
        for fname in TARGET_FILENAMES:
            for hit in directory.rglob(fname):
                if hit.is_file() and hit.stat().st_size > 0:
                    found.append(hit)
        for hit in directory.rglob("*.sel"):
            if hit.is_file() and hit.stat().st_size > 0:
                found.append(hit)
    except PermissionError:
        pass
    return found


def parse_watchlist_file(file_path: Path) -> List[str]:
    """解析同花顺 SelfStockInfo.json / StockBlock.ini / .sel 或通达信 ZXG.blk 中的 6 位 A 股代码。"""
    raw_bytes = file_path.read_bytes()
    codes: List[str] = []

    if file_path.suffix.lower() == ".json":
        text = raw_bytes.decode("utf-8", errors="ignore")
        try:
            obj = json.loads(text)
            text_dump = json.dumps(obj, ensure_ascii=False)
            codes.extend(A_SHARE_RE.findall(text_dump))
        except json.JSONDecodeError:
            codes.extend(A_SHARE_RE.findall(text))
    elif file_path.name.lower() == "stockblock.ini":
        text = raw_bytes.decode("gbk", errors="ignore")
        # 优先提取 [SelfStock] 或包含自选的区段，若无明确区段则全量正则提取
        in_self_section = False
        section_lines: List[str] = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("[") and s.endswith("]"):
                in_self_section = any(k in s.lower() for k in ("self", "zxg", "自选"))
                continue
            if in_self_section:
                section_lines.append(s)
        target_text = "\n".join(section_lines) if section_lines else text
        codes.extend(A_SHARE_RE.findall(target_text))
    else:
        # 兼容 .sel / .blk / .txt / .csv（含通达信 0/1+6位码）
        text = raw_bytes.decode("gbk", errors="ignore")
        for line in text.splitlines():
            s = line.strip()
            m7 = re.match(r"^[01](00\d{4}|30\d{4}|60\d{4}|688\d{3})$", s)
            if m7:
                codes.append(m7.group(1))
            else:
                codes.extend(A_SHARE_RE.findall(s))

    # 去重保序，并过滤掉常见指数代码
    exclude = {"000001", "000300", "000905", "399001", "399006"}
    return [c for c in dict.fromkeys(codes) if c not in exclude]


def sync_watchlist(
    source_path: Optional[str] = None,
    replace: bool = True,
    dry_run: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    existing = load_existing_watchlist()
    target_file = discover_ths_watchlist_file(source_path)

    if not target_file:
        payload = {
            "status": "not_found",
            "synced_at": dt.datetime.now().isoformat(timespec="seconds"),
            "message": "未自动检测到同花顺本地自选股文件，请在 .env 中配置 THS_WATCHLIST_PATH 或使用 --path 指定路径，或保留当前 35 只自选股。",
            "count": len(existing),
            "added": [],
            "removed": [],
            "stocks": list(existing.values()),
        }
        if not dry_run:
            SYNC_PAYLOAD_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return 2, payload

    detected_codes = parse_watchlist_file(target_file)
    # 自选观察/标注池限定：同花顺自选列表默认顺序前 100 只（保持原始顺序，不排序；与 load_watchlist/前端/定时任务一致）
    try:
        from fetch_market import WATCHLIST_LIMIT
    except ImportError:
        WATCHLIST_LIMIT = 100
    detected_codes = detected_codes[:WATCHLIST_LIMIT]
    if not detected_codes:
        payload = {
            "status": "empty_parse",
            "synced_at": dt.datetime.now().isoformat(timespec="seconds"),
            "source_file": str(target_file),
            "message": f"已定位文件 {target_file}，但未解析出有效 A 股代码，请确认文件格式或改用截屏导入。",
            "count": len(existing),
            "added": [],
            "removed": [],
            "stocks": list(existing.values()),
        }
        if not dry_run:
            SYNC_PAYLOAD_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return 3, payload

    today_iso = dt.date.today().isoformat()
    old_codes = set(existing.keys())
    new_codes_set = set(detected_codes)

    added_codes = [c for c in detected_codes if c not in old_codes]
    removed_codes = [c for c in existing.keys() if c not in new_codes_set] if replace else []

    updated_map: Dict[str, Dict[str, Any]] = {} if replace else dict(existing)
    for code in detected_codes:
        if code in existing:
            updated_map[code] = existing[code]
        else:
            board = "创业板 20%" if code.startswith(("300", "301")) else ("科创板 20%" if code.startswith("688") else ("北交所 30%" if code.startswith(("8", "92")) else "主板 10%"))
            updated_map[code] = {
                "code": code,
                "name": f"待同步_{code}",
                "price": 0.0,
                "pct": 0.0,
                "turnover_rate": 0.0,
                "vol_ratio": 1.0,
                "market_cap_yi": 0.0,
                "added_date": today_iso,
                "added_price": None,
                "added_return_pct": None,
                "concept": "待同步概念",
                "board": board,
            }

    stocks_list = list(updated_map.values())
    # 融合修复：自动用全市场行情/行业补齐名称、概念与最新行情，避免新增代码落成「待同步_」占位
    try:
        import market_data as _md
        enriched = _md.enrich_stocks(stocks_list, with_kline=False)
        stocks_list = enriched["stocks"]
        print(f"[sync_ths_watchlist] 已补齐名称/概念/行情：真实名称 {enriched['resolved']}/{enriched['total']}")
    except Exception as _e:
        print(f"[sync_ths_watchlist] 行情补齐失败（保留原值）: {_e}")
    now_iso = dt.datetime.now().isoformat(timespec="seconds")

    payload = {
        "status": "ok",
        "synced_at": now_iso,
        "mode": "replace" if replace else "merge",
        "source_file": str(target_file),
        "count": len(stocks_list),
        "added_count": len(added_codes),
        "removed_count": len(removed_codes),
        "added": added_codes,
        "removed": removed_codes,
        "stocks": stocks_list,
    }

    if not dry_run:
        WATCHLIST_JSON.write_text(
            json.dumps(
                {
                    "updated_at": now_iso,
                    "source": f"ths_auto:{target_file.name}",
                    "count": len(stocks_list),
                    "stocks": stocks_list,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        if stocks_list:
            fieldnames = list(stocks_list[0].keys())
            with WATCHLIST_CSV.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                for s in stocks_list:
                    writer.writerow({k: s.get(k, "") for k in fieldnames})
        SYNC_PAYLOAD_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return 0, payload


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    parser = argparse.ArgumentParser(description="方案B：自动读取本地同花顺自选股目录并生成云端同步载荷")
    parser.add_argument("--path", type=str, default=None, help="手动指定同花顺目录或 SelfStockInfo.json / StockBlock.ini / .sel 路径")
    parser.add_argument("--merge", action="store_true", help="增量合并模式（默认为完全置换模式，与同花顺保持严格一致）")
    parser.add_argument("--dry-run", action="store_true", help="仅检测并打印变动，不写入本地文件")
    args = parser.parse_args()

    exit_code, payload = sync_watchlist(source_path=args.path, replace=not args.merge, dry_run=args.dry_run)
    print(json.dumps(
        {k: v for k, v in payload.items() if k != "stocks"},
        ensure_ascii=False,
        indent=2,
    ))
    if exit_code == 0:
        print(f"[OK] 同花顺自选同步完成：共 {payload['count']} 只（新增 {payload['added_count']}，剔除 {payload['removed_count']}），已输出 {SYNC_PAYLOAD_JSON}")
    else:
        print(f"[WARN] {payload.get('message', '同步未完成')}")


if __name__ == "__main__":
    main()
