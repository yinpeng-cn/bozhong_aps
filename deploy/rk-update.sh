#!/usr/bin/env bash
set -Eeuo pipefail

# Upgrade the existing RK installation to the current v1.0.3 release.
app_root=/opt/bozhong-aps
current="$app_root/current"
backups="$app_root/backups"
flow_file=/var/lib/bozhong-aps/node-red/flows.json
source_version=v1.0.2
target_version=v1.0.3
last_backup="$backups/rk-update-$target_version-last"
source_release_commit=291ef2057dbb41f52c3873c27bc58ab409f0152f
migration_release_commit=cf4b4d4fce9515eb93af74fb8c2066d66be2c38a
backend_env=/etc/bozhong-aps/backend.env
migration=backend/sql/050_erp_order_line_status.sql
purchase_migration=backend/sql/051_order_purchase_materials.sql
completed_orders_migration=backend/sql/052_exclude_completed_orders_from_schedule.sql
flow_template=backend/integrations/node-red/aps_production_sync_flow.json
manual_flow_template=backend/integrations/node-red/k3cloud_to_aps_sequential_flow.json
services=(bozhong-backend bozhong-k3-adapter bozhong-nodered)
repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"

usage() {
    printf '用法：sudo bash deploy/rk-update.sh %s [--flow-file /绝对路径/flows.json]\n' "$target_version"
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
    python3 - "$live" "$before" "$after" "$output" "${5:-}" <<'PY'
import json
from pathlib import Path
import sys

live, before, after, output = (Path(path) for path in sys.argv[1:5])
installed = Path(sys.argv[5]) if sys.argv[5] else None
managed = ('aps-source-request', 'aps-source-retry-router', 'aps-normalize', 'aps-aps-retry-router',
           'k3-source-config', 'k3-prepare', 'k3-next', 'k3-http-ack')

def read(path):
    document = json.loads(path.read_text(encoding="utf-8"))
    values = document.get("flows") if isinstance(document, dict) else document
    if not isinstance(values, list):
        sys.exit(f"无法读取 Node-RED 流程：{path}")
    nodes = {}
    for node in values:
        key = node.get("id")
        if key not in managed:
            continue
        if key in nodes or node.get("type") != "function" or not isinstance(node.get("func"), str):
            sys.exit(f"Node-RED 函数节点异常：{key}（{path}）")
        nodes[key] = node
    return document, nodes

def normalize(node):
    return node["func"].replace("\r\n", "\n").rstrip("\n") if node else None

document, current = read(live)
old = read(before)[1]
new = read(after)[1]
previous = read(installed)[1] if installed else {}
changed = False
for key in managed:
    target = new.get(key)
    if normalize(target) == normalize(old.get(key)):
        continue
    node = current.get(key)
    if target is None or node is None:
        sys.exit(f"未找到需升级的 Node-RED 函数节点：{key}")
    if normalize(node) == normalize(target):
        continue
    if normalize(node) not in (normalize(old.get(key)), normalize(previous.get(key))):
        sys.exit(f"现场「{node.get('name') or key}」函数和 Git 版本有差异，请先核对该节点。")
    node["func"] = target["func"]
    changed = True

if changed:
    output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
}

write_flow_template() {
    python3 - "$repo" "$1" "$2" "$flow_template" "$manual_flow_template" <<'PY'
import json
from pathlib import Path
from subprocess import check_output
import sys

repo, revision, output, *templates = sys.argv[1:]
nodes = []
for template in templates:
    nodes.extend(json.loads(check_output(['git', '-C', repo, 'show', f'{revision}:{template}'])))
Path(output).write_text(json.dumps(nodes, ensure_ascii=False), encoding='utf-8')
PY
}

