# 项目进度交接说明 · A股短线监控与决策终端

> 用途：把本项目当前进度完整交代给「另一台设备 / 云电脑 / 下一次会话」，实现无损接力。
> 更新时间：2026-12-30（最后实跑与发布状态）；**2027-01-01 底座重构为 v5（见「8.」），同日 v5.1 限额调整（见「9.」）、v5.2 回测与周度权重自优化（见「10.」）**

---

## 1. 项目一句话定位

以**全市场每日短线选股池（市场热点 + 新资讯催化 + 近期强势）**为底座、自选股（**同花顺默认顺序前 100 只**，仅作观察池）做特征标注，融合「盘前简报」「短线炒股」两套体系的 **A 股短线决策终端**：本机每日收盘同步自选，云端每早出简报与**综合评分 Top20 精选**，浏览器随时查看 V3 深色终端。

| 关键标识 | 值 |
|---|---|
| 线上访问 | https://a-share-terminal-77569.app.workbuddy.host/?sharecode=IXUBZFULFM |
| 云服务应用 ID（`applicationId` / `appId`） | `wbapp_wUVUEEAZ7gQ6K17bLxGaEz` |
| 入口文件（`.genie` 的 `entryHtml`） | `index.html`（根路径直接提供应用本体，OAuth 回调不丢参） |
| 本机同花顺路径（仅本机 15:10 用，不入库） | 见根目录 `.env` 的 `THS_WATCHLIST_PATH` |
| 本机定时任务 15:10「A股收盘同花顺自选同步」 | `df4b727f` |
| 本机定时任务 15:20「A股收盘T+1选股回测验证」 | `0dcdafb4` |
| 本机定时任务 周五15:35「A股每周选股权重回测优化」 | `b5ae0bc4` |
| 云端定时任务 08:35「A股早盘8:35主线简报与精选池」 | `a9b6a54b`（2027-01-01 已清空 `cwds`，客户端需确认云端来源类型） |

---

## 2. 当前进度总览（已完成）

1. **自选股真实识别**：442 只全部为真实名称/行情/概念，无 `待同步_` 占位；云库 `watchlist` 校验 `total=442 / named=437 / concepts=128`（剩余 5 个为 4 个同花顺板块指数码与 `002013` 特殊标的）。
2. **真实行情与股性基因**：`market_data.py` 以腾讯全市场行情 + 腾讯前复权日 K 为主数据源，`kline_gene()` 计算 60 日涨停、最高/当前连板、MA 多头、60 日新高、放量倍数、距低点、跳空缺口。
3. **融合评分引擎**：`score_and_brief.py` 以工作台五维评分（资讯催化 25% / 个股活跃 25% / 概念热度 20% / 走势形态 20% / 板块联动 10%）为基准，吸收 stock-radar 的资讯催化推荐股池、真实/近似 K 线基因、风险扣分与操作分型（连板接力 / 放量突破 / 首板观察 / 趋势低吸 / 异动观察）。盘前精选 **Top20（综合评分降序）** 强制至少 2 只来自热点簇关联推荐股，按 `0.45×催化分 + 0.55×技术分` 融合排序，分档 S/A+/A/A-/B+/B 级。
4. **云数据库 4 表 + RLS**：`watchlist`、`daily_snapshots`、`hotspot_clusters`、`premarket_picks`，全部仅授权 `authenticated`（未登录访客不可见）；`premarket_picks.extra_json` 存 tag/compositeScore/fromNewsCatalyst/bucket/riskNotes。
5. **登录与设备信任**：微信 / WorkBuddy OAuth 扫码登录，回调保参；**登录一次原设备 30 天免重复验证**（`TRUST_DAYS=30` + 每 5 分钟/切前台主动续期）。
6. **页面重排**：V3 深色终端 6 页单屏布局——①决策主盘 ②资讯热点 ③资金北向 ④短线预警 ⑤个股详情 ⑥自选全表（唯一可整页滚动）。概念矩阵点题材→②带筛选；任意股票点击→⑤并可返回；1440×900 无头 Chrome 验证 5 个单屏页零溢出。
7. **浏览器导入自选**：网页右上角「选同花顺文件夹」用 `<input webkitdirectory>` 选文件夹，自动识别 `SelfStockInfo.json > StockBlock.ini > *.sel/*.ebk > ZXG.blk`，直连腾讯行情补齐名称/现价/涨幅/换手后覆盖云库——**彻底摆脱本机路径依赖**。
8. **08:35 任务精简**：自选观察池 `LIMIT 100`（云库已由 15:10 同步/前端导入在源头收敛为同花顺默认顺序前 100 只）+ 全市场短线候选，单次落库热点簇 ≤8 / 精选 20 / 快照 1，检索过大时按「①热点簇→②关联股→③精选与快照」分阶段写入。
9. **多端准备（本轮）**：`git init`、`.gitignore`（排除 `.env` 与生成物）、脱敏 `.env.example`、本交接文档、README 更新。

