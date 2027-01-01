"""
A股行情 / 行业 / K线技术基因数据模块（纯标准库，零第三方依赖）。

职责（融合 stock-radar 的采集与涨停基因算法，概念归属以本工作台 concept_taxonomy.yaml 为准）：
- fetch_quotes_all()   : 腾讯全市场快照，一次性拿到 4600+ 只的名称/价格/涨跌幅/换手/量比/成交额/市值/主力净流入
- fetch_industry_map() : 新浪行业归属（带磁盘缓存），用于补齐概念
- fetch_kline()        : 东财日K（前复权）
- kline_gene()         : 涨停基因 + 技术形态（60日涨停/最高连板/MA/60日新高/放量倍数/跳空/距低点）
- enrich_stocks()      : 给自选股列表补齐名称/板块/概念/行情（可选附带 K 线基因）
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
_CACHE_DIR = BASE_DIR / "data" / "cache"
_CACHE_DIR.mkdir(parents=True, exist_ok=True)
_IND_CACHE = _CACHE_DIR / "sina_industry.json"
_IND_FULL_CACHE = _CACHE_DIR / "industry_map.json"
_QUOTE_CACHE = _CACHE_DIR / "quotes_all.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

TX_RANK = ("https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList?"
           "board_code=aStock&sort_type=PriceRatio&direct=down&offset=%d&count=200")


def _f(v: Any, d: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return d


def http_get(url: str, headers: Optional[Dict[str, str]] = None,
             timeout: float = 10.0, encoding: str = "utf-8", retries: int = 2) -> str:
    hdr = {"User-Agent": UA}
    if headers:
        hdr.update(headers)
    last_err: Optional[Exception] = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            return raw.decode(encoding, errors="ignore")
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(0.25)
    raise RuntimeError(f"GET failed: {url} -> {last_err}")


def get_json(url: str, headers: Optional[Dict[str, str]] = None,
             timeout: float = 10.0, encoding: str = "utf-8") -> Any:
    txt = http_get(url, headers=headers, timeout=timeout, encoding=encoding)
    return json.loads(txt[txt.find("{"):txt.rfind("}") + 1] if "{" in txt else txt)


# ---------------------------------------------------------------- 全市场快照
def fetch_quotes_all(ttl: int = 600, use_cache: bool = True) -> Dict[str, Dict[str, Any]]:
    """腾讯全市场行情，返回 {code: {...}}；带本地磁盘缓存避免频繁外网请求。"""
    if use_cache and _QUOTE_CACHE.exists():
        try:
            d = json.loads(_QUOTE_CACHE.read_text(encoding="utf-8"))
            if time.time() - d.get("updated", 0) < ttl and len(d.get("quotes") or {}) > 2000:
                return d["quotes"]
        except Exception:
            pass

    def page(offset: int) -> List[Dict[str, Any]]:
        try:
            d = get_json(TX_RANK % offset, timeout=18)
            return ((d or {}).get("data") or {}).get("rank_list") or []
        except Exception:
            return []

    rows: List[Dict[str, Any]] = list(page(0))
    offsets = list(range(200, 5200, 200))
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for chunk in ex.map(page, offsets):
            if chunk:
                rows.extend(chunk)

    quotes: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        code = str(r.get("code") or "").split(".")[-1][-6:]
        name = str(r.get("name") or "").strip()
        price = _f(r.get("zxj"))
        if not re.fullmatch(r"\d{6}", code) or not name or price <= 0:
            continue
        quotes[code] = {
            "code": code,
            "name": name,
            "price": price,
            "pct": round(_f(r.get("zdf")), 2),
            "amount": round(_f(r.get("turnover")) * 1e4, 0),       # 万元 -> 元
            "turnover": round(_f(r.get("hsl")), 2),                # 换手率 %
            "volRatio": round(_f(r.get("lb")), 2),                 # 量比
            "mktcap": round(_f(r.get("zsz")) * 1e8, 0),
            "floatcap": round(_f(r.get("ltsz")) * 1e8, 0),
            "mainIn": round(_f(r.get("zljlr")) * 1e4, 0),          # 主力净流入
            "d5": _f(r.get("zdf_d5")), "d20": _f(r.get("zdf_d20")), "d60": _f(r.get("zdf_d60")),
            "amp": _f(r.get("zf")),
            "stockType": str(r.get("stock_type") or ""),
        }
    if len(quotes) < 2000:
        raise RuntimeError(f"腾讯全市场快照异常，仅 {len(quotes)} 只")
    try:
        _QUOTE_CACHE.write_text(json.dumps({"updated": time.time(), "quotes": quotes}, ensure_ascii=False),
                                encoding="utf-8")
    except Exception:
        pass
    return quotes


# ---------------------------------------------------------------- 行业归属
def fetch_industry_map(force: bool = False, ttl_days: int = 30) -> Dict[str, str]:
    """全市场行业归属 {code: 行业名}，优先读全量细分行业缓存，带磁盘缓存。"""
    if not force and _IND_FULL_CACHE.exists():
        try:
            d = json.loads(_IND_FULL_CACHE.read_text(encoding="utf-8"))
            if len(d.get("map") or {}) > 3000:
                return d["map"]
        except Exception:
            pass
    if not force and _IND_CACHE.exists():
        try:
            d = json.loads(_IND_CACHE.read_text(encoding="utf-8"))
            if time.time() - d.get("updated", 0) < ttl_days * 86400 and len(d.get("map") or {}) > 1000:
                return d["map"]
        except Exception:
            pass
    try:
        raw = http_get("https://vip.stock.finance.sina.com.cn/q/view/newSinaHy.php",
                       headers={"Referer": "https://finance.sina.com.cn/"}, encoding="gbk")
        d = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
        boards = []
        for k, v in d.items():
            p = str(v).split(",")
            if len(p) >= 2:
                boards.append((p[0], p[1]))
        m: Dict[str, str] = {}
        for code, name in boards[:60]:
            for page in range(1, 16):
                url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                       "Market_Center.getHQNodeData?page=%d&num=100&sort=changepercent&asc=0"
                       "&node=%s&symbol=&_s_r_a=page" % (page, code))
                try:
                    rows = get_json(url, headers={"Referer": "https://finance.sina.com.cn/"}, ttl=0)
                except Exception:
                    break
                if not rows:
                    break
                for r in rows:
                    c = str(r.get("code") or "")
                    if c:
                        m[c] = name
                if len(rows) < 100:
                    break
        if len(m) > 1000:
            _IND_CACHE.write_text(json.dumps({"updated": time.time(), "map": m}, ensure_ascii=False),
                                  encoding="utf-8")
            return m
    except Exception:
        pass
    return {}


# ---------------------------------------------------------------- 概念映射（以工作台 taxonomy 为准）
def infer_board(code: str, name: str = "") -> str:
    if code.startswith(("300", "301")):
        return "创业板 20%"
    if code.startswith(("688", "689")):
        return "科创板 20%"
    if code.startswith(("43", "83", "87", "88", "92")):
        return "北交所 30%"
    if "ST" in name.upper():
        return "主板 ST 10%"
    return "主板 10%"


# 申万二级细分行业 -> 工作台两级概念（大类·细分）；优先沿用工作台 5 大主线
_SW_CONCEPT = {
    "半导体": "半导体自主可控·芯片", "光学光电子": "半导体自主可控·光学光电", "元件": "端侧AI芯片·高速连接",
    "其他电子Ⅱ": "电子·其他电子", "消费电子": "端侧AI·消费电子", "电子化学品Ⅱ": "半导体自主可控·电子材料",
    "IT服务Ⅱ": "信创算力·IT服务", "软件开发": "信创算力·软件", "计算机设备": "信创算力·计算机设备",
    "通信设备": "AI算力与应用·通信设备", "通信服务": "AI算力与应用·通信运营",
    "游戏Ⅱ": "AI应用·游戏", "数字媒体": "AI应用·数字媒体", "广告营销": "AI应用·营销",
    "出版": "AI应用·出版传媒", "影视院线": "AI应用·影视院线", "电视广播Ⅱ": "AI应用·广电",
    "通用设备": "高端装备·通用设备", "专用设备": "高端装备·专用设备", "自动化设备": "具身智能·自动化设备",
    "电机Ⅱ": "具身智能·电机", "工程机械": "高端装备·工程机械", "轨交设备Ⅱ": "高端装备·轨交装备",
    "航空装备Ⅱ": "军工航天·航空装备", "航天装备Ⅱ": "军工航天·航天装备", "军工电子Ⅱ": "军工航天·军工电子",
    "地面兵装Ⅱ": "军工航天·地面兵装", "航海装备Ⅱ": "军工航天·航海装备",
    "电力": "高端装备·电力电网", "电网设备": "高端装备·特高压电网", "其他电源设备Ⅱ": "新能源·电源设备",
    "电池": "新能源·锂电储能", "光伏设备": "新能源·光伏", "能源金属": "新能源·能源金属",
    "汽车零部件": "新能源汽车·汽车零部件", "商用车": "新能源汽车·商用车", "汽车服务": "新能源汽车·汽车服务",
    "化学制品": "新材料·化学制品", "化学原料": "新材料·化学原料", "农化制品": "新材料·农化化工",
    "塑料": "新材料·改性塑料", "橡胶": "新材料·橡胶", "化学纤维": "新材料·化纤",
    "金属新材料": "新材料·金属新材料", "小金属": "资源周期·小金属稀土", "工业金属": "资源周期·工业金属",
    "普钢": "资源周期·钢铁", "炼化及贸易": "资源周期·炼化", "油服工程": "资源周期·油服",
    "水泥": "基建地产·水泥", "装修建材": "基建地产·装修建材", "装修装饰Ⅱ": "基建地产·装修装饰",
    "专业工程": "基建地产·专业工程", "基础建设": "基建地产·基础建设", "工程咨询服务Ⅱ": "基建地产·工程咨询",
    "房地产开发": "基建地产·地产", "房地产服务": "基建地产·地产服务",
    "物流": "物流运输·物流", "航运港口": "物流运输·航运港口", "铁路公路": "物流运输·铁路公路",
    "环境治理": "绿色低碳·环境治理", "环保设备Ⅱ": "绿色低碳·环保设备", "燃气Ⅱ": "公用事业·燃气",
    "化学制药": "医药健康·化学制药", "中药Ⅱ": "医药健康·中药", "生物制品": "医药健康·生物制品",
    "医疗器械": "医药健康·医疗器械", "医疗服务": "医药健康·医疗服务", "医药商业": "医药健康·医药商业",
    "医疗美容": "大消费·医美",
    "白色家电": "大消费·白色家电", "黑色家电": "大消费·黑色家电", "小家电": "大消费·小家电",
    "家电零部件Ⅱ": "大消费·家电零部件", "其他家电Ⅱ": "大消费·家电",
    "服装家纺": "大消费·纺织服装", "饰品": "大消费·饰品", "一般零售": "大消费·零售",
    "专业连锁Ⅱ": "大消费·专业连锁", "贸易Ⅱ": "大消费·贸易", "旅游及景区": "大消费·旅游",
    "休闲食品": "大消费·休闲食品", "食品加工": "大消费·食品加工", "饮料乳品": "大消费·饮料乳品",
    "种植业": "大消费·种植业", "养殖业": "大消费·养殖业", "渔业": "大消费·渔业", "农产品加工": "大消费·农产品",
    "个护用品": "大消费·个护", "教育": "大消费·教育", "体育Ⅱ": "大消费·体育",
    "造纸": "轻工制造·造纸", "包装印刷": "轻工制造·包装印刷", "家居用品": "大消费·家居",
    "多元金融": "大金融·多元金融", "证券Ⅱ": "大金融·券商", "银行Ⅱ": "大金融·银行",
    "专业服务": "综合服务·专业服务", "综合Ⅱ": "综合·题材",
}

# 行业 -> 工作台两级概念（大类·细分）；优先沿用工作台 5 大主线，其余按行业真实归类
_IND_CONCEPT = {
    "电子信息": "AI算力与应用·端侧硬件", "电子器件": "半导体自主可控·电子元件", "电子化学品": "半导体自主可控·材料",
    "计算机": "信创算力·AI应用", "软件服务": "信创算力·软件", "互联网": "AI应用·互联网", "传媒娱乐": "AI应用·文娱传媒",
    "机械行业": "高端装备·通用机械", "仪器仪表": "高端装备·精密仪器", "发电设备": "高端装备·电力设备",
    "电力行业": "高端装备·电力电网", "汽车制造": "新能源汽车·整车", "汽车服务": "新能源汽车·后市场",
    "摩托车": "新能源汽车·两轮", "化工行业": "新材料·化工", "化学原料": "新材料·化工原料",
    "化纤行业": "新材料·化纤", "塑料制品": "新材料·改性塑料", "橡胶制品": "新材料·橡胶",
    "有色金属": "资源周期·工业金属", "小金属": "资源周期·小金属稀土", "贵金属": "资源周期·黄金贵金属",
    "钢铁行业": "资源周期·钢铁", "煤炭行业": "资源周期·煤炭", "石油行业": "资源周期·油气",
    "生物制药": "医药健康·创新药", "医疗器械": "医药健康·器械", "中药": "医药健康·中药",
    "医药商业": "医药健康·流通", "食品行业": "大消费·食品饮料", "酿酒行业": "大消费·白酒",
    "商业百货": "大消费·零售", "酒店旅游": "大消费·旅游", "家电行业": "大消费·家电",
    "纺织服装": "大消费·纺服", "农牧饲渔": "大消费·农业", "造纸印刷": "轻工制造·造纸包装",
    "建筑建材": "基建地产·建材", "水泥行业": "基建地产·水泥", "房地产": "基建地产·地产",
    "金融行业": "大金融·银行券商", "证券": "大金融·券商", "银行": "大金融·银行", "保险": "大金融·保险",
    "船舶制造": "军工航天·船舶", "飞机制造": "军工航天·航空", "航天航空": "军工航天·航空发动机",
    "交通运输": "物流运输·交运", "港口水运": "物流运输·航运港口", "航空机场": "物流运输·航空",
    "公用事业": "公用事业·燃气水务", "环保工程": "绿色低碳·环保", "电池": "新能源·锂电储能",
    "光伏设备": "新能源·光伏", "风电设备": "新能源·风电", "能源金属": "新能源·能源金属",
    "综合行业": "综合·题材", "贵金属·黄金": "资源周期·黄金贵金属",
}

# 精确核心股（以工作台 concept_taxonomy.yaml 的 core_stocks 为准，优先级最高）
_CORE_CONCEPT = {
    "300386": "金融科技·数字货币", "002104": "金融科技·数字货币", "300674": "金融科技·数字货币",
    "603106": "金融科技·数字货币", "603138": "金融科技·数字货币", "300520": "信创算力·量子科技", "600797": "信创算力·AI应用",
    "003021": "物理AI·灵巧手", "301661": "物理AI·智能装备", "300488": "具身智能·精密丝杠",
    "000678": "具身智能·机器人轴承", "301119": "具身智能·精密传动", "300278": "具身智能·工业机器人",
    "300307": "具身智能·智能装备", "603893": "端侧AI芯片·SoC", "300456": "端侧AI芯片·半导体",
    "300991": "高速连接器·AI硬件", "603169": "核电装备·氢能重装", "300215": "电力检测·特高压",
    "603098": "绿色建筑·BIPV", "300473": "固态电池·汽车电子", "002245": "新能源·锂电芯片",
    "600152": "新能源·钠离子电池", "300530": "新能源·储能电池",
}


def concept_of(code: str, name: str, industry: str) -> str:
    if code in _CORE_CONCEPT:
        return _CORE_CONCEPT[code]
    ind = (industry or "").strip()
    if ind in _SW_CONCEPT:
        return _SW_CONCEPT[ind]
    if ind in _IND_CONCEPT:
        return _IND_CONCEPT[ind]
    # 行业名本身作为细分概念（如「半导体」「专用设备」）
    return f"{ind}·题材" if ind else "市场热点·题材"


# ---------------------------------------------------------------- K线技术基因
def _limit_pct(code: str, name: str = "") -> float:
    if code.startswith(("300", "301", "688", "689")):
        return 19.5
    if code.startswith(("43", "83", "87", "88", "92")):
        return 29.0
    if "ST" in (name or "").upper():
        return 4.9
    return 9.8


def _rows_to_kline(rows: List[List[Any]]) -> List[Dict[str, Any]]:
    """腾讯 newfqkline / fqkline 的 qfqday 数组 -> 标准日K字典列表。"""
    out: List[Dict[str, Any]] = []
    prev_close = None
    for p in rows:
        if len(p) < 6:
            continue
        try:
            o, c, h, low, vol = float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])
            pct = ((c / prev_close - 1) * 100.0) if prev_close else 0.0
            amp = ((h - low) / prev_close * 100.0) if prev_close else 0.0
            out.append({"date": p[0], "open": o, "close": c, "high": h, "low": low,
                        "vol": vol, "amount": 0.0, "amp": round(amp, 2),
                        "pct": round(pct, 2), "turnover": 0.0})
            prev_close = c
        except Exception:
            continue
    return out


def fetch_kline(code: str, lmt: int = 130) -> List[Dict[str, Any]]:
    """前复权日K多源链路：腾讯 newfqkline（主，稳定）→ 新浪 KLineData（兜底）→ 东财（末位）。

    2027-01-01 探测结论：旧接口 web.ifzq.gtimg.cn/appstock/app/fqkline/get 已返回 501，
    改用 proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get（12/12 成功，~1s/12只），
    新浪 CN_MarketData.getKLineData 作第二兜底（12/12 成功）。统一返回 kline_gene 所需字段，按日期升序。
    """
    mk = "sh" if code.startswith(("6", "9")) else ("bj" if code.startswith(("43", "83", "87", "88", "92")) else "sz")
    qq = mk + code

    # 源1：腾讯新接口 newfqkline（前复权 qfqday）
    url = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param=%s,day,,,%d,qfq"
           % (qq, lmt))
    for _attempt in range(2):
        try:
            d = get_json(url, timeout=4.0)
            node = ((d or {}).get("data") or {}).get(qq) or {}
            rows = node.get("qfqday") or node.get("day") or []
            out = _rows_to_kline(rows)
            if len(out) >= 6:
                return out
            break
        except Exception:
            time.sleep(0.15)

    # 源2：新浪 KLineData（前复权，日线 scale=240，返回 dict 数组）
    sina_url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                "CN_MarketData.getKLineData?symbol=%s&scale=240&ma=no&datalen=%d" % (qq, lmt))
    try:
        d = get_json(sina_url, timeout=4.0,
                     headers={"Referer": "https://finance.sina.com.cn"})
        if isinstance(d, list) and len(d) >= 6:
            out = []
            prev_close = None
            for p in d:
                try:
                    o, c, h, low, vol = float(p["open"]), float(p["close"]), float(p["high"]), float(p["low"]), float(p["volume"])
                    pct = ((c / prev_close - 1) * 100.0) if prev_close else 0.0
                    amp = ((h - low) / prev_close * 100.0) if prev_close else 0.0
                    out.append({"date": str(p["day"])[:10], "open": o, "close": c, "high": h, "low": low,
                                "vol": vol, "amount": 0.0, "amp": round(amp, 2),
                                "pct": round(pct, 2), "turnover": 0.0})
                    prev_close = c
                except Exception:
                    continue
            if len(out) >= 6:
                return out
    except Exception:
        pass

    # 源3：东财 push2his（末位兜底，本网络偶发被拒，短超时）
    secid = ("1." + code) if code.startswith(("6", "9")) else ("0." + code)
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%s"
           "&fields1=f1,f2,f3,f4,f5,f6"
           "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f61&klt=101&fqt=1&end=20500101&lmt=%d"
           % (secid, lmt))
    try:
        d = get_json(url, timeout=2.5)
    except Exception:
        return []
    out = []
    for line in ((d or {}).get("data") or {}).get("klines") or []:
        p = line.split(",")
        if len(p) < 10:
            continue
        try:
            out.append({"date": p[0], "open": float(p[1]), "close": float(p[2]),
                        "high": float(p[3]), "low": float(p[4]), "vol": float(p[5]),
                        "amount": float(p[6]), "amp": float(p[7]), "pct": float(p[8]),
                        "turnover": float(p[9])})
        except Exception:
            continue
    return out


def kline_gene(rows: List[Dict[str, Any]], code: str, name: str = "") -> Optional[Dict[str, Any]]:
    """由日K计算涨停基因与技术形态（移植自 stock-radar/core/scoring.py:kline_stats）。"""
    if not rows or len(rows) < 6:
        return None
    lim = _limit_pct(code, name)
    hist = rows[-121:]
    today = hist[-1]
    prev = hist[:-1]
    lu = [r for r in hist[-60:] if r["pct"] >= lim]
    ld = sum(1 for r in hist[-60:] if r["pct"] <= -lim)
    streak = best = 0
    for r in hist[-60:]:
        if r["pct"] >= lim:
            streak += 1
            best = max(best, streak)
        else:
            streak = 0
    cur = 0
    for r in reversed(hist):
        if r["pct"] >= lim:
            cur += 1
        else:
            break
    closes = [r["close"] for r in prev] or [today["close"]]
    highs = [r["high"] for r in prev] or [today["high"]]
    lows = [r["low"] for r in prev] or [today["low"]]
    win60 = closes[-60:]
    high60 = max(win60) if win60 else today["close"]
    low60 = min(lows[-60:]) if lows else today["low"]
    ma = lambda n: round(sum(closes[-n:]) / float(n), 2) if len(closes) >= n else round(closes[-1], 2)
    ma5, ma10, ma20 = ma(5), ma(10), ma(20)
    vols = [r["vol"] for r in prev[-5:]] or [max(1.0, today["vol"])]
    vavg5 = sum(vols) / float(len(vols)) or 1.0
    return {
        "limitUp60": len(lu),
        "limitDown60": ld,
        "maxStreak60": best,
        "curStreak": cur,
        "high60": round(high60, 2),
        "low60": round(low60, 2),
        "newHigh60": today["high"] >= high60 * 0.999,
        "aboveMa5": today["close"] >= ma5,
        "aboveMa10": today["close"] >= ma10,
        "aboveMa20": today["close"] >= ma20,
        "ma5": ma5, "ma10": ma10, "ma20": ma20,
        "volMult": round((today["vol"] or 0) / vavg5, 2),
        "upFromLow": round((today["close"] / low60 - 1) * 100, 1) if low60 else 0.0,
        "gapUp": today["open"] > max(highs[-3:]) if len(highs) >= 3 else False,
        "lastPct": round(today["pct"], 2),
        "limit": lim,
    }


def batch_genes(codes: List[str], max_workers: int = 8,
                time_budget: float = 18.0) -> Dict[str, Dict[str, Any]]:
    """并发拉取多只 K 线基因，失败静默跳过；带总时间预算，超时即降级近似基因。"""
    def one(code: str) -> Optional[Dict[str, Any]]:
        try:
            return code, kline_gene(fetch_kline(code), code)
        except Exception:
            return None
    out: Dict[str, Dict[str, Any]] = {}
    t0 = time.time()
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    try:
        futs = [ex.submit(one, c) for c in codes]
        try:
            for fut in concurrent.futures.as_completed(futs, timeout=time_budget):
                try:
                    res = fut.result()
                    if res and res[1]:
                        out[res[0]] = res[1]
                except Exception:
                    pass
                if time.time() - t0 > time_budget:
                    break
        except concurrent.futures.TimeoutError:
            pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return out


# ---------------------------------------------------------------- 主入口
def fetch_single_quote(code: str) -> Optional[Dict[str, Any]]:
    """腾讯单只行情兜底，覆盖停牌/ST/退市股（全市场榜单常不含这些）。"""
    mk = "sh" if code.startswith(("6", "9")) else ("bj" if code.startswith(("43", "83", "87", "88", "92")) else "sz")
    try:
        txt = http_get(f"https://qt.gtimg.cn/q={mk}{code}", encoding="gbk", retries=0, timeout=4)
        p = txt.split("~")
        if len(p) > 4 and p[1].strip():
            return {"name": p[1].strip(), "price": _f(p[3]), "pct": _f(p[32]) if len(p) > 32 else 0.0}
    except Exception:
        pass
    return None


def enrich_stocks(stocks: List[Dict[str, Any]], with_kline: bool = False) -> Dict[str, Any]:
    """给自选股列表补齐名称/板块/概念/行情（可选 K 线基因），不破坏已有 added_* 字段。"""
    quotes = fetch_quotes_all()
    ind_map = fetch_industry_map()
    today_iso = time.strftime("%Y-%m-%d")
    enriched: List[Dict[str, Any]] = []
    filled = 0
    for st in stocks:
        code = str(st.get("code", ""))
        q = quotes.get(code, {})
        name = q.get("name") or ("" if str(st.get("name", "")).startswith("待同步_") else st.get("name", ""))
        # 全市场榜单缺失的停牌/ST/退市股，用单只接口兜底
        if not name or name.startswith("待同步_"):
            sq = fetch_single_quote(code)
            if sq and sq.get("name"):
                name = sq["name"]
                if not q:
                    q = {"price": sq.get("price", 0), "pct": sq.get("pct", 0)}
        if not name or name.startswith("待同步_"):
            name = code
        else:
            filled += 1
        industry = ind_map.get(code, "")
        concept = st.get("concept", "")
        # 占位概念一律按真实行业重算；已有明确概念的（33只核心股/手工标注）保留
        if not concept or concept in ("待同步概念", "市场热点·题材") or "·题材" in concept:
            concept = concept_of(code, name, industry)
        floatcap_yi = round(q.get("floatcap", 0) / 1e8, 2) if q.get("floatcap") else float(st.get("market_cap_yi") or 0)
        pct = q.get("pct", st.get("pct", 0.0))
        price = q.get("price", st.get("price", 0.0))
        added_price = st.get("added_price")
        # 有建仓价时按最新价重算自选收益
        added_return = (round((price / added_price - 1) * 100, 2)
                        if (added_price and price > 0) else st.get("added_return_pct"))
        rec = {
            "code": code,
            "name": name,
            "board": st.get("board") or infer_board(code, name),
            "concept": concept,
            "industry": industry,
            "price": round(price, 2),
            "pct": round(pct, 2),
            "turnover_rate": round(q.get("turnover", st.get("turnover_rate", 0.0) or 0.0), 2),
            "vol_ratio": round(q.get("volRatio", st.get("vol_ratio", 1.0) or 1.0), 2),
            "market_cap_yi": floatcap_yi,
            "amount": q.get("amount", 0),
            "main_in": q.get("mainIn", 0),
            "added_date": st.get("added_date") or today_iso,
            "added_price": added_price,
            "added_return_pct": added_return,
        }
        # 若首次拿到价格且尚无建仓价，用当前价作为基准
        if added_price is None and price > 0:
            rec["added_price"] = round(price, 2)
            rec["added_return_pct"] = 0.0
        if with_kline:
            try:
                rec["gene"] = kline_gene(fetch_kline(code), code, name)
            except Exception:
                rec["gene"] = None
        enriched.append(rec)

    return {
        "stocks": enriched,
        "resolved": filled,
        "pending": len(enriched) - filled,
        "total": len(enriched),
        "quote_source": "tencent_rank+sina_industry",
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="补齐自选股名称/概念/行情")
    ap.add_argument("--with-kline", action="store_true", help="附带真实K线技术基因（较慢）")
    ap.add_argument("--out", default=str(BASE_DIR / "data" / "watchlist.json"))
    args = ap.parse_args()
    src = json.loads((BASE_DIR / "data" / "watchlist.json").read_text(encoding="utf-8"))
    res = enrich_stocks(src.get("stocks", []), with_kline=args.with_kline)
    out = {"updated_at": res["updated_at"], "source": res["quote_source"],
           "count": res["total"], "stocks": res["stocks"]}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] 已补齐 {res['total']} 只：真实名称 {res['resolved']}，仍缺 {res['pending']}")