prepare_database() {
    systemd-run --quiet --wait --pipe --collect --property="EnvironmentFile=$backend_env" \
        /usr/bin/python3 - "$backup" "$@" <<'PY'
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

backup = Path(sys.argv[1])
migrations = [path for path in sys.argv[2:] if path]
url = urlsplit(os.environ.get('DATABASE_URL', ''))
if url.scheme.split('+', 1)[0] not in ('postgres', 'postgresql') or not url.path.strip('/'):
    sys.exit('后端服务配置中缺少有效的 PostgreSQL DATABASE_URL。')
query = dict(parse_qsl(url.query, keep_blank_values=True))
environment = os.environ.copy()
password = query.pop('password', None)
if password is None and url.password is not None:
    password = unquote(url.password)
if password is not None:
    environment['PGPASSWORD'] = password
ssl_password = query.pop('sslpassword', None)
if ssl_password is not None:
    environment['PGSSLPASSWORD'] = ssl_password
authority = url.netloc.rsplit('@', 1)[-1]
if url.username is not None:
    authority = url.netloc.rsplit('@', 1)[0].split(':', 1)[0] + '@' + authority
dsn = f'postgresql://{authority}{url.path}'
if query:
    dsn += '?' + urlencode(query)
os.umask(0o077)
temporary_dump = backup / 'database.dump.partial'
database = ['--no-password', '--dbname', dsn]
if subprocess.run(['pg_dump', *database, '--format=custom', '--file', str(temporary_dump)], env=environment).returncode:
    sys.exit('数据库备份失败，迁移未执行。')
temporary_dump.rename(backup / 'database.dump')
for migration in migrations:
    if subprocess.run(['psql', '-X', *database, '--set', 'ON_ERROR_STOP=1', '--file', migration], env=environment).returncode:
        sys.exit(f'数据库迁移 {Path(migration).name} 执行失败。')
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
    local mode="${1:-}" command revision stamp installed_revision installed_template= migration_path
    local flow_base="$source_version"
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

    for command in git tar systemd-run pg_dump; do
        command -v "$command" >/dev/null || fail "缺少命令：$command"
    done
    revision=$(git -C "$repo" rev-parse --verify "${target_version}^{commit}") ||
        fail "请先在克隆目录获取 Git 标签 $target_version。"
    git -C "$repo" merge-base --is-ancestor "$source_release_commit" "$revision" ||
        fail "Git 标签 $target_version 的提交不属于 $source_version 发布历史。"
    if [[ -f "$current/.bozhong-release" && "$(<"$current/.bozhong-release")" == "$revision" ]]; then
        check_services || fail '已安装目标版本，但服务健康检查失败。'
        printf '当前已是 %s，服务正常。\n' "$target_version"
        return
    fi
    [[ -f "$backend_env" ]] || fail "未找到现有后端服务配置：$backend_env"
    [[ -f "$flow_file" && ! -L "$flow_file" ]] || fail "未找到 Node-RED 流程文件：$flow_file。流程文件不同可用 --flow-file 指定。"
    check_services || fail '现有服务健康检查失败，升级尚未开始。'
    stamp=$(date +%Y%m%d-%H%M%S)
    install -d -- "$backups" "$app_root/releases"
    backup=$(mktemp -d "$backups/rk-update-$target_version-$stamp.XXXXXXXX")
    release="$app_root/releases/$(basename -- "$backup")"
    mkdir -- "$release"
    printf '%s\n' "$release" > "$backup/release-path"
    printf '%s\n' "$flow_file" > "$backup/flow-path"
    migration_path="$release/$migration"
    if [[ -f "$current/.bozhong-release" ]]; then
        installed_revision=$(<"$current/.bozhong-release")
        if [[ "$installed_revision" =~ ^[0-9a-f]{40}$ ]] &&
                git -C "$repo" cat-file -e "${installed_revision}^{commit}" 2>/dev/null; then
            if git -C "$repo" merge-base --is-ancestor "$migration_release_commit" "$installed_revision"; then
                flow_base="$installed_revision"
                migration_path=
            else
                installed_template="$backup/installed-template.json"
                write_flow_template "$installed_revision" "$installed_template"
            fi
        fi
    fi
    command -v psql >/dev/null || fail '缺少命令：psql'
    write_flow_template "$flow_base" "$backup/old-template.json"
    write_flow_template "$revision" "$backup/new-template.json"
    cp -a -- "$flow_file" "$backup/old-flows.json"
    prepare_flow "$backup/old-flows.json" "$backup/old-template.json" "$backup/new-template.json" "$backup/new-flows.json" "$installed_template"
    git -C "$repo" archive "$revision" | tar --no-same-owner -xf - -C "$release"
    [[ -f "$release/backend/app/main.py" && -f "$release/frontend/index.html" && -f "$release/$migration" && -f "$release/$purchase_migration" && -f "$release/$completed_orders_migration" ]] || fail '新版本不完整。'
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
    printf '%s\n' '正在备份数据库并更新订单物料和排产状态规则。'
    prepare_database "$migration_path" "$release/$purchase_migration" "$release/$completed_orders_migration" || fail "数据库准备失败，请核对备份目录：$backup"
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