---

## 3. 运行闭环与数据契约

```
[本机 15:10] 同花顺 SelfStockInfo.json ──sync_ths_watchlist.py + market_data.enrich_stocks──> 云库 watchlist
                                                                                                   │
[云端 08:35] 联网资讯/行情 ──聚焦池+关联股补查、融合评分──> 云库 daily_snapshots / hotspot_clusters / premarket_picks
                                                                                                   │
[网站应用]   OAuth 登录 ──cloud-layer.js 读 4 表（watchlist 前 100）+ 内联离线兜底快照──> 7 页 V3 终端（手机/电脑/云电脑均可）
```

- 资讯催化来源：`hotspot_clusters[].relatedStocks`（字段 `code/relevance/role`）。
- 评分权重与概念树定义见 `config/concept_taxonomy.yaml`；云库表结构见 `workbuddy/cloud_db_schema.json`；08:35 完整规则见 `workbuddy/03_cloud_task_0835_prompt.md`。

---

## 4. 多端协作方案（已按推荐落地本地部分）

采用 **方案 A（Git 私有仓库做代码主干）+ 方案 C（浏览器选文件夹导入替代本机路径）**：

- **已在本机完成**：初始化 Git、`.gitignore`、`.env.example`、脱敏、初始提交。
- **需要你在 Gitee / GitHub 建一个私有仓库并推送**（含密钥的 `.env` 不会入库）：
  ```bash
  git remote add origin <你的私有仓库地址>
  git branch -M main
  git push -u origin main
  ```

### 在云电脑建立项目并继承进度

> 说明：当前会话运行在本机，与小程序云电脑沙箱磁盘隔离，**无法直接往云电脑写入文件**；但通过上面的私有仓库 + 本交接文档，云电脑里一步即可「建项目 + 接进度」。

在云电脑打开 WorkBuddy 任务，把下面这段直接发给它即可：

```text
我在云电脑继续维护一个 A 股短线决策终端项目。请在本工作区执行：
1. git clone <我的私有仓库地址> .（若目录非空则 clone 到子目录）
2. 阅读根目录 PROJECT_HANDOFF.md 与 README.md 了解全部进度
3. pip install -r requirements.txt
4. python scripts/build_web_app.py   # 重建被 .gitignore 排除的根 index.html
5. 不要创建或填写 .env（云电脑不需要本机同花顺路径与密钥）；
   自选股更新用网页右上角「选同花顺文件夹上传」完成。
完成后告诉我当前项目状态与可执行的维护操作。
```

重建根入口后，若需在云电脑侧重新发布网站应用，对这份目录发布即可，**链接与 `applicationId` 保持不变**（发布入口见 `.genie`：appId `wbapp_wUVUEEAZ7gQ6K17bLxGaEz`、entryHtml `index.html`）。

---

## 5. 关键文件与脚本速查

