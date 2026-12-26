# 账号、会话与反向代理

[返回 README](../README.md) · [部署与运维](deployment.md) · [API 参考](api.md)

## 管理员与普通用户

在 Visual 目录的 `.env` 中设置 `ADMIN_USERNAME` 和 `ADMIN_PASSWORD`。启动时，[应用](../app.py)读取这两项配置。

- 数据库中还没有管理员时，应用创建首个管理员。缺少任一配置时无法完成初始化。
- 已有同名管理员时，应用同步口令。修改配置后需让进程重新读取环境变量，口令变更会使旧口令和旧会话失效。使用 Compose 时请[重新创建容器](deployment.md#docker-部署)。
- 如果用户名已被普通用户占用，或已有其他管理员，应用会记录警告。更改用户名无法提升普通用户权限或创建第二个管理员。

系统关闭了公开注册。管理员在「用户管理」中查看、新增或删除普通用户，重置密码并设置持仓监控。普通用户也可以在[监控中心](features.md#监控中心)切换自己的参与状态，跨账号查看持仓仍需管理员权限。

## 会话与 CSRF

[交易数据库](trades.md)位于 `data/trades.db`，首次运行自动创建。`data/` 不纳入版本控制。用户口令采用 PBKDF2-SHA256 和独立随机盐，迭代 200,000 次。SQLite 的 `sessions` 表直接保存会话令牌，请限制数据库及备份的读取权限。

1. 登录成功后，服务端用 `secrets.token_hex(32)` 生成令牌。Flask 通过 `set_cookie` 下发 `session`，有效期 30 天，设有 `HttpOnly` 和 `SameSite=Lax`。每次请求都通过数据库校验会话。
2. 浏览器首次访问首页、HTML 页面或 `/api/auth/me` 时，服务端会补发可由脚本读取的 `csrf_token` Cookie。登录成功后会更新此值。
3. 浏览器调用 `POST`、`PUT`、`DELETE` 接口时，[前端请求模块](../static/js/api.js)把该值同时写入 `X-CSRF-Token` 请求头。登录和登出在尚无 CSRF Cookie 时允许通过，已有 Cookie 时也要校验。缺少登录态的受保护请求返回 `401`，CSRF 校验失败返回 `403`。

周频策略的服务接口 `GET /api/weekly/snapshot` 和 `POST /api/weekly/results` 使用独立的服务凭据。详见[周频策略账户](trades.md#周频策略账户)。

## 速率限制

[安全模块](../security.py)为单个服务进程的 API 请求设置全局令牌桶，默认每分钟补充 120 个令牌。超限返回 HTTP `429`。健康检查 `/api/health` 不消耗此额度。行情供应商另有[取数限额](alphafeed-limits.md)。

登录请求还按客户端 IP 限流。单个用户名累计失败 5 次后锁定 15 分钟。经代理访问时，客户端地址的判定取决于以下配置。

## 反向代理与会话

Waitress 默认监听 `localhost`。通过 HTTPS 访问时，请在 Visual 的 `.env` 中设置 `VISUAL_SECURE_COOKIES=1`，让会话和 CSRF Cookie 带上 `Secure`。

如需按实际客户端 IP 限制登录请求，将 `VISUAL_TRUSTED_PROXY` 设为 **Waitress 直接连接的可信代理 IP**。同机原生部署通常是 `127.0.0.1`，Docker 桥接部署应核对网关地址。未设置时，服务按直连对端的 IP 限流。

Nginx 转发页面、API 和 SSE 时均应覆盖以下请求头。若由前置 CDN 终止 TLS，先在 Nginx 中按受信任的 CDN 节点地址还原客户端 IP，并使用 HTTPS 回源。

```nginx
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Forwarded-Proto $scheme;
```

公开的 `/api/health` 返回健康状态，仅登录管理员可查看诊断明细。镜像内的 `/app/installed-packages.txt` 记录了构建时安装的包版本。JSON 压缩和 SSE 转发配置见[技术细节](technical.md)。

## 同源访问与静态资源

- **CORS**　前端使用同源请求，服务默认不放开跨域访问。
- **Content-Security-Policy**　所有响应均带 CSP。脚本和样式允许 `'self'` 和 `'unsafe-inline'`，以兼容页面内联代码。ECharts 等库由 [static/vendor/](../static/vendor/) 自托管，不加载第三方脚本源。
- **缓存**　带版本号的第三方静态资源返回 `public, max-age=31536000, immutable`，HTML 和其他静态资源（如 `/js/*.js`）返回 `no-store`。

## SQL、日志与错误脱敏

[交易模块](../trades.py)使用带 `?` 占位符的参数化查询传入用户数据。[日志模块](../logger.py)对 `password`、`token`、`api_key` 等字段脱敏，接口通过 `sanitize_error` 过滤错误信息中的敏感片段。

分享日志前请检查第三方库的重试警告。麦蕊请求的 URL 路径可能包含密钥，导出测试输出时也应遮盖这部分内容。
