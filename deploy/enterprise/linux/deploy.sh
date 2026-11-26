#!/usr/bin/env bash
# One host / one Gateway worker; explicit images, external configuration/data.
set -euo pipefail
umask 077
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd -P)
home=${DEERFLOW_HOME:-/data/deerflow}
stop() { printf '停止：%s\n' "$1" >&2; exit 1; }
[[ $home == /data/* && $home != *:* && $home != *' '* && $home != *'..'* ]] || stop 'DEERFLOW_HOME 必须是 /data 下的独立绝对目录。'
docker=(sudo docker)

read_env() {
  local file=$1 name value
  [[ -f $file ]] || stop "缺少配置：$file"
  while IFS='=' read -r name value || [[ -n $name ]]; do
    [[ -z $name || $name == \#* ]] && continue
    [[ $name =~ ^[A-Z][A-Z0-9_]*$ && $value != *$'\r'* ]] || stop "环境文件格式错误：$file"
    export "$name=$value"
  done < "$file"
}

host_check() {
  [[ $EUID != 0 ]] || stop '请用普通部署账号运行，Docker 命令通过 sudo 执行。'
  mountpoint -q /data || stop '/data 未挂载。'
  sudo -n true || stop '需要 sudo 权限。'
  [[ $(uname -m) == x86_64 ]] || stop '此包固定为 Linux amd64。'
  "${docker[@]}" info >/dev/null
  mkdir -p "$home"/{incoming,releases,config,data,images,logs,backups}
  mkdir -p "$home/data/"{gateway,skills} "$home/config/tls/private"
  chmod 700 "$home/config" "$home/config/tls" "$home/config/tls/private"
}

build_images() {
  host_check
  command -v python3 >/dev/null || stop '需要宿主机 python3，仅使用标准库生成 Dockerfile。'
  local release revision backend frontend frontend_base base_digest base_image name
  release=$(basename "$source_dir")
  [[ $release =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || stop 'release 目录名不能含空格或特殊字符。'
  revision=$(git -C "$source_dir" rev-parse HEAD 2>/dev/null || cat "$source_dir/enterprise-release.txt")
  backend="deerflow-enterprise-gateway:$release"
  frontend="deerflow-enterprise-frontend:$release"
  frontend_base=ghcr.io/bytedance/deer-flow-frontend:sha-4223e07
  base_digest=sha256:faf7a74eec4a3897dd32cef8abcd38858fded47560661813970e05981e35d7da
  base_image="ghcr.io/bytedance/deer-flow-backend@$base_digest"
  mkdir -p "$source_dir/.enterprise-build"
  python3 "$source_dir/deploy/enterprise/linux/prepare_build.py" --source "$source_dir" --output "$source_dir/.enterprise-build"
  # Unmodified images are pulled, never rebuilt. GHCR is independent of ECR.
  for name in "$base_image" "$frontend_base" public.ecr.aws/docker/library/nginx:1.31.2-alpine public.ecr.aws/docker/library/postgres:17-alpine public.ecr.aws/docker/library/redis:7-alpine enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:1.11.0; do
    "${docker[@]}" pull --platform linux/amd64 "$name"
    [[ $("${docker[@]}" image inspect --format '{{.Architecture}}' "$name") == amd64 ]] || stop "镜像架构不是 amd64：$name"
  done
  [[ $("${docker[@]}" image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$frontend_base") == 4223e0710c2061d6047c7988ec6552611764e5f4 ]] || stop '上游前端镜像标签发生变化。'
  "${docker[@]}" image inspect --format '{{join .RepoDigests "\n"}}' "$frontend_base" | grep -Fq '@sha256:61fa2096265e277046f36f64d6e2c5ece91e76b8203463ba4b91ad77ae439fb9' || stop '上游前端 digest 不匹配。'
  "${docker[@]}" build --platform linux/amd64 --progress plain --build-arg "UPSTREAM_BACKEND_IMAGE=$base_image" --build-arg "UV_INDEX_URL=${UV_INDEX_URL:-https://pypi.org/simple}" --build-arg "ENTERPRISE_REVISION=$revision" -f "$source_dir/.enterprise-build/backend.Dockerfile" -t "$backend" "$source_dir" 2>&1 | tee "$home/logs/build-$release.log"
  "${docker[@]}" build --platform linux/amd64 --progress plain -f "$source_dir/deploy/enterprise/linux/Frontend.Dockerfile" -t "$frontend" "$source_dir" 2>&1 | tee "$home/logs/frontend-build-$release.log"
  local pending="$source_dir/.enterprise-build/images.env"
  printf '%s\n' "GATEWAY_IMAGE=$backend" "FRONTEND_IMAGE=$frontend" 'NGINX_IMAGE=public.ecr.aws/docker/library/nginx:1.31.2-alpine' 'POSTGRES_IMAGE=public.ecr.aws/docker/library/postgres:17-alpine' 'REDIS_IMAGE=public.ecr.aws/docker/library/redis:7-alpine' 'AIO_SANDBOX_IMAGE=enterprise-public-cn-beijing.cr.volces.com/vefaas-public/all-in-one-sandbox:1.11.0' > "$pending"
  [[ ! -e $home/config/images.env ]] || cp -p "$home/config/images.env" "$home/backups/images-$(date +%Y%m%d%H%M%S).env"
  install -m 600 "$pending" "$home/config/images.env"
  printf '%s\n' '镜像已准备；下一步执行 init，填写私有配置及证书。'
}

compose() {
  "${docker[@]}" compose --project-name deerflow-enterprise --env-file "$home/config/site.env" --env-file "$home/config/secrets.env" --env-file "$home/config/images.env" -f "$home/config/compose.yaml" "$@"
}

run_python() {
  "${docker[@]}" run --rm --network none --user "$(id -u):$(id -g)" --entrypoint /app/backend/.venv/bin/python -v "$source_dir:/source:ro" -v "$home/config:/output" "$GATEWAY_IMAGE" "$@"
}

render() {
  read_env "$home/config/images.env"
  read_env "$home/config/site.env"
  local host=${DEER_FLOW_PUBLIC_ORIGIN#https://}
  [[ $DEER_FLOW_PUBLIC_ORIGIN == https://* && $host != */* && $host != *:* ]] || stop '正式入口需要 https://域名，无路径或自定义端口。'
  run_python /source/deploy/enterprise/render_nginx.py --source /source/docker/nginx/nginx.conf --output /output/nginx.conf --tls-host "$host"
  run_python /source/deploy/enterprise/linux/render_compose.py --source /source --home "$home" --output /output/compose.yaml
}

