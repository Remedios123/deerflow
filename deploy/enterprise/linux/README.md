# Linux 完整功能部署

面向 Ubuntu amd64、已挂载 `/data`、普通部署账号具备 sudo 权限的单机服务器。使用一个 Gateway worker，前端、Gateway、Nginx、PostgreSQL、Redis 分容器，AIO 按线程创建沙箱容器。Windows 部署延后；不以关闭模型功能的模式替代完整服务器部署。

## 镜像来源

| 组件 | 处理 |
| --- | --- |
| Frontend | 校验官方 `ghcr.io/bytedance/deer-flow-frontend:sha-4223e07`，复用其依赖构建企业登录页和工作区 |
| Gateway | 基于官方后端 `sha-4223e07` 的固定 digest，只叠加修改后的 backend、企业扩展和依赖锁 |
| Nginx | `public.ecr.aws/docker/library/nginx:1.31.2-alpine`，挂载生成的 HTTPS 配置，不重打镜像 |
| PostgreSQL / Redis | 官方 `postgres:17-alpine`、`redis:7-alpine` 的 ECR public 副本，不重打镜像 |
| AIO 沙箱 | 上游推荐的 `enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:1.11.0`，不重打镜像 |

官方前后端镜像的 OCI manifest、amd64 架构及 revision 已核对，记录在 `upstream-images.json`。当前代码基线为 `339bd42`；与镜像提交 `4223e07` 的前端差异仅 4 篇内置文档，应用代码和依赖锁一致。企业后端仍使用本分支完整后端源码及锁文件。镜像实际下载和容器启动需在构建机执行验证。

不使用滚动 `latest` 或 `nightly`。Nginx 沿用上游固定版本，避免旧 Docker/kernel 上较新 musl 的 pwritev2 问题。ECR 不代理 GHCR 或 AIO 仓库；某一仓库可达不代表其他仓库可拉取。

## 目录

```text
/data/docker/                     Docker 数据
/data/containerd/                 containerd image store
/data/deerflow/
  incoming/                      上传包、SHA256
  releases/<版本>/               源码与部署脚本
  current -> releases/<版本>      成功启动后切换
  config/                        私有实例配置、环境、TLS
    tls/fullchain.pem
    tls/private/privkey.pem
  data/{gateway,skills,postgres,redis}/
  images/<版本>/                 离线镜像、镜像清单和 SHA256
  logs/                          构建日志（运行日志由 Docker local driver 管理）
  backups/                       配置、数据库、密钥、运行数据恢复点
```

## 外网窗口内安装和构建

把源码包解压到独立 release 目录，再从该目录执行。以下域名是占位示例，请换成实际站点。脚本不连接或修改其他网关服务器。

```bash
cd /data/deerflow/releases/<版本>
bash deploy/enterprise/linux/install-runtime.sh prepare-docker --aliyun
bash deploy/enterprise/linux/install-runtime.sh check
bash deploy/enterprise/linux/deploy.sh build
bash deploy/enterprise/linux/deploy.sh init https://agents.example.org
```

Docker CE 默认采用阿里云 Ubuntu 仓库，检查当前 codename 的 InRelease；也支持 `--official` 和含五项 Docker `.deb` 的本地目录。安装前分别配置 `/data/docker` 与 `/data/containerd`，systemd 设置 `RequiresMountsFor=/data`。已有不同 Docker/containerd 配置会停止，不自动卸载或覆盖。

企业前后端基于已发布的官方镜像。前端用已有依赖重新编译企业页面，后端只叠加企业代码及依赖。Python 需要新增下载时，可显式传入 `UV_INDEX_URL=https://mirrors.aliyun.com/pypi/simple bash deploy/enterprise/linux/deploy.sh build`；依赖仍由 `uv sync --locked` 校验。宿主 Ubuntu 软件源、Docker CE 源、容器镜像仓库和 Python 源各自独立。GHCR 不通时应在另一台获准的 Linux/WSL 构建机准备相同镜像，不能把 ECR 地址套用到 GHCR。

## 填写实例配置

`init` 生成全新部署密钥及数据库口令，保存在私有 `config/secrets.env`，不会覆盖已有 `config.yaml`。重启、升级和恢复时保留它；丢失 Fernet key 无法解密现有员工 refresh token。环境文件使用不带引号的 `NAME=value`，不要添加行尾注释。

编辑 `config/site.env` 与 `config/enterprise.json`：正式 Keycloak issuer、独立 DeerFlow client secret、Registry URL/发现凭据、模型授权接口和 NewAPI 主机白名单。生产 CAS 沿用现有网关正式环境。`resolve_host_header` 默认 `null`，仅接口实际需要时设置，保持 TLS 证书域名验证。模型 IP 字段仅记录，允许 `127.0.0.1`，员工身份来自受保护工号 claim。

