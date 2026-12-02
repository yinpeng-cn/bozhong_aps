#!/usr/bin/env bash
set -Eeuo pipefail

# Upgrade the existing RK installation from v1.0.1 to v1.0.2.
app_root=/opt/bozhong-aps
current="$app_root/current"
backups="$app_root/backups"
last_backup="$backups/rk-update-v1.0.2-last"
flow_file=/var/lib/bozhong-aps/node-red/flows.json
source_version=v1.0.1
target_version=v1.0.2
original_release_commit=4fc66ee374e3470c7479ac73bfeda50a34b9f4cd
flow_template=backend/integrations/node-red/aps_production_sync_flow.json
services=(bozhong-backend bozhong-k3-adapter bozhong-nodered)
repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

usage() {
    printf '%s\n' '用法：sudo bash deploy/rk-update.sh v1.0.2 [--flow-file /绝对路径/flows.json]'
    printf '%s\n' '回退：sudo bash deploy/rk-update.sh --rollback'
}

fail() { printf '%s\n' "$*" >&2; exit 1; }

check_services() {
    local service
    for service in "${services[@]}"; do
        systemctl is-active --quiet "$service" || return 1
    done
    curl -fsS --max-time 5 --retry 6 --retry-delay 2 --retry-connrefused \
        http://127.0.0.1:8080/api/v1/health |
        python3 -c 'import json, sys; state=json.load(sys.stdin); sys.exit(not (state.get("status")==state.get("database")=="ok"))'
}

start_services() {
    systemctl start "${services[0]}" "${services[1]}" &&
        systemctl start "${services[2]}" && check_services
}

replace_flow() {
    local staged="$1" temporary
    temporary=$(mktemp "$(dirname -- "$flow_file")/.bozhong-flow.XXXXXXXX") || return 1
    if cp -a -- "$staged" "$temporary" && mv -fT -- "$temporary" "$flow_file"; then
        return 0
    fi
    unlink -- "$temporary"
    return 1
}

