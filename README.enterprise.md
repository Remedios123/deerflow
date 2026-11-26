# 企业内部部署

基线为 2026-11-25 获取的官方提交 `339bd42e2b0ca45acb2d0231d070683f38087cc8`。官方 Git 历史与 `upstream` 来源保留，企业规则集中于独立扩展，便于合并上游更新。

- 通过现有 Keycloak / CAS 单点登录，邮箱可选，工号使用受保护的 `employee_id` claim。
- 按员工获取模型目录，记录请求 IP，在后端发送请求时注入密钥，并检查输出上限及账号状态。IP 是记录参数，允许 `127.0.0.1`。
- 仅直接调用 Registry 的 `search_registry_tools`、`invoke_tool` 两项远程工具；业务 MCP 路由和凭据由网关处理。
- 后台记忆与定时任务使用所属员工最近可信请求的 IP 建立模型上下文，浏览器关闭后仍可执行。
- 企业 Nginx 入口 `/` 直接进入 `/login`，无需项目介绍页或 Get Started。

[扩展设计与配置](examples/deerflow-extension-enterprise/README.md) · [部署总览](deploy/enterprise/README.md) · [Linux 服务器部署](deploy/enterprise/linux/README.md)

优先部署 Linux 完整功能版本，Windows 验收延后。Linux 沿用上游多容器结构，首版保持一个 Gateway 实例、一个 worker，使用 PostgreSQL、Redis 和按线程创建的 AIO 容器沙箱。前端与 Gateway 复用已核对的上游基础镜像，再构建企业修改。Nginx、数据库、Redis、沙箱镜像直接拉取，断网前导出完整运行镜像集合。

本仓库已经通过官方扩展管理器固定 `backend/extensions/sources/deerflow-extension-enterprise`、依赖组及 `uv.lock`；部署构建从这个快照安装。初始化配置时，将 `deploy/enterprise/config.overlay.yaml` 合并到对应上游配置，不能直接用上游示例的共享模型密钥替代企业授权流程。

智能体入口由 `agents_api.enabled` 控制。企业登录通过 `identity_provider_hint` 选择 Keycloak 中的正式 CAS。管理员模型列表为空，可直接管理配置。模型高级模式按 `enterprise.json` 的 `model_reasoning` 配置，仅对已获授权且配置了推理能力的模型生效。

公开仓库只包含源码和通用模板。正式服务地址、主机白名单、Keycloak client secret、部署密钥、凭据和运行数据应保存于私有实例配置。生产登录使用现有网关的正式 CAS 环境。

本地验证包含企业授权回归、OIDC 与摘要测试、严格阻塞 I/O 检查，以及 Windows 运行包的后端/数据库、前端资源、Nginx 和 PowerShell 预检。真实内网链路和 Linux 离线沙箱创建需由部署环境验收；上游完整测试结果按实际运行情况另行记录，不将本地模拟通过等同于内网端到端通过。
