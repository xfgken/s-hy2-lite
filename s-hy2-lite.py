#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
import fcntl
import grp
import hashlib
import ipaddress
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
from urllib.parse import quote, urlencode

HY2_UNIT = "hysteria-server.service"
HY2_CONFIG = Path("/etc/hysteria/config.yaml")
NGINX_CONFIG = Path("/etc/nginx/conf.d/s-hy2-lite.conf")
STATE = Path("/var/lib/s-hy2-lite")
CERT_DIR = Path("/etc/hysteria/s-hy2-lite")
OFFICIAL_INSTALLER = "https://get.hy2.sh/"
CERT_NAME = "hy2.internal"
LETS_ENCRYPT_LIVE = Path("/etc/letsencrypt/live")


def run(*args, capture=False):
    return subprocess.run(args, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def hostname(value):
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        value = value.rstrip(".").lower()
    if len(value) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in value.split(".")
    ):
        raise argparse.ArgumentTypeError("请输入 IP 或域名，无协议、端口或路径")
    return value


def port(value):
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("端口必须为 1–65535")
    return int(value)


def authority(host, number):
    return f"[{host}]:{number}" if ":" in host else f"{host}:{number}"


def ip_addresses(values):
    addresses = []
    for value in values:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            continue
        if address not in addresses:
            addresses.append(address)
    return addresses