initialize() {
  host_check
  [[ $# == 1 ]] || stop '用法：deploy.sh init https://员工访问域名'
  read_env "$home/config/images.env"
  run_python /source/deploy/enterprise/init_config.py --source /source --destination /output --platform linux --public-origin "$1"
  cp -a "$source_dir/skills/." "$home/data/skills/"
  render
  printf '%s\n' '请编辑 config/site.env、enterprise.json，放置 TLS 证书，随后运行 check。不会覆盖已有配置或密钥。'
}

verify_tls() {
  [[ $# == 3 ]] || stop 'verify-tls 需要 fullchain、私钥、域名三个参数。'
  local cert=$1 key=$2 host=$3
  [[ -f $cert && -f $key ]] || stop '缺少 TLS fullchain.pem 或 private/privkey.pem。'
  openssl x509 -in "$cert" -checkend 86400 -noout || stop '证书已过期或将在 24 小时内到期。'
  # -checkhost can exit zero on mismatch; verification enforces failure status.
  openssl verify -verify_hostname "$host" -partial_chain -trusted "$cert" "$cert" || stop '证书不覆盖 DeerFlow 域名或无效。'
  [[ $(openssl x509 -in "$cert" -pubkey -noout | openssl sha256) == $(openssl pkey -in "$key" -passin pass: -pubout | openssl sha256) ]] || stop '证书与私钥不匹配。'
  chmod 600 "$key"
}

check() {
  host_check
  read_env "$home/config/images.env"
  read_env "$home/config/site.env"
  render
  "${docker[@]}" run --rm --network none --env-file "$home/config/site.env" --env-file "$home/config/secrets.env" --env-file "$home/config/images.env" --entrypoint /app/backend/.venv/bin/python -v "$source_dir:/source:ro" -v "$home/config:/output:ro" "$GATEWAY_IMAGE" /source/deploy/enterprise/linux/preflight.py
  local host=${DEER_FLOW_PUBLIC_ORIGIN#https://} cert="$home/config/tls/fullchain.pem" key="$home/config/tls/private/privkey.pem"
  verify_tls "$cert" "$key" "$host"
  compose config --quiet
  local name
  for name in "$GATEWAY_IMAGE" "$FRONTEND_IMAGE" "$NGINX_IMAGE" "$POSTGRES_IMAGE" "$REDIS_IMAGE" "$AIO_SANDBOX_IMAGE"; do "${docker[@]}" image inspect "$name" >/dev/null; done
  printf '%s\n' '静态配置、证书、Compose 与本地镜像检查通过；企业接口连通性需要实际联调。'
}

export_images() {
  host_check
  read_env "$home/config/images.env"
  local release target name
  release=$(basename "$source_dir")
  target="$home/images/$release"
  [[ ! -e $target ]] || stop '该版本离线镜像目录已存在，不覆盖。'
  mkdir -p "$target"
  cp "$home/config/images.env" "$target/images.env"
  for name in "$GATEWAY_IMAGE" "$FRONTEND_IMAGE" "$NGINX_IMAGE" "$POSTGRES_IMAGE" "$REDIS_IMAGE" "$AIO_SANDBOX_IMAGE"; do
    "${docker[@]}" image inspect --format '{{json .}}' "$name" >> "$target/images.jsonl"
  done
  "${docker[@]}" save "$GATEWAY_IMAGE" "$FRONTEND_IMAGE" "$NGINX_IMAGE" "$POSTGRES_IMAGE" "$REDIS_IMAGE" "$AIO_SANDBOX_IMAGE" | gzip -1 > "$target/images.tar.gz"
  (cd "$target" && sha256sum images.tar.gz images.env images.jsonl > SHA256SUMS)
  printf '离线镜像：%s\n' "$target"
}

case "${1:-help}" in
  build) build_images ;;
  init) shift; initialize "$@" ;;
  check) check ;;
  verify-tls) shift; verify_tls "$@" ;;
  up)
    check
    [[ ! -e $home/current || -L $home/current ]] || stop 'current 已存在且不是符号链接。'
    compose up -d --pull never --wait --wait-timeout 180
    ln -sfn "$source_dir" "$home/current"
    compose ps
    ;;
  stop) compose stop ;;
  status) compose ps ;;
  logs) shift; compose logs --tail 100 "$@" ;;
  export-images) export_images ;;
  help|-h|--help) printf '%s\n' 'build | init https://域名 | check | up | stop | status | logs [服务] | export-images' ;;
  *) stop '未知操作。请运行 deploy.sh help。' ;;
esac
