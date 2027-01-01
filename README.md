# A股短线监控与决策终端

同花顺自选股（当前 **442 只真实标的**）本地同步 + WorkBuddy 云端自动化 + 网站应用发布，融合「盘前简报」「短线炒股」两套体系的五维评分与资讯催化选股。

- **线上访问**：https://a-share-terminal-77569.app.workbuddy.host/?sharecode=IXUBZFULFM
- **云服务应用 ID**：`wbapp_wUVUEEAZ7gQ6K17bLxGaEz`
- **页面风格**：V3 深色终端，6 页单屏布局（决策主盘 / 资讯热点 / 资金北向 / 短线预警 / 个股详情 / 自选全表），除自选全表外均一屏内显示并通过跳转联动
- **登录**：微信 / WorkBuddy 扫码，登录一次原设备 30 天免重复验证
- **多端协作**：见 [`PROJECT_HANDOFF.md`](PROJECT_HANDOFF.md)——含完整进度交代与云电脑落地步骤

## 运行闭环

| 环节 | 位置 | 说明 |
|---|---|---|
| 15:10 收盘同步 | 本机定时任务 `df4b727f` | 读本机同花顺 `SelfStockInfo.json`，`market_data.enrich_stocks()` 自动补齐名称/概念/行情，写入云数据库 `watchlist` |
| 08:35 早盘简报 | 纯云端定时任务 `a9b6a54b` | 聚焦池 + 热点关联股按需补查，资讯精简、盘前精选关联资讯催化并融合五维/技术/股性评分，落库 3 表 |
| 网站应用 | 云端常驻 | OAuth 登录 + 云数据库 4 表（RLS 仅 authenticated）+ 浏览器「选同花顺文件夹上传」替代本机路径 |

## 目录结构

- `index.html`：站点根入口（1.4M，**生成物**，由 `scripts/build_web_app.py` 从 `frontend/app.html` + `frontend/data/latest_snapshot.js` 重建；已加入 `.gitignore`）
- `frontend/app.html`：6 页单屏前端模板；`frontend/cloud-layer.js`：OAuth 登录、30 天信任、云数据库读写、文件夹导入核心逻辑；`frontend/data/latest_snapshot.js`：442 只融合离线兜底快照
- `scripts/`：`sync_ths_watchlist.py`（同花顺同步）、`market_data.py`（腾讯行情/前复权日K/股性基因）、`score_and_brief.py`（融合评分引擎）、`fetch_market.py` / `fetch_news.py` / `build_snapshot.py` / `import_watchlist.py`、`build_web_app.py`（构建根入口）、`sync_cloud_watchlist.py`（参数化同步云库）
- `data/watchlist.json` & `watchlist.csv`：442 只自选清单；`data/cache/`：行情缓存（可重建，不入库）
- `config/concept_taxonomy.yaml`：两级概念树与五维评分权重（资讯催化 25% / 个股活跃 25% / 概念热度 20% / 走势形态 20% / 板块联动 10%）
- `workbuddy/`：`cloud_db_schema.json`（4 表结构）、3 份定时任务提示词与部署指南
- `.wbapp_wUVUEEAZ7gQ6K17bLxGaEz.genie`：应用发布入口配置
- `.env.example`：环境变量模板；真实 `.env` 含密钥，已被 `.gitignore` 排除，各设备单独配置

## 快速开始

```bash
pip install -r requirements.txt
cp .env.example .env          # 按本机情况填写；云电脑可留空 THS_WATCHLIST_PATH
python scripts/build_web_app.py   # 重建根 index.html
```

云电脑 / 跨设备修改的完整流程与进度交代，请看 [`PROJECT_HANDOFF.md`](PROJECT_HANDOFF.md)。