def server_ips():
    public = []
    for endpoint in ("https://api.ipify.org", "https://api6.ipify.org"):
        try:
            reply = subprocess.check_output(
                ["curl", "-fsS", "--max-time", "3", endpoint],
                text=True, stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            continue
        public.extend(addr for addr in ip_addresses([reply]) if addr.is_global)
    try:
        local = ip_addresses(run("hostname", "-I", capture=True).split())
    except (OSError, subprocess.CalledProcessError):
        local = []
    return list(dict.fromkeys(public + [addr for addr in local if addr.is_global])), local


def ask(label, parse, default=""):
    while True:
        suffix = f" [{default}]" if default else ""
        value = input(f"{label}{suffix}：").strip() or default
        try:
            return parse(value)
        except (ValueError, argparse.ArgumentTypeError) as error:
            print(error)


def choice(value):
    if value not in ("1", "2"):
        raise ValueError("请输入 1 或 2")
    return value


def domain_name(value):
    normalized = hostname(value)
    if ip_addresses([normalized]) or "." not in normalized:
        raise ValueError("请输入完整域名，例如 hy2.example.com")
    return normalized


def matching_certificate(host):
    if ip_addresses([host]):
        return None
    folder = LETS_ENCRYPT_LIVE / host
    cert, key = folder / "fullchain.pem", folder / "privkey.pem"
    if not cert.is_file() or not key.is_file():
        return None
    checked = subprocess.run(
        ["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", host,
         "-untrusted", str(cert), str(cert)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return (cert, key) if checked.returncode == 0 else None


def pem_path(value):
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("请输入存在的 PEM 文件绝对路径")
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)):
        raise ValueError("证书路径只能使用字母、数字、点、斜杠、连字符和下划线")
    return path


def interactive_arguments():
    public, local = server_ips()
    print("检测到的公网 IP：" + (", ".join(map(str, public)) or "未检测到"))
    if local:
        print("本机网卡 IP：" + ", ".join(map(str, local)))
    print("1. 使用 IP     2. 使用域名")
    if ask("选择连接地址", choice, "1") == "1":
        suggested = public[0] if public else local[0] if local else ""
        host = str(ask("客户端连接 IP", ipaddress.ip_address, str(suggested)))
    else:
        while True:
            host = ask("客户端连接域名", domain_name)
            try:
                records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
                resolved = ip_addresses(record[4][0] for record in records)
            except socket.gaierror:
                resolved = []
            matches = set(resolved) & set(public or local)
            print("域名解析地址：" + (", ".join(map(str, resolved)) or "未解析到 IP"))
            if matches:
                print("域名已匹配服务器 IP：" + ", ".join(map(str, sorted(matches, key=str))))
                unmatched = [addr for addr in resolved if addr not in set(public + local)]
                if unmatched:
                    print("同时存在其他解析地址，请确认对应的 A / AAAA 记录。")
                break
            print("域名未匹配检测到的服务器 IP，请检查 A / AAAA 记录。")
            if input("仍然使用这个域名？[y/N]：").strip().lower() == "y":
                break

    cert = key = None
    pair = matching_certificate(host)
    if pair:
        print(f"找到匹配的 HTTPS 证书：{pair[0]}")
    print("1. HTTP 订阅     2. HTTPS 订阅")
    web = "https" if ask("选择 Clash 分发协议", choice, "2" if pair else "1") == "2" else "http"
    if web == "https":
        if pair:
            cert, key = pair
        else:
            print("请输入已有 HTTPS 证书和私钥。")
            cert = ask("证书链 PEM 路径", pem_path)
            key = ask("私钥 PEM 路径", pem_path)
    web_port = ask("Clash 订阅 TCP 端口", port, "8443" if web == "https" else "8080")
    return argparse.Namespace(host=host, hy2_port=None, web=web, web_host=host,
                              web_port=web_port, web_cert=cert, web_key=key)


def arguments():
    parser = argparse.ArgumentParser(description="官方 Hysteria 2 与 HY2 / Clash 订阅分发")
    parser.add_argument("--host", required=True, type=hostname, help="HY2 公网 IP 或域名")
    parser.add_argument("--hy2-port", type=port, help="UDP 端口，默认沿用现有配置或使用 443")
    parser.add_argument("--web", required=True, choices=("http", "https"), help="订阅分发方式")
    parser.add_argument("--web-host", type=hostname, help="订阅域名或 IP，默认使用 --host")
    parser.add_argument("--web-port", type=port, help="TCP 端口，HTTP 默认 8080，HTTPS 默认 8443")
    parser.add_argument("--web-cert", type=Path, help="HTTPS 证书链 PEM 绝对路径")
    parser.add_argument("--web-key", type=Path, help="HTTPS 私钥 PEM 绝对路径")
    if len(sys.argv) == 1:
        if not sys.stdin.isatty():
            parser.error("无终端时请指定 --host 和 --web")
        return interactive_arguments()
    options = parser.parse_args()
    if options.web == "https":
        if options.web_cert is None or options.web_key is None:
            parser.error("HTTPS 需要 --web-cert 和 --web-key")
        try:
            pem_path(str(options.web_cert))
            pem_path(str(options.web_key))
        except ValueError as error:
            parser.error(str(error))
    elif options.web_cert or options.web_key:
        parser.error("HTTP 模式无需传入证书")
    options.web_host = options.web_host or options.host
    options.web_port = options.web_port or (8443 if options.web == "https" else 8080)
    return options


def atomic_write(path, data, mode=0o600, uid=0, gid=0):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            os.fchmod(temp.fileno(), mode)
            os.fchown(temp.fileno(), uid, gid)
            temp.write(data)
            temp.flush()
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


@contextmanager
def replace_files(files):
    previous = {}
    try:
        for path, data, mode, gid in files:
            if path.exists():
                if path.is_symlink():
                    raise ValueError(f"请使用常规文件：{path}")
                attrs = path.stat()
                previous[path] = (path.read_bytes(), stat.S_IMODE(attrs.st_mode),
                                  attrs.st_uid, attrs.st_gid)
            else:
                previous[path] = None
            atomic_write(path, data, mode, 0, gid)
        yield
    except BaseException:
        for path, snapshot in reversed(previous.items()):
            if snapshot is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, *snapshot)
        raise


def load_config(yaml, fresh):
    if fresh or not HY2_CONFIG.exists():
        auth = {"type": "password", "password": secrets.token_urlsafe(24)}
        return {"listen": ":443", "auth": auth}
    raw = HY2_CONFIG.read_text()
    config = yaml.safe_load(raw)
    if not isinstance(config, dict):
        raise ValueError("现有 HY2 配置无效")
    strings = yaml.load(raw, Loader=yaml.BaseLoader)
    auth = strings.get("auth", {})
    if auth.get("type") == "password" and auth.get("password"):
        config["auth"]["password"] = auth["password"]
    elif (auth.get("type") == "userpass" and isinstance(auth.get("userpass"), dict)
          and len(auth["userpass"]) == 1):
        config["auth"]["userpass"] = auth["userpass"]
    else:
        raise ValueError("仅支持共享密码或已有的单条 userpass，请保留原配置处理其他认证方式")
    obfs = strings.get("obfs") or {}
    if obfs.get("type") not in (None, "", "salamander"):
        raise ValueError("订阅只支持无混淆或 Salamander")
    if obfs.get("type") == "salamander":
        password = (obfs.get("salamander") or {}).get("password")
        if not password:
            raise ValueError("Salamander 缺少密码")
        config["obfs"]["salamander"]["password"] = password
    return config