在现有 Keycloak realm 建立**一个**独立 DeerFlow confidential client，所有员工共用应用注册，各有用户会话。启用标准授权码流及 PKCE S256，精确登记 `https://站点域名/api/v1/auth/callback/mcp-gateway` 和站点 Web Origin。`mcp-gateway` 是 DeerFlow 的 provider alias，不是 client ID。沿用正式 CAS 身份提供方；启用 `profile`、现有 `basic` audience scope、受保护的 `cas-employee`/工号 mapper 和所需 offline_access。确保 ID token 中 `employee_id` 是工号，用户不能自行改该属性，邮箱可以缺省。Registry token audience 应符合现有网关校验。

DeerFlow 新签发的登录凭证自签发起有效 48 小时。上线前已签发的凭证继续使用原有到期时间，升级时保留现有 JWT 签名密钥。

Registry 发现使用独立机器 client，只应允许 initialize/tools/list；业务 tools/call 始终使用当前员工 Bearer。该最小权限策略需要在现有网关确认；不要用共享管理员业务执行凭据代替。不要运行旧网关中硬编码另一个 client/回调地址的脚本覆盖原有 client。

将现有网关使用的有效 TLS fullchain 和私钥通过私有渠道放到 `config/tls/` 指定路径。证书应覆盖 DeerFlow 域名，DNS 指向此服务器；证书、私钥、实例 env 和模型密钥不放公共源码仓库。默认只映射 HTTPS 443；数据库、Redis、Gateway、前端无宿主端口，不占用已有 5433。

## 检查与启动

```bash
bash deploy/enterprise/linux/deploy.sh check
bash deploy/enterprise/linux/deploy.sh up
bash deploy/enterprise/linux/deploy.sh status
bash deploy/enterprise/linux/deploy.sh logs gateway
```

`check` 验配置占位项、精确回调、Registry 地址一致性、证书有效期/域名/公私钥匹配、Compose 与镜像存在性，不联系企业模型 API。`up` 用 `--pull never` 启动；入口 `/` 直接重定向 `/login`。Nginx 自身终止 TLS 并覆盖员工 IP/协议头，Gateway 只信任内部 nginx 对端。首次管理员初始化由部署人员在受控入口完成，再开放员工访问。

完整包默认保留模型、Registry、后台记忆和定时任务。接口暂时不可达时仍可测 CAS、工号、邮箱可选、登录状态及账户接口；模型目录/运行会明确失败，不回退共享 key。恢复接口连通后继续模型/MCP 联调，不需要改部署模式。

AIO 使用上游 DooD 方式，Gateway 挂载 Docker socket，具备创建容器的宿主机权限；沙箱容器按线程分开，生产部署需按这一信任边界管理 Gateway。新部署的 `sandbox.replicas` 为 4，是每个 Gateway 进程中活跃与空闲沙箱总数的软目标。创建新容器时，达到该值会优先清理最早释放的空闲容器；并发任务仍可创建容器，实际数量可能超过 4。空闲清理仍由 `sandbox.idle_timeout` 控制，默认 600 秒。数据和技能目录在宿主与容器映射保持一致。

新部署默认关闭 Agent 自主创建和修改技能的功能。已有部署可先备份 `/data/deerflow/config/config.yaml`，再在现有 YAML 段落内修改这两个值。技能扫描由 `skill_scan` 单独配置。

```yaml
skill_evolution:
  enabled: false
sandbox:
  replicas: 4
```

已有实例在维护窗口内仅重建 Gateway，使容器重新挂载修改后的配置文件。

```bash
sudo docker compose --project-name deerflow-enterprise \
  --env-file /data/deerflow/config/site.env \
  --env-file /data/deerflow/config/secrets.env \
  --env-file /data/deerflow/config/images.env \
  -f /data/deerflow/config/compose.yaml \
  up -d --no-deps --pull never --force-recreate --wait --wait-timeout 180 gateway
```

## 断网前留存

```bash
bash deploy/enterprise/linux/deploy.sh export-images
```

导出六类完整运行镜像，包括未创建过的 AIO 沙箱镜像，附 images.env、Docker image metadata 和 SHA256。企业镜像已预取 cl100k/o200k tokenizer。此包是已有 Docker 主机的应用离线恢复包，不等同于包含所有 Ubuntu 系统依赖的裸机离线安装包。