| 文件 | 作用 |
|---|---|
| `scripts/build_web_app.py` | 从 `frontend/app.html` + `frontend/data/latest_snapshot.js` 重建根 `index.html`（发布前必跑） |
| `scripts/build_snapshot.py` | 生成 `snapshots/YYYY-MM-DD/dashboard.json`、`mobile_brief.html`、`frontend/data/latest_snapshot.js` |
| `scripts/sync_ths_watchlist.py` | 读 `.env` 指向的同花顺文件，生成 `data/watchlist*.json` 与同步载荷 |
| `scripts/sync_cloud_watchlist.py` | 参数化分批把 442 只 UPSERT 到云库 `watchlist` |
| `scripts/market_data.py` / `score_and_brief.py` | 行情/日K/股性基因 + 融合评分引擎 |
| `frontend/cloud-layer.js` | OAuth、30 天信任、云库读写、文件夹导入（核心前端逻辑） |
| `workbuddy/03_cloud_task_0835_prompt.md` | 08:35 云端任务完整提示词 |

常用命令：
```bash
pip install -r requirements.txt
python scripts/build_web_app.py
python scripts/sync_ths_watchlist.py --dry-run   # 仅本机，需 .env 指向同花顺文件
```

---

## 6. 已知边界与注意事项

- **密钥绝不入库**：`.env` 含 `GEMINI_API_KEY / TUSHARE_TOKEN / ZSXQ_ACCESS_TOKEN` 与本机同花顺路径，已由 `.gitignore` 排除；云电脑/其他设备按需单独配置，且知识星球令牌严禁上公网。
- **同花顺路径仅本机有效**：云电脑不存在 `C:\Users\mslyx\Soft\同花顺\...`，15:10 脚本在云电脑直接跑会找不到文件，改用浏览器「选文件夹上传」。
- **根 `index.html` 是生成物**：clone 后本地没有它，先跑 `python scripts/build_web_app.py` 再发布或离线预览。
- **云电脑 BETA 差异**：产物「打开文件夹」为灰（需另存为本地）；不支持专家团/套件技能，但本项目用的定时任务、云服务、应用发布均不受影响。
- **概念虚高已修正**：非主线股统一归入中性概念 `c_broad`，避免蹭主线 92 分。

---

## 7. 后续待观察

- 08:35 / 15:10 两条定时任务的实跑稳定性与数据量（当前云库总计 <90KB，无需真分批）。
- 若后续要让 15:10 也完全脱离本机，可将收盘同步一并改为纯云端/浏览器导入（方案 C 彻底版），从此任何设备打开网页即可维护数据。

### 11. 定时任务云端化（2027-01-01）

**需求与决策**：将定时任务改为云端自动化任务；评估硬约束（云端沙箱无法访问本机文件、无法运行本机 Python 脚本）后，用户选择「仅 08:35 上云」。

- **08:35 `a9b6a54b`**：提示词本就是纯云端逻辑（联网检索 + 云数据库 4 表读写，不引用任何本机路径）；本轮通过自动化接口清空 `cwds`（`[]`）、解除工作区绑定，`workspaceScope` 由 `workspace` 变为 `task`，频率/提示词/ACTIVE 不变。
- **关键边界**：WorkBuddy「本地 / 项目 / 云端」来源类型由客户端决定，自动化接口无切换开关。要真正成为「电脑关机也能跑」的云端任务，需在客户端定时任务卡片确认带「云端」标识，否则删除后按 `workbuddy/03_cloud_task_0835_prompt.md` 新建云端定时任务并粘贴提示词（历史运行记录仍保留）。
- **其余 3 条保留本地**：15:10 `df4b727f`（读本机同花顺 `SelfStockInfo.json`）、15:20 `0dcdafb4`（`backtest.py daily` + 本地 `records.jsonl`）、周五 15:35 `b5ae0bc4`（`backtest.py weekly`），均强依赖本机文件与脚本，需开机执行。

---

## 8. v5 底座重构（2027-01-01）

