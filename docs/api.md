# Visual API 参考

[返回 README](../README.md) · [安全与会话](security.md) · [技术细节](technical.md)

以下示例使用相对路径，本地部署的默认地址是 <http://localhost:8888>。查询参数中的 `symbol=600519.SH` 是标的代码示例。路径中的 `{id}` 需替换成实际记录编号。

## 页面与会话

除公开接口外，浏览器访问 API 需要登录。写入请求按[会话与 CSRF 规则](security.md#会话与-csrf)提交令牌。管理接口还会检查管理员身份。

| 端点 | 说明 |
|------|------|
| `GET /` | 打开行情首页 `index.html`，未登录时转到登录页 |
| `POST /api/auth/login` | 提交 `{username,password}`，成功后通过 `Set-Cookie` 下发 `session` 和 `csrf_token` |
| `POST /api/auth/logout` | 删除当前会话并清除会话 Cookie |
| `GET /api/auth/me` | 当前用户，返回 `{username,is_admin,monitor_enabled}`（未登录 401） |
| `GET/PUT /api/me/panel-config` | 读取或保存当前用户的图表配置 |
| `GET/PUT /api/me/search-history` | 读取或同步搜索历史，写入时不接受空列表 |
| `DELETE /api/me/search-history?symbol=600519.SH` | 删除单条历史，最后一条也通过此接口删除 |

## 行情与图表

| 端点 | 说明 |
|------|------|
| `GET /api/search?q=茅台` | 按代码或名称模糊搜索，最多 50 条，股票（含港美股）、ETF、指数依次排序。标的列表使用内存和磁盘两级缓存，24 小时刷新 |
| `GET /api/quote?symbol=600519.SH` | 实时快照，含交易日标记 `is_trading_day`。换手率由 AlphaFeed 的小数转为百分数 |
| `GET /api/quotes?symbols=600519.SH,000001.SZ` | 批量快照，结果以代码为键。`cache_only=1` 仅读缓存 |
| `GET /api/stream/quotes?symbols=600519.SH` | 订阅 SSE 快照。可加 `depth=1` 请求五档，`tail=1d`、`1w` 或 `1M` 订阅对应周期的指标 |
| `GET /api/kline?symbol=600519.SH&period=1d&count=1006` | K 线、预计算指标（含 OBV、MAOBV、量均线）及流通股本元数据。日 K 默认计算 1006 根，含约三年可见行情及 250 根 RSI 预热数据 |
| `GET /api/kline/tail?symbol=600519.SH&period=1d&count=1006&n=2` | 返回最后 `n` 根日、周或月 K 及指标，用于[增量刷新](#k-线增量刷新) |
| `GET /api/intraday?symbol=600519.SH` | 分时走势 |
| `GET /api/chips?symbol=600519.SH&period=1w` | 股票、ETF 筹码直方图与汇总，含 `source` 和 `period`。`1d`、`1w`、`1M` 分别回看 210、600、600 根日线，指数返回 `chips=null`。`CHIPS_SOURCE=af` 默认使用 AlphaFeed 近似源，`em` 使用东财精确源 |
| `GET /api/depth?symbol=600519.SH` | 各周期的[五档盘口](#五档盘口)。优先使用 AlphaFeed，空数据或限流时回退到麦蕊 `stock_real_five`。网页五档使用每分钟 24 次的独立滚动预算 |
| `GET /api/stock-info?symbol=600519.SH` | 侧栏基本信息（行业/总手/成交额/换手/量比/涨停跌停/N日涨幅/PE/PB/交易状态；AlphaFeed + 麦蕊 + 日K，整包 60s 缓存，港/美股降级为 None） |

### K 线增量刷新

`/api/kline/tail` 与 `/api/kline` 共用指标计算逻辑。两次请求的 `count` 应保持一致，避免 OBV 等依赖完整序列的指标发生偏移。`n` 默认 1，取值范围为 1–10。

- 服务端缓存最后 10 根，不同的 `n` 和多个连接可复用计算结果。盘中还未取得当天 K 线时不写入这份缓存。
- `KLINE_TAIL_TTL` 默认 2 秒，应短于 SSE 指标间隔 `INDICATOR_SSE_INTERVAL`（默认 5 秒，可调至 15 秒观察 CPU 占用）。
- 前端根据 `meta.today_quote_timestamp` 和 `meta.today_quote_revision` 校正末根 K 线与指标。当天快照只能更新后端已生成的 K 线，不新增 K 线。若快照更新，只合入增量响应的指标，保留现有开高低收和成交量。

### 五档盘口

上游以 `0.0` 表示缺档时，后端把该档的价量同时置为 `null`，页面显示「—」。全部档位为零时按无数据处理。

盘后和周末使用 `.cache/depth_day.json` 回放。仅保存较新的完整盘口，盘前和集合竞价（09:15–09:30、14:57–15:00）不留档。买一等于卖一或仅有单档的异常盘口会被拒绝，并记录警告和 `perf` 计数。

盘后或周末读到收盘前抓取的旧快照或异常盘口时，系统消耗一个取数令牌请求收盘盘口，随后各视图直接复用。原有实测中，上游此时返回当天最后一份连续竞价盘口。详见[已知问题第 9 节](known-issues.md#9-收盘集合竞价的塌陷盘口被当成当天最后一份五档缓存下来)。

## 市场时段与健康检查

`GET /api/health` 和 `GET /api/ping` 公开可读。前者提供健康状态，管理员登录后可查看诊断信息。后者提供市场状态，供冷启动、兜底心跳和标签页回到前台时使用。盘中状态变化通过 SSE 的 `event: market` 推送，详见[行情实时更新与断线恢复](technical.md#行情实时更新与断线恢复)。

| `/api/ping` 字段 | 含义 |
| --- | --- |
| `is_trading_day`、`in_session`、`is_auction` | 是否为交易日、是否处于交易时段（含收盘集合竞价）、是否处于开盘集合竞价。详见[交易时段](features.md#交易时段与断线恢复) |
| `session_phase` | `non_trading`、`pre`、`auction`、`trading`、`break`、`closed` 或 `unavailable` |
| `quote_live`、`stream_allowed` | 是否应取行情（含竞价）、是否允许建立 SSE 连接 |
| `next_open_at`、`next_live_at`、`next_stream_at` | 下次开盘、开始取数、允许建流的时刻 |
| `next_open_in_sec`、`next_live_in_sec`、`next_stream_in_sec` | 对应的剩余秒数。前端用这些相对时间唤醒，避免本机时钟偏差 |
| `calendar_source` | 交易日历来源，取值为 `sse`、`local` 或 `unavailable` |
| `calendar_paused`、`calendar_range`、`calendar_warnings` | 日历暂停状态、日期覆盖范围、警告信息 |
| `server_ms`、`time` | 服务端时间戳和时间 |

## A 股市场数据

以下接口的 `symbol=` 后填写标的代码。

| 端点 | 说明 |
|------|------|
| `GET /api/cn/fund-flow?symbol=` | 个股资金流向（东财，15min 缓存） |
| `GET /api/cn/lhb?symbol=` | 龙虎榜（近 7 日，30min 缓存） |
| `GET /api/cn/dividends?symbol=` | 分红送配（1h 缓存） |
| `GET /api/cn/announcements?symbol=` | 公告（巨潮/akshare，近 90 天，30min 缓存） |
| `GET /api/cn/exchange-announcement?symbol=` | 交易所公告（麦蕊 `/hsstock/announcement`，源升序→按日期倒序展示，30min 缓存） |
| `GET /api/cn/zljlr?symbol=` | 当前股票主力净流入（单票键值视图：主力净额/率、主力流入/流出、净额/率、量价换手、全市场排名；麦蕊 `/higg/zljlr` 全市场快照，10min 缓存） |
| `GET /api/cn/holder-change?symbol=` | 股东户数变化趋势（麦蕊 `/hscp/gdbh`，6h 缓存；`截止日期`在出口归一成 ISO，认不出的给 `null`；按截止日期倒序，前端取近三年作图、表格列全部记录） |
| `GET /api/cn/top-holders?symbol=` | 十大股东（最新报告期展平，麦蕊 `/hscp/sdgd`，6h 缓存） |
| `GET /api/cn/float-holders?symbol=` | 十大流通股东（麦蕊 `/hscp/ltgd`，6h 缓存） |
| `GET /api/cn/unlock?symbol=` | 解禁限售（麦蕊 `/hscp/jjxs`，12h 缓存；附 解禁市值(亿)、解禁均价(元)=市值÷数量、占流通股% = 解禁数量÷流通股本） |

## 画线与监控

画线按用户、代码和周期隔离。操作示例见[画线模式](drawing-mode.md)和[监控中心](features.md#监控中心)。

| 端点 | 说明 |
|------|------|
| `GET /api/drawings?symbol=&period=` | 当前用户的图表画线（用户+代码+周期隔离） |
| `PUT /api/drawings` | 整体保存画线 `{symbol,period,drawings}`（登录+CSRF，≤500条） |
| `DELETE /api/drawings?symbol=&period=` | 清空该代码/周期的画线（登录+CSRF） |
| `GET /api/trendline-monitors` | 当前用户的趋势线监控列表（配置存于画线 `monitor` 字段，只读展示） |
| `PUT /api/trendline-monitors/{drawing_id}` | `{enabled}` 启停该画线的趋势线监控（只改 `monitor.enabled`，画线本身保留） |
| `GET /api/monitor/overview` | 监控页主数据：持仓风控 + 趋势线监控 + 条件预警 + 最近告警（均限当前用户，`?all=1` 管理员可放宽持仓范围） |
| `GET/POST /api/alerts`、`PUT/DELETE /api/alerts/{id}` | 条件价格预警 CRUD（`rule` 为 1-3 条 `{metric,op,value}`，AND 组合） |
| `GET /api/monitor/status` | 监控线程状态 + 当前用户最近告警 |
| `POST /api/monitor/enabled` | 普通用户以 `{enabled}` 切换自己是否参与持仓监控，管理员恒开 |

## 用户管理

| 端点 | 说明 |
|------|------|
| `GET /api/admin/users` | 用户列表（仅管理员） |
| `POST /api/admin/users` | 添加用户 `{username,password}`（仅管理员） |
| `DELETE /api/admin/users/{id}` | 删除用户（仅管理员） |
| `POST /api/admin/users/{id}/reset-password` | 重置密码 `{password}`（仅管理员） |
| `POST /api/admin/users/{id}/monitor` | `{enabled}` 设置该用户是否参与持仓监控（仅管理员） |

## 条件选股与因子库

参阅[条件选股](screener.md)和[因子库](factors.md)了解筛选条件、构建策略和任务状态。

| 端点 | 说明 |
|------|------|
| `GET /api/admin/screener/runs` | 选股队列 + 最近完成（全用户，仅管理员；`limit` 默认 20） |
| `GET /api/factors/status` | 因子库状态：当前构建 + 最近 5 个交易日 + 最新快照日 + `auto_mode` / `outdated` / `expected_day` |
| `POST /api/factors/rebuild` | 手动构建因子库 `{force, day}`（仅管理员，子进程执行，进度看 status） |
| `POST /api/factors/mode` | `{auto: bool}` 切换自动/手动构建（仅管理员；缺省手动） |
| `GET /api/screener/metrics` | 指标目录（四组 + 每种类型的取值方式；文本类带可选值） |
| `POST /api/screener/run` | 提交选股任务 `{conditions,mode,price_mode}`；同一快照版本、同条件命中缓存时直接返回 `from_cache`；本人已有排队/运行中返回 409 |
| `GET /api/screener/status` | 本人当前任务（`active`）+ 最近 3 次历史（`recent`）+ 当前展示的 `current`（默认**不含** `results`，用 `?full=1` 或 `/runs/{id}` 取详情）+ 因子库版本 |
| `GET /api/screener/runs/{id}` | 本人或管理员可查看含 `conditions` 和 `results` 的任务详情。结果按 `offset`、`limit` 分页，默认每页 200 条，最多 3000 条 |
| `POST /api/screener/stop` | 取消任务 `{run_id}`（缺省取消自己的当前任务；管理员可停任意） |

## 交易记录、量化模型与信号忽视

完整请求示例、字段约束及统计公式见[交易记录与持仓监控](trades.md)。

| 端点 | 说明 |
|------|------|
| `GET /api/trades` | 交易记录列表（需登录，`status/symbol/q/from/to/model_id/limit/offset`） |
| `POST /api/trades` | 新建交易记录 |
| `PUT /api/trades/{id}` | 更新交易记录 |
| `DELETE /api/trades/{id}` | 删除交易记录 |
| `GET /api/trades/stats?from=&to=` | 盈亏/胜率统计（按周/月/年分桶 + 按股票汇总 + 按模型汇总） |
| `GET /api/trade-reasons` | 预设买卖理由分类 |
| `GET /api/models` | 量化模型列表（需登录，含停用项） |
| `POST /api/models` | 新增量化模型 `{name,description,hold_days}`（仅管理员） |
| `PUT /api/models/{id}` | 更新量化模型（仅管理员） |
| `DELETE /api/models/{id}` | 软删除量化模型（仅管理员，交易记录不受影响） |
| `POST /api/models/{id}/restore` | 恢复停用量化模型（仅管理员） |
| `GET /api/ignore-reasons` | 信号忽视的预设剔除理由（仅管理员） |
| `GET /api/signal-ignores` | 信号忽视记录列表（仅管理员，`q/model_id/from/to/limit/offset`） |
| `POST /api/signal-ignores` | 新增信号忽视记录（仅管理员，模型与剔除理由必填） |
| `PUT /api/signal-ignores/{id}` | 更新信号忽视记录（仅管理员，字段局部更新，空串清空价位） |
| `DELETE /api/signal-ignores/{id}` | 删除信号忽视记录（仅管理员） |
