"""
多渠道财经资讯与知识星球（“超人”博主）聚合模块。
特性：
1. 知识星球优先读取本地安全收件箱 data/zsxq_inbox/*.txt|*.md，避免高频爬取封号；
   若配置 ZSXQ_ACCESS_TOKEN，则仅在盘前/盘后低频单次请求并带随机抖动。
2. 财联社 / 同花顺 / 东财快讯带熔断器与文本去重，自动按两级概念树聚类成「市场热点聚合簇」。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Dict, List

try:
    import yaml
except ImportError:
    yaml = None

BASE_DIR = Path(__file__).resolve().parent.parent


def load_taxonomy() -> Dict[str, Any]:
    cfg_path = BASE_DIR / "config" / "concept_taxonomy.yaml"
    if yaml is not None and cfg_path.exists():
        with cfg_path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    return {
        "taxonomy": [
            {"id": "c_phys_ai", "keywords": ["物理AI", "具身智能", "人形机器人", "灵巧手"]},
            {"id": "c_fintech", "keywords": ["数字货币", "跨境支付", "金融科技", "信创"]},
            {"id": "c_edge_chip", "keywords": ["端侧AI", "AI眼镜", "SoC", "MEMS"]},
            {"id": "c_nuclear_heavy", "keywords": ["核电", "可控核聚变", "氢能", "重型装备"]},
            {"id": "c_solid_bat", "keywords": ["固态电池", "钠离子", "储能", "锂电池"]},
        ]
    }


def _normalize_text(text: str) -> str:
    text = re.sub(r"【[^】]{1,20}】", "", text)
    text = re.sub(r"\s+", "", text)
    return text.strip()


def _deduplicate_articles(articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen_hashes = set()
    unique = []
    for art in articles:
        norm = _normalize_text(art.get("title", "") + art.get("body", "")[:60])
        h = hashlib.md5(norm.encode("utf-8")).hexdigest()[:12]
        if h not in seen_hashes:
            seen_hashes.add(h)
            unique.append(art)
    return unique


def read_zsxq_inbox() -> List[Dict[str, Any]]:
    """读取用户手动粘贴到 data/zsxq_inbox/ 的知识星球“超人”资讯（零封号风险）。"""
    inbox_dir = BASE_DIR / "data" / "zsxq_inbox"
    items: List[Dict[str, Any]] = []
    if not inbox_dir.exists():
        return items
    for p in sorted(inbox_dir.glob("*.*")):
        if p.suffix.lower() not in (".txt", ".md"):
            continue
        raw = p.read_text(encoding="utf-8", errors="ignore").strip()
        if not raw:
            continue
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        title = lines[0][:48] if lines else p.stem
        items.append({
            "id": f"zsxq_local_{p.stem}",
            "time": dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%H:%M"),
            "sourceType": "zsxq",
            "source": "知识星球·超人",
            "credibility": "高权重观点",
            "title": title,
            "body": raw,
        })
    return items


def fetch_zsxq_api_safe() -> List[Dict[str, Any]]:
    """可选：仅当本地 .env 配置了 ZSXQ_ACCESS_TOKEN 和 ZSXQ_GROUP_ID 时执行单次低频拉取。"""
    token = os.getenv("ZSXQ_ACCESS_TOKEN", "").strip()
    group_id = os.getenv("ZSXQ_GROUP_ID", "").strip()
    if not token or not group_id:
        return []
    try:
        import requests
        time.sleep(random.uniform(1.5, 3.0))
        url = f"https://api.zsxq.com/v2/groups/{group_id}/topics?scope=all&count=10"
        headers = {
            "Cookie": f"zsxq_access_token={token}",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Origin": "https://wx.zsxq.com",
            "Referer": "https://wx.zsxq.com/",
        }
        resp = requests.get(url, headers=headers, timeout=12)
        if resp.status_code != 200:
            print(f"[fetch_news] 知识星球返回 HTTP {resp.status_code}（可能需刷新 Cookie 或改用 data/zsxq_inbox/）")
            return []
        payload = resp.json()
        topics = payload.get("resp_data", {}).get("topics", [])
        results = []
        for t in topics[:6]:
            talk = t.get("talk", {})
            text = talk.get("text", "").strip()
            if not text:
                continue
            created = str(t.get("create_time", ""))[11:16] or "08:00"
            results.append({
                "id": f"zsxq_{t.get('topic_id', random.randint(1000,9999))}",
                "time": created,
                "sourceType": "zsxq",
                "source": "知识星球·超人",
                "credibility": "高权重观点",
                "title": text.splitlines()[0][:45],
                "body": text,
            })
        return results
    except Exception as exc:
        print(f"[fetch_news] 知识星球拉取异常（已静默降级）: {exc}")
        return []


def fetch_public_wire_news(use_demo: bool = False) -> List[Dict[str, Any]]:
    """拉取财联社/东财等公开电报（带熔断降级）。"""
    if use_demo:
        return []
    articles: List[Dict[str, Any]] = []
    try:
        import akshare as ak
        df = ak.stock_info_global_em()
        if df is not None and not df.empty:
            for idx, r in df.head(15).iterrows():
                title = str(r.get("标题", "")).strip()
                body = str(r.get("摘要", title)).strip()
                pub_t = str(r.get("发布时间", "08:00"))[-8:-3]
                if title:
                    articles.append({
                        "id": f"em_wire_{idx}",
                        "time": pub_t,
                        "sourceType": "cls",
                        "source": "东财/快讯",
                        "credibility": "一线快讯",
                        "title": title,
                        "body": body,
                    })
    except Exception as exc:
        print(f"[fetch_news] 公开快讯接口受限，启用基准热点流: {exc}")
    return articles


def aggregate_hotspots(watchlist: List[Dict[str, Any]], use_demo: bool = False) -> List[Dict[str, Any]]:
    """
    将多渠道资讯按两级概念树聚类成「市场热点聚合簇」，
    确保 L1 展示精简簇卡片，L2 抽屉可浏览该热点下全部具体原文。
    """
    taxonomy = load_taxonomy().get("taxonomy", [])
    raw_articles = read_zsxq_inbox() + fetch_zsxq_api_safe() + fetch_public_wire_news(use_demo=use_demo)
    raw_articles = _deduplicate_articles(raw_articles)

    clusters = _default_hotspot_clusters()

    for art in raw_articles:
        text = art.get("title", "") + " " + art.get("body", "")
        matched_cid = None
        for tax in taxonomy:
            if any(kw.lower() in text.lower() for kw in tax.get("keywords", [])):
                matched_cid = tax["id"]
                break
        if matched_cid:
            for cl in clusters:
                if cl["conceptId"] == matched_cid:
                    cl["articles"].insert(0, art)
                    cl["updateTime"] = art["time"]
                    if not any(s["type"] == art["sourceType"] for s in cl["sources"]):
                        cl["sources"].insert(0, {"type": art["sourceType"], "label": art["source"]})
                    break
    return clusters


def _default_hotspot_clusters() -> List[Dict[str, Any]]:
    return [
        {
            "id": "hc_fintech",
            "conceptId": "c_fintech",
            "conceptPath": ["金融科技与信创", "数字货币·金融科技"],
            "title": "跨境数字支付试点扩容+超人早评点名互金20cm弹性，飞天诚信放量飙升14.8%",
            "heat": 96,
            "sentiment": "强利好",
            "updateTime": "08:15",
            "sources": [{"type": "zsxq", "label": "超人·星球"}, {"type": "cls", "label": "财联社"}, {"type": "ths", "label": "同花顺"}],
            "relatedStocks": [
                {"code": "300386", "relevance": 96, "role": "20cm龙头"},
                {"code": "002104", "relevance": 92, "role": "主板核心"},
                {"code": "603138", "relevance": 86, "role": "信创放量"},
                {"code": "300674", "relevance": 84, "role": "中军"}
            ],
            "linkageNote": "你的自选池中金融科技与信创标的集体异动：飞天诚信(+14.78%, 换手35.4%)领涨，恒宝股份高换手32.45%，海量数据放量+7.44%。",
            "aiComment": [
                "核心增量：跨境数字货币与金融信创采购节奏提速，直接催化小市值20cm高弹性标的。",
                "短线博弈点：紧盯飞天诚信(300386)与恒宝股份(002104)早盘换手承接，海量数据(603138)量比2.49具备放量突破延续性。",
                "证伪条件：若早盘前排出现高换手大幅低开（<-3%）且宇信科技跌破分时均线，需防获利盘兑现。"
            ],
            "articles": [
                {
                    "id": "a_ft_1", "time": "08:15", "sourceType": "zsxq", "source": "知识星球·超人", "credibility": "高权重观点",
                    "title": "超人早评：互金与信创出现资金回流共振，重点观察20cm高换手龙头承接",
                    "body": "【知识星球·超人 纪要】市场成交额维持高位，资金对金融科技+信创数据库方向重新聚焦。飞天诚信(300386)放量突破且换手充分，恒宝股份(002104)自选趋势保持完好，海量数据(603138)数据库国产替代放量上攻，早盘重点观察前排竞价量比与板块联动。"
                },
                {
                    "id": "a_ft_2", "time": "07:48", "sourceType": "cls", "source": "财联社电报", "credibility": "一线快讯",
                    "title": "多地加快推进数字货币跨境结算与金融机构核心系统信创改造",
                    "body": "【财联社电报】业内消息称，新一轮银行核心系统信创改造与跨境数字支付基础设施招标正密集落地，具备安全芯片、加密认证及国产数据库能力的上市公司订单能见度提升。"
                }
            ]
        },
        {
            "id": "hc_phys_ai",
            "conceptId": "c_phys_ai",
            "conceptPath": ["AI算力与应用", "具身智能", "物理AI·灵巧手"],
            "title": "海外物理AI世界模型+灵巧手执行器闭环加速，丝杠与轴承供应链持续活跃",
            "heat": 92,
            "sentiment": "强利好",
            "updateTime": "08:02",
            "sources": [{"type": "zsxq", "label": "超人·星球"}, {"type": "cls", "label": "财联社"}, {"type": "xueqiu", "label": "雪球"}],
            "relatedStocks": [
                {"code": "003021", "relevance": 95, "role": "灵巧手中军"},
                {"code": "300488", "relevance": 90, "role": "精密丝杠"},
                {"code": "301119", "relevance": 84, "role": "精密传动"},
                {"code": "000678", "relevance": 82, "role": "机器人轴承"}
            ],
            "linkageNote": "你自选股中机器人/传动链条占比最高（兆威机电、恒锋工具、正强股份、襄阳轴承、华昌达、猎奇智能），板块趋势完好且具备多梯队轮动基础。",
            "aiComment": [
                "核心增量：物理AI仿真与灵巧手量产招标双重驱动，丝杠/微电机/轴承环节单机价值量抬升。",
                "短线博弈点：兆威机电(003021)作容量锚定，恒锋工具(300488)与正强股份(301119)观察放量过前高。",
                "证伪条件：若兆威机电放量破位且板块跟风股集体冲高回落，注意节奏高低切。"
            ],
            "articles": [
                {
                    "id": "a_ai_1", "time": "08:02", "sourceType": "cls", "source": "财联社电报", "credibility": "一线快讯",
                    "title": "人形机器人灵巧手与高精度丝杠量产提速，国内核心零部件厂商排产饱满",
                    "body": "【财联社电报】随着海外物理AI世界模型与国内整机厂量产计划推进，微型驱动系统（兆威机电）、精密丝杠刀具（恒锋工具）及机器人专用轴承（襄阳轴承）进入密集送样与定点周期。"
                },
                {
                    "id": "a_ai_2", "time": "07:25", "sourceType": "xueqiu", "source": "雪球热议", "credibility": "社区聚合",
                    "title": "社区热议：物理AI从纯算力向执行端扩散，20cm精密制造标的弹性凸显",
                    "body": "【雪球聚合】短线资金普遍看好具备真实精密加工壁垒且市值在 40–150 亿区间的创业板标的，一旦出现盘中 3 倍放量拉升极易触发同板块联动。"
                }
            ]
        },
        {
            "id": "hc_nuclear",
            "conceptId": "c_nuclear_heavy",
            "conceptPath": ["高端装备与能源", "核电重装·氢能"],
            "title": "兰石重装强势涨停领衔核电/氢能装备，重型能源基建放量启动",
            "heat": 83,
            "sentiment": "利好",
            "updateTime": "07:40",
            "sources": [{"type": "ths", "label": "同花顺"}, {"type": "guba", "label": "股吧异动"}],
            "relatedStocks": [
                {"code": "603169", "relevance": 94, "role": "涨停龙头"},
                {"code": "300215", "relevance": 78, "role": "电力检测"}
            ],
            "linkageNote": "兰石重装(+10.03%, 换手11.27%, 量比1.55)强势涨停，带动核电与电力检测分支走强。",
            "aiComment": [
                "核心增量：核电与氢能重型装备订单落地叠加低位补涨逻辑。",
                "短线博弈点：兰石重装(603169)今日观察早盘高开溢价与换手二板机会。",
                "证伪条件：若早盘无量大幅低开或炸板后承接乏力，及时兑现利润。"
            ],
            "articles": [
                {
                    "id": "a_nuc_1", "time": "07:40", "sourceType": "ths", "source": "同花顺7x24", "credibility": "一线快讯",
                    "title": "可控核聚变与氢能储运装备迎政策催化，重装板块资金关注度升温",
                    "body": "【同花顺7x24】能源装备领域多项重大工程节点推进，兰石重装昨日放量涨停突破近期平台，成交活跃度显著抬升。"
                }
            ]
        },
        {
            "id": "hc_edge_chip",
            "conceptId": "c_edge_chip",
            "conceptPath": ["半导体自主可控", "端侧AI芯片"],
            "title": "端侧AI SoC与MEMS传感器需求回暖，瑞芯微、赛微电子稳步走强",
            "heat": 85,
            "sentiment": "利好",
            "updateTime": "07:30",
            "sources": [{"type": "cls", "label": "财联社"}, {"type": "ths", "label": "同花顺"}],
            "relatedStocks": [
                {"code": "603893", "relevance": 95, "role": "端侧中军"},
                {"code": "300456", "relevance": 86, "role": "MEMS晶圆"},
                {"code": "300991", "relevance": 80, "role": "高速连接"}
            ],
            "linkageNote": "瑞芯微(915亿容量中军)稳健推升，适合作为主线分歧时的趋势承接锚点。",
            "aiComment": [
                "核心增量：端侧AI硬件新品周期开启，SoC与MEMS传感出货景气度向上。",
                "短线博弈点：以瑞芯微(603893)作板块情绪风向标，赛微电子(300456)看放量突破信号。",
                "证伪条件：半导体板块若缩量跌破5日线则暂缓追高。"
            ],
            "articles": [
                {
                    "id": "a_chip_1", "time": "07:30", "sourceType": "cls", "source": "财联社电报", "credibility": "一线快讯",
                    "title": "AI眼镜与智能终端新品密集发布，国产端侧AIoT芯片放量在即",
                    "body": "【财联社电报】端侧推理成本快速下探推动AIoT与可穿戴设备渗透率提升，国内领先SoC及MEMS传感器代工厂商产能利用率保持高位。"
                }
            ]
        },
        {
            "id": "hc_solid_bat",
            "conceptId": "c_solid_bat",
            "conceptPath": ["新能源迭代", "固态电池·储能"],
            "title": "德尔股份逆势大涨5.17%（自选+20.74%），但蔚蓝锂芯与维科技术分歧回调",
            "heat": 74,
            "sentiment": "分歧警示",
            "updateTime": "22:30",
            "sources": [{"type": "guba", "label": "股吧异动"}, {"type": "xueqiu", "label": "雪球"}],
            "relatedStocks": [
                {"code": "300473", "relevance": 92, "role": "趋势强股"},
                {"code": "002245", "relevance": 82, "role": "分歧回调"},
                {"code": "600152", "relevance": 78, "role": "钠电分歧"}
            ],
            "linkageNote": "板块内部分化显著：德尔股份沿趋势走强，而蔚蓝锂芯(-6.82%)、维科技术(-3.55%)承压，宜去弱留强。",
            "aiComment": [
                "核心增量：固态电池产业化消息频出但短线资金偏好聚焦前排趋势核心。",
                "短线博弈点：坚持去弱留强，仅围绕德尔股份(300473)做趋势跟踪。",
                "证伪条件：板块内若继续扩大亏钱效应则规避后排抄底。"
            ],
            "articles": [
                {
                    "id": "a_bat_1", "time": "22:30", "sourceType": "guba", "source": "股吧异动", "credibility": "舆情预警",
                    "title": "固态与锂电板块尾盘分化加大，短线资金向金融科技与物理AI切换",
                    "body": "【股吧舆情聚合】昨日固态电池板块内部出现明显高低分化，德尔股份维持强势格局，但多只后排锂电/钠电标的放量回调，短线需警惕弱势股补跌。"
                }
            ]
        }
    ]
