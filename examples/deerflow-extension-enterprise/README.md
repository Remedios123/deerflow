# DeerFlow 企业接入扩展

基线：上游 `339bd42e2b0ca45acb2d0231d070683f38087cc8`（2026-11-25 main）。
独立扩展负责企业规则，主仓库只提供可选身份适配、无邮箱 OIDC、MCP 拦截器作用域及模型摘要阈值几个通用接缝。不复制旧包的 Agent 调度、逐业务 MCP 探测、固定加密密钥或运行数据。

## 调用链

浏览器 → DeerFlow → Keycloak（CAS）完成登录。应用用户按 provider + subject 绑定，受保护 `employee_id` claim 为工号。无邮箱时，只有显式配置 `email_fallback_domain` 的提供方允许生成内部占位地址；占位邮箱不参与管理员提升。

Gateway 从可信请求取得员工 IP，后端构造 `clientIps`、值为工号的 `userName`、值为 `apex` + 工号的 `userAccount`，调用 resolve。模型目录缓存按 issuer、subject、工号、IP 隔离，TTL 60 秒，最多 256 项。模型密钥只在后端内存和发往批准 NewAPI 地址的 Authorization 头中出现。运行配置只保存经过加密完整性保护的身份引用；模型实际发送请求前重新校验员工、IP、模型、目的地址和输出上限。

DeerFlow 仅加载一个远程 MCP server `registry`，仅向模型提供 `search_registry_tools` 和 `invoke_tool`。独立调用拦截器也拒绝其他远程调用以及个人 MCP 连接，并把当前员工 Keycloak token 作为 Bearer 凭据发送给 Registry。内置文件、任务等工具按上游配置保留。Registry 继续负责业务 MCP 路由、权限和业务凭据。

## 后台任务

后台任务包括聊天后的记忆提取/整理，以及员工创建的定时任务。标题、摘要、子任务则随当前运行继承员工上下文。记忆后端复用上游 DeerMem 的存储、队列和回调，只替换模型依赖，不改其 vendor 源码。

无人值守任务使用**任务所属员工最近一次请求记录的 IP**，浏览器关闭后仍可执行。该 IP 是模型接口的记录参数，允许 `127.0.0.1`；后台不改用调度服务器地址，也不要求后台向已关闭的浏览器取值。注销、用户停用、refresh token 失效或模型撤权后，调用不能回退共享模型。后台执行需要 Keycloak 允许刷新；关闭浏览器与注销授权是两件事。

采用上游 `AUTH_TRUSTED_PROXIES` 规则，优先使用可信 TCP 对端覆盖的 `X-Real-IP`，否则记录 TCP 对端地址。入口代理覆盖该头；不通过浏览器 JavaScript 取网卡地址。IP 不作为本扩展的准入条件，不添加硬编码测试 IP。员工身份始终来自已验证的 SSO 工号。

## 配置和安装

生产参数及 Windows 联调说明见 `deploy/enterprise/README.md`。本分支已固定托管扩展快照与依赖锁，克隆后按锁同步即可安装；不要重复执行 install。以下命令只适用于把示例首次接入尚未安装该扩展的上游副本：

```powershell
uv run --no-sync --project backend deerflow extensions install ./examples/deerflow-extension-enterprise --yes --required
```

此命令使用官方扩展管理器，将本目录快照到 `backend/extensions/sources`，更新 `backend/pyproject.toml`、`uv.lock` 和配置中的 plugins。修改扩展源码后用官方 `extensions upgrade` 重新生成快照，不能只修改示例目录然后沿用旧运行包。

配置进程变量：

```text
DEER_FLOW_IDENTITY_ADAPTER=deerflow_enterprise.gateway:EnterpriseIdentityAdapter
DEER_FLOW_ENTERPRISE_CONFIG=<绝对路径>/enterprise.json
DEER_FLOW_CREDENTIALS_KEY=<每个部署独立生成并持久保存的 Fernet key>
GATEWAY_WORKERS=1
DEER_FLOW_MULTI_INSTANCE=false
```

首版仅支持**一个 Gateway 实例、一个 worker**。Frontend、Gateway、数据库、Redis 分容器不等于多个 Gateway 副本。OIDC access/refresh token 和最近可信 IP 使用上游部署密钥加密持久化，NewAPI key 不写入该存储。密钥备份必须与数据备份配套。

## 必须现场确认的契约

- 独立 Keycloak client、精确回调、`employee_id` mapper、CAS 默认身份提供方、refresh/offline_access 策略及 Registry audience。员工不能自行编辑受保护工号属性。
- Registry 的实际部署路径：参考包为 `/airegistry-tools/mcp`，源码示例为 `/mcpgw/mcp`，不能靠猜测确定。
- 工具发现使用单独的最小权限机器凭据，仅允许 initialize/tools/list；实际两项 tools/call 必须再次按员工 Bearer 鉴权。不得用具备业务执行权限的共享管理员 token 代替发现账号。
- resolve 的正式 URL 与 Host 由私有配置指定；覆盖 Host 不会改变 TLS SNI/证书校验域名，默认不覆盖。
- NewAPI 返回地址的主机白名单、TLS 信任和 HTTP Chat Completions `/v1/chat/completions`；IP 字段仅记录。DeerFlow 展示 `modelName`，向 NewAPI 发送 `modelId`。供应商端点或别名由 NewAPI 渠道处理。

模型返回 401/403 时清掉当前员工目录缓存，下一次操作重新解析。失败的生成与工具调用不自动重放，避免流式部分输出和写工具的不确定重复执行。接口不可用时不会使用其他员工或共享模型密钥兜底。

测试均使用模拟传输；尚未在企业内网完成 CAS、Registry、resolve 和 NewAPI 的真实联调。Windows 功能验收与 Linux 容器隔离验收分开记录。