def prepare_certificate(gid):
    cert = CERT_DIR / "server.crt"
    key = CERT_DIR / "server.key"
    if not CERT_DIR.exists():
        with tempfile.TemporaryDirectory(dir=CERT_DIR.parent) as tmp:
            staging = Path(tmp) / "certs"
            staging.mkdir()
            run("openssl", "req", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                "-days", "36500", "-subj", f"/CN={CERT_NAME}",
                "-addext", f"subjectAltName=DNS:{CERT_NAME}",
                "-addext", "extendedKeyUsage=serverAuth",
                "-out", str(staging / cert.name), "-keyout", str(staging / key.name))
            os.chown(staging, 0, gid)
            staging.chmod(0o750)
            for path in (staging / cert.name, staging / key.name):
                os.chown(path, 0, gid)
                path.chmod(0o640)
            staging.rename(CERT_DIR)
    for path in (cert, key):
        os.chown(path, 0, gid)
        path.chmod(0o640)
    os.chown(CERT_DIR, 0, gid)
    CERT_DIR.chmod(0o750)
    run("openssl", "x509", "-in", str(cert), "-checkend", "86400", "-noout", capture=True)
    return cert, key


def export_links(yaml, config, host, hy2_port, fingerprint):
    auth = config["auth"]
    if auth["type"] == "userpass":
        username, password = next(iter(auth["userpass"].items()))
        if not username or not password or ":" in username:
            raise ValueError("现有 userpass 的用户名或密码无效")
        credential = username.lower() + ":" + password
    else:
        credential = auth["password"]

    query = {"sni": CERT_NAME, "insecure": "1", "pinSHA256": fingerprint}
    node = {"name": "Hysteria2", "type": "hysteria2", "server": host, "port": hy2_port,
            "password": credential, "sni": CERT_NAME, "skip-cert-verify": True,
            "fingerprint": fingerprint}
    obfs = config.get("obfs") or {}
    if obfs.get("type") == "salamander":
        fields = {"obfs": "salamander", "obfs-password": obfs["salamander"]["password"]}
        query.update(fields)
        node.update(fields)
    uri = (f"hysteria2://{quote(credential, safe='')}@{authority(host, hy2_port)}/?"
           f"{urlencode(query, quote_via=quote)}#Hysteria2")
    profile = {
        "mode": "rule",
        "geodata-mode": True,
        "proxies": [node],
        "proxy-groups": [{"name": "PROXY", "type": "select", "proxies": ["Hysteria2"]}],
        "rules": [
            "GEOSITE,private,DIRECT",
            "GEOSITE,cn,DIRECT",
            "GEOIP,CN,DIRECT,no-resolve",
            "MATCH,PROXY",
        ],
    }
    return uri, yaml.safe_dump(profile, sort_keys=False, allow_unicode=True)


def nginx_site(options, token):
    first_listen = f"[::]:{options.web_port}" if ":" in options.web_host else str(options.web_port)
    tls = ""
    if options.web == "https":
        first_listen += " ssl"
        tls = f"""
    ssl_certificate {options.web_cert};
    ssl_certificate_key {options.web_key};
    ssl_protocols TLSv1.2 TLSv1.3;"""
    return f"""server {{
    listen {first_listen};
    server_name {options.web_host};{tls}
    access_log off;
    default_type text/plain;
    add_header Cache-Control "no-store" always;
    location = /sub/{token}/clash.yaml {{ alias {STATE}/web/clash.yaml; }}
    location / {{ return 404; }}
}}
"""


