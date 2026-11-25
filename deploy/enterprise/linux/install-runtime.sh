#!/usr/bin/env bash
# Prepare the Docker runtime only. Application startup is a separate step.
set -euo pipefail

base=/data/deerflow
packages=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)
stop() { printf '停止：%s\n' "$1" >&2; exit 1; }

verify_runtime() {
  local root version
  [[ $(sudo docker info --format '{{.DockerRootDir}}') == /data/docker ]] || stop 'Docker 数据目录不是 /data/docker，请核对现有运行时。'
  root=$(sudo containerd config dump | awk -F= '/^root[[:space:]]*=/ {gsub(/[[:space:]"]/, "", $2); print $2}')
  [[ $root == /data/containerd ]] || stop 'containerd 数据目录不是 /data/containerd，请核对现有运行时。'
  version=$(sudo docker compose version --short)
  dpkg --compare-versions "${version#v}" ge 2.24.4 || stop 'Compose 需要 2.24.4 或更新版本。'
  sudo docker buildx version
}

check_host() {
  [[ $EUID != 0 ]] || stop '请用普通部署账号执行，必要步骤由 sudo 提权。'
  . /etc/os-release
  [[ $ID == ubuntu && $(dpkg --print-architecture) == amd64 ]] || stop '本脚本适用于 Ubuntu amd64。'
  mountpoint -q /data || stop '/data 尚未挂载。'
  sudo -n true || stop '需要 sudo 权限；请由服务器管理员配置后再执行。'
}

install_checked() {
  local source=$1 target=$2
  if sudo test -e "$target"; then
    sudo cmp -s "$source" "$target" || stop "$target 已有不同配置，请先核对，脚本没有覆盖它。"
  else
    sudo install -m 0644 "$source" "$target"
  fi
}

prepare_docker() {
  check_host
  local selection=${1:---aliyun} repo=https://mirrors.aliyun.com/docker-ce/linux/ubuntu
  local work package deb_dir name architecture
  local -a install_args=()
  case "$selection" in
    --aliyun) ;;
    --official) repo=https://download.docker.com/linux/ubuntu ;;
    --*) stop '使用 --aliyun、--official，或指定含五项 Docker 软件包的目录。' ;;
    *) deb_dir=$(cd -- "$selection" && pwd) || stop 'Docker .deb 目录不存在。' ;;
  esac
  if command -v docker >/dev/null; then verify_runtime; return; fi
  command -v containerd >/dev/null && stop '检测到已有 containerd，请先确认其他项目是否使用它。'
  if [[ -n ${deb_dir:-} ]]; then
    for package in "${packages[@]}"; do
      local -a matches=("$deb_dir"/"${package}"_*.deb)
      [[ ${#matches[@]} == 1 && -f ${matches[0]} ]] || stop "目录中需要且只能有一份 $package 软件包。"
      name=$(dpkg-deb -f "${matches[0]}" Package)
      architecture=$(dpkg-deb -f "${matches[0]}" Architecture)
      [[ $name == "$package" && $architecture == amd64 ]] || stop '软件包名称或架构不匹配。'
      install_args+=("${matches[0]}")
    done
  else
    install_args=("${packages[@]}")
  fi
  umask 077
  mkdir -p "$base"/{incoming,releases,config,data,images,logs,backups}
  work=$(mktemp -d "$base/incoming/runtime-XXXXXXXX")
  # Keep diagnostic files on a failed installation; there is no recursive cleanup.
  printf '%s\n' '{"data-root":"/data/docker","log-driver":"local"}' > "$work/daemon.json"
  printf '%s\n' 'version = 2' 'root = "/data/containerd"' 'state = "/run/containerd"' > "$work/config.toml"
  printf '%s\n' '[Unit]' 'RequiresMountsFor=/data' > "$work/50-deerflow-data-mount.conf"
  if [[ -z ${deb_dir:-} ]]; then
    command -v curl >/dev/null || stop '需要 curl，请先从可用的 Ubuntu 软件源安装 curl 和 ca-certificates。'
    printf '验证 Docker CE 软件源：%s (%s)\n' "$repo" "${UBUNTU_CODENAME:-$VERSION_CODENAME}"
    curl -fSL --retry 3 --connect-timeout 10 --max-time 60 "$repo/dists/${UBUNTU_CODENAME:-$VERSION_CODENAME}/InRelease" -o "$work/InRelease"
    curl -fSL --retry 3 --connect-timeout 10 --max-time 60 "$repo/gpg" -o "$work/docker.asc"
    printf '%s\n' 'Types: deb' "URIs: $repo" "Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}" 'Components: stable' 'Architectures: amd64' 'Signed-By: /etc/apt/keyrings/deerflow-docker.asc' > "$work/deerflow-docker.sources"
  fi
  # Configure storage before apt can auto-start either service.
  sudo install -d -m 0711 /data/docker /data/containerd
  sudo install -d /etc/docker /etc/containerd
  install_checked "$work/daemon.json" /etc/docker/daemon.json
  install_checked "$work/config.toml" /etc/containerd/config.toml
  for name in docker containerd; do
    sudo install -d "/etc/systemd/system/$name.service.d"
    install_checked "$work/50-deerflow-data-mount.conf" "/etc/systemd/system/$name.service.d/50-deerflow-data-mount.conf"
  done
  sudo systemctl daemon-reload
  if [[ -z ${deb_dir:-} ]]; then
    sudo install -d -m 0755 /etc/apt/keyrings
    install_checked "$work/docker.asc" /etc/apt/keyrings/deerflow-docker.asc
    install_checked "$work/deerflow-docker.sources" /etc/apt/sources.list.d/deerflow-docker.sources
  fi
  if [[ -z ${deb_dir:-} ]]; then sudo apt-get -o Acquire::Retries=3 update; fi
  sudo apt-get -o Acquire::Retries=3 -o Dpkg::Options::='--force-confold' install -y "${install_args[@]}"
  sudo systemctl enable --now containerd docker
  verify_runtime
  dpkg-query -W -f='${Package}\t${Version}\t${Architecture}\n' "${packages[@]}" > "$base/config/docker-packages.tsv"
  printf 'Docker 运行时已准备；版本记录：%s/config/docker-packages.tsv\n' "$base"
  printf '%s\n' '本步骤没有部署应用。下一步验证具体基础镜像拉取，再构建 DeerFlow。'
}

case "${1:-help}" in
  prepare-docker) (( $# <= 2 )) || stop '参数过多。'; prepare_docker "${2:---aliyun}" ;;
  check) check_host; verify_runtime ;;
  help|-h|--help)
    printf '%s\n' 'bash install-runtime.sh prepare-docker --aliyun' 'bash install-runtime.sh prepare-docker /data/deerflow/incoming/docker-debs' 'bash install-runtime.sh check'
    ;;
  *) stop '未知操作。请先运行 bash install-runtime.sh help。' ;;
esac
