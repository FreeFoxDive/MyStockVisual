# 行情数据与图表技术参考

[返回 README](../README.md) · [功能与操作](features.md) · [API 参考](api.md) · [模块索引](#模块索引)

- [K 线数据源配置](#k-线数据源配置)与[缓存策略](#缓存策略)介绍服务端从哪里取数、何时刷新。
- [指标计算](#指标计算)、[筹码分布](#筹码分布-cyq)与[自适应提示框](#自适应提示框)说明图表数值的含义。
- [行情实时更新与断线恢复](#行情实时更新与断线恢复)、[盘中监控取数](#盘中监控取数)与[限流](#限流)说明网页和监控如何共享行情。
- [传输与性能排查](#传输与性能排查)列出压缩配置、观测方法及测试样本。

## K 线数据源配置

[`kline_source.py`](../kline_source.py) 按类别选择数据源。单次请求遇到空数据、异常、超时或分钟数据过旧时，依次尝试下一源。修改 Visual 目录的 `.env` 后重启服务，启动日志会打印各类别生效的顺序。查看 `/api/kline` 响应的 `meta.source` 可确认实际数据源。

以下是默认值。Python 启动时会把行尾注释也当作配置值，注释请单独成行。

```dotenv
KLINE_SOURCE_MINUTE=alphafeed,akshare
KLINE_SOURCE_INTRADAY=alphafeed_intraday
KLINE_SOURCE_STOCK=mairui,alphafeed,akshare
KLINE_SOURCE_INDEX=mairui,alphafeed,akshare
KLINE_SOURCE_FUND=alphafeed,akshare
KLINE_SOURCE_HK=alphafeed,akshare
KLINE_SOURCE_US=alphafeed,akshare
```

| 数据源 | 分钟K | 股票/指数/基金 日周月K | 说明 |
|---|---|---|---|
| `mairui` | 5m/15m/30m/60m（`hszbl/fsjy`，仅未复权；1m/北交所不支持） | 股票等比前复权 `fr`；指数无复权；基金 `jj/lskx` 仅未复权 | 付费证书；分钟/基金在图表前复权链上会被跳过 |
| `alphafeed` | 全周期前复权（`minute` 类别） | 股票/ETF/指数 日周月K（指数 `000001.SH` 等已实测；hfq→`backward`） | 付费证书 `AF_API_KEY` |
| `alphafeed_intraday` | 分时（`intraday` 类别）：日内走势接口，只回当日 | — | 分时图主源（默认链只有它）；权限不可用时当日退回 `klines.batch` |
| `akshare` | ✓（东财源，1m 仅近 5 个交易日） | 免费前复权 `qfq` | 无需 key，作兜底；东财限流期可能持续失败 |

- 禁用股票回退可设置 `KLINE_SOURCE_STOCK=mairui`
- 麦蕊可加入分钟回退，例如 `KLINE_SOURCE_MINUTE=alphafeed,mairui,akshare`。麦蕊分钟数据仅支持 `adjust=none`，图表固定前复权时会跳过它。`_minute_fresh` 按交易时段检验末根 K 线，分时须匹配最近交易时段，多日分钟图可接受上一完整交易日。
- 基金日K口径：默认链 AlphaFeed/东财 volume 为「手」，与快照一致；麦蕊 `jj/lskx` 为「股」，仅在显式配置且未复权时可用
- ETF 溢价线用未复权收盘价对齐单位净值；股吧链接 ETF 带 `sh`/`sz` 前缀（如 `list,sh588200.html`）

### 分时与跨日分钟 K

- **分时图**（`intraday`）只取一个交易日。AlphaFeed 日内走势接口 `/v1/klines/intraday` 每分钟限 60 次，权限被拒后当日退回分钟 K 批量接口。`market._fetch_intraday_kline` 和监控补种通过 [`af_intraday.py`](../af_intraday.py) 共享权限状态。
- **分钟 K 线**（`minute`）使用跨日历史。1m、5m、15m、30m、60m 仍走批量接口，每分钟限 30 次，与日内走势分别计入各自额度。1m 视图需要 1200 根，约为 5 个交易日。

AlphaFeed 按功能和市场分别授权。[2026-09-18 的套餐实测](alphafeed-limits.md)中，A 股两个接口都可用，港股和美股两个接口均返回 403。若当前套餐仍缺少权限，默认链可能无法取得港美股分时数据。需要东财兜底时可设 `KLINE_SOURCE_INTRADAY=alphafeed_intraday,akshare`。`af_intraday.available(symbol)` 按市场记录权限拒绝，监控补种也按市场分批。

### 涨跌停价与估值

- **涨跌停价**优先取 AlphaFeed `instruments` 的 `ext.limit_up` / `ext.limit_down`。ETF 保留三位小数，缺值显示 `—`，不估算。仅个股缺值时回退麦蕊 `/hsstock/`，再缺失则按前收 ±10% 估算并置 `limit_estimated=true`。港股、美股与指数返回 `None`。
  - 侧栏和持仓监控遇到 `99999`、空值或缺字段时，5 分钟后可继续补取。侧栏对 AlphaFeed 和麦蕊分别计时，补充包缓存不会延长重试间隔。补取失败或并发请求迟到时，保留当前交易时段已确认的有效价格。
  - 侧栏的前收和两家数据源的限价缓存均不跨日，连续交易开始后首次查询会重新核对盘前资料。
  - 历史 bug（2026-09-15 修复）：曾用 `plain = not _is_etf(...) and not _is_index_symbol(...)` 把 ETF 整段挡在涨跌停查询之外，且 ±10% 回退在该门禁内部，导致 ETF 侧栏长期显示 `—`；该门禁现只保留给麦蕊专属的行业/PE/PB。

**麦蕊估值数据。** PE/PB 以逐股快照为主，旧快照优先保留，缺值由市盈率日榜 `dpe`（TTM）/市净率日榜 `sjl` 补齐，不再调用 ROE 榜单。估值按股盘中 30min 缓存，盘外沿用旧值、无缓存可首次补取；日榜仅补缺时触发，每榜共享锁与 12h 内存/磁盘缓存，来源日期随个股缓存落盘。`/api/stock-info` 返回 `pe_source`/`pb_source`、`pe_date`/`pb_date`，日榜值旁显示日期并提示 TTM 口径。

其余长缓存包括主力净流入 10min、股东 6h、解禁 12h、公告 30min、个股基础信息 24h、行业 7d。

基本信息整包 60s，核心首包不等待估值/行业补全；换股/换周期即时拉取，盘中另每 60s 刷新一次。量比盘中按已过交易分钟折算，非盘中按最近一个交易日全天 240 分钟口径。付费版额度见 stock_pick 主仓库根目录的 `MAIRUI_API.md`。

⚠️ **麦蕊股票日K当日 bar 盘中为滞后/部分成交快照**：如 601058.SH 2026-09-10，麦蕊 `low=14.30/vol=144462`，而实时快照与 AlphaFeed 为 `low=14.18/vol=264196`（当日无除权）。成交校验与日K图表当日 bar 均已改为以实时快照为准（`market.get_daily_bar` / `_maybe_append_today_bar`）；非交易日、停牌（volume=0）不覆盖。详见 [docs/known-issues.md](known-issues.md)

## 缓存策略

### K 线与快照

下表列出 [`market.py`](../market.py) 中的默认值。图表优先查[日 K 预热仓](#图表日-k-预热仓)，未命中时才使用常规磁盘缓存和数据源。K 线缓存中不保存随响应返回的 `quote`，服务端每次返回前附上快照。

| 数据 | 缓存和刷新规则 |
| --- | --- |
| A 股前复权或未复权日 K | 交易日跳过整图内存缓存。磁盘缓存盘中 300 秒、盘外 1800 秒，分别由 `KLINE_DISK_TTL_SEC`、`KLINE_DISK_TTL_OFF_SEC` 控制。 |
| A 股后复权日 K | 盘中以及收盘前写入的未完成日 K 最多缓存 60 秒。收盘后写入的完整日 K 才用长缓存。 |
| 港股和美股日 K | 按各自市场交易日取数，磁盘缓存 60 秒。 |
| 分钟 K | 盘中 60 秒，盘外 300 秒。A 股跨时段后重新取数。 |
| 周 K、月 K | 磁盘缓存 600 秒。交易日用日 K 实时聚合时跳过旧的整图缓存。 |
| 按代码采集的快照 | 从数据可用起算，实时缓存 1.25 秒。HTTP 与 SSE 共用批量采集、缓存及每分钟 48 次的预算。 |

磁盘缓存按**数据源链隔离**（key 含 `kline_source.chain_tag`）：改 `KLINE_SOURCE_*` 后旧源缓存自动失效，不会串源；改配置仍需重启生效（`.env` 仅启动时加载）。磁盘缓存启动时和此后每 6 小时清理一次。删除超过 24 小时的文件，总量超过 50 MB 时先淘汰最旧文件。

- 全量股票搜索列表: 24h TTL，内存 + 磁盘双层缓存；过期后 stale-while-revalidate（立即返回旧数据 + 后台刷新，不阻塞请求）
- 全市场质押数据: 24h 保鲜兜底 + 每日 15:30 定时刷新 (stale-while-revalidate，磁盘保留最近 7 个交易日)

### 图表日 K 预热仓

`.cache/daily_chart/` 是 Visual 自己的前复权仓库，与主仓库 `out_files/daily_qfq` 分开管理。交易日默认 16:05 后写入全部 A 股股票及 ETF，默认每只 1006 根，合计约 200 MB。沪深指数能拉到的一并写入，失败不影响股票。

**读取。** 日、周、月前复权图表优先读取内存映射（mmap），服务端用快照补上当日 bar。仓库落后于上一交易日，或日 K 受容量限制无法满足 `count` 时，回退到常规缓存和数据源。周、月 K 由日 K 重采样，日期取期内最后一个交易日，与 AlphaFeed 原生一致。即使约 200 周或 50 个月短于前端请求的 300 根，仍使用这些数据。因子库在启用 18:00 自动构建时优先读最后 150 根，避免再次全市场取数。

**全量构建。** 启动时预热 mmap。仓库过时且允许构建时立即拉起全量任务。停机或构建失败导致数据落后时，调度器在盘后或非交易日补跑。构建写入新目录，切换 `current.json` 前请求继续读旧映射。

- 交易日 09:05 至收盘（含竞价与午休）禁止自动全量落盘。
- 失败后 30 分钟内不自动重试，当天失败满 3 次停止自动重试。每天最多成功 2 次，失败不计入成功次数。
- 盘中补入当日 bar 后，服务端用快照昨收核对仓内上一根收盘价。偏离超过 `DAILY_CHART_DRIFT_EPS`（默认 0.15%）时只重拉该标的，写入当前版本的 `<gen>/patch/<symbol>.npz`。

**检查与重建。** `GET /api/daily-chart/status` 查看状态。管理员可用 `POST /api/daily-chart/rebuild` 触发重建。在 Visual 目录激活虚拟环境后，也可以手动运行以下命令。

```bash
python -u build_daily_chart_cache.py --status
python -u build_daily_chart_cache.py --full
```

`{"force":true}` 和命令行参数 `--force` 仅用于测试。可跳过盘中、未到构建时间或已是最新等检查，仍受每日成功 2 次的上限约束。

## 指标计算

- 常规图表指标由服务端 Python 计算。
- 主图 OHLC 与 MA/MACD/RSI/KDJ/ATR / 动力系统默认使用**前复权**（与东财默认观感一致）；成交校验 `get_daily_bar` 与监控 1m 仍用**未复权**真实价
- MA5/MA10/MA20 使用 **SMA** (简单移动平均，算术平均)，对标东方财富/同花顺/通达信标准
- MACD/KDJ/RSI/ATR/OBV 算法详见 [`indicators.py`](../indicators.py)，已逐项与东财 PC 端验证
- OBV(能量潮): 涨累加量、跌累减量、平不变，首根为 0；MAOBV = OBV 的 SMA(30)（东财/通达信默认）
- OBV 从**图表加载的首根 K 线**起算（累计量）：绝对数值随数据加载窗口变化，跨平台/跨加载根数不可直接比较（比较请看走势）。东财会随滚动懒加载历史而改变 OBV 起点，故其数值与我们的默认加载根数不同属正常
- 成交量均线: VOL MA5/MA10/MA20（东财/通达信默认）
- Elder 动力系统: EMA13 方向 + MACD 柱方向 → 蜡烛颜色（红=多/绿=空/蓝=中性）
- Elder ATR 通道: EMA13 ± 1×/2×/3× ATR，虚线叠加在 K线主图
- 日、周、月 K 的实时末根及其指标由后端产出。前端 `applyServerBars` 按 `date` 合并 `/api/kline/tail` 或 SSE 下发的末根，不从快照拼 bar。客户端自定义 MA/BOLL 和缠论分钟历史的重算见[传输与性能排查](#传输与性能排查)。
- 换手率/振幅由 AlphaFeed `ext`（小数）统一 ×100 为百分数；流通/总股本取 `instruments.ext`（24h 缓存）

## 筹码分布 (CYQ)

- 服务端 [`chips.py`](../chips.py) 移植东财官网 `CYQCalculator`：150 价格分桶 + 按日换手率衰减 + 三角分布（一字板特例）
- 数据源由 `CHIPS_SOURCE` 控制：
  - `af`（**默认**）：AlphaFeed 前复权日K + 当前流通股本回算换手率（`换手=成交量/流通股本`），近似、不依赖东财；
  - `em`：东财 `push2his` 日K（`fqt=1` 前复权，`f61` 真实换手率），精确；走 `http→https→备用主机` 回退重试；
  - `auto`：先东财，失败再 AlphaFeed。
- 前复权价与图表价格轴对齐；支持股票/ETF（日/周/月 K），指数返回 `chips=null`（无份额与换手率，筹码对其无意义）；盘中成功缓存 60s（失败 30s）
- ETF 的换手率分母用 AlphaFeed 的**份额**（`float_shares`）回算，与东财 `f61` 口径实测一致；份额随申赎变动，历史值为近似。源未返回换手率（全 0）时视为无数据（`_has_turnover` 守卫），`auto` 模式回退 AF

- **算法粒度始终为日线**（分辨率最高）；周/月 K 只是把回看窗口加长（`WINDOW_BY_PERIOD`：1d/1w/1M = 210/600/600 根日线，月线与周线同样封顶 600，避免 1500 根的纯 Python 双重循环打满 CPU），不换成周/月 bar 重算（周期 bar 会把区间成交摊在一根 H-L 上，反而失真）。因此同一只股在周/月 K 看到的筹码数值与日 K 不同属正常，摘要标题会标注「周窗口/月窗口」

### 成本与价格精度

- 价格字段由服务端按 `PRICE_DP=3` 输出（`min/max/avgCost/medianCost/pct90/pct70/桶价`）：低位 ETF（0.5 元级）的第 3 位小数有意义（如 `0.332`、`0.301~0.358`）；曾统一取整到 2 位，导致前端的 3 位小数格式实际显示不出来
- 汇总口径：同时返回并显示两种成本线——**均本**（`avgCost`，加权平均 `Σ价×筹码/Σ筹码`，语义更准、对齐东财 App）与**中位价**（`medianCost`，50% 分位中位成本，对齐东财网页版原生输出）；均本为黄色虚线、中位价为紫色点线，右侧数字标签与摘要中对应文本均与线同色，颜色随亮/暗主题切换；90%/70% 成本为分位区间（与口径无关）
- 汇总指标在桶内**线性插值**（不按整桶取价）：否则切换周期改变价格轴下界→分桶变粗，`profitRatio`/`pct90` 会摆动数个百分点，而筹码分布其实没变。插值后高换手标的（如 ETF）三周期数值基本一致，低换手标的仍能真实反映长历史成本

### 叠加渲染

- 前端 [`chips.js`](../static/js/chips.js) 右侧叠加横向直方图（基线在 K 线右缘、向右延伸），按末收价分获利(红)/套牢(绿)，随 dataZoom 与主图价格轴联动；摘要位于筹码条下方右侧窄带，`source=af` 时标注「近似」
- 摘要为**两列**（标签左对齐、数值右对齐成列；`summaryRows` 结构化返回，`paintLabels` 支持 `align`），**字号自适应 13→10px**（基准 13px，仅窄窗/矮带逐级减小以免超宽或超出画布），价格最多 3 位小数并去掉尾随 0（`4.690→4.69`、`3.4000→3.4`）；获利/均本/中位价数值分别用红/黄/紫与对应线同色。筹码带占右侧 17%（`rightPct`，overlay 83%~97%），给两列文本留出宽度（实测 1200px 图宽用 13px，1050px 降到 11px，均不溢出）
- 筹码 y 轴 = 主图可见价格范围（通道开启时并入可见 `EMA13±3ATR` 带），保证与主图价格轴对齐不错位
- 渲染时把 150 桶按**当前可见价格区间线性插值重采样**到「约 1.5px/根」（`TARGET_PX`），缩放/拉伸窗口时保持细密，不会因主图变高而变粗

## 自适应提示框

- 打开提示框的 ATR 开关，日、周、月、分钟 K 线及分时主图均显示所指那根柱的 `ATR(14)` 和 `ATR(20)`。周期按当前图表计算，数据不足显示 `—`，ATR 副图仍为 14 期。手机端在完整字段之间换行。
- 用 ECharts 底层 zrender canvas 的 `mousemove` 事件追踪鼠标像素坐标
- 与各 grid 像素位置比对，判断鼠标在哪个面板 → 显示对应数据
- 分时同一条口径：0=K线、1=成交量（可关）、其后依次是指标面板（关掉成交量时下标整体前移）；各面板文案与日K 对应分支一致，成交量面板报「成交量 + VOL MA5/MA10/MA20 + 成交额」（`/api/intraday` 的 bar 随带 `amount`/`vol_ma*`），K 线面板多报一行「均价」（`avg_price`，口径见[分时均价线](features.md#分时均价线)）

## 配置持久化

- 面板设置（面板开关/指标参数/提示框/复权/折叠状态）：服务端跟账号存（`users.panel_config`，`/api/me/panel-config`），默认开启、跨设备恢复；`localStorage` key `visual_chart_config` 为本地镜像与离线兜底
- 主题：本地共享键 `visual-theme`（`/js/theme.js`），亮/暗跨页同步，不做账号同步
- 搜索历史：服务端跟账号存（`users.search_history`），前端可与本地合并同步；单条删除走 `DELETE /api/me/search-history?symbol=` （PUT 有意拒绝空列表以防误抹账号历史，故删除最后一条必须走 DELETE）

## 行情实时更新与断线恢复

前端行情状态由 Vue 3 + Pinia 的 [`static/js/market-store.js`](../static/js/market-store.js) 统一接收；首次请求、SSE 和轮询都必须经该 Store 验收后才更新页面。第三方运行时自托管在 `static/vendor/`，不依赖外部 CDN。

主图、监控中心、交易记录和选股结果的现价共用 [`live-market.js`](../static/js/live-market.js)；价格最多三位小数，去掉末尾零，计算不舍入。选股结果的筛选指标保留扫描时口径。

主图一条 SSE 承载快照、可选 `depth` 五档及 `bars` 日/周/月 K 指标事件。收到有效新值后更新 DOM/下一动画帧绘图；分钟 K 与分时历史仍使用各自的数据源刷新周期，不由快照合成。

恢复判定按标的及数据类型分别进行：建立连接不算恢复，只有有效数据才能暂停该类型的轮询；连接错误立即回退，15 秒无有效进展则重连。空帧、错误响应和失效快照不会清空已有数据。交易所时间戳、服务端采集版本、连接代次和请求期间的 SSE 更新序号共同防止倒退；旧连接、旧标的请求、恢复前 HTTP 响应均不能覆盖有效推送。切回标签页或从浏览器页面缓存恢复时重新订阅。

集合竞价、午休与收盘等时段变化由 SSE 推送。连接正常或标签页隐藏期间不额外探测时段。断连时的兜底心跳间隔不超过 10 分钟。

- SSE 建连失败从 5 秒开始，每次等待时间翻倍，最长 120 秒。
- HTTP 轮询失败从 2.5 秒开始退避，最长 30 秒。恢复成功后重置等待时间。
- 选股进度徽章在扫描中每 10 秒更新一次，平时每 60 秒更新一次。

### 全市场快照

- Visual 默认用 `QUOTE_SNAPSHOT_MODE=universe` 分开请求 `CN_Stock`、`CN_ETF`。`QUOTE_SNAPSHOT_INTERVAL_SEC=3` 是每轮启动间隔，两次池请求均计入 54 次/分钟预算。`QUOTE_SNAPSHOT_TIMEOUT_SEC` 默认 5 秒。需要回退时将 `QUOTE_SNAPSHOT_MODE` 改为 `legacy` 后重启。
- 午休缺少当日上午快照时分池补取。收盘后按池记录成功轮次并对失败的池退避重试，快照存于 `.cache/quote_close.json.gz`。日 K 仓发布当日数据后，逐标的核对行情时间、收盘及前收价格。缺少终值依据时显示“收盘待确认”及实际行情时间，页面每分钟查一次本地快照缓存直到确认。周末、假期和重启使用最近归档。成交校验和五档沿用各自原有链路。

## 限流

Waitress 使用多个线程并行处理行情与交易 API。服务端缓存和相同请求的合并可以减少上游调用。

[`af_limits.py`](../af_limits.py) 定义 AlphaFeed Pro 套餐限额。按标的快照每分钟 120 次，日 K 批量每分钟 60 次，分钟 K 批量和盘口批量各每分钟 30 次。批量请求每次最多 100 个标的。

| 网页请求 | 预算与回退 |
| --- | --- |
| 按标的快照 | 每分钟 48 次，两次调用起点至少间隔 1.25 秒。 |
| 五档盘口 `/api/depth` | 所有周期使用独立令牌桶。`AF_DEPTH_RATE_PER_MIN` 默认为 30，按 4/5 折算为每分钟 24 次。从请求起点计时缓存 2.5 秒。优先用 SSE 推送，断线后轮询。 |
| 麦蕊快照 | AlphaFeed 未配置或故障时启用。`MR_QUOTE_RATE_PER_MIN` 默认每分钟 20 次，用完后本轮沿用缓存。 |

2026-09-14 的五档探测前 30 次成功，第 31 次返回 `RateLimitError`。同一主机上共用 `.cache` 的进程通过 SQLite 合计连续 60 秒内的调用次数。使用同一账户且缓存目录独立的部署需另行协调[额度分配](alphafeed-limits.md#visual-各路径的额度分配)。

## 盘中监控取数

[持仓监控规则](trades.md) · [交易日历](deployment.md#交易日历) · [额度分配](alphafeed-limits.md#visual-各路径的额度分配)

服务端监控与网页共用 A 股和 ETF 两个快照池，默认每 3 秒一轮。各池发布时通知监控线程，关闭网页后仍可触发预警。监控中心每 15 秒更新总览和持仓订阅，盘中现价由 `LiveMarket` 接收推送和按需回退，午休和盘后仍可取最后一份快照。

普通持仓的加速判断沿用 20 秒采样间隔，监控持仓标的超过 100 只时为 30 秒。池外标的、快照缺失或过期时，监控按这个节奏用 `quotes.get(symbols=...)` 补查，仍限每分钟 6 次。关闭全池采集后沿用按代码查询。吊灯的正式收盘核对仍使用未复权日 K。

普通持仓接近涨跌停、接近止损或已击穿止损时，监控另取五档盘口。它按市场调用 `depth.batch`，同市场每批最多 100 只，所有批次合计 27 次/分钟。只有上游明确拒绝某市场的批量套餐权限，监控才在当天对该市场改用 `depth.get`，逐只调用合计上限为 30 次/分钟。次日重新尝试批量。普通用户可在监控页切换「参与持仓监控」，管理员也可在 `/admin.html` 为其设置。

批量盘口、逐只盘口和监控按代码补查分别处理 429 退避。补查限流时，全池有效快照和已收到的报价照常用于监控。逐只盘口额度重新可用时，监控从上轮待查标的接续。

普通持仓的涨停封板提醒要求现价等于官方涨停价、卖一量为零且买一有量。盘口提供买方报价列时，买一价格也须有效且等于涨停价。盘口须与快照属于同一交易日的交易时段，时间差最多 30 秒。五档完整时，常规加速下跌按卖买量比确认。盘口过期或档位缺失时，监控按价格速度、量比与预计触达止损的时间判断。

## 校准、探测与测试

在 Visual 目录中激活虚拟环境。`probe_feed.py` 会访问真实行情服务并消耗额度。`monitor.py --replay` 优先读取本地样本，缺失且配置了密钥时可能从 AlphaFeed 补取并保存。只运行单元测试时，用下面的第三条命令。

```bash
python -u probe_feed.py
python -u monitor.py --replay 603698.SH:2026-08-19 603118.SH:2026-08-13
python -m unittest discover -s test
```

`discover` 会跑前端逻辑的 **Node 镜像测试**（`test_daily_tail_js.py`、`test_chart_patch_js.py`、`test_quote_poll_js.py`、`test_gaps_js.py`、`test_chips_js.py`、`test_patterns_js.py`、`test_drawings_js.py`），需本机安装 **Node.js**；无 Node 时这些用例 skip，其余 Python mock 测试仍可通过。

仅在需要实际发送一条钉钉测试消息时，在 Windows 命令提示符中运行以下命令。

```bat
set DINGTALK_LIVE=1
python -u test/test_monitor.py TestDingTalk.test_live_robot_reachable
set DINGTALK_LIVE=
```

## 传输与性能排查

### 首页和历史分页

- 首页日 K 按 1006 根计算，首次返回最近 300 根，并附最多 249 个先前收盘价供客户端自定义 MA/BOLL 计算。向左浏览、双击全览或打开历史画线时，按日期补足历史。紧凑图表数据缩短可往返 `float32` 的价格尾数，指标在传输时保留 6 位小数。接近零点或均线、MACD 交叉的值保留识别信号所需的精度。
- 分时首次返回完整交易日，之后按版本传新增或修订的分钟。分时刷新复用交易标记和已经收到的五档。交易页保存后，列表与统计更新完成才重新订阅依赖的报价。

缠论线补齐分钟历史时，`/api/kline` 使用 `format=rows&history=remote&raw=1` 和 `before` 游标，只传原始量价、预热及接缝等数据。每页最多补 4750 根，另留 249 根预热和 1 根接缝。浏览器合并已核对的分页后统一重算指标。排查慢加载时，用 `performance.getEntriesByName('visual:chan-history').at(-1)?.detail` 查看最近一批的成功页数、增加根数、取页及校验耗时、指标重算和主图同步重绘耗时（毫秒）。结合各页 `Server-Timing` 的 `fetch`、`coalesced_wait`、`serialize`、`json` 区分行情源、等待同一在途请求及服务端处理开销。

### HTTP 与 SSE 压缩

Docker Compose 和直连 Waitress 默认使用 `VISUAL_HTTP_COMPRESSION=app`。行情和 `/api/screener/status` 的 JSON 响应达到 1 KiB 后按 `Accept-Encoding` 协商，权重相同时优先使用 `zstd` level 1，兼容端使用 `gzip` level 3。Cloudflare 负责公网 CSS、JS 压缩，也可协商发给浏览器的 JSON 编码。用 Network 面板的 transferred 大小与 `Content-Encoding` 核对传输效果。Python 3.14 使用标准库，旧版 Python 按 `requirements.txt` 安装 `zstandard`。已有容器需要重建镜像以安装依赖。

宿主机 Nginx 接管普通 JSON 压缩时，可引用 [`api-compression.conf`](../deploy/nginx/api-compression.conf) 和 [`sse-streaming.conf`](../deploy/nginx/sse-streaming.conf)。前者用于普通 API，后者用于 `/api/stream/quotes`。沿用站点的 upstream 与[代理请求头配置](security.md#反向代理与会话)，执行 `nginx -t` 后再重载。确认 Nginx 自身能压缩 JSON 后，在 Compose 使用的 `.env` 里设置 `VISUAL_HTTP_COMPRESSION=proxy`，重建容器并核对回源和公网响应。

SSE 常规订阅使用流式 `gzip` level 3。达到 20 个标的、客户端明确支持 `zstd` 且权重允许时使用 `zstd` level 3。Apple WebKit 使用 gzip 兼容路径。每帧立即刷新压缩器，响应保持 `X-Accel-Buffering: no`。盘中日志里的 `sse_wire_gzip_bytes` 和 `sse_wire_zstd_bytes` 可用于观察实际压缩体积。

### 测量方法

验证时使用同一账户、标的及代理压缩配置。浏览器 Network 面板核对冷启动、热启动、切股、换分时、补历史与连续停留 5 分钟的请求次数、传输大小及 `Server-Timing`。首页第一张图可用 `performance.getEntriesByName('visual:first-chart')[0]?.startTime` 查看浏览器时间。

在服务器启用 `VISUAL_API_PERF_LOG=1` 输出 JSON 大小与服务端耗时，启用 `KLINE_PERF_LOG=1` 输出快照下载、整轮 P95、候选标的时间戳、容器内存与 SSE 各事件类型的累计增量。连续竞价时段查看日志后确认 3 秒配置。可用下面的命令查看相关记录。

```bash
docker logs --since 10m stock-visual 2>&1 | grep -E 'quote_pool_round|quote_pool pool|api_perf'
```

### 本地测试样本

- 本机已登录浏览器使用同一批日 K 和模拟盘中行情，日 K 实际传输约 331 kB → 92 kB，首屏 300 根可补齐至 1006 根。300 笔样本交易的图表请求约 5.4 kB → 2.6 kB。冷启动首图单次约 714 ms → 384 ms，热启动单次约 191 ms → 253 ms。
- 分时首次传输约 40.6 kB → 34.2 kB。随后 5 分钟内，稳定行情的分时请求累计约 202.9 kB → 2.6 kB，完整交易列表重复下载由 5 次降至 0 次。
- 独立 300 秒 SSE 回放中，单标的报价由 240 帧降至 100 帧，报价、五档、指标及保活合计约 141 kB → 116 kB。服务内用模拟的 7227 只标的测得标准化和发布 P95 约 201 ms。线上传输和容器性能以部署后的盘中测量为准。

## 模块索引

以下路径以 Visual 目录为根，列出主要模块及部分测试文件。请求和响应字段见 [API 参考](api.md)。

```text
visual/
├── server.py          # 入口: Flask create_app + Waitress
├── app.py             # Flask 工厂 / 静态页鉴权 / 后台任务启动
├── api/               # 所有 /api/* 路由 (Blueprint 包)
│   ├── __init__.py    # api_bp 蓝图 + 子模块 import 注册
│   ├── common.py      # 共用: JSON 响应 / 登录态助手
│   ├── auth.py        # /api/auth/*
│   ├── market.py      # /api/ping|search|quote|quotes|depth|pledge|quota
│   ├── kline.py       # /api/kline|kline/tail|chips|intraday
│   ├── trades.py      # /api/trades*|fees|trade-reasons|repo-maturity
│   ├── models.py      # /api/models*
│   ├── admin.py       # /api/admin/users* 用户管理
│   ├── screener.py    # /api/screener/* 条件选股任务与 /api/admin/screener/runs 队列视图
│   ├── factors.py     # /api/factors/status|rebuild|mode (因子库状态、重建、手动/自动)
│   ├── me.py          # /api/me/search-history (GET/PUT/DELETE)、/api/me/panel-config、/api/monitor/status
│   ├── monitor.py     # 监控总览与参与开关
│   ├── alerts.py      # 价格预警与画线监控
│   ├── daily_chart.py # 日 K 预热仓状态与重建
│   ├── stream.py      # 行情 SSE
│   ├── weekly.py      # 周频账户
│   ├── reviews.py     # 复盘
│   ├── review_history.py # 历史行情
│   ├── chan.py        # 缠论折线与配置
│   ├── macd.py        # MACD 椭圆
│   └── drawings.py    # /api/drawings 画线同步 (用户+代码+周期)
├── security.py        # CSP / 限流 / 登录锁定 / 会话 Cookie / CSRF
├── market.py          # 行情代理、缓存、质押等数据层
├── kline_source.py    # K线数据源注册/回退路由 (KLINE_SOURCE_* 配置)
├── daily_chart_store.py       # 日 K 仓读取与重采样
├── build_daily_chart_cache.py # 日 K 仓构建与调度
├── quote_snapshots.py # 股票与 ETF 快照池
├── logger.py          # 日志配置 + 密钥脱敏
├── indicators.py      # 指标计算
├── chips.py           # 东财筹码分布 (CYQ 算法移植 + 取数/缓存)
├── trades.py          # 交易记录后端 (DB / 鉴权 / CRUD / 统计 / 选股任务表)
├── monitor.py         # 持仓监控循环 (快照序列 + 告警 + 风控价缺失提醒 + 钉钉)
├── factors.py         # 每日因子库 (默认手动; 可切交易日 18:00 自动; 调度/存储/外部快照)
├── screener_metrics.py # 选股条件注册表 (指标目录 + 判定, 前后端共用)
├── af_limits.py       # AlphaFeed Pro 限额表与取数预算折算
├── feed.py            # AlphaFeed REST 行情接入 (令牌桶)
├── dingtalk.py        # 钉钉薄包装 (myappnotify)
├── scripts/
│   ├── host_memwatch.sh          # 宿主机内存和容器事件监控
│   └── host_memwatch_dingtalk.py # 独立的钉钉签名与发送
├── notify.py          # 有序非阻塞业务通知队列 (单线程 FIFO + 进度去重)
├── monitor_format.py  # 监控通知的行情精度与 Markdown 文本处理
├── error_notify.py    # 脱敏错误告警 (按 source 聚合 + 预算)
├── market_hours.py    # A 股交易日历与时段
├── cn_calendar.py     # A 股交易日校验
├── probe_feed.py      # 探测快照刷新频率 / 接口权限
├── smoke_server.py    # 冒烟测试工具 (临时 DB + 8899 端口完整服务)
├── test/
│   ├── test_trades.py
│   ├── test_monitor.py
│   ├── test_pledge.py
│   ├── test_kline_source.py
│   ├── test_logger_redact.py
│   ├── test_flask_auth.py
│   └── fixtures/
├── static/
│   ├── css/theme.css  # 共享亮暗主题变量
│   ├── js/theme.js    # 主题读写 (visual-theme)
│   ├── js/api.js      # fetch + CSRF 头
│   ├── js/gaps.js     # 缺口扫描
│   ├── js/chips.js    # 筹码分布叠加渲染
│   ├── js/live-market.js  # 实时行情传输 (SSE + HTTP 回退, 失败指数退避)
│   ├── js/market-clock.js # 市场时段时钟 (相位/唤醒/心跳/恢复, 四页共用)
│   ├── js/market-store.js # Pinia 行情状态 (唯一验收入口)
│   ├── js/drawings.js # 画线模式纯逻辑 (坐标/命中/磁吸/ZigZag/评分/回归)
│   ├── index.html
│   ├── monitor.html   # 监控中心
│   ├── screener.html  # 条件选股
│   ├── review.html    # 复盘
│   ├── analysis.html  # 量化分析
│   ├── trades.html
│   ├── weekly.html    # 周频策略账户、仓位、现金及实盘统计
│   ├── admin.html
│   ├── quant.html     # 量化管理 (模型管理 + 信号忽视记录, 仅管理员)
│   └── login.html
├── Dockerfile
├── docker-compose.yml
├── requirements.txt   # Python 依赖
├── run.sh             # Linux / macOS 启动脚本
├── docs/              # 功能指南、技术参考、部署与专题文档
└── README.md          # 项目简介、部署命令与目录概览
```
