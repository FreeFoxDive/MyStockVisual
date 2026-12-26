# 交易记录与持仓监控

[返回 README](../README.md) · [监控中心](features.md#监控中心) · [钉钉与监控配置](deployment.md#持仓监控配置) · [账号与安全](security.md)

> 面向 `visual` 项目的多账户交易日志：登录、买卖记录增删改查、量化模型关联、按周/月/年统计盈亏与胜率、按股票/模型归因。
> HTTP 层为 **Flask + Waitress**（`app.py` / Blueprint）；业务库与口令仍用标准库 `sqlite3` / `hashlib` / `secrets`（`trades.py`）。

- 入口：主页（`index.html`）左上角「📒 交易记录」按钮，点击跳转 `/trades.html`。
- 未登录访问 `/trades.html` 会重定向到 `/login.html`，登录成功后进入统计界面。
- 数据按账户隔离：每个账户只能看到自己的交易记录。

## 录入与复盘

1. 在交易记录页选择单笔或批次，录入代码、名称、成交价格、数量、买卖日期和理由。保存时会在弹窗中提示日期或日 K 校验错误。单笔平仓必须填写完整的卖出信息。
2. 每次买入都可单独勾选[融资买入](#融资买入与手续费)。打开「扣除手续费」后，交易记录和量化分析会将融资利息计入手续费并单列金额。
3. 量化模型默认选「无」。关联普通模型后可按推荐周期接收到期提醒。使用吊灯模型时需填写 N，初始保护价按持仓加权均价计算，后续变化见[持仓监控](#5-持仓监控)。
4. 图表默认按周汇总，可改为按月或按年，查看盈亏、胜率、盈亏比、最大单笔盈亏和平均持仓天数，也可按股票或模型比较。

管理员可从交易页用户菜单进入「量化管理」（`/quant.html`），维护共享模型，或在「信号忽视记录」中登记人工剔除的标的、信号日期和理由。可选择预设理由并补充说明，之后按标的或模型查找、编辑和删除记录。

## 周频策略账户

- 管理员在「量化管理」选择账户，为宽基 ETF、行业 ETF、个股动量分别绑定一个模型。已有成交或估值时锁定绑定。仅该用户和模型对应的交易退出原有盘中风控、吊灯检查、到期及未设风控提醒。交易记录继续展示行情和盈亏。绑定前应确认收盘脚本可按时运行。
- 周频服务密钥在同页按用户生成、测试和撤销。完整密钥只显示一次，数据库保存摘要及脱敏标识。先换新密钥并检查连接，再撤销旧密钥。远程连接使用 HTTPS，本机可用 `http://localhost:8888`、`127.0.0.1` 或 `[::1]` 的 HTTP 服务。脚本凭 Bearer 密钥只能调用 `GET /api/weekly/snapshot` 和 `POST /api/weekly/results`。服务器按账户版本和实际成交校验提交，重复请求沿用原结果。
- 从主页「周频」、交易记录顶栏「周频账户」或量化管理页「查看我的策略账户」打开独立页面 `/weekly.html`。旧书签 `/trades.html#weekly` 自动跳转。交易页仍负责登记实际成交，点击记录中的「周频策略」可直接查看所属账户。
- 在各策略内独立维护现金和仓位模式。初始本金只在启动前直接修改。运行后新增资金用「追加资金」，录错初始金额用「更正初始资金」并填写原因。调拨同步产生两笔反向流水。可提取金额受已核实现金限制。全部出金且无持仓时暂停。
- 每次实际成交后，用普通交易或分批记录登记真实成交，再做「现金核对」。核对金额覆盖该策略余额。发生时间填券商余额所属时间，补录历史流水尤其要核对日期。已包含在余额内的手续费、利息和分红避免重复记账。后续加减仓沿用首笔真实成交价、周选 ATR 与最高收盘，清仓后重新建仓才重置。遇送转请核实实际数量后重新核对余额。
- 初始单位净值为 1。出入金和调拨按对应净值增减份额，盈亏等于现金加持仓市值减累计净投入。交易日开盘前或非交易日使用上个确认收盘净值，盘中及盘后用剔除当日该类资金变动后的收盘净值。收盘估值或现金缺失时会提示核对，依赖缺失净值的份额统计等待补算。成交有更正时，脚本会尝试修复相关日期的收盘市值。
- 仓位设置可基于最近周选名单和已核实持仓试算补减、费用及余额。已运行账户的模式和上限在下次正式周选生效，出单后入金不会放大已发布数量。统计按持仓所属模式分段，切换后从计划执行日开始计入新阶段。收益和回撤按单位净值计算，年化和夏普按 252 个交易日折算，未单列费用的交易日按账户费率估算。真实成交仍由用户自行执行。

---

## 1. 数据表设计

数据库文件：`visual/data/trades.db`（SQLite，WAL 模式）。

连接参数：`journal_mode=WAL`、`foreign_keys=ON`、`busy_timeout=5000`。每次操作使用短连接（线程安全，适配 Waitress 多线程）。用户输入一律走 **SQL 参数化**（`?` 占位），不把请求字符串拼进语句。

### 表 `users` — 用户账户

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `id` | INTEGER | PRIMARY KEY AUTOINCREMENT | 用户 ID |
| `username` | TEXT | UNIQUE NOT NULL | 用户名（2~32 字符） |
| `password_hash` | TEXT | NOT NULL | PBKDF2-SHA256 哈希（hex） |
| `salt` | TEXT | NOT NULL | 随机盐（hex，16 字节） |
| `is_admin` | INTEGER | NOT NULL DEFAULT 0 | 是否管理员（仅单一管理员为 1） |
| `monitor_enabled` | INTEGER | NOT NULL DEFAULT 0 | 是否参与持仓监控（管理员恒开，不看此字段） |
| `created_at` | TEXT | NOT NULL | 创建时间 ISO8601 |

### 表 `sessions` — 会话令牌

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `token` | TEXT | PRIMARY KEY | `secrets.token_hex(32)` |
| `user_id` | INTEGER | NOT NULL，FK→users(id) ON DELETE CASCADE | 所属用户 |
| `created_at` | TEXT | NOT NULL | 创建时间 |
| `expires_at` | TEXT | NOT NULL | 过期时间（30 天） |

索引：`idx_sessions_user(user_id)`。

### 表 `models` — 量化模型（全局共享，软删除）

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `id` | INTEGER | PRIMARY KEY AUTOINCREMENT | 模型 ID |
| `name` | TEXT | NOT NULL | 模型名称（启用中唯一，见下） |
| `description` | TEXT | NOT NULL DEFAULT '' | 策略描述 |
| `hold_days` | INTEGER | 可空 | 推荐持仓交易日（空=不发到期平仓提醒） |
| `active` | INTEGER | NOT NULL DEFAULT 1 | 是否启用（0=已软删除） |
| `created_at` | TEXT | NOT NULL | 创建时间 |
| `deleted_at` | TEXT | 可空 | 软删除时间（恢复时置空） |

- **名称唯一性**：部分唯一索引 `idx_models_name_active`（`UNIQUE(name) WHERE active=1`），仅启用中的模型名不可重复；停用后可复用同名。
- **软删除**：管理员「删除」仅置 `active=0` 并记录 `deleted_at`，**不物理删除、不动交易记录**，历史交易与按模型统计永久可追溯；同名模型可「恢复」。
- **种子数据**：首次建库自动播种 A–E 五个模型（对应回测管线）：`A 60分钟超短`（3 日）、`B 日线波段`（20 日）、`C 日线波段·阳包阴`（10 日）、`D 动力管线`（7 日）、`E K线反转管线`（不提醒）；策略描述默认留空，不暴露内部策略细节。旧库升级时仅在刚补 `hold_days` 列时回填 A–D 默认值，之后不覆盖人工修改。
- **推荐持仓**：管理员可改 `hold_days`（1~250 或空）。关联该模型的 **open 持仓** 在到期日（买入日起算第 N 个交易日；批次用最晚一笔买入日）上午 10:00、下午 14:00 各发一次钉钉平仓提醒。无模型或未填天数的持仓不提醒。
- **管理入口**：模型增删改查在 **`/quant.html`（量化管理）**，仅管理员；普通用户只读。

### 表 `signal_ignores` — 信号忽视记录（仅管理员录入）

记录「模型给出了信号但人工剔除」的标的与原因，用于复盘模型的假信号。

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `id` | INTEGER | PRIMARY KEY AUTOINCREMENT | 记录 ID |
| `user_id` | INTEGER | NOT NULL, FK→`users` ON DELETE CASCADE | 记录人（管理员） |
| `symbol` | TEXT | NOT NULL | 股票代码（入库前去空格并大写） |
| `name` | TEXT | NOT NULL | 股票名称 |
| `model_id` | INTEGER | **NOT NULL**, FK→`models` ON DELETE RESTRICT | 关联模型，**不可为空**（`models` 只软删，RESTRICT 不会误伤） |
| `reason` | TEXT | NOT NULL | 剔除理由（预设，见 `IGNORE_REASONS`），**不可为空**，≤ 64 字 |
| `reason_note` | TEXT | 可空 | 剔除理由补充（自由文本），≤ 500 字 |
| `signal_date` | TEXT | NOT NULL | 信号日期 `YYYY-MM-DD`（不得晚于今天） |
| `current_price` | REAL | 可空 | 选股时的现价 |
| `take_profit` / `breakeven` / `stop_loss` | REAL | 可空 | 止盈 / 保本 / 止损 |

- **录入校验**（`validate_signal_ignore` → `_clean_signal_ignore`）：代码与名称必填；模型必填且必须存在（空/非整数 → `请选择模型`，不存在 → `模型不存在`）；剔除理由必填非空；信号日期归一为 `YYYY-MM-DD` 且不得晚于今天（`20260805` 这类紧凑写法会先归一，避免字典序比较打挂未来日校验）；现价/止盈/保本/止损各自可空，非空须 > 0，**已填的风控价之间**须满足 止盈 > 保本 > 止损（不像交易记录那样要求三个齐全）。
- **更新语义**：局部更新，未提供的字段保留原值；清空价位传空串（`''` 与 `null` 都按未填处理）。
- **删除**：物理删除单条记录（与模型的软删除不同）。模型停用不影响已录记录，列表仍显示「（已删除）」徽标。
- **页面**：`/quant.html`「信号忽视记录」区，支持按代码/名称/理由搜索、按模型与信号日期区间过滤、分页（每页 20 条），行内代码可点回主页 K 线。

### 表 `trades` — 交易记录

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `id` | INTEGER | PRIMARY KEY AUTOINCREMENT | 记录 ID |
| `user_id` | INTEGER | NOT NULL，FK→users(id) ON DELETE CASCADE | 归属账户 |
| `symbol` | TEXT | NOT NULL | 归一化代码（如 `000001.SZ`） |
| `name` | TEXT | NOT NULL | 完整名称（如 `平安银行`） |
| `status` | TEXT | NOT NULL | `open`（持仓中）/ `closed`（已平仓）；逆回购恒 `open`，到期由 `exit_date` 判定 |
| `entry_price` | REAL | NOT NULL | 买入价；**逆回购=成交年化利率（%）** |
| `exit_price` | REAL | 可空（open 时为空） | 退出价；逆回购为空 |
| `quantity` | INTEGER | NOT NULL | 数量 / 股数；**逆回购=本金金额（元）** |
| `entry_date` | TEXT | NOT NULL | 买入日期 `YYYY-MM-DD` |
| `entry_time` | TEXT | 可空 | 单笔买入的交易所当地时间，保留到分钟或秒 |
| `exit_date` | TEXT | 可空 | 卖出日期；**逆回购=到期日（自动算）** |
| `exit_time` | TEXT | 可空 | 已平仓单笔的卖出时间，格式同 `entry_time` |
| `financing_rate` | REAL | 可空 | 单笔融资买入时保存的年利率小数。自有资金、批次父记录和逆回购为空 |
| `entry_reason` | TEXT | NOT NULL | 买入理由分类（预设值） |
| `entry_note` | TEXT | 可空 | 买入理由自由文本补充 |
| `exit_reason` | TEXT | 可空（open 时为空） | 卖出理由分类 |
| `exit_note` | TEXT | 可空 | 卖出理由自由文本补充 |
| `model_id` | INTEGER | 可空，FK→models(id) ON DELETE SET NULL | 关联量化模型（`NULL`=无；软删不触发置空） |
| `type` | TEXT | NOT NULL DEFAULT `'simple'` | 交易类型：`simple`（单笔买卖，默认）/ `batch`（批次多次买卖）/ `reverse_repo`（国债逆回购） |
| `take_profit` | REAL | 可空 | 建议止盈价（与保本/止损全空或全填，且 止盈 > 保本 > 止损） |
| `stop_loss` | REAL | 可空 | 建议止损价 |
| `breakeven` | REAL | 可空 | 建议保本价 |
| `repo_days` | INTEGER | 可空 | 逆回购实际计息天数（默认=期限，可覆盖节假日放大） |
| `created_at` | TEXT | NOT NULL | 创建时间 |
| `updated_at` | TEXT | NOT NULL | 更新时间 |

索引：`idx_trades_user_exit(user_id, exit_date)`、`idx_trades_user_symbol(user_id, symbol)`。

### 表 `trade_legs` — 批次交易腿（多次买卖明细）

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `id` | INTEGER | PRIMARY KEY AUTOINCREMENT | 腿 ID |
| `trade_id` | INTEGER | NOT NULL，FK→trades(id) ON DELETE CASCADE | 所属批次交易 |
| `side` | TEXT | NOT NULL | `buy`（买入）/ `sell`（卖出） |
| `price` | REAL | NOT NULL | 该腿成交价 |
| `quantity` | INTEGER | NOT NULL | 该腿成交数量（股） |
| `date` | TEXT | NOT NULL | 成交日期 `YYYY-MM-DD` |
| `time` | TEXT | 可空 | 成交时间 `HH:MM[:SS]`（用于同日内正T/反T排序） |
| `financing_rate` | REAL | 可空 | 该笔融资买入时保存的年利率小数。自有资金和卖出为空 |
| `reason` | TEXT | 可空 | 该腿理由（如 加仓/止盈/做T） |
| `note` | TEXT | 可空 | 该腿自由文本备注 |
| `created_at` | TEXT | NOT NULL | 创建时间 |
| `updated_at` | TEXT | NOT NULL | 更新时间 |

索引：`idx_trade_legs_trade(trade_id, date, id)`。

### 表 `monitor_alerts` — 持仓监控告警（去重持久化）

| 字段 | 类型 | 约束 | 说明 |
|------|------|------|------|
| `id` | INTEGER | PRIMARY KEY | |
| `user_id` | INTEGER | NOT NULL，FK→users ON DELETE CASCADE | |
| `trade_id` | INTEGER | 可空，FK→trades ON DELETE SET NULL | |
| `symbol` | TEXT | NOT NULL | |
| `alert_type` | TEXT | NOT NULL | `accel_down` / `accel_up` / `sl_breached` / `tp_reached` / `breakeven_hit` / `be_broken` / `limit_up_sealed` / `hold_exit_am` / `hold_exit_pm` |
| `trade_date` | TEXT | NOT NULL | 触发当日 `YYYY-MM-DD` |
| `fired_at` | TEXT | NOT NULL | 触发时间 ISO8601 |
| `price` | REAL | 可空 | 触发时现价 |
| `detail` | TEXT | 可空 | 详情文案 |

索引：`idx_monitor_alerts_lookup(user_id, symbol, alert_type, fired_at)`。

### 两种交易类型与结束规则

- **单笔 `simple`**（默认）：一行记录 = 一次完整往返。`status='closed'` 要求 `exit_price`/`exit_date`/`exit_reason` 必填（`exit_date >= entry_date`）；`status='open'` 只要求 `entry_*` 字段完整，卖出字段置空。
- **批次 `batch`**：父行只存**冗余汇总**（净持仓/加权均价/首买日/末卖日/status），明细在 `trade_legs`。每次腿写入时按时间顺序滚动重算：
  - 同一天既有融资买入又有卖出时，当天所有成交时间须全部填写或全部留空。当天没有卖出但有多笔融资买入时，这些融资买入也须全部填时间或全部留空，以确定后续分批还款顺序。此时自有资金买入的时间可单独留空。
  - 上述成交时间全部留空按原笔序核算，全部填写按时间核算，同一时刻按原笔序。其他日期可分别选择。只填一部分时，核对前会提示日期、笔号并定位到缺失时间，接口也会拒绝保存这组明细。
  - 其余情况按交易日结转持仓。同日先沿用原核算顺序（缺时间的按零点排序，同一时刻按原笔序）。若由此出现负持仓，未填时间的笔放回当天原笔序的位置，已填时间的笔按成交时间依次填入其余位置。按此顺序仍然超卖则拒绝保存。例如第 1 笔在 `10:03:27` 用自有资金买入 100 股、第 2 笔卖出 100 股且时间留空，可以正常平仓，卖出时间仍为空。
  - **买入**：`held += qty`，`cost_total += price × qty`，加权均价 = `cost_total / held`。
  - **卖出**：校验 `qty <= held`（否则「卖出数量超过当前持仓」拒绝），实现盈亏 `(price − avg) × qty`，`held -= qty`，`cost_total = held × avg`（**卖出不改变均价**）。
  - 循环结束 `held == 0` → `status='closed'`，否则 `open`。
- 后端在 `create_trade` / `update_trade` 中统一校验，不满足即拒绝（返回 400 + 具体错误信息）。

### 日期 / 价格与日 K 校验（`simple` / `batch`）

服务端强制（前端日期 `max=今天` 仅为预检）：

| 规则 | 说明 |
|------|------|
| 非未来日 | 买入日 / 卖出日 / 批次腿日期不得晚于今天 |
| 有日 K | `market.get_daily_bar(symbol, date)` 取当日 OHLC；无该日 bar → 拒绝（非交易日或未上市） |
| 成交量 > 0 | 当日 `volume≤0` → 拒绝（疑似停牌） |
| 价在振幅内 | 买入/卖出价须落在当日 `[low, high]`（分位比较，避免浮点毛刺）；批次腿错误带「第 N 条腿」前缀 |
| 逆回购 | 只拦未来买入日，不查 OHLC |

> **兼容性**：老库 `trades` 表自动补 `type` 列（默认 `'simple'`），`trade_legs` 表用 `CREATE TABLE IF NOT EXISTS` 新建；存量记录零改动，行为与历史逐位一致。

---

## 2. 鉴权流程

1. 口令用 **PBKDF2-SHA256**（`hashlib.pbkdf2_hmac`，200,000 次迭代）加随机盐（`secrets.token_hex(16)`）派生，密文与盐分开存储。
2. 登录成功后生成会话令牌 `secrets.token_hex(32)`，写入 `sessions` 表，30 天过期（**仍为 SQLite 会话，非 Flask 签名 session**）。
3. 令牌经 Flask `Response.set_cookie` 下发：`session=<token>; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000`（HTTPS 时加 `Secure`）。
4. 受保护接口从 `request.cookies` 读令牌 → 查 `sessions` → 校验过期 → 得到当前用户（含 `is_admin`）；未登录返回 401。
5. **CSRF**：变更方法（POST/PUT/DELETE）须 Cookie `csrf_token` + 请求头 `X-CSRF-Token` 双提交；前端 `static/js/api.js` 自动带上。

### 用户与管理员

- **关闭公开注册**：不存在自助注册接口，新用户只能由管理员添加。
- **首个管理员引导**：服务启动时读取环境变量 `ADMIN_USERNAME` / `ADMIN_PASSWORD`，若库里没有任何管理员（`is_admin=1`）则自动创建；已有同名管理员则同步口令（`.env` 为权威来源，改 `.env` 后重启即生效，旧口令及会话立即失效）。
- **仅单一管理员**：引导出的账号是唯一管理员；管理员通过 `POST /api/admin/users` 添加的用户一律为普通用户，无「设为管理员」入口。
- 管理员可添加用户、查看列表、删除普通用户、重置密码和设置持仓监控。
- **参与持仓监控**。管理员恒开。普通用户可在监控中心自行开启，管理员也可代为设置。开启后，该用户配置了风控规则的持仓参与盘中监控，查看其他用户持仓仍要求管理员身份。

---

## 3. API 端点

所有 `/api/*` 均受令牌桶限流（120 次/分钟，超限 429）。路由在 `auth_routes.py` / `api_routes.py`（Flask Blueprint）。

| 方法 | 路径 | 鉴权 | 说明 |
|------|------|------|------|
| POST | `/api/auth/login` | 否 | 校验 → 建会话，`Set-Cookie` |
| POST | `/api/auth/logout` | 是 | 删除会话，清 Cookie |
| GET | `/api/auth/me` | 是 | 返回 `{username,is_admin,monitor_enabled}`；未登录 401 |
| GET | `/api/admin/users` | 管理员 | 用户列表 `[{id,username,is_admin,monitor_enabled,created_at}]` |
| POST | `/api/admin/users` | 管理员 | 添加用户 `{username,password}` → 普通用户，重名 409 |
| DELETE | `/api/admin/users/{id}` | 管理员 | 删除用户（管理员拒绝 400，不存在 404） |
| POST | `/api/admin/users/{id}/reset-password` | 管理员 | 重置密码 `{password}`（至少 6 位） |
| POST | `/api/admin/users/{id}/monitor` | 管理员 | `{enabled: bool}` 开启/关闭该用户的持仓监控 |
| GET | `/api/monitor/status` | 是 | 监控线程状态 + 当前用户最近 20 条告警 |
| GET | `/api/models` | 是 | 模型列表 `[{id,name,description,hold_days,active,created_at,deleted_at}]`（含停用项，前端过滤） |
| POST | `/api/models` | 管理员 | 新增模型 `{name,description,hold_days}`，重名 409 |
| PUT | `/api/models/{id}` | 管理员 | 更新模型 `{name,description,hold_days}`（不存在 404） |
| DELETE | `/api/models/{id}` | 管理员 | 软删除模型（置 `active=0`，交易记录不受影响） |
| POST | `/api/models/{id}/restore` | 管理员 | 恢复停用模型（启用中重名 409） |
| GET | `/api/trades` | 是 | 列表，参数 `status,symbol,q,from,to,model_id,limit,offset` |
| GET | `/api/trades/minute-bars?symbol=&date=` | 是 | 按标的和交易所当地日期返回未复权、有成交量的 1 分钟柱，含柱时间口径和交易时段，供录入时按成交价筛选 |
| POST | `/api/trades` | 是 | 新建（body 见 `trades` 字段） |
| PUT | `/api/trades/{id}` | 是 | 更新（部分字段合并） |
| DELETE | `/api/trades/{id}` | 是 | 删除 |
| GET | `/api/trades/stats?from=&to=` | 是 | 统计汇总 + 时序序列 + 按股票汇总 + 按模型汇总 |
| GET / PUT | `/api/fees` | 是 | 读取或保存本账户费率，`financing_rate` 默认 `0.0699` |
| GET | `/api/trade-reasons` | 否 | 返回 `{entry:[...], exit:[...]}` 预设分类 |
| GET | `/api/ignore-reasons` | 管理员 | 返回 `{reasons:[...]}` 信号忽视的预设剔除理由 |
| GET | `/api/signal-ignores` | 管理员 | 信号忽视记录列表，参数 `q,model_id,from,to,limit,offset`；`q` 对 `symbol`/`name`/`reason`/`reason_note` 模糊匹配，`from`/`to` 作用于 `signal_date`；返回 `{ignores,total}` |
| POST | `/api/signal-ignores` | 管理员 | 新增信号忽视记录（模型与剔除理由必填，校验失败 400 + 固定文案） |
| PUT | `/api/signal-ignores/{id}` | 管理员 | 更新（字段局部合并，空串清空价位；不存在 404） |
| DELETE | `/api/signal-ignores/{id}` | 管理员 | 删除（不存在 404） |

- `GET /api/trades` 的 `from`/`to` 作用于 `COALESCE(exit_date, entry_date)`（即平仓用卖出日、持仓用买入日作为归属日期）；`q` 对 `symbol`/`name` 模糊匹配；`model_id` 为空不加条件，`none`/`null` 匹配未关联模型，正整数精确匹配。
- 股票代码/名称补全复用现有 `GET /api/search?q=...`。
- 单笔的 `entry_time`、`exit_time` 与批次每笔的 `time` 保留实际填写的精度。输入 `0935`、`093512` 可分别得到 `09:35`、`09:35:12`。更新单笔时省略该字段会保留原时间，显式传空可清除。
- `GET /api/trades?view=chart&symbol=...` 返回图表所需的成交明细和时间。按价查找和图表共用分钟区间规则，例如结束时间标注的 1 分钟图中，`10:03:27` 属于 `10:04` 柱。只有日期的成交在日、周、月 K 线上显示。
- 分钟行情按交易所当地时段识别起始或结束标签。仅有盘中柱、无法从同源数据确定标签含义时，沿用结束时间口径。同柱多笔按成交顺序列入提示框，每个方向各画一个标记。

### 请求体示例

**单笔买卖（`simple`，默认）**：`POST /api/trades`

```json
{
  "symbol": "000001.SZ",
  "name": "平安银行",
  "status": "closed",
  "quantity": 1000,
  "entry_price": 10.5,
  "financing_rate": 0.0699,
  "entry_date": "2026-07-31",
  "entry_time": "10:03:27",
  "entry_reason": "突破买入",
  "entry_note": "",
  "exit_price": 12.0,
  "exit_date": "2026-08-10",
  "exit_time": "14:35",
  "exit_reason": "止盈(达到目标价)",
  "exit_note": "",
  "model_id": 2,
  "take_profit": 13.0,
  "stop_loss": 9.8,
  "breakeven": 10.5
}
```

**批次多次买卖（`batch`）**：`POST /api/trades`

```json
{
  "type": "batch",
  "symbol": "000001.SZ",
  "name": "平安银行",
  "model_id": null,
  "legs": [
    { "side": "sell", "price": 16.0,  "quantity": 700,  "date": "2026-08-07", "time": "09:45", "reason": "清仓",   "note": "" },
    { "side": "sell", "price": 15.0,  "quantity": 800,  "date": "2026-08-05", "time": "14:00", "reason": "减仓",   "note": "" },
    { "side": "buy",  "price": 12.0,  "quantity": 500,  "date": "2026-08-03", "time": "10:00", "reason": "加仓",   "note": "", "financing_rate": 0.0699 },
    { "side": "buy",  "price": 10.0,  "quantity": 1000, "date": "2026-07-31", "time": "09:30", "reason": "建仓",   "note": "" }
  ]
}
```

- `legs` 非空且至少一条 `buy`；每条腿 `side∈{buy,sell}`、`price>0`、`quantity>0`、`date` 合法（`time`/`reason`/`note` 可选）。
- 批次买入和卖出可以选择各自的理由预设，也可以手填或留空。切换买卖方向时，若理由与原方向独有的预设完全匹配（忽略首尾空白），则清空理由。其他文本和备注会保留。
- 更新批次时如传入 `legs`，须按编辑器顺序（最新笔在前）提交完整明细，保留每笔的 `financing_rate`。查询结果按原笔序（第一笔在前）返回。局部更新省略 `legs` 会保留原明细。
- 列表 / 详情 / 持仓接口对批次交易额外返回 `legs`（腿明细）与 `t_stats`（做T统计）字段。
- 交易记录列表分别摘要显示买卖理由，点开记录可读全文。已平仓和已到期记录默认只读，确认「切换编辑」后可修改。批次的「核对更改」固定在弹窗底部，仅有改动时可用；逐项核对后，点击「确认保存」提交完整批次。

---

## 4. 统计口径（`compute_stats`）

只统计 `status='closed'` 且 `exit_date` 落在 `[from, to]` 区间内的记录。

| 指标 | 定义 |
|------|------|
| 单笔盈亏 | `(exit_price - entry_price) × quantity`，开启扣费时再减手续费合计 |
| 单笔收益率 | `单笔盈亏 / (entry_price × quantity) × 100%` |
| 总盈亏 | 所有平仓记录盈亏之和 |
| 总收益率 | `总盈亏 / Σ(entry_price × quantity) × 100%` |
| 胜率 | `盈利笔数 / (盈利笔数 + 亏损笔数)`，盈亏持平不计入分母 |
| 盈亏比 (profit factor) | `Σ盈利 / \|Σ亏损\|`，无亏损时为 ∞ |
| 平均盈利 / 平均亏损 | 盈利（亏损）笔盈亏金额的平均值 |
| 最大单笔盈利 / 最大单笔亏损 | 单笔盈亏最大正值 / 最小负值（含金额 + 收益率） |
| 平均持仓天数 | `mean(exit_date - entry_date)`（天） |

### 时序分桶序列（`series`）

按 `exit_date` 归桶，返回 `week` / `month` / `year` 三种粒度，每桶 `{label, pnl, count, win_rate}`。前端盈亏走势图默认粒度 **周**（`localStorage` 非法值回退为 week）：

- `week`：`2026-W33`（ISO 年-周）
- `month`：`2026-08`
- `year`：`2026`

### 按股票汇总（`by_symbol`）

按 `symbol` 聚合 `{symbol, name, pnl, count, win_rate}`，按盈亏金额降序。

### 按模型汇总（`by_model`）

按 `model_id` 聚合 `{model_id, name, active, pnl, count, win_rate}`，按盈亏金额降序。

- `model_id=NULL` 归入「无」。
- 停用（软删）模型的历史交易仍计入，`name` 带「（已删除）」后缀，`active=false`。
- 与 `by_symbol` 相同的盈亏/胜率口径，仅分组维度不同。

### 未平仓持仓（`open_positions`）

`status='open'` 且非逆回购的持仓列表，供前端持仓市值/分布饼图使用：

| 字段 | 说明 |
|------|------|
| `symbol` / `name` | 股票代码与名称 |
| `entry_price` / `quantity` | 买入价与数量 |
| `position_cost` | 剩余持仓的未扣费总成本。持仓概览和分布按市值减此金额计算浮盈 |
| `take_profit` / `stop_loss` / `breakeven` | 风控价（可空） |
| `model_id` | 关联量化模型 ID（`null`=无） |

浮盈亏与持仓金额由前端结合 `/api/quotes` 现价计算。持仓分布展示为：**左圆环 60%（按股票市值聚合，同股多笔合并）+ 右侧图例 40%（名称、模型简称 `a60m|b30m`、占比同色）+ 下方 slim 表格（按量化模型汇总笔数/金额/占比）**；点击图例或表格行可跳转 K 线或筛选持仓列表。模型简称取模型名按空白切分后的首段。

### 融资买入与手续费

在单笔的买入区域或批次里的任一笔买入勾选「融资买入」。可在同一批次混用自有资金和融资。账户「费率」中的默认年利率为 **6.99%**，调整只影响新勾选的买入。单笔转批次时原年利率会带到第一笔买入。旧库启动时自动加列，历史交易均按自有资金处理。

- 接口以 `financing_rate` 保存该笔年利率，例如 `0.0699`。新买入省略或传 `null` 表示自有资金，`0` 表示零利率融资。修改单笔时省略保留原值，明确传 `null` 取消融资。卖出、批次父记录和逆回购不接受非空利率。
- 每笔融资按全部成交额估算，不含其他费用。利息等于**对应买入价 × 未偿股数 × 该笔年利率 × 本段自然日数 ÷ 360**。计买入日、不计偿还日，周末和节假日计息，当天还清为零天。持仓按查询时的北京时间日期计算，不含当天。
- 每次卖出按股数优先偿还同一条交易记录中最早的融资买入。还完一笔再冲减下一笔，剩余股数才冲减自有资金。清仓停止计息，重新买入独立起算，保留之前的利息。实际提前还款、部分融资及券商日内调息未纳入估算。
- 同日先卖出自有持仓再融资买回，融资从买回日计息。若先融资买入再卖出等量股票，则当日偿还，利息为零。已保存的混填时间记录沿用原顺序，列表和详情提示「成交时间待补」，接口返回 `financing_time_warning`。请核实成交先后再补齐时间，系统不会自动改写历史成交。
- 例如周五融资买入 3,600 股，每股 10 元，周一全部原价卖出。按默认费率计息 3 天，利息 20.97 元，A 股手续费合计 49.69 元。若周一只卖出 1,200 股、周三卖完余下 2,400 股，两次结息分别为 6.99 元和 23.30 元，累计 30.29 元。
- 交易列表和统计接口传 `deduct_fees=1` 时，`fees` 与 `fee_breakdown.total` 已含 `fee_breakdown.financing_interest`。概览的 `summary.total_fees` 和其中的 `summary.total_financing_interest` 只汇总所选区间已平仓记录。关闭「扣除手续费」后不扣利息及其他手续费，融资标识保留。
- 计息时用十进制累计每段的本金、年利率与占用天数的乘积，结息或查询时再除以 360，四舍五入保留四位小数。同日连续分批卖出时，交换两笔卖出的顺序不会改变累计利息。
- 交易列表使用 `fee_breakdown.total_display` 和 `fee_breakdown.financing_interest_display`，与统计、量化分析统一按十进制四舍五入到分，如 8.155 元显示为 8.16 元。费用汇总先累加四位金额再取分，可能与逐行显示值之和有分位差异。
- 量化分析在「平仓结算」中按卖出日计入偿还部分的利息，在「逐日盯市」中按上个交易日到当前交易日的新增利息扣除，周末利息随下一交易日计入。区间手续费卡跟随所选模式，交易明细显示截至报告末日的整笔累计费用。
- 分批卖出的分位尾差在该轮清仓时结清。自首次融资买入起，每轮独立累计毛盈亏和费用，清仓时锁定净盈亏。即使同日清仓再买，前后两轮的舍入尾差也互不影响。融资当日还清或年利率为零时，仍按融资交易的规则取分，期初资金大小不影响清仓盈亏。
- 持仓浮盈概览按未扣费价差展示。融资不改变成交均价、做 T 毛收益、风控基准和周频账户现金核对。

### 批次交易盈亏（移动加权平均）

批次交易通过统一的「归一化单笔指标」并入上面的统计口径（`_trade_metrics`），父行字段含义如下：

| 父行字段 | 批次含义 |
|------|------|
| `entry_price` | 当前加权均价（`cost_total / held`；已平仓时为 `0.0`） |
| `quantity` | 净持仓股数（已平仓时为 `0`） |
| `entry_date` | 全部买入腿中最早的成交日期，包括后补录的买入 |
| `ch_entry_date` | 吊灯批次当前连续持仓的首买日。全部卖出后重新建仓，从新一轮的首买日计时 |
| `ch_basis_entry` | 快照日的监控基准。已有底仓时按开盘前的持仓均价计算，跨除权时逐笔换算价格 |
| `batch_basis_key` | 多笔买入的成交顺序、日期和均价计算依据的摘要，用于识别需要重算的吊灯快照 |
| `exit_date` | 末条卖出腿日期（仅平仓时） |
| `entry_reason` | 该侧笔数最前一笔买入理由（列表按笔数第1→第N 合并非空理由） |
| `exit_reason` | 该侧笔数最前一笔卖出理由（有卖出时；列表同上） |

- **批次盈亏**按滚动实现的毛盈亏之和（每笔卖出 `(卖价 − 当时加权均价) × 数量`）扣除费用。列表的 `gross_pnl` 直接返回已实现毛盈亏，避免用已取分的净盈亏反推股价变动。
- **收益率分母**为累计买入金额 `cost = Σ(买入价 × 数量)`，`return_pct = pnl / cost × 100%`。融资利息计入盈亏，分母保持不变。
- **费用**按每笔买卖单独计算佣金、印花税和过户费，再加上累计融资利息，合计计入 `pnl` 与 `fees`。
- **持仓中的批次**使用剩余持仓总成本 `position_cost` 计算浮盈。展示均价 `entry_price` 保留四位小数，仍用于原有风控逻辑。计算浮盈时直接用市值减总成本，避免均价尾差被持仓股数放大。
- 交易列表有报价时，用市值减去 `valuation.net_outlay`（买入额减卖出额，加上已启用的费用），将这部分盈亏取到分，再加上已结算的 `valuation.settled_pnl`。无报价时显示接口返回的 `pnl`。逐日盯市按每条交易记录取分后再汇总到账户权益，期初资金不参与盈亏舍入。

> 举例（扣费前）：买 1000@10 → 买 500@12（加权均价 16000/1500=10.667）→ 卖 800@15（实现 `(15−10.667)×800=3466.67`）→ 卖 700@16（实现 `(16−10.667)×700=3733.33`）。毛盈亏 7200，累计买入金额 16000，收益率 45%。

### 做T 统计（正T / 反T / 成功率）

批次交易的腿按 `date` 分组，**同一天既有买入又有卖出**记一次做T：

- 配对数量 `matched_qty = min(当日Σ买入量, 当日Σ卖出量)`；超出部分按加仓/减仓计，不计入做T。
- 方向取持仓核算顺序中的当日首笔。首笔买入记正 T，首笔卖出记反 T。
- T 盈亏 = `(当日平均卖价 − 当日平均买价) × matched_qty`（毛差价）；`> 0` 记为成功。

汇总返回 `t_stats = {count, positive, reverse, success, success_rate, pnl}`：
- `count` 做T次数，`positive`/`reverse` 正T/反T次数，`success_rate` 成功率（成功次数 / 总次数 × 100%，无做T时为 `null`），`pnl` 做T盈亏合计。

> 口径与同花顺/东方财富一致：只要同一天既有买又有卖即记一次做T，**不要求先有非零底仓**（建仓当日「先买后卖」的日内往返也计一次正T）。
>
> 例：09:30 买 500@10.00 → 14:00 卖 500@10.50 ⇒ 正T，T盈亏 = (10.50−10.00)×500 = +250（成功）。

---

## 5. 持仓监控

交易记录可填可选的止盈 / 保本 / 止损价（弹窗「风控价格」）。**单笔与批次均可填**（规则相同，批次写在父行、相对净持仓加权均价）；逆回购无此面板。**须三个都填或都空**，且 **止盈 > 保本 > 止损**；空串表示清空。旧记录不完整或顺序不对时仍可读，列表该列文字标黄；改风控字段时须符合新规则。填齐三个价的 **open 持仓**，在用户开启持仓监控后，由 `visual/monitor.py` 在交易时段后台跟踪。持仓行在现价刷新时展示「止盈/保本/止损 + 相对现价的差百分比」（正红负绿）。

- **谁会被监控**：管理员恒开；普通用户需 `monitor_enabled=1`。未填风控价的持仓（含批次）不进监控列表；`reverse_repo` 不参与价位监控。
- **盘中价格**来自服务端定时采集的 `CN_Stock` 和 `CN_ETF` 快照，默认每 3 秒一轮，分池发布。连续竞价时段收到有效报价后，监控检查条件预警、画线、普通持仓止盈止损和吊灯预警。池外标的、快照缺失或过期时，按原有 20 秒或 30 秒间隔补查，最多每分钟 6 次。补查期间若股价回升，监控先检查补查前已读到且仍有效的触线报价，再处理新快照。未启用全池时沿用按代码批量查询。
- **补充数据**按规则获取。条件预警和前复权或不复权水平线用快照即可判断。趋势线和射线需要 K 线日期，后复权价格比较需要当日后复权开盘价。涨跌停价和缺失的证券名称取自 `instruments.batch`。吊灯使用前复权与未复权日 K 换算价位，最终收盘确认使用未复权日 K。日 K 请求与图表、因子库共用限额。
- **吊灯跌停判断**优先使用当日官方跌停价。开盘暂未成交或刚启用监控时，首笔有效报价也会检查该价格。数据源未提供限价时沿用原有推算规则，等下一次定时采样再查。
- **吊灯批次**与单笔一样，在交易记录中选择启用吊灯的模型并填写 N。已有未填 N 的旧记录继续沿用原风控，补填 N 后启用吊灯。分批买入按当前持仓股数和实际成交价计算加权均价，不含费用。例如 10 元买 100 股、13 元买 200 股，持仓均价为 12 元。减仓不改均价，加仓按剩余持仓重新加权。平仓后停止监控，重新建仓时从新一轮首笔买入起算。N 使用本轮首买日的价格口径。周频绑定账户继续由周频脚本负责。
- **已有底仓时加仓**立即更新交易记录中的均价。当天的盘中止损、尾盘预警和收盘核对都用开盘前的持仓均价，下一交易日再用新均价。跨除权时按每笔买入日分别换算。成交均价和监控基准不同时分别展示。
- **批次回放**与实时监控共用开盘基准。回放文件可提供当日有效的吊灯快照，或在 `position.legs` 中提供完整成交明细并附上 `prior_bars` 历史日 K。回放只用截至目标日的成交重建当时的持仓，后续清仓重开不影响此前的记录。若日 K 重算结果的价格口径尚未核验，优先使用当天已核验的快照。缺少计算依据时会提示并跳过，避免用最新账面均价倒推历史止损。
- **K 线主图**在建仓及清仓重开当日标注试算价，补算完成后仍不检查止损。从下一交易日起，若快照的价格口径尚未核验，主图、监控页和交易记录会显示「价格口径待核验」，暂不展示或高亮这些监控线。收到校准后的快照时恢复显示。
- **吊灯早盘和补算**只更新监控价位。建仓当日（含清仓重开）只展示试算价，不检查止损。已有持仓未校准时，卡片显示「价格待核验」，隐藏止损线和收盘线，保留持有天数及当日有成交则到期的提醒。已核验的收盘线与止损线重合时只列一次价位。
- **吊灯尾盘预警**同时跌破收盘线和持仓到期时，卡片列出两项依据。即使价格收回到收盘线上，仍需按正式日 K 核对到期退出条件。
- **校准后补发**需要当日有效行情完成价格口径校准，并成功保存当日快照。同一轮完成校准的持仓合并补发一次。若该笔持仓同轮已有告警，监控价位随告警一起发送。历史回放、只读查询、快照保存失败均不触发补发。
- **关闭模型的吊灯监控**会使未平仓交易的旧快照和待开板状态失效。系统保留 N，原派生价不用于普通风控。若改用普通风控，请填写止盈、保本和止损价。
- **吊灯持仓**从本轮建仓后的下一交易日开始，用日内最低成交价判断硬止损。最低成交价触及或低于止损线即触发，之后回升不撤销。14:49 和 14:54 的尾盘预警均待收盘确认。收盘后按正式日 K 判断收盘价是否严格低于收盘线，或是否持满 15 个有量交易日。未满足退出条件时解除此前预警。一字跌停触发退出时保留待卖原因，开板后再提醒。日 K 延迟时后台保留当日检查并重试。监控提醒不会自动下单。
- **除权除息**：吊灯按买入日和监控日的前复权、未复权价格换算 N 与保护线，再与实际成交价比较。普通模型的手填风控价仍须人工调整。见 [known-issues.md §10](known-issues.md)。
- **普通持仓的保本穿越和加速度**使用最近 30 分钟的价格序列，每 20 秒采样一次，监控持仓标的超过 100 只时每 30 秒一次。仅普通持仓需要在序列为空时补种分时数据。交易所 `timestamp` 未前进时跳过采样。五档盘口在采样时按需获取。加速判断使用 60 秒和 180 秒窗口，结合 z-score、加速度、量比和盘口压力。开盘 09:30–09:35 走绝对门槛（相对开盘跌/涨 ≥2% 且连续 3 个采样点同向）。
- **告警类型与节流**：
  - 每日一次：到达保本价（上穿 `breakeven_hit` / 从上方跌破或跌回 `be_broken`）、止损击穿、止盈达成、涨停封板、推荐持仓到期上午（`hold_exit_am`）、到期下午（`hold_exit_pm`）。封板要求现价等于官方涨停价、卖一量明确为零且买一有量。盘口提供买一报价时也须核对到同一板价。
  - 同股同类型 30 分钟一次：加速下跌、加速上涨
  - **每个数据源每天一次**：麦蕊 429 退避告警（见 `visual/source_alert.py`），带退避时长与脱敏后的最后一次请求信息，`SOURCE_ALERT_DISABLED=1` 可关。
- **到期平仓提醒**：参与监控用户的 open 持仓若关联了填了 `hold_days` 的模型，在推荐周期**最后一个交易日**的 10:00–11:30 与 14:00–15:00 各推一次钉钉（不拉行情、不要求风控价）。单笔从买入日起算第 N 个交易日（含买入日）；批次从**最晚一笔买入腿**起算。同用户同标的按 `trade_id` 分别去重。
- **钉钉通知**由 `visual/dingtalk.py` 调用 `myappnotify`。Visual 的外部通知只发钉钉，需要 `DINGDING_WEB_HOOK_TOKEN` 与 `DINGDING_BOT_SIGN`。配置不完整时跳过推送并记录日志，站内告警照常保留。
- **持仓卡片**按账户、单笔持仓和交易日合并同轮事件。同一标的的不同持仓分别展示。每个账户按其中最紧急的告警排序，同级按账户名排序。账户内优先列出止损和确认退出，同笔持仓的公共行情只列一次。正文按 UTF-8 字节数分页，每页不超过 4,096 字节。
- **运行**时，`visual/server.py`（Waitress）通过 `app.start_background_jobs` 启动后台采集和监控线程，无需保持网页打开。也可 `python -u visual/monitor.py` 单跑，`--replay 603698.SH:2026-08-19` 做离线校准。探测脚本 `python -u visual/probe_feed.py`。
- **测试**默认通过 `python -m unittest discover -s visual/test` 运行模拟通知。只有需要实际发送钉钉测试消息时才设置 `DINGTALK_LIVE=1`。

---

## 5.5 国债逆回购

「新增记录」类型选「逆回购」录入出借资金操作。只支持交易所标准逆回购（沪 `204xxx.SH` / 深 `1318xx.SZ`，共 18 个代码，期限 1/2/3/4/7/14/28/91/182 天）。

**字段映射**：`entry_price`=成交年化利率（%），`quantity`=本金（元），`entry_date`=买入日，`repo_days`=实际计息天数，`exit_date`=到期日（买入日+期限自然日，非交易日顺延到下一交易日）。新增逆回购或从其他交易类型切换过来时，周四买入 1 天期逆回购默认计息 3 天，其余默认按期限，可手动调整。`status` 恒为 `open`，到期由 `exit_date` 判定（自动视为平仓，无需手动改状态）。

**收益口径**：

```
到期利息   = 本金 × 利率% × 计息天数 ÷ 365
佣金       = 本金 × 期限佣金率 (reverse_repo_rates: 1天十万分之1 … 182天十万分之30)
净收益     = 到期利息 − 佣金
```

**统计**：`summary.repo_income`（按到期日落在所选区间内的净收益合计，`repo_count` 笔数，`repo_list` 明细）**单独一行展示，不并入总盈亏/胜率/按股票归因**。逆回购不进持仓市值/浮盈亏聚合，也不进盘中持仓监控。

---

## 6. 预设理由分类

### 买入理由 `ENTRY_REASONS`

突破买入、均线金叉、MACD金叉、回踩支撑、超跌反弹、趋势跟随、形态突破、放量上涨/资金流入、业绩增长/基本面改善、估值低估、政策利好/行业景气、题材热点/消息面、动力绿转、动力蓝转、一买、二买、三买、其他。

### 卖出理由 `EXIT_REASONS`

止盈(达到目标价)、止损(跌破止损位)、初始止损、保本止损、吊灯回撤、20日新低、均线死叉/MACD死叉、跌破支撑/破位、基本面恶化、利空消息/政策风险、资金流出/放量下跌、调仓换股、时间止损(持有超期)、动力红转、一卖、二卖、三卖、其他。

初始止损、保本止损、吊灯回撤和 20日新低沿用海龟脚本的退出原因。吊灯回撤表示触发了吊灯线，实际盈亏按成交价、成本和费用计算。

### 信号忽视的剔除理由 `IGNORE_REASONS`

量能不足、位置过高/追高风险、涨停或无法买入、大盘环境不佳、板块/题材不持续、业绩/基本面存疑、估值过高、流动性不足(成交额小)、已有同标的持仓、风控/仓位已满、信号与模型不符、其他。

> 与买卖理由同款交互：预设分类（下拉，必选）+ 自由文本补充；分类之外的原因写在补充里。

> 分类参考券商/交易社区（东方财富、雪球、淘股吧等）常用口径；每条记录可在分类之外补充自由文本说明。
>
> 「动力红转 / 动力绿转 / 动力蓝转」来自管线 D（动力管线）的颜色转换信号：红转=卖出，绿转=买入，蓝转=买入。

---

## 7. Docker 持久化

- `docker-compose.yml` 挂载 `./data:/app/data`，SQLite 数据库持久化到宿主机 `visual/data/trades.db`。
- `Dockerfile` 中 `RUN mkdir -p .cache data && chown -R appuser:appuser /app` 确保目录可写。
- 容器重启后数据仍在；删除 `data/` 目录即清空全部账户与记录（慎用）。
- `data/` 已加入 `.gitignore` / `.dockerignore`，不纳入版本控制与镜像。

---

## 8. 文件清单

| 文件 | 说明 |
|------|------|
| `visual/server.py` | 入口：`create_app` + Waitress |
| `visual/app.py` | Flask 工厂、静态页鉴权、后台任务（监控线程等） |
| `visual/api/auth.py` | `/api/auth/*` Blueprint |
| `visual/api/` | 其余 `/api/*` Blueprint |
| `visual/security.py` | CSP、限流、登录锁定、会话/CSRF Cookie |
| `visual/market.py` | 行情代理、缓存、质押、`get_daily_bar` |
| `visual/logger.py` | 日志配置 + 密钥脱敏 |
| `visual/trades.py` | DB 建表/连接、口令哈希、会话、交易 CRUD、模型 CRUD、信号忽视记录 CRUD、统计、监控告警、录入校验 |
| `visual/monitor.py` | 持仓监控循环 / 告警判定 / `--replay` 回放 |
| `visual/feed.py` | AlphaFeed REST 行情接入（令牌桶 + 429 退避） |
| `visual/dingtalk.py` | 钉钉薄包装（myappnotify） |
| `visual/market_hours.py` | A 股交易日历与时段 |
| `visual/probe_feed.py` | 一次性探测快照刷新频率与接口权限 |
| `visual/test/` | `test_trades` / `test_monitor` / `test_pledge` / `test_flask_auth` / `test_logger_redact` 等 |
| `visual/static/js/api.js` | 同源 fetch + CSRF 头 |
| `visual/static/css/theme.css` / `js/theme.js` | 共享亮暗主题（`visual-theme`） |
| `visual/static/trades.html` | 交易记录前端：概览、盈亏图表、记录表、录入弹窗 |
| `visual/static/weekly.html` | 周频策略账户、持仓风控、周选计划、资金流水及实盘统计 |
| `visual/static/admin.html` | 管理后台，含用户管理与参与持仓监控设置 |
| `visual/static/quant.html` | 量化模型管理和信号忽视记录（仅管理员） |
| `visual/static/login.html` / `index.html` | 登录页；主页含「📒 交易记录」入口 |
| `visual/data/trades.db` | SQLite 数据库文件（运行时自动创建，不入库） |