**需求**：整体底座从「在自选股中选股」改为「全市场每日短线选股池（市场热点 + 新资讯催化 + 近期强势）」，自选股仅对符合条件的个股做特点标注。

**改动清单**：
- 新增 `scripts/daily_pool.py`：`build_daily_pool()` 从腾讯全市场 4607 只行情按短线逻辑筛出 120 只（资讯催化全纳入 + 近期强势前排 + 市场热点补位），叠加真实日K基因增强（带时间预算，接口不可达降级近似基因）；`annotate_watchlist()` 给每只自选股打 `inPool / poolSources / poolTags / label / factorScore` 标注。
- `scripts/score_and_brief.py`：选股域 `universe` 切换为 `pool_enriched`，输出新增 `base_type / pool_meta / pool_codes / watchlist_stocks / watchlist_annotations`。
- `scripts/build_snapshot.py`：接入全市场行情与每日短线池，同步自选行情后生成新快照。
- `scripts/market_data.py`：`fetch_kline()` 腾讯重试 + 东财兜底缩超时，`batch_genes()` 加总时间预算避免阻塞。
- `frontend/app.html`：7 页导航（①决策主盘 ②每日短线池 ③资讯热点 ④资金北向 ⑤短线预警 ⑥个股详情 ⑦自选标注）；新增 ② 全市场短线池表（来源/特征筛选）与 ⑦ 自选特征标注表（命中/标签/仅看符合筛选）。
- `frontend/cloud-layer.js`：`buildSnapshot()` 底座改为短线池（云库 `pool_json` 优先，否则内联快照），`annotateWatchlistRows()` 按代码对自选股动态标注。
- `workbuddy/03_cloud_task_0835_prompt.md`、`cloud_db_schema.json`：08:35 任务与表结构补充 `pool_meta_json / pool_json`。

**验证**：实跑 `build_snapshot.py` 全市场 4607 → 短线池 120 只（仅 21 只与自选重合，99 只为自选外新标的）、448 只自选全部标注；`build_web_app.py` 重建根入口 686287 字节，内联脚本 `node --check` 通过；无头 Chrome 1440×900 验证 7 页导航单行、5 个单屏页零溢出、2 个全表页正常滚动。

**上线提示**：本次改动已推送至 GitHub `https://github.com/gmlyx1-cn/ths`，**线上 WorkBuddy 网站应用与 08:35 定时任务尚未同步更新**；如需上线，需重新发布根 `index.html` 并把新 08:35 提示词覆盖到定时任务 `a9b6a54b`。

---

## 9. v5.1 限额调整（2027-01-01）

**需求**：自选股限定只取前 100 只（按同花顺自选列表**默认顺序**，不按代码升序、也不按添加时间排序——因 416 只 `added_date` 同为 2026-12-30 无区分度）；精选改为综合评分前 20。定时任务与云电脑交接单同步调整。

**统一口径**：「同花顺默认顺序前 100 只」在**源头即收敛**——`sync_ths_watchlist.py`（15:10 本地同步）与前端 `replaceWatchlist()`（浏览器导入）都只保留前 100 只写入云库 `watchlist`，因此本地 `data/watchlist.json`、云库 `watchlist`、前端、08:35 任务四处集合天然一致（`WATCHLIST_LIMIT = 100`）。

**改动清单**：
- `scripts/fetch_market.py`：新增常量 `WATCHLIST_LIMIT = 100`，`load_watchlist()` 按文件默认顺序取前 100（不排序）。
- `scripts/sync_ths_watchlist.py`：解析同花顺代码后 `detected_codes[:WATCHLIST_LIMIT]`，源头只写前 100。
- `scripts/score_and_brief.py`：盘前精选 Top5 → **Top20**（`chosen[:20]`、`len(chosen) >= 20`），`priority_list` 改为 `_priority_of(idx)` 六档（S级必盯 / A+级前排 / A级趋势 / A-级活跃 / B+级轮动 / B级观察），仍强制 ≥2 只资讯催化、按综合评分降序。
- `frontend/cloud-layer.js`：`WATCHLIST_LIMIT = 100`，`buildSnapshot()` 不再按 code 排序、取前 100；`replaceWatchlist()` 源头截断前 100。
- `frontend/app.html`、README.md：精选 Top20 与自选前 100 文案更新。
- `workbuddy/03_cloud_task_0835_prompt.md` + 线上定时任务 `a9b6a54b`（08:35）与 `df4b727f`（15:10）：均同步为「自选前 100（同花顺默认顺序）/ 精选 Top20 / `LIMIT 100`」。