prepare_flow() {
    local live="$1" before="$2" after="$3" output="$4"
    cp -a -- "$live" "$output"
    python3 - "$live" "$before" "$after" "$output" <<'PY'
import json
from pathlib import Path
import sys

live, before, after, output = (Path(path) for path in sys.argv[1:])

def nodes(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        value = value.get("flows")
    if not isinstance(value, list):
        sys.exit(f"无法读取 Node-RED 流程：{path}")
    matches = [item for item in value if item.get("id") == "aps-normalize" and item.get("type") == "function"]
    if len(matches) != 1 or not isinstance(matches[0].get("func"), str):
        sys.exit(f"未找到唯一的「校验并拆分实体」函数节点：{path}")
    return matches[0]

def normalize(source):
    return source.replace("\r\n", "\n").rstrip("\n")

old = nodes(before)["func"]
new = nodes(after)["func"]
current_node = nodes(live)
if normalize(current_node["func"]) == normalize(new):
    sys.exit(0)
if normalize(current_node["func"]) != normalize(old):
    sys.exit("现场「校验并拆分实体」函数和 Git 版本有差异，请先核对该节点。")

# Keep the JSON document shape and every other node, including site settings.
document = json.loads(live.read_text(encoding="utf-8"))
live_nodes = document["flows"] if isinstance(document, dict) else document
next(node for node in live_nodes if node["id"] == current_node["id"])["func"] = new
output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
}

restore_installation() {
    local flow_to_restore="$1" rc=0
    if [[ -e "$backup/current" || -L "$backup/current" ]]; then
        if [[ -L "$current" && "$(readlink -- "$current")" == "$release" ]]; then
            unlink -- "$current" || rc=1
        fi
        if [[ ! -e "$current" && ! -L "$current" ]]; then
            mv -T -- "$backup/current" "$current" || rc=1
        else
            rc=1
        fi
    fi
    if [[ -n "$flow_to_restore" ]]; then
        replace_flow "$flow_to_restore" || rc=1
    fi
    start_services || rc=1
    return "$rc"
}

rollback_on_error() {
    local rc=$?
    trap - EXIT INT TERM
    if (( rc != 0 && switching )); then
        printf '%s\n' '升级失败，正在恢复原代码和 Node-RED 流程。' >&2
        systemctl stop "${services[@]}" || true
        if restore_installation "$rollback_flow"; then
            printf '%s\n' '已恢复原版本并通过健康检查。' >&2
        else
            printf '自动回退需要现场检查。备份目录：%s\n' "$backup" >&2
        fi
    fi
    exit "$rc"
}

main() {
    local mode="${1:-}" command revision stamp
    if [[ "$mode" == --help || "$mode" == -h ]]; then
        usage
        return
    fi
    if [[ "$mode" == "$target_version" && $# -eq 3 && "$2" == --flow-file && "$3" == /* ]]; then
        flow_file="$3"
    elif [[ $# -ne 1 || ( "$mode" != "$target_version" && "$mode" != --rollback ) ]]; then
        usage >&2
        exit 2
    fi
    [[ $EUID -eq 0 ]] || fail '请在客户 RK 上用 sudo 执行。'
    for command in systemctl curl python3 flock; do
        command -v "$command" >/dev/null || fail "缺少命令：$command"
    done
    [[ -d "$app_root" && -d "$current" ]] || fail "未找到现有 APS 安装目录：$current"
    exec 9>"$app_root/.rk-update.lock"
    flock -n 9 || fail '已有 APS 升级或回退正在运行。'

    if [[ "$mode" == --rollback ]]; then
        [[ -L "$last_backup" && -d "$last_backup" ]] || fail '未找到最近一次成功升级的备份。'
        backup=$(readlink -f -- "$last_backup")
        release=$(<"$backup/release-path")
        flow_file=$(<"$backup/flow-path")
        [[ -L "$current" && "$(readlink -- "$current")" == "$release" ]] ||
            fail '当前代码与该升级备份不匹配。'
        [[ -e "$backup/current" || -L "$backup/current" ]] || fail '原代码目录已不存在。'
        cp -a -- "$flow_file" "$backup/before-rollback-flows.json"
        if cmp -s -- "$backup/before-rollback-flows.json" "$backup/new-flows.json"; then
            cp -a -- "$backup/old-flows.json" "$backup/rollback-flows.json"
        else
            prepare_flow "$backup/before-rollback-flows.json" "$backup/new-flows.json" \
                "$backup/old-flows.json" "$backup/rollback-flows.json"
        fi
        if ! systemctl stop "${services[@]}"; then
            start_services || true
            fail '停止服务失败，代码和流程尚未切换。'
        fi
        if ! cmp -s -- "$flow_file" "$backup/before-rollback-flows.json"; then
            start_services || true
            fail '准备回退后 Node-RED 流程有变更，请重新运行回退。'
        fi
        restore_installation "$backup/rollback-flows.json" ||
            fail "回退未通过健康检查，请核对备份：$backup"
        printf '已回退并通过健康检查。备份：%s\n' "$backup"
        return
    fi

    for command in git tar; do
        command -v "$command" >/dev/null || fail "缺少命令：$command"
    done
    revision=$(git -C "$repo" rev-parse --verify "${target_version}^{commit}") ||
        fail "请先在克隆目录获取 Git 标签 $target_version。"
    git -C "$repo" merge-base --is-ancestor "$original_release_commit" "$revision" ||
        fail "Git 标签 $target_version 的提交不属于 v1.0.2 发布历史。"
    if [[ -f "$current/.bozhong-release" && "$(<"$current/.bozhong-release")" == "$revision" ]]; then
        check_services || fail '已安装目标版本，但服务健康检查失败。'
        printf '当前已是 %s，服务正常。\n' "$target_version"
        return
    fi
    [[ -f "$flow_file" && ! -L "$flow_file" ]] || fail "未找到 Node-RED 流程文件：$flow_file。流程文件不同可用 --flow-file 指定。"
    check_services || fail '现有服务健康检查失败，升级尚未开始。'
    stamp=$(date +%Y%m%d-%H%M%S)
    install -d -- "$backups" "$app_root/releases"
    backup=$(mktemp -d "$backups/rk-update-$target_version-$stamp.XXXXXXXX")
    release="$app_root/releases/$(basename -- "$backup")"
    mkdir -- "$release"
    printf '%s\n' "$release" > "$backup/release-path"
    printf '%s\n' "$flow_file" > "$backup/flow-path"
    git -C "$repo" show "$source_version:$flow_template" > "$backup/old-template.json"
    git -C "$repo" show "$revision:$flow_template" > "$backup/new-template.json"
    cp -a -- "$flow_file" "$backup/old-flows.json"
    prepare_flow "$backup/old-flows.json" "$backup/old-template.json" "$backup/new-template.json" "$backup/new-flows.json"
    git -C "$repo" archive "$revision" | tar --no-same-owner -xf - -C "$release"
    [[ -f "$release/backend/app/main.py" && -f "$release/frontend/index.html" ]] || fail '新版本不完整。'
    printf '%s\n' "$revision" > "$release/.bozhong-release"
    chown -R --reference="$(readlink -f -- "$current")" -- "$release"
    chmod --reference="$(readlink -f -- "$current")" -- "$release"
    printf '已准备 %s，备份目录：%s\n' "$target_version" "$backup"

    switching=1
    rollback_flow=
    trap rollback_on_error EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    systemctl stop "${services[@]}"
    cmp -s -- "$flow_file" "$backup/old-flows.json" || fail '备份后 Node-RED 流程有变更，请重新运行升级。'
    mv -T -- "$current" "$backup/current"
    ln -s -- "$release" "$current"
    if ! cmp -s -- "$backup/old-flows.json" "$backup/new-flows.json"; then
        rollback_flow="$backup/old-flows.json"
        replace_flow "$backup/new-flows.json"
    fi
    start_services || fail '新版本启动或健康检查失败。'
    ln -s -- "$backup" "$backup/last-link"
    mv -Tf -- "$backup/last-link" "$last_backup"
    switching=0
    printf '已升级到 %s，服务和数据库健康检查通过。\n' "$target_version"
}

main "$@"
