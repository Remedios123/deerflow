# 企业部署与联调

代码基线和行为见 `examples/deerflow-extension-enterprise/README.md`。当前优先完成 Linux 完整功能服务器部署，Windows 验收延后。Linux 操作入口及镜像策略见 [服务器部署](linux/README.md)，不要直接执行网关包中针对另一台主机的安装脚本。

## Windows 测试包

在新目录解压运行包，路径结构：

```text
deerflow-enterprise-win64/
  deploy/enterprise/windows/    初始化、检查、启动、停止脚本
  source/                      固定的后端、技能和上游配置模板
  runtime/                     Python、Node、Nginx、tokenizer 缓存
  frontend/                    本机 Windows 编译的 standalone 产物
  manifest.json                文件 SHA256 清单
  config/                      在目标机初始化产生，不能放进公共交付包
  data/  logs/  run/            启动后产生
```

不需要在目标机安装 Python/Node/uv/pnpm，不执行依赖安装或构建。需要 Windows x64 和允许启动普通用户进程的策略。若应用控制策略阻止随包运行时，应把实际拦截交给管理员处理，不能靠在线临时安装规避。

```powershell
.\deploy\enterprise\windows\Initialize.ps1
# 编辑 config\site.env、config\enterprise.json，确认域名、回调和 Registry 路径。
.\deploy\enterprise\windows\Check.ps1
.\deploy\enterprise\windows\Start.ps1
# 需要从员工电脑直接访问测试机时，先完成本地管理员初始化，再按网络策略使用：
.\deploy\enterprise\windows\Start.ps1 -BindHost 0.0.0.0
.\deploy\enterprise\windows\Stop.ps1
```

默认入口 `127.0.0.1:2028`，Gateway `127.0.0.1:8102`，Frontend `127.0.0.1:3101`。避开旧版 2027/8101/3100，不停止其他进程。生产前端重写已在构建时固定指向 8102，不能仅改运行环境变量就随意更换这个端口。

首次配置在目标机生成全新 `secrets.env`。保留配置和 data 才能恢复已有会话及加密 refresh token，不能每次重启重新生成密钥。配置中的环境文件使用 `NAME=value`，不加引号和行尾注释；日志不得贴出密钥。初始化脚本不覆盖已有 config.yaml。

Keycloak 建立独立测试 client，回调精确匹配 `KEYCLOAK_REDIRECT_URI`。测试机访问入口、`DEER_FLOW_PUBLIC_ORIGIN`、`GATEWAY_CORS_ORIGINS` 和回调必须一致。通过 HTTPS 代理时由代理覆盖 X-Real-IP，并配置 AUTH_TRUSTED_PROXIES。IP 只用于记录，允许 localhost 返回的 `127.0.0.1`，无需为了模型接口记录强制使用 LAN 地址；员工工号仍取自 SSO。


`enterprise.json.registry_url` 和 site.env 的 REGISTRY_MCP_URL 必须一致。参考网关包路径为 `/airegistry-tools/mcp`，仍需现场核实。发现 client 必须只允许 initialize/tools/list；执行始终使用员工 token。resolve Host 覆盖默认关闭，只有实际接口验证需要时才在 enterprise.json 填正式服务要求的 Host，同时验证 URL 域名证书。

Windows 使用上游 LocalSandboxProvider，主机 bash 默认不可用；此阶段检验 SSO、模型和 MCP，不算 Linux 容器隔离验收。Windows Stop.ps1 用进程停止结束后端，不能据此认定后台记忆队列已优雅清空；生产阶段验证 Linux SIGTERM 和队列排空。

Windows Nginx 仅作功能验收入口，官方对其平台限制见 [Windows 文档](https://nginx.org/en/docs/windows.html)。运行包固定从 [官方下载页](https://nginx.org/en/download.html) 获取的 1.31.10，记录下载包 SHA256；不把 Windows 测试入口当 Linux 生产代理。

## 内网验收顺序

1. 检查 /health/ready 和三项进程日志；完成本地管理账号初始化，避免未初始化入口对员工网段开放。
2. 无邮箱员工完成 CAS 登录和重复登录，工号来自受保护 claim；A/B 两名员工各自获取模型列表，互相不可见对方密钥。
3. 分别执行最小对话、子任务、标题与摘要；确认 Registry 只有 search_registry_tools/invoke_tool 两项远程工具且调用带当前员工身份。
4. 调用模型并检查记录的 IP；改变 IP 应重新解析员工目录，IP 本身不作为准入条件。撤销模型或吊销 key 后确认拒绝且不回退共享模型。401/403 清缓存，不自动重放生成或写工具。
5. 关闭浏览器，检验记忆整理及一个定时任务使用该员工最近可信 IP；随后注销或停用员工，确认新调用失败。关闭浏览器不等于注销 SSO。
6. 重启应用，确认历史、文件、OAuth 加密凭据恢复；Linux 另验容器沙箱和断网后首次创建沙箱。

## Linux 目录与离线准备

```text
/data/deerflow/
  incoming/     堡垒机上传包与 SHA256
  releases/     每个版本完整源码和部署脚本
  current       指向当前 release
  config/       config.yaml、extensions_config.json、enterprise.json、env、TLS
  data/         应用运行目录、数据库、Redis 与 sandbox 数据的明确子目录
  images/       固定镜像离线导出包与清单
  logs/         日志
  backups/      配置、数据库、运行数据及加密密钥的恢复点
```

Linux 从上游 `docker/docker-compose.yaml` 生成独立实例 Compose，加入企业环境、配置、HTTPS、PostgreSQL 和显式 DooD socket；保留上游文件。第一阶段一个 Gateway worker；多容器不需要改成多副本。AIO 沙箱按线程创建容器，不能用 Windows 本地沙箱验收代替。

外网窗口内选择目标服务器原生构建或本机 WSL 构建，先确认 OS/CPU 架构、磁盘、内存、Docker/Compose、证书和内网 DNS。镜像列表必须包括 frontend、企业 gateway、nginx、PostgreSQL、Redis 和 AIO 沙箱镜像，固定版本/digest；离线包包含首次创建沙箱需要的镜像及依赖。不得只验证已存在的 sandbox 容器重启。

本机 Windows 编译产物只交给 Windows；Linux 镜像使用官方 Linux amd64 镜像。目标服务器已确认 Ubuntu amd64、/data 独立数据盘、sudo 权限及 Docker 尚未安装，脚本采用 /data/docker、/data/containerd 和以上应用目录，不修改另一台服务器上的现有网关。

代码仓库只提供通用模板。正式 Keycloak、Registry、CAS/UC、模型授权地址与主机白名单由私有配置提供；生产登录沿用现有网关的正式 CAS，不配置 UAT。

企业入口由生成的 Nginx 配置把精确路径 `/` 临时重定向到 `/login`，员工无需经过项目介绍页或 Get Started。`/api`、SSO 回调、分享和其他路径沿用上游规则。首次管理员初始化仍由部署人员完成；登录后的去向由上游登录页处理。原 Nginx 模板和 Next.js 首页均保持不变。
Linux 生成入口配置：`python deploy/enterprise/render_nginx.py --source docker/nginx/nginx.conf --output /data/deerflow/config/nginx.conf`，企业 Compose 将该文件挂载到 Nginx 模板路径。
