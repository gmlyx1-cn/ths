# WorkBuddy 步骤 2：配置「本地定时任务（每个交易日 15:10）」读取同花顺目录并同步云数据库

在 WorkBuddy 电脑客户端左侧导航栏点击 **「定时任务」→「新建」**，选择 **本地定时任务**：
- **任务名称**：`A股收盘同花顺自选同步`
- **工作空间**：选择 `C:\Users\mslyx\Documents\AI-files\Gemini\a-share-terminal`
- **执行权限**：允许读写该工作目录（以及你的同花顺安装目录）
- **重复频率**：每周一、二、三、四、五，时间 **15:10**
- **消息推送**：可开启「推送到企业微信」（需提前用 WebSocket 长连接绑定企业微信机器人）

### 提示词（直接复制粘贴）：

```text
请执行每日 15:10 A股收盘自选股同步任务（严格在当前工作区 C:\Users\mslyx\Documents\AI-files\Gemini\a-share-terminal 中执行）：

1. 在终端运行：
   python scripts/sync_ths_watchlist.py
   （如果脚本提示未自动找到同花顺文件，请先检查 .env 中的 THS_WATCHLIST_PATH 配置，或保留现有 data/watchlist.json 并提醒我补填路径。）

2. 读取生成的 data/watchlist_sync_payload.json：
   - 如果 status 为 "ok"，请把 stocks 数组全量覆盖同步到我已发布的「A股短线决策终端」网站应用的云数据库 `watchlist` 表中。
   - 同时在本地运行 `python scripts/build_snapshot.py` 刷新一份本地盘后备份快照（若接口限流则降级用 `--demo`）。

3. 输出一份简短的同步回执：
   - 同花顺源文件位置与同步时间
   - 当前自选股总数
   - 今日新增的股票代码/名称列表、今日剔除的股票代码列表
   - 云数据库 `watchlist` 表是否已同步成功
```