**云电脑注意**：若云电脑/其他设备首次运行时云库 `watchlist` 仍是旧的全量数百只，跑一次 15:10 同步或网页「选同花顺文件夹上传」即会按默认顺序收敛为前 100 只。

**发布状态**：2027-01-01 23:05 已完成一次刷新并重新发布线上（自选 100 / 短线池 120 / 精选 20），线上链接不变。

---

## 10. v5.2 日K多源 + 选股回测与周度权重自优化（2027-01-01）

**需求**：① 探测更稳定的日K线接口；② 建立选股回测任务——每日收盘后拉取 T 日选股的 T+1 收盘数据验证推荐池成功率，每个自然周据回测优化权重与模型。

**日K接口探测结论**：旧接口 `web.ifzq.gtimg.cn/appstock/app/fqkline/get` 已返回 501（此前偶发不可达的根因）。实测多接口后确定多源链路（写入 `scripts/market_data.py:fetch_kline`）：
- 主：**腾讯 `proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get`**（12/12 成功，1s/12只，前复权 qfqday）
- 兜底：**新浪 `CN_MarketData.getKLineData`**（12/12 成功）
- 末位：东财 `push2his`（本网络常被拒，短超时）
- 经三方案子智能体对比评估后定稿：A 的回测口径 + B 的优化算法 + C 的工程落地。

**核心新增 `scripts/backtest.py`**（纯标准库，三子命令）：
- `daily`（本机定时任务 `0dcdafb4`，工作日 15:20）：`record` 从最新快照冻结精选 Top20（T=交易日历≤快照日的最近交易日，防未来函数、幂等）→ `verify` 用上证指数日K作交易日历定位 T+1（自动跨节假日），拉 T/T+1 前复权收盘算 `ret_pct`/相对上证 `excess_pct`/`is_success(ret>0)`/`mae_pct`，并做可执行性过滤（剔除T日封死涨停、停牌、ST）。明细落 `snapshots/backtest/records.jsonl`（已 gitignore）。
- `weekly`（本机定时任务 `b5ae0bc4`，每周五 15:35）：自然周分层归因（是否资讯催化/分型/来源/五维分数段）+ 因子 IC + 「因子IC加权 + 收缩式坐标上升 + 显著性门控」优化五维权重。最小样本≥4周且≥80只、单周单维|Δw|≤0.05、单维∈[0.05,0.40]、向默认 25/25/20/20/10 收缩；不达标或不显著则维持默认。周报 `reports/weekly_weight_report_YYYYWW.md`。
- **权重生效/回滚**：触发时写 `config/weight_params.json`（active=true），`score_and_brief.load_config()` 自动读取覆盖 `stock_5dim_weights` 与 `blend_alpha`；删文件或置 active=false 即回滚。周报与权重配置纳入 Git，回测明细不入库。

**验证**：`fetch_kline` 12/12 全真实日K；`backtest.py` 用真实历史交易日隔离测试——record 冻结 20 条、verify 真实日K回填 120 条（可执行 106，胜率 61.3%，均超额 +1.95%）、weekly 样本不足正确降级、扩充至≥4周后走完 IC 归因与显著性门控（宁可少调未触发）；测试后已恢复正式记录（T=2026-12-31 精选 20 条待 1/4 收盘 T+1 回填）。