恢复时先在 `images/<版本>` 执行 `sha256sum -c SHA256SUMS`，再 `gzip -dc images.tar.gz | sudo docker load`；恢复配套源码、config、数据库、数据和密钥，镜像清单与源码版本保持一致。不要重跑 `init` 生成新密钥。`up` 不访问外部镜像仓库。

断网验收至少覆盖：重启全部服务、首次创建新沙箱、历史/上传文件恢复、CAS、两名员工的模型隔离、Registry 搜索/调用、浏览器关闭后的记忆及定时任务、注销/停用后的拒绝。仅验证旧沙箱重启不算离线首次使用通过。

## 从 SkillHub 提供企业技能

启用个人空间与企业技能目录分流时，先升级 SkillHub 后端并完成数据库迁移，再升级 DeerFlow Gateway 和前端。两类目录在 SkillHub 端分别搜索、鉴权和分页。DeerFlow 会检查 SkillHub 返回的范围确认，旧 SkillHub 仍运行时会提示目录不可用。

在测试环境先更新 SkillHub 后端与 DeerFlow Gateway、前端。DeerFlow 镜像沿用本指南的构建及离线交付流程。SkillHub 继续使用 `v0.2.28-geehy.1` 目录。SkillHub 的镜像在能访问构建依赖的 Linux amd64 机器上准备，在生产服务器离线导入。

```bash
cd /path/to/skillhub
docker build --platform linux/amd64 \
  --secret id=maven_settings,src=server/.mvn/settings.xml \
  --label com.geehy.skillhub.upstream-revision=b81af32f145c393c03051865031eae7bfbeaafa4 \
  -f server/Dockerfile -t local/skillhub-server:v0.2.28-geehy.1-deerflow server
docker save local/skillhub-server:v0.2.28-geehy.1-deerflow | gzip -1 > skillhub-deerflow-server.tar.gz
sha256sum skillhub-deerflow-server.tar.gz > skillhub-deerflow-server.SHA256SUMS
```

通过堡垒机上传这两个文件和 SkillHub 仓库中的 `deploy/enterprise/linux/install-deerflow-server.py` 到 `/data/skillhub/incoming/`。现有的 SkillHub 登录补丁文件、镜像、数据库、技能和登录期限由原部署管理。

```bash
cd /data/skillhub/incoming
sha256sum -c skillhub-deerflow-server.SHA256SUMS && \
  sudo docker load -i skillhub-deerflow-server.tar.gz && \
  python3 install-deerflow-server.py
```

安装器保留现有登录页配置，输出回退备份目录。保留上游后端镜像及输出的四个文件。回退时把备份里的 `compose.override.yml`、`deployment.py` 放回当前发布目录的 `deploy/enterprise/linux/`，把 `images.env`、`images.jsonl` 放回 `/data/skillhub/images/v0.2.28-geehy.1/`，执行现有 `deploy.sh up`。

在 Keycloak 的 **DeerFlow confidential client** 专用 client scope 添加 Audience mapper，Access token 专用值设为 `skillhub-deerflow`。保持现有正式 CAS 和 Registry mapper。编辑 `/data/skillhub/config/site.env`，把 `YOUR_DEERFLOW_CLIENT_ID` 换成正式 DeerFlow client ID。

```dotenv
SKILLHUB_ENTERPRISE_BEARER_ENABLED=true
SKILLHUB_ENTERPRISE_BEARER_AUDIENCE=skillhub-deerflow
SKILLHUB_ENTERPRISE_BEARER_AUTHORIZED_PARTY=YOUR_DEERFLOW_CLIENT_ID
```

```bash
bash /data/skillhub/current/deploy/enterprise/linux/deploy.sh up
```

在 DeerFlow 的 `/data/deerflow/config/enterprise.json` 增加以下配置，先在试点实例打开 `enabled`，再重启 Gateway 并确认两边的试点员工使用同一企业账号。旧 DeerFlow 会话如还没有新的 audience，员工退出并重新企业登录。SkillHub 未建档的员工按「开通 SkillHub」走现有审批流程。

```json
{
  "skillhub": {
    "enabled": true,
    "base_url": "https://mcpgateway.geehy.com/skillhub",
    "cache_max_bytes": 10737418240,
    "cache_idle_seconds": 604800
  }
}
```

试点先验证 DeerFlow 当前技能扫描策略能通过。配置为扫描异常时拒绝的实例，需要按现有技能上传流程配置可用的审核模型。试点使用两名同权限员工和一名非成员。验证目录、首次并发使用、旧版本撤回、移出命名空间、临时不可用及恢复会话。关闭 `skillhub.enabled` 并重启可停止 DeerFlow 侧入口和运行加载。共享缓存位于 DeerFlow 的持久数据目录，启动和每日按配置清理。
