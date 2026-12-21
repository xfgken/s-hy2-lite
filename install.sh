#!/usr/bin/env bash
set -euo pipefail

if (( EUID != 0 )); then
    printf '%s\n' '请使用 sudo bash install.sh ...' >&2
    exit 1
fi

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
installer="$script_dir/s-hy2-lite.py"
download_dir=""
if [[ ! -f "$installer" ]]; then
    download_dir=$(mktemp -d)
    trap 'rm -rf -- "$download_dir"' EXIT
    installer="$download_dir/s-hy2-lite.py"
    curl -fsSL --retry 2 https://raw.githubusercontent.com/xfgken/s-hy2-lite/main/s-hy2-lite.py -o "$installer"
fi
if [[ ${1:-} == --help || ${1:-} == -h ]]; then
    /usr/bin/python3 "$installer" --help
    exit
fi

packages=()
for package in curl ca-certificates openssl nginx python3-yaml; do
    if ! dpkg-query -W -f='${Status}\n' "$package" 2>/dev/null | grep -qx 'install ok installed'; then
        packages+=("$package")
    fi
done
if (( ${#packages[@]} )); then
    apt-get update
    apt-get install -y "${packages[@]}"
fi

if [[ -z "$download_dir" ]]; then
    exec /usr/bin/python3 "$installer" "$@"
fi
/usr/bin/python3 "$installer" "$@"
