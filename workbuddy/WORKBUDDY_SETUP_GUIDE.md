# 方案 B 部署指南：本地 15:10 同花顺自动同步 + WorkBuddy 云端自动化与应用发布

> 提示：本文为首次配置指引，项目已迭代至 442 只自选股 / 6 页单屏终端 / 浏览器文件夹导入。最新完整进度与云电脑多端协作请见根目录 `PROJECT_HANDOFF.md`。

本目录（`C:\Users\mslyx\Documents\AI-files\Gemini\a-share-terminal`）已为你准备好全部本地脚本、442 只真实自选股基准数据、V3 定版前端以及 WorkBuddy 专属配置文件。

## 整体运行闭环

1. **每日 15:10（本地电脑 · WorkBuddy 本地定时任务）**
   - 自动运行 `python scripts/sync_ths_watchlist.py`，扫描你本机同花顺目录里的 `SelfStockInfo.json` / `StockBlock.ini` / `*.sel`（也可兼容通达信 `ZXG.blk`）。
   - 计算新增/剔除清单，更新 `data/watchlist.json` 和 `data/watchlist_sync_payload.json`，并由 WorkBuddy 写入云数据库 `watchlist` 表。
2. **每日 08:35（纯云端 · WorkBuddy 云端定时任务，电脑关机也能跑）**
   - 从云数据库 `watchlist` 表读取昨晚同步的自选股，联网抓取隔夜资讯与盘前催化，生成最新快照、热点聚合流、盘前精选池与 ≥30% 催化占比的早盘简报，写回云数据库并推送到手机端。
3. **随时打开（手机 / 电脑浏览器 · WorkBuddy 网站应用）**
   - 登录你自己的私有链接查看 V3 终端；如果某天收盘电脑没开，也随时可以在网页右上角用「截屏置换」上传一张同花顺截屏手动覆盖自选股。

---

## 首次配置 3 步走（约 5 分钟）

### 第 1 步：确认本机 Python 依赖与同花顺路径
1. 在本目录打开 PowerShell，安装基础依赖（如已安装可跳过）：
   ```powershell
   pip install -r requirements.txt
   ```
2. 测试一次同花顺自选股自动扫描：
   ```powershell
   python scripts/sync_ths_watchlist.py --dry-run
   ```
   - 如果自动扫到了你的同花顺文件，无需额外配置。
   - 如果提示未找到，把 `config/env_template.txt` 复制到项目根目录并重命名为 `.env`，在 `THS_WATCHLIST_PATH=` 后填入你的同花顺目录或自选文件路径（例如 `C:\同花顺软件\同花顺\mx_136588541`）再测一次即可。

### 第 2 步：在 WorkBuddy 创建并发布网站应用
- 打开 `workbuddy/01_web_app_prompt.md`，把里面的提示词发给 WorkBuddy（同时将本文件夹设为项目工作区）。
- 在 WorkBuddy 询问是否开启 **用户登录 / 云数据库 / 文件存储 / 大模型接入** 时全部点确认。
- 验证登录和 442 只初始自选股展示无误后，点击「分享 → 发布」获取你的专属访问链接。

### 第 3 步：在 WorkBuddy 创建两条定时任务
- **本地定时任务（工作日 15:10）**：按 `workbuddy/02_local_task_1510_prompt.md` 创建，负责读取本机同花顺目录并同步到云数据库。
- **云端定时任务（工作日 08:35）**：按 `workbuddy/03_cloud_task_0835_prompt.md` 创建，负责电脑关机时也能按时在云端出早报并推送到手机。

## 知识星球（“超人”博主）安全投递说明
- 为避免高频抓取导致账号风控，建议看到“超人”重要早评或晚评时，直接复制到 `data/zsxq_inbox/` 目录新建一个 `.txt` 文件（或直接在 WorkBuddy 聊天里转发让它写入当日 `hotspot_clusters`）。
