"""
自选股多渠道智能导入脚本：
1. --file <path>      读取通达信 ZXG.blk / .ebk 或 同花顺 .txt / .csv / .sel / SelfStockInfo.json / StockBlock.ini
2. --image <path>     调用 Gemini Vision 识别同花顺/通达信/手机截屏中的自选股（含代码、名称、加入日期与价格）
3. --clipboard        在 Windows 上直接读取剪贴板截屏（Win+Shift+S）并识别导入
4. --replace          置换模式（默认合并；加 --replace 则完全以本次识别结果替换原自选池）
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args, **_kwargs):
        return False

BASE_DIR = Path(__file__).resolve().parent.parent
WATCHLIST_JSON = BASE_DIR / "data" / "watchlist.json"
WATCHLIST_CSV = BASE_DIR / "data" / "watchlist.csv"


def load_existing_watchlist() -> Dict[str, Dict[str, Any]]:
    if not WATCHLIST_JSON.exists():
        return {}
    data = json.loads(WATCHLIST_JSON.read_text(encoding="utf-8"))
    return {s["code"]: s for s in data.get("stocks", [])}


def save_watchlist(stocks_by_code: Dict[str, Dict[str, Any]], source_tag: str) -> None:
    stocks = list(stocks_by_code.values())
    WATCHLIST_JSON.write_text(
        json.dumps(
            {
                "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
                "source": source_tag,
                "count": len(stocks),
                "stocks": stocks,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    if stocks:
        fieldnames = list(stocks[0].keys())
        with WATCHLIST_CSV.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for s in stocks:
                writer.writerow({k: s.get(k, "") for k in fieldnames})


def parse_tdx_or_ths_file(file_path: Path) -> List[Dict[str, Any]]:
    """
    兼容通达信 ZXG.blk (0/1+6位码)、同花顺 SelfStockInfo.json / StockBlock.ini / .sel / .txt / .csv。
    """
    raw_bytes = file_path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue

    codes: List[str] = []
    for line in text.splitlines():
        line = line.strip()
        m7 = re.match(r"^[01](00\d{4}|30\d{4}|60\d{4}|688\d{3})$", line)
        if m7:
            codes.append(m7.group(1))
            continue
        for c in re.findall(r"(?<!\d)(00\d{4}|30\d{4}|60\d{4}|688\d{3})(?!\d)", line):
            codes.append(c)

    unique = list(dict.fromkeys(codes))
    return [
        {
            "code": c,
            "name": f"待同步_{c}",
            "price": 0.0,
            "pct": 0.0,
            "turnover_rate": 0.0,
            "vol_ratio": 1.0,
            "market_cap_yi": 0.0,
            "added_date": dt.date.today().isoformat(),
            "added_price": None,
            "added_return_pct": None,
            "concept": "待同步概念",
            "board": "创业板 20%" if c.startswith(("300", "301")) else ("科创板 20%" if c.startswith("688") else "主板 10%"),
        }
        for c in unique
    ]


def ocr_watchlist_image(image_path: Path) -> List[Dict[str, Any]]:
    """调用 Gemini Vision 识别行情软件自选股截屏，输出结构化 JSON。"""
    load_dotenv(BASE_DIR / ".env")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("未检测到 GEMINI_API_KEY，请先在 .env 中配置后再使用截屏 OCR 功能。")

    from google import genai
    from PIL import Image

    client = genai.Client(api_key=api_key)
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    img = Image.open(image_path)
    prompt = (
        "请精准识别这张中国A股行情软件自选股截屏中的所有股票行，"
        "严格返回一个 JSON 数组，每项包含字段："
        "code(6位数字字符串), name(中文简称), price(数字), pct(涨跌幅数字如14.78), "
        "turnover_rate(换手率数字), vol_ratio(量比数字), market_cap_yi(总市值亿元数字), "
        "added_date(自选日期YYYY-MM-DD或空串), added_price(数字或null), added_return_pct(数字或null)。"
        "不要输出任何多余解释或 Markdown 代码块以外的文字。"
    )
    resp = client.models.generate_content(model=model, contents=[prompt, img])
    text = (resp.text or "").strip()
    text = re.sub(r"^```json\s*|\s*```$", "", text, flags=re.IGNORECASE | re.MULTILINE).strip()
    parsed = json.loads(text)
    results = []
    for item in parsed:
        code = str(item.get("code", "")).strip()
        if not re.match(r"^\d{6}$", code):
            continue
        results.append({
            "code": code,
            "name": str(item.get("name", code)),
            "price": float(item.get("price") or 0.0),
            "pct": float(item.get("pct") or 0.0),
            "turnover_rate": float(item.get("turnover_rate") or 0.0),
            "vol_ratio": float(item.get("vol_ratio") or 1.0),
            "market_cap_yi": float(item.get("market_cap_yi") or 0.0),
            "added_date": str(item.get("added_date") or ""),
            "added_price": item.get("added_price"),
            "added_return_pct": item.get("added_return_pct"),
            "concept": "待同步概念",
            "board": "创业板 20%" if code.startswith(("300", "301")) else ("科创板 20%" if code.startswith("688") else "主板 10%"),
        })
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="A股自选股智能导入工具（通达信/同花顺/截屏OCR）")
    parser.add_argument("--file", type=str, help="通达信 ZXG.blk 或 同花顺 SelfStockInfo.json / StockBlock.ini / .sel / .csv 路径")
    parser.add_argument("--image", type=str, help="同花顺/通达信/手机自选股截屏图片路径")
    parser.add_argument("--clipboard", action="store_true", help="直接读取 Windows 剪贴板截屏并识别")
    parser.add_argument("--replace", action="store_true", help="完全置换原自选池（默认仅增量合并）")
    args = parser.parse_args()

    existing = load_existing_watchlist()
    imported: List[Dict[str, Any]] = []
    source_tag = "manual_import"

    if args.file:
        p = Path(args.file)
        imported = parse_tdx_or_ths_file(p)
        source_tag = f"file:{p.name}"
    elif args.image:
        p = Path(args.image)
        imported = ocr_watchlist_image(p)
        source_tag = f"ocr:{p.name}"
    elif args.clipboard:
        from PIL import ImageGrab
        img = ImageGrab.grabclipboard()
        if img is None:
            print("[import_watchlist] 剪贴板中没有图片，请先按 Win+Shift+S 截屏后再运行。")
            return
        tmp_img = BASE_DIR / "data" / "_clipboard_capture.png"
        img.save(tmp_img)
        imported = ocr_watchlist_image(tmp_img)
        source_tag = "ocr:clipboard"
    else:
        parser.print_help()
        return

    if args.replace:
        merged: Dict[str, Dict[str, Any]] = {}
        for item in imported:
            prev = existing.get(item["code"], {})
            merged_item = {**prev, **{k: v for k, v in item.items() if v not in ("", None, 0.0, "待同步概念") or k not in prev}}
            merged[item["code"]] = merged_item
        save_watchlist(merged, source_tag + ":replace")
        print(f"[OK] 置换完成：已替换为 {len(merged)} 只自选股。")
    else:
        added = 0
        for item in imported:
            if item["code"] not in existing:
                existing[item["code"]] = item
                added += 1
            else:
                existing[item["code"]].update({k: v for k, v in item.items() if v not in ("", None, 0.0, "待同步概念")})
        save_watchlist(existing, source_tag)
        print(f"[OK] 导入完成：识别 {len(imported)} 只，新增 {added} 只，当前自选总数 {len(existing)} 只。")


if __name__ == "__main__":
    main()