def setup(options, yaml):
    installed_units = run("systemctl", "list-unit-files", "--type=service",
                          "--no-legend", "--no-pager", capture=True)
    installed = any(line.split()[0] == HY2_UNIT for line in installed_units.splitlines()
                    if line.strip())
    fresh = not installed and not HY2_CONFIG.exists()
    if not installed:
        with tempfile.TemporaryDirectory() as tmp:
            installer = str(Path(tmp) / "official-install.sh")
            run("curl", "-fsSL", OFFICIAL_INSTALLER, "-o", installer)
            run("bash", installer)

    account = run("systemctl", "show", "-p", "User", "--value", HY2_UNIT,
                  capture=True).strip() or "root"
    gid = pwd.getpwnam(account).pw_gid
    unit_group = run("systemctl", "show", "-p", "Group", "--value", HY2_UNIT,
                     capture=True).strip()
    if unit_group:
        gid = grp.getgrnam(unit_group).gr_gid
    config = load_config(yaml, fresh)
    previous_listen = config.get("listen") or ":443"
    hy2_port = options.hy2_port or port(str(previous_listen).rsplit(":", 1)[-1])
    if options.hy2_port:
        config["listen"] = f"{str(previous_listen).rpartition(':')[0]}:{hy2_port}"
    cert, key = prepare_certificate(gid)
    fingerprint = hashlib.sha256(subprocess.check_output(
        ["openssl", "x509", "-in", str(cert), "-outform", "DER"]
    )).hexdigest()
    config.pop("acme", None)
    existing_tls = config.get("tls") or {}
    if existing_tls.get("clientCA"):
        raise ValueError("现有服务使用客户端证书认证，本脚本无法为它导出普通订阅")
    config["tls"] = {**existing_tls, "cert": str(cert), "key": str(key)}
    uri, profile = export_links(yaml, config, options.host, hy2_port, fingerprint)

    token_path = STATE / "token"
    if not token_path.exists():
        atomic_write(token_path, secrets.token_urlsafe(24).encode())
    token = token_path.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", token):
        raise ValueError("订阅令牌文件无效")
    web_dir = STATE / "web"
    web_gid = grp.getgrnam("www-data").gr_gid
    web_dir.mkdir(mode=0o750, exist_ok=True)
    os.chown(web_dir, 0, web_gid)
    web_dir.chmod(0o750)
    base = f"{options.web}://{authority(options.web_host, options.web_port)}/sub/{token}"
    links = f"HY2 直连  {uri}\nClash    {base}/clash.yaml\n"
    files = (
        (HY2_CONFIG, yaml.safe_dump(config, sort_keys=False).encode(), 0o640, gid),
        (web_dir / "clash.yaml", profile.encode(), 0o640, web_gid),
        (NGINX_CONFIG, nginx_site(options, token).encode(), 0o644, 0),
        (STATE / "links.txt", links.encode(), 0o600, 0),
    )

    run("nginx", "-t")
    backup = STATE / "original-hysteria.yaml"
    if not fresh and HY2_CONFIG.is_file() and not backup.exists():
        atomic_write(backup, HY2_CONFIG.read_bytes())
    active_before = subprocess.run(["systemctl", "is-active", "--quiet", HY2_UNIT]).returncode == 0
    hy2_restarted = False
    try:
        with replace_files(files):
            run("nginx", "-t")
            hy2_restarted = True
            run("systemctl", "restart", HY2_UNIT)
            run("systemctl", "is-active", "--quiet", HY2_UNIT)
            run("systemctl", "reload-or-restart", "nginx.service")
    except (OSError, subprocess.CalledProcessError):
        if hy2_restarted:
            action = "restart" if active_before else "stop"
            subprocess.run(["systemctl", action, HY2_UNIT], check=False)
        raise
    run("systemctl", "enable", HY2_UNIT, "nginx.service")
    (web_dir / "hy2.txt").unlink(missing_ok=True)
    print(links, end="")


def main():
    if os.geteuid() != 0 and not any(arg in ("--help", "-h") for arg in sys.argv[1:]):
        raise ValueError("请以 root 身份运行")
    options = arguments()
    import yaml

    STATE.mkdir(mode=0o711, exist_ok=True)
    STATE.chmod(0o711)
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        setup(options, yaml)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        command = " ".join(error.cmd) if error.cmd[0] == "systemctl" else error.cmd[0]
        sys.exit(f"配置失败：{command} 退出码 {error.returncode}")
    except (EOFError, KeyboardInterrupt):
        sys.exit("已取消配置")
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as error:
        sys.exit(f"配置失败：{error}")
