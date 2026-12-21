# S-Hy2 精简版

用于 Ubuntu 22.04 / Debian 的 systemd 服务器。脚本调用 [Hysteria 2 官方安装器](https://get.hy2.sh/)，用 Nginx 提供 HY2 原始链接和 Clash Meta / Mihomo 订阅。功能范围参考 [Xiaofei-Z/s-hy2](https://github.com/Xiaofei-Z/s-hy2)，实现独立。入口是本目录的 `install.sh`。

## 从 GitHub 一键安装到 VPS

在 VPS 的 root 终端粘贴整段命令。仓库为私有，按 GitHub CLI 提示在手机浏览器完成设备授权。本命令安装已验证的交互版源码，自动检测公网 IPv4，并使用 HTTP 分发 Clash 订阅。

```bash
(
  set -euo pipefail
  if ! command -v gh >/dev/null || ! command -v curl >/dev/null; then
    apt-get update
    apt-get install -y gh curl ca-certificates
  fi

  tmp=$(mktemp -d)
  trap 'rm -rf -- "$tmp"' EXIT
  export GH_CONFIG_DIR="$tmp/gh"
  mkdir -p "$GH_CONFIG_DIR" "$tmp/src"

  gh auth login --hostname github.com --web --git-protocol https --insecure-storage
  gh api --hostname github.com \
    repos/xfgken/s-hy2-lite/tarball/92833f61e7a8e942bfefaf0a155134fbdb91785c \
    > "$tmp/source.tar.gz"
  tar -xzf "$tmp/source.tar.gz" --strip-components=1 -C "$tmp/src"

  address=$(curl -4fsS --max-time 10 https://api.ipify.org)
  bash "$tmp/src/install.sh" --host "$address" --web http
)
```

首次安装默认使用 UDP 443 和 TCP 8080。成功后终端会显示 HY2 直连与 Clash 订阅两条链接。需要域名或 HTTPS 时，改用下方的交互安装。

## 交互安装

```bash
sudo bash install.sh
```

1. 脚本补装缺少的依赖，显示检测到的公网 IP 和网卡 IP。
2. 选「使用 IP」可接受检测值，也可以手动填写。选「使用域名」时输入你的域名，脚本查询解析并和检测到的服务器 IP 对比。如果未匹配，先检查 DNS 的 A / AAAA 记录。
3. 选 HTTP 或 HTTPS 分发。脚本在 `/etc/letsencrypt/live/<域名>/` 找到有效且匹配的证书时，默认建议 HTTPS。选 HTTPS 时，也支持手动填已有的证书和私钥；证书签发由你的证书工具处理。
4. 选择订阅 TCP 端口，HTTP 默认 8080，HTTPS 默认 8443。脚本完成配置后只打印 HY2 直连和 Clash 订阅。Clash YAML 内含分流规则，由客户端执行。

下面两节是跳过交互菜单的命令示例。

## 公网 IP，HTTP 订阅

1. 把 `s-hy2-lite.zip` 上传到 VPS，解压并进入 `s-hy2-lite` 目录。
2. 在云安全组和 VPS 防火墙放行 HY2 监听端口和订阅端口。首次安装默认用 UDP 443 和 TCP 8080。已有 HY2 服务默认保留 UDP 监听端口。
3. 执行安装，将示例地址换成 VPS 的公网 IP。

   ```bash
   sudo bash install.sh --host 203.0.113.10 --web http
   ```

4. 安装结束后，复制 `HY2 直连` 到支持 `hysteria2://` 的客户端，或把 `Clash` URL 添加到 Clash Meta / Mihomo 的远程配置。Clash 客户端使用「规则」模式。之前已订阅此精简版的客户端刷新配置即可获取新规则。

HY2 使用长期自签 TLS 证书。HTTP 只用于分发 Clash 订阅，响应包含节点密码，适合临时调试或可信网络。

## 域名，HTTPS 订阅

准备已经签发、由客户端信任的证书和私钥。将订阅域名解析到 VPS，再运行：

```bash
sudo bash install.sh \
  --host 你的VPS公网IP \
  --web https --web-host sub.example.com --web-port 443 \
  --web-cert /etc/letsencrypt/live/sub.example.com/fullchain.pem \
  --web-key /etc/letsencrypt/live/sub.example.com/privkey.pem
```

HTTPS 省略 `--web-port` 时用 TCP 8443。本脚本读取提供的 HTTPS 证书，证书签发和续期由你的证书工具处理。替换或续期后执行 `sudo systemctl reload nginx`。TCP 443 可以与 HY2 的 UDP 443 同时使用。请在安全组和系统防火墙放行实际使用的 UDP、TCP 端口。如果机器已有同域名、同 TCP 端口的 Nginx 站点，给订阅换一个端口或域名。

## 查看和重新发布

```bash
sudo cat /var/lib/s-hy2-lite/links.txt
```

- `HY2 直连` 是标准 `hysteria2://` 链接，可复制到支持的客户端。
- `Clash` 返回完整的 Mihomo YAML，默认启用规则模式。按顺序匹配局域网域名、中国大陆域名、中国大陆目的 IP，其余流量走 HY2。中国大陆 IP 规则使用 `no-resolve`，自身不会触发额外的 DNS 解析。首次加载且客户端缺少 GeoSite / GeoIP 数据时，需要获取这两个规则库。
- 从上一版升级时，使用相同的主机、协议和端口重新运行安装。Clash 订阅地址保持一致，原来的 `hy2.txt` 地址停用。
- HY2 自签证书在 `/etc/hysteria/s-hy2-lite/`，有效期 36,500 天。重复运行沿用这对文件、节点密码和订阅令牌。证书主题 `hy2.internal` 是固定 SNI，无需添加 DNS 记录。两个导出格式都包含证书指纹。导入自签节点的客户端需要支持相应的证书指纹字段。
- 已运行的官方 `hysteria-server.service` 可直接复用。脚本会更新 `/etc/hysteria/config.yaml` 的 TLS 段并重启服务，旧客户端需要导入新链接。默认沿用现有 HY2 监听端口，首次安装用 UDP 443。保留共享密码或已有的一条 `userpass`，并支持沿用顶层 Salamander 配置。已有 S-Hy2 的其他 Nginx 站点需由管理员按需停用，旧版管理菜单和精简版请勿交替写同一配置。
- 此版没有用户管理界面。上游正常配置流程使用一组共享密码，两个修复脚本使用单条 `userpass`。HY2 官方核心可以在 YAML 中维护多组 `userpass`。
- 首次接入现有服务时，原 HY2 配置会以仅 root 可读的权限保存在 `/var/lib/s-hy2-lite/original-hysteria.yaml`。
- 安装脚本检查并补装缺少的系统依赖。脚本没有定时更新检测或自动升级。
