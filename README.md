# A股短线监控与决策终端（v5 · 全市场每日短线选股池底座）

以**全市场每日更新的短线选股池**为底座，按短线选股逻辑从 4600+ 只 A 股中筛选「市场热点 + 新资讯催化 + 近期强势」候选，融合「盘前简报」「短线炒股」两套体系的五维评分与资讯催化选股；**自选股不再限定选股范围**，仅作为观察池逐只做短线特征标注。

- **线上访问**：https://a-share-terminal-77569.app.workbuddy.host/?sharecode=IXUBZFULFM
- **云服务应用 ID**：`wbapp_wUVUEEAZ7gQ6K17bLxGaEz`
- **页面风格**：V3 深色终端，7 页导航（①决策主盘 ②每日短线池 ③资讯热点 ④资金北向 ⑤短线预警 ⑥个股详情 ⑦自选标注）；除每日短线池与自选标注两个全表页外均一屏内显示并通过跳转联动
- **登录**：微信 / WorkBuddy 扫码，登录一次原设备 30 天免重复验证
- **多端协作 / 完整进度**：见 [`PROJECT_HANDOFF.md`](PROJECT_HANDOFF.md)

## v5 底座逻辑

```
全市场 4600+ 行情（腾讯实时）
   ├─ 市场热点：强势题材/行业领涨 + 高换手 + 主力抢筹
   ├─ 新资讯催化：热点簇 relatedStocks（资讯/公告/政策催化）
   └─ 近期强势：涨停/连板/放量突破/5日20日跑赢/60日新高
        ↓ 叠加真实日K股性基因（可用则增强，否则近似基因降级）
   每日短线选股池（默认 120 只）→ 五维融合评分 → 盘前精选 Top20（综合评分降序） / 短线预警 / 概念研判
自选股（同花顺默认顺序前 100 只）→ 仅标注「入池 / 资讯催化 / 近期强势 / 市场热点 + 特征标签」
```

## 每日运行闭环

| 环节 | 位置 | 说明 |
|---|---|---|
| 全市场快照构建 | 本机/云电脑 `python scripts/build_snapshot.py` | 抓全市场行情 + 资讯，构建每日短线池、评分、标注自选，落盘快照 |
| 15:10 收盘同步 | 本机定时任务 `df4b727f` | 读本机同花顺 `SelfStockInfo.json` **默认顺序前 100 只**，自动补齐名称/概念/行情，更新云库 `watchlist`（观察/标注池，源头即收敛为 100 只） |
| 08:35 早盘简报 | 云端定时任务 `a9b6a54b` | 按「市场热点+新资讯催化+近期强势」提炼全市场短线候选，精简落库 3 表 + pool_meta_json/pool_json；纯云端逻辑、不绑定本机目录，电脑关机也能跑（客户端确认云端来源类型，见 `workbuddy/03_cloud_task_0835_prompt.md`） |
| 其余 3 条 | 本机定时任务 | 15:10 自选同步 / 15:20 回测 / 周五 15:35 权重优化均依赖本机同花顺文件与 Python 脚本，保留本地执行，需开机 |
| 15:20 收盘 T+1 回测 | 本机定时任务 `0dcdafb4` | `backtest.py daily`：冻结 T 日精选 Top20、拉取 T+1 收盘验证胜率/超额/可执行过滤，落盘 `snapshots/backtest/records.jsonl` |
| 周五 15:35 权重优化 | 本机定时任务 `b5ae0bc4` | `backtest.py weekly`：自然周分层归因+因子IC+收缩式坐标上升，输出周报与 `config/weight_params.json`（样本不足/不显著则不调整） |
| 网站应用 | 云端常驻 | OAuth 登录 + 云数据库 4 表（RLS 仅 authenticated）+ 浏览器「选同花顺文件夹上传」 |

## 回测与模型自优化（v5.2）

- **主口径**：T 日收盘买 → T+1 收盘卖，`ret>0` 为成功；辅以后相对上证指数超额，扣双边成本 0.15%。分母仅取可执行样本（剔除 T 日封死涨停买不进、停牌、ST），防未来函数（T 日评分只读冻结、绝不回写）。
- **周度优化**：因子 IC 归因 + 收缩式坐标上升 + 显著性门控；最小样本≥4 周且≥80 只、单周单维权重变动≤0.05、向默认 25/25/20/20/10 收缩。未达标或改善不显著时锚定默认权重，宁可少调不追噪声。
- **权重生效与回滚**：触发调整后写 `config/weight_params.json`，`score_and_brief.load_config()` 自动读取覆盖五维权重与融合系数；删除该文件或置 `active=false` 即一键回滚。
- **明细与周报**：`snapshots/backtest/records.jsonl`（运行时数据，已 gitignore）；`reports/weekly_weight_report_YYYYWW.md` 与 `config/weight_params.json` 纳入 Git 便于版本回溯。

## 目录结构

- `index.html`：站点根入口（**生成物**，由 `scripts/build_web_app.py` 从 `frontend/app.html` + `frontend/data/latest_snapshot.js` 重建；已加入 `.gitignore`）
- `scripts/daily_pool.py`：**v5 核心**，全市场每日短线选股池生成 + 自选股特征标注
- `scripts/score_and_brief.py`：融合评分引擎（选股域=短线池，五维评分 + 资讯催化 + K线基因 + 风险扣分 + 操作分型）
- `scripts/market_data.py`：腾讯全市场行情/行业/前复权日K/股性基因（带时间预算）；日K多源链路：腾讯 `newfqkline`（主）→ 新浪 `KLineData`（兜底）→ 东财（末位）
- `scripts/backtest.py`：**v5.2 回测与模型优化**，冻结每日精选Top20 → T+1收盘验证成功率/超额/可执行过滤 → 每周分层归因+因子IC+收缩式权重优化
- `scripts/build_snapshot.py`：每日快照总控；`scripts/build_web_app.py`：重建根入口
- `scripts/sync_ths_watchlist.py` / `sync_cloud_watchlist.py`：同花顺自选同步与云库参数化 UPSERT
- `frontend/app.html`：7 页单屏前端模板；`frontend/cloud-layer.js`：OAuth、30 天信任、云库读写、短线池底座适配与自选动态标注、文件夹导入
- `config/concept_taxonomy.yaml`：两级概念树与五维评分权重
- `workbuddy/`：`cloud_db_schema.json`、3 份定时任务提示词与部署指南
- `.env.example`：脱敏环境变量模板；真实 `.env` 含密钥已排除入库

## 快速开始

```bash
pip install -r requirements.txt
cp .env.example .env          # 按需填写；云电脑可留空 THS_WATCHLIST_PATH
python scripts/build_snapshot.py          # 全市场构建每日短线池与快照
python scripts/build_web_app.py           # 重建根 index.html
```
