#!/usr/bin/env bash
# Agent-Gateway 发版检查。
#
#   release_checks.sh sources  <仓库目录>   pyproject.toml / uv.lock 是否还有 git 依赖
#   release_checks.sh artifact <wheel 路径>  发布包的元数据和 sha256
#   release_checks.sh pypi     <版本>       PyPI 上 openjiuwen-agent-gateway 的版本
#
# 退出码：0 表示通过；1 表示检查项有问题；3 表示 PyPI 上还没有该版本（项目也还没创建时同样返回 3）。
set -euo pipefail

PACKAGE=openjiuwen-agent-gateway
status=0

sha256_of() {
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    sha256sum "$1" | awk '{print $1}'
  fi
}

case "${1:-}" in
  sources)
    root="${2:?用法: release_checks.sh sources <仓库目录>}"
    py="$root/pyproject.toml"
    lock="$root/uv.lock"
    [ -f "$py" ] || { echo "结果: 缺少 $py"; exit 1; }
    [ -f "$lock" ] || { echo "结果: 缺少 $lock"; exit 1; }
    echo "== pyproject.toml =="
    # 只匹配依赖声明里的直接地址。裸 :// 会误伤 [project.urls] 的主页链接；
    # .git 收成 .git@ / .git#，避免命中 [project.urls] 里以 .git 结尾的仓库地址。
    if hits=$(grep -n -i -E 'git\+|\.git[@#]|atomgit|\[tool\.uv\.sources| @ [a-z][a-z0-9+.-]*://' "$py"); then
      printf '%s\n' "$hits"
      echo "结果: pyproject.toml 含 git 地址、直接 URL 或 [tool.uv.sources]"
      status=1
    else
      echo "结果: 没有 git 地址"
    fi
    echo "== uv.lock =="
    git_sources=$(grep -c -E 'git = "|git\+' "$lock" || true)
    echo "git 来源: $git_sources"
    [ "$git_sources" = "0" ] || status=1
    registries=$({ grep -o 'registry = "[^"]*"' "$lock" || true; } | sort -u)
    echo "索引:"
    printf '%s\n' "$registries" | sed '/^$/d' | sed 's/^/  /'
    if [ "$registries" != 'registry = "https://pypi.org/simple"' ]; then
      echo "结果: uv.lock 的索引不止 pypi.org"
      status=1
    fi
    echo "关键包的版本:"
    { grep -A1 -E '^name = "(openjiuwen|openjiuwen-e2a|openjiuwen-runtime-foundation|openjiuwen-agent-gateway)"$' "$lock" || true; } \
      | { grep -E '^(name|version) = ' || true; } | paste - - \
      | awk '{gsub(/"/, "", $3); gsub(/"/, "", $6); print "  " $3 " " $6}' || true
    [ "$status" = "0" ] && echo "结果: 通过" || echo "结果: 未通过"
    ;;
  artifact)
    whl="${2:?用法: release_checks.sh artifact <wheel 路径>}"
    [ -f "$whl" ] || { echo "结果: 找不到 $whl"; exit 1; }
    meta=$(unzip -p "$whl" '*.dist-info/METADATA') || { echo "结果: 无法从 $whl 读取 METADATA"; exit 1; }
    echo "== 元数据 =="
    printf '%s\n' "$meta" | { grep -E '^(Name|Version|Requires-Python):' || true; }
    printf '%s\n' "$meta" | { grep -E '^Requires-Dist: openjiuwen' || true; }
    direct=$(printf '%s\n' "$meta" | grep -c -E '^Requires-Dist: .*(git\+|file://|gitcode|atomgit)' || true)
    echo "带地址的依赖: $direct"
    if [ "$direct" != "0" ]; then status=1; fi
    echo "sha256: $(sha256_of "$whl")"
    [ "$status" = "0" ] && echo "结果: 通过" || echo "结果: 未通过"
    ;;
  pypi)
    version="${2:?用法: release_checks.sh pypi <版本>}"
    body=$(mktemp)
    trap 'rm -f "$body"' EXIT
    code=$(curl -s --max-time 30 -o "$body" -w '%{http_code}' "https://pypi.org/pypi/${PACKAGE}/json") || {
      echo "结果: 查询 PyPI 失败"; exit 1;
    }
    case "$code" in
      200) ;;
      404) echo "项目 $PACKAGE 尚未创建，${version} 未发布"; exit 3 ;;
      *) echo "结果: 查询 PyPI 失败（HTTP $code）"; exit 1 ;;
    esac
    python3 -I - "$version" "$body" <<'PY'
import json
import sys

version, path = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as source:
    data = json.load(source)
releases = data.get("releases", {})
print("PyPI 上的版本:", " ".join(sorted(releases)))
print("最新版本:", data.get("info", {}).get("version", "unknown"))
files = releases.get(version, [])
if not files:
    print("版本 %s 尚未发布" % version)
    raise SystemExit(3)
for item in files:
    print("版本 %s: %s | %s | sha256 %s" % (
        version, item["filename"], item.get("upload_time_iso_8601"),
        item.get("digests", {}).get("sha256", "unknown")))
PY
    ;;
  *)
    sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac

exit "$status"
