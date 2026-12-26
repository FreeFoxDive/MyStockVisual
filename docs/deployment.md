# Visual 部署与运维

[返回 README](../README.md) · [Python 部署](#python-部署) · [Docker 部署](#docker-部署) · [交易日历](#交易日历) · [持仓监控配置](#持仓监控配置) · [日志](#日志) · [内存告警](#内存告警)

本文所有项目命令都在含 `server.py` 和 `docker-compose.yml` 的目录执行。使用主仓库时进入 `visual/`，使用 Visual 独立仓库时进入仓库根目录。启动后用浏览器访问 <http://localhost:8888>。

## 首次配置

在 Visual 目录新建或编辑 `.env`，将示例值换成自己的配置。已有文件只需补充或更新对应项。请勿将密钥和口令提交到仓库。

```dotenv
AF_API_KEY=你的AlphaFeed密钥
ADMIN_USERNAME=你的管理员用户名
ADMIN_PASSWORD=你的管理员口令
```

- **Python** 启动时保留进程已有的环境变量，依次从当前项目的 `.env` 和上一级目录的 `.env` 补齐缺项，见 [app.py](../app.py)。
- **Docker Compose** 通过 `env_file` 读取 Visual 目录的 `.env`。即使主仓库有配置文件，Compose 仍需此文件。
- **管理员账号**需要同时设置用户名和口令。首次创建时用户名为 2–32 个字符，口令至少 6 个字符。系统没有管理员时会自动创建，已有同名管理员时会在启动时同步口令。口令变更后，该账号的旧会话失效。普通用户不会因此升级为管理员。
- 使用麦蕊等其他行情源时请参阅[行情数据与缓存](technical.md)。通过 HTTPS 或 Nginx 访问时，请核对[反向代理与会话](security.md#反向代理与会话)。

## Python 部署

推荐使用 Python 3.12，与 [Docker 镜像](../Dockerfile)一致。使用虚拟环境安装 [requirements.txt](../requirements.txt) 中的依赖，包括 Flask、Waitress、AlphaFeed、麦蕊、NumPy、pandas、AkShare 和 `pandas_market_calendars`。安装和启动使用同一个解释器，以免系统 Python 缺少 `mairui` 等包。

前端自托管 ECharts 5.5.0 等第三方库。`static/vendor/echarts-5.5.0.min.js` 的来源和 SHA-256 见[第三方库清单](../static/vendor/README.md)。

### Linux 和 macOS

```bash
bash run.sh
```

[run.sh](../run.sh) 会按需创建 `venv/`，检测不到 `alphafeed` 时安装依赖。默认监听 `127.0.0.1:8888`，可用 `bash run.sh 9999 127.0.0.1` 指定端口和地址。升级时请显式更新依赖，停止旧进程后再启动。

```bash
./venv/bin/python -m pip install -r requirements.txt
./venv/bin/python -u server.py
```

### Windows PowerShell

独立部署时可在 Visual 目录创建虚拟环境。已有环境可跳过第一行。

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -u server.py
```

如果主仓库根目录已有 `venv/`，可直接复用。以 `D:\projects\stock_pick\visual` 为例，在该目录执行以下命令。

```powershell
..\venv\Scripts\python.exe -m pip install -r requirements.txt
..\venv\Scripts\python.exe -u server.py
```

## Docker 部署

[Compose 配置](../docker-compose.yml) 要求宿主机上的 `.cache` 和 `data` 已存在。首次部署时，请先按[首次配置](#首次配置)填写 `.env`。在 Linux 上使用普通部署账号创建两个目录，并查看该账号的 UID。

```bash
mkdir -p .cache data
id -u
```

将 `id -u` 输出的数字填入 `.env` 的 `VISUAL_UID`，例如 `VISUAL_UID=1000`。**升级已有部署时应沿用两个目录的属主 UID**，确保容器用户能写入缓存和交易数据库。默认 UID 为 1000。

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f
```

按 `Ctrl+C` 结束日志跟踪。更新代码或依赖后，重新执行 `docker compose up -d --build`。仅修改 `.env` 中的运行时配置，可用 `docker compose up -d --force-recreate` 重新注入。需要停止并移除容器时执行 `docker compose down`，宿主机挂载目录仍保留。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| 端口 | `127.0.0.1:8888` | 仅本机访问 |
| 缓存卷 | `./.cache` | 绑定挂载至 `/app/.cache` |
| 数据卷 | `./data` | 绑定挂载至 `/app/data`，保存 `trades.db` |
| 用户 | `appuser` | 非 root，镜像构建参数 `UID` 取自 `VISUAL_UID` |
| 内存 | `400m` | `mem_limit` 限制容器内存，`memswap_limit` 限制内存和 Swap 合计为 `512m` |
| CPU | 0.8 核 | 避免持续满核触发 VPS 限频 |
| OOM 优先级 | `oom_score_adj=500` | 宿主机全局内存不足时提高容器进程被终止的优先级，降低对 sshd 等服务的影响 |
| 日志 | `json-file` | 单个文件上限为 10 MB，最多保留 3 个文件 |

容器每分钟探测 `/api/health`。`unhealthy` 表示健康检查未通过，`restart: unless-stopped` 在进程退出后才生效。镜像内的 `/app/installed-packages.txt` 记录了构建时安装的包版本。

### 镜像体积与磁盘清理

构建上下文为 Visual 目录。[.dockerignore](../.dockerignore) 排除了 `venv/`、`.venv/`、`.cache/`、`data/`、`.env`、`test/`、`docs/`、`.github/` 和 `*.log` 等文件。新增本机专用的大目录时，同步补充排除规则。尤其注意 `run.sh` 在 Visual 目录创建的虚拟环境，漏掉它曾让 `COPY` 层额外增加约 305 MB。

可用 `docker compose images` 确认镜像名，再查看镜像分层。例如 `docker history mystockvisual-stock-visual:latest`。以下为原部署的参考大小，实际以本机构建为准。

| 层 | 参考大小 |
| --- | --- |
| `python:3.12-slim` 基础层 | 约 130 MB |
| `RUN pip install` | 约 280 MB |
| `COPY --chown` | 约 3 MB |
| `RUN mkdir/chown .cache data` | 约 0 MB |
| **合计** | **约 400 MB** |

维护 [Dockerfile](../Dockerfile) 时保留 `COPY --chown=appuser:appuser . .`，仅对新建的 `.cache` 和 `data` 做非递归 `chown`。在 OverlayFS 上，`chown -R appuser:appuser /app` 会触发整棵目录的复制，额外生成与 `COPY` 层大小相近的一层。

看到 `ERROR: 上下文混入宿主机目录` 时请检查构建目录和 `.dockerignore`。当前检查在 `COPY --chown` 之前执行，只能检查当时的 `/app`，仍需核对排除规则与实际 `COPY` 层大小。

重复执行 `docker compose build` 可能留下 `<none>:<none>` 悬空镜像。先执行 `docker system df -v` 查看占用，确认影响范围后按需选择清理命令。下列操作会影响同一 Docker 守护进程管理的其他项目。

| 命令 | 用途 |
| --- | --- |
| `docker image prune -f` | 清除悬空镜像，不删除卷 |
| `docker builder prune -f` | 清除悬空构建缓存 |
| `docker builder prune -a -f` | 磁盘紧张时清除所有未使用的构建缓存，后续构建可能需要重新安装依赖 |

避免直接执行 `docker system prune -a --volumes`。它还会清理未使用的镜像等资源，并可能删除其他项目未使用的卷。Visual 的 `data` 和 `.cache` 使用宿主机目录绑定挂载。

## 交易日历

[cn_calendar.py](../cn_calendar.py) 按年核对 `pandas_market_calendars==5.7.2` 内置 SSE 的完整 A 股交易日序列。主库缺失或日期有误时，改用随代码发布的 [cn_holidays.txt](../cn_holidays.txt)。两者都要匹配独立保存的年度摘要。目前已核验到 2027 年底，推算年份不视为已公布日历。港美股沿用各自的交易所日历。

### 升级与离线自检

Python 部署需重新安装依赖并重启进程，Docker 部署须重建镜像。以下命令按部署方式选用，[自检脚本](../check_calendar.py) 不访问网络或行情服务。

```bash
# Linux 或 macOS 虚拟环境
./venv/bin/python -m pip install -r requirements.txt
./venv/bin/python check_calendar.py 2027
```

Windows 将 `./venv/bin/python` 换成启动服务的 `.\venv\Scripts\python.exe` 或 `..\venv\Scripts\python.exe`。

```bash
# Docker Compose
docker compose up -d --build stock-visual
docker compose exec -T stock-visual python check_calendar.py 2027
```

自检分别检查主库、备用表和服务入口。2027 年的预期摘要为 `ddbb5cbee26eb837`，全年 243 个交易日，首日为 1 月 4 日。任一来源缺失、校验不符或仍有日期差异时，自检返回非零。部署后再查 `/api/ping`，确认正在服务的进程已加载新版本。

| `calendar_source` | 运行状态 |
| --- | --- |
| `sse` | 使用已核验的主库日期 |
| `local` | 使用已核验的本地日期，正常运行，约 5 分钟后重试主库 |
| `unavailable` | 暂停受影响的任务并告警，保留已有数据查询和状态探测。表损坏等故障会在后续请求中重试 |

当日无法核验时，`/api/ping` 返回 `calendar_paused=true` 和 `is_trading_day=null`。下一开盘日尚未公布时，已核验的当日仍有效，缺失字段留空，见 `calendar_warnings`。正常休市返回 `non_trading`，不会触发日历异常告警。

暂停期间，历史盯市仍可查询已核验的区间。A 股历史缓存未命中时，批量查询截止到所需末日收盘，不拼入今日快照。港美股成交可凭对应日期的未复权日 K 校验，缺少有效成交量或价格超出当日范围时拒绝录入。

暂停和恢复通知按年去重。队列满或入队异常时，下次检查同一年会重试。若暂停通知尚未入队就已恢复，取消待发通知，避免只收到恢复消息。

### 年度维护

1. [上交所发布休市通知](https://www.sse.com.cn/disclosure/dealinstruc/closed/list/)后，按公告在 `cn_holidays.txt` 追加当年休市工作日并注明链接。周六、周日调休上班也不开市。
2. 将 Visual 和使用同一日历的选股机更新到收录该年度的库版本。写入新摘要之前运行 `python check_calendar.py 年份`，此时预期未通过核验。
3. 独立核对公告、全年休市日期、各节后首日和两份结果，再把摘要登记到 `cn_calendar.py` 的 `_VERIFIED`，同步更新年度测试。切勿用推算结果直接生成核验基准。
4. 两端重新运行自检和跨年回归。

## 持仓监控配置

Visual 的外部通知发到钉钉，站内告警可在监控中心查询。除 `AF_API_KEY` 外，在 `.env` 中补充以下两项。

```dotenv
DINGDING_WEB_HOOK_TOKEN=机器人地址中的access_token参数值
DINGDING_BOT_SIGN=机器人加签设置中的密钥
```

两项配置缺一时跳过推送并记录日志，监控继续运行。

- **名称和备注**。趋势线、条件预警和持仓监控卡片统一显示「名称（代码）」，例如「贵州茅台（600519.SH）」。名称为空或只填了代码时，依次用本轮行情、证券资料和名称缓存补齐。都查不到时只显示代码，照常发送。自定义线名和预警备注仅在站内显示。
- **持仓卡片**。按账户、单笔持仓和交易日合并同轮事件。账户按各自最紧急的告警排序，同一账户内优先展示止损和确认退出。同笔持仓的行情只列一次，每页正文最多 4,096 个 UTF-8 字节。
- **吊灯模型**。建仓当日只展示试算价。已有持仓的价格口径待核验时隐藏保护线，保留持有天数和到期提醒。当日有效行情完成校准且快照保存成功后，系统合并补发监控价位。同轮已有这笔持仓的告警时，价位随告警一起发送。历史回放和只读查询不补发。详见[持仓监控规则](trades.md)。
- **数据源告警**。麦蕊返回 429 时仍退避并异步发送通知，按源名每天最多一条。可在 `.env` 用 `SOURCE_ALERT_DISABLED=1` 关闭通知。K 线遇到空数据、异常或超时只在本次请求内回退，后续请求仍按配置顺序尝试。

## 日志

[logger.py](../logger.py) 统一配置 Python 标准库 `logging`。每行格式为 `时间戳 [级别] 模块名 消息`，时间戳固定为北京时间，与容器时区无关。默认输出到标准输出，Docker 下可用 `docker compose logs` 查看。

- `LOG_LEVEL` 支持 `DEBUG`、`INFO`、`WARNING` 和 `ERROR`，默认为 `INFO`。
- 设置 `LOG_FILE` 可额外写入本地文件，`RotatingFileHandler` 在 5 MiB 时轮转，保留 3 份备份。

### K 线慢请求排查

查看 `/api/kline` 响应头 `Server-Timing`。`app` 是路由内耗时，`chart_read`、`disk_read`、`fetch`（含 `src_*`）、`quote`、`indicators` 和 `json` 给出实际执行过的阶段，嵌套阶段无需相加。

若浏览器耗时明显更长，再检查服务器排队、代理和网络。`KLINE_PERF_LOG=1` 可同时记录缓存命中、实际数据源及各阶段耗时。传输压缩和快照性能见[技术细节](technical.md)。

## 内存告警

进程内的 [memguard](../memguard.py) 随服务启动并读取 cgroup 用量。默认达到 75% 时只记录内部警告，达到 90% 时发钉钉紧急通知、清缓存、释放空闲内存并停止因子构建子进程。用量降到约 65% 以下时，只有此前到过 90% 才发恢复通知。

### Linux 宿主机监控

为在容器退出后仍能报告内存不足、Swap 偏高、OOM 和重启风暴，将 [host_memwatch.sh](../scripts/host_memwatch.sh) 与 [host_memwatch_dingtalk.py](../scripts/host_memwatch_dingtalk.py) 部署到宿主机同一目录。脚本使用 Bash 和系统 `python3` 标准库，无需安装项目虚拟环境或在容器内执行。常驻监听账户需要有权运行 `docker events`。

两个入口都优先使用环境变量 `DINGDING_WEB_HOOK_TOKEN` 和 `DINGDING_BOT_SIGN`，缺项从脚本目录上一级的 `.env` 补齐。也可在 cron 和常驻服务环境中分别设置 `HOST_MEMWATCH_ENV` 指向配置文件的绝对路径。凭据缺失时只记录跳过。请只让运行账户读取配置文件。

将下列示例中的 `/path/to/visual` 替换为实际项目目录。用 crontab 每分钟检查一次可用内存和 Swap。

```cron
* * * * * /bin/bash /path/to/visual/scripts/host_memwatch.sh check
```

监听容器事件的 systemd 常驻服务可使用以下配置片段。

```ini
[Service]
ExecStart=/bin/bash /path/to/visual/scripts/host_memwatch.sh events
Restart=always
```

**升级脚本后，请重启宿主机上运行 `events` 的常驻服务。** 仅重建 Visual 容器不会刷新宿主机进程。`check` 在下次 cron 调用时自动使用新版。

| 检查项 | 默认行为 | 环境变量 |
| --- | --- | --- |
| 可用内存和 Swap | 可用内存低于 120 MB 或 Swap 使用率超过 60% 时分别提醒 | `HOST_MEM_AVAILABLE_MB`、`HOST_SWAP_USED_PCT` |
| 容器退出 | 监听 `stock-visual`，同一次 OOM 产生的 `oom` 和 `die(137)` 在 10 秒内只通知一次 | `HOST_WATCH_CONTAINER` |
| 重启风暴 | 600 秒内退出超过 3 次时提醒 | `HOST_RESTART_WINDOW_SEC`、`HOST_RESTART_MAX` |
| 通知冷却 | 内存、Swap 和重启风暴分别冷却 1,800 秒 | `HOST_MEM_COOLDOWN_SEC` |
| 状态目录 | 默认 `/tmp/host_memwatch`，运行账户需有写权限 | `HOST_MEMWATCH_STATE` |
