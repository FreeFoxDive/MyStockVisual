# Visual — 本地股票 K 线可视化

[![Tests](https://github.com/FreeFoxDive/MyStockVisual/actions/workflows/visual-test.yml/badge.svg?branch=master)](https://github.com/FreeFoxDive/MyStockVisual/actions/workflows/visual-test.yml)
[![Docker Build](https://github.com/FreeFoxDive/MyStockVisual/actions/workflows/visual-docker.yml/badge.svg?branch=master)](https://github.com/FreeFoxDive/MyStockVisual/actions/workflows/visual-docker.yml)

Visual 是一款可在本地部署的股票行情与交易记录工具，基于 Flask、Waitress 和 ECharts 5，支持 AlphaFeed 和麦蕊数据源。你可以查看实时行情和多周期 K 线，画线复盘、筛选标的、记录交易并监控持仓。

- **行情与复盘**　[功能指南](docs/features.md) · [画线](docs/drawing-mode.md) · [缠论折线](docs/chan-drawing.md) · [缠论判定规则](docs/chan-analysis.md) · [MACD 背驰](docs/macd-ellipses.md) · [复盘](docs/reviews.md) · [历史数据导入](docs/review-history.md)
- **选股与交易**　[条件选股](docs/screener.md) · [因子库](docs/factors.md) · [交易记录与持仓监控](docs/trades.md)
- **开发与运维**　[API 参考](docs/api.md) · [技术细节](docs/technical.md) · [AlphaFeed 限额](docs/alphafeed-limits.md) · [部署与运维](docs/deployment.md) · [安全与反向代理](docs/security.md) · [已知问题](docs/known-issues.md)

## 项目部署

在包含 `server.py` 的 Visual 目录下执行命令。按[首次配置说明](docs/deployment.md#首次配置)新建或补充 `.env`，替换以下占位值。管理员用户名须为 2–32 个字符，密码至少 6 个字符。

```dotenv
AF_API_KEY=你的行情密钥
ADMIN_USERNAME=管理员用户名
ADMIN_PASSWORD=你的管理员密码
```

任选一种方式启动后，打开 [http://localhost:8888](http://localhost:8888)，使用上述管理员账号登录。

### Python

推荐使用 Python 3.12，与 Docker 镜像一致。

**Windows PowerShell**

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -u server.py
```

**Linux / macOS**

```bash
bash run.sh
```

### Docker Compose

在 Linux 上用普通部署账号运行 `id -u`，把输出的数字填入 `.env` 的 `VISUAL_UID`（例如 `VISUAL_UID=1000`），再执行以下命令。

```bash
mkdir -p .cache data
docker compose up -d --build
```

更新、日志和停止命令见 [Docker 部署](docs/deployment.md#docker-部署)。

## 项目结构

```text
visual/
├── server.py             # Waitress 启动入口
├── app.py                # Flask 应用与后台任务
├── api/                  # HTTP 接口与行情推送
├── static/               # 页面、样式、脚本与本地依赖
├── market.py             # 行情数据与缓存
├── feed.py               # AlphaFeed 接口
├── factors.py            # 选股因子库
├── trades.py             # 交易记录与账户
├── monitor.py            # 持仓监控与告警
├── scripts/              # 运维脚本
├── deploy/               # 反向代理配置
├── test/                 # 自动化测试
├── docs/                 # 专题文档与模块索引
├── requirements.txt      # Python 依赖
├── run.sh                # Linux / macOS 启动脚本
├── Dockerfile            # 镜像构建
└── docker-compose.yml    # 容器部署
```

各模块的职责见[模块索引](docs/technical.md#模块索引)。
