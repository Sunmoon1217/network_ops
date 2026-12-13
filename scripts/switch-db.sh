#!/bin/bash
# 切换数据库引擎（postgresql / mysql）：改写 envs/common.env 的 DB_ENGINE 并做只读自检。
# compose 侧不由环境变量选择：MySQL 内建在 compose.yml，PostgreSQL 用
#   docker compose -f compose.yml -f compose.db.yml up -d（!override 整体替换 db 服务）。
# 不改连接地址、不连库、不启停容器；完整语义见 handbook/deploy.md「MySQL 后端」。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"
COMMON_FILE="$ROOT/envs/common.env"
ENV_KEYS="DB_IMAGE_POSTGRES DB_IMAGE_MYSQL DB_PORT_POSTGRES DB_PORT_MYSQL"
COMMON_TMP=""
ENV_ERRORS=0
ENV_WARNS=0
CFG_ERRORS=0

cleanup() {
    if [ -n "$COMMON_TMP" ] && [ -f "$COMMON_TMP" ]; then rm -f "$COMMON_TMP"; fi
    return 0
}
trap cleanup EXIT

info() { printf '%s\n' "$*"; }
warn() { printf '警告: %s\n' "$*" >&2; }
die() { printf '错误: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
用法:
  ./scripts/switch-db.sh                    # 本帮助
  ./scripts/switch-db.sh mysql              # 改写 envs/common.env 的 DB_ENGINE（检查通过才落盘）
  ./scripts/switch-db.sh mysql --dry-run    # 只显示改动与校验结果，不写文件
  ./scripts/switch-db.sh --check            # 只读自检：当前引擎、compose 结构、envs 嵌套、凭据、连接地址

  --check 只报告问题、不改文件；有错误时退出码 1。
引擎取值: mysql（默认，compose.yml 内建）| postgresql（-f compose.db.yml 覆盖；CLI 也接受 pg/postgres 别名）
EOF
}

default_port() {
    case "$1" in mysql) printf '3306\n' ;; *) printf '5432\n' ;; esac
}

# 读某个 env 文件里某个键的值：去行内注释、去引号与空白
read_key() {
    local file="$1" key="$2"
    sed -nE "s|^[[:space:]]*${key}=(.*)$|\1|p" "$file" 2>/dev/null \
        | tail -n 1 \
        | sed -E 's/(^|[[:space:]]+)#.*$//' \
        | sed -E 's/[[:space:]]+$//; s/^["'"'"']//; s/["'"'"']$//'
}

read_var() {
    local value
    value="$(read_key "$ENV_FILE" "$1")"
    printf '%s\n' "${value:-$2}"
}

# 某后端用的内置库镜像（只用于展示）
image_for() {
    case "$1" in
        mysql) read_var DB_IMAGE_MYSQL mysql:8.0-oracle ;;
        postgresql) read_var DB_IMAGE_POSTGRES timescale/timescaledb:2.27.1-pg16 ;;
        *) printf '未知\n' ;;
    esac
}

env_key_count() {
    grep -cE "^[[:space:]]*$2=" "$1" 2>/dev/null || true
}

normalize() {
    case "$1" in
        postgresql|postgres|pg) printf 'postgresql\n' ;;
        mysql|mariadb) printf 'mysql\n' ;;
        *) die "不支持的数据库后端: $1（只接受 postgresql / mysql）" ;;
    esac
}

env_error() { ENV_ERRORS=$((ENV_ERRORS + 1)); info "  错误: $*"; }
env_warn() { ENV_WARNS=$((ENV_WARNS + 1)); info "  提示: $*"; }
cfg_error() { CFG_ERRORS=$((CFG_ERRORS + 1)); info "  错误: $*"; }

# 检查 .env 的数据库键：存在、唯一、取值合法；CRLF / 行尾空白只提示
check_env_file() {
    local file="$1" key count value
    ENV_ERRORS=0
    ENV_WARNS=0

    if [ "$file" = "$ENV_FILE" ]; then
        info "数据库键检查（.env）："
    else
        info "数据库键检查（候选内容）："
    fi
    if grep -q $'\r' "$file"; then env_warn "文件含 CRLF 换行，值里会带上 \\r"; fi
    if grep -qE '[[:space:]]+$' "$file"; then env_warn "存在行尾空白"; fi

    for key in $ENV_KEYS; do
        count="$(env_key_count "$file" "$key")"
        if [ "$count" -eq 0 ]; then
            if grep -qE "^[[:space:]]*#[[:space:]]*${key}=" "$file"; then
                env_error "$key 只有被注释掉的一行，等于没配"
            else
                env_error "缺少 $key"
            fi
            continue
        fi
        [ "$count" -eq 1 ] || env_error "$key 出现 $count 次（dotenv 取最后一个）"
        value="$(read_key "$file" "$key")"
        case "$key" in
            DB_IMAGE_*)
                [ -n "$value" ] || env_error "$key 为空"
                ;;
            DB_PORT_*)
                if ! printf '%s' "$value" | grep -qE '^[0-9]+$'; then
                    env_error "$key=$value 不是端口号"
                elif [ "$value" -lt 1 ] || [ "$value" -gt 65535 ]; then
                    env_error "$key=$value 超出 1-65535"
                fi
                ;;
        esac
    done

    if [ "$ENV_ERRORS" -eq 0 ] && [ "$ENV_WARNS" -eq 0 ]; then
        info "  通过：4 个数据库键齐全且合法"
    elif [ "$ENV_ERRORS" -eq 0 ]; then
        info "  通过（${ENV_WARNS} 处提示）"
    fi
}

# 取 compose 文件里某个 service / volume / secret 的块（按 2 空格缩进切）
block_of() {
    awk -v key="$2" '
        !inside && $0 ~ "^  " key ":[[:space:]]*$" { inside = 1; next }
        inside && ($0 ~ /^[^[:space:]]/ || $0 ~ "^  [A-Za-z0-9_.-]+:[[:space:]]*$") { exit }
        inside { print }
    ' "$1"
}

has() { printf '%s\n' "$1" | grep -qF -- "$2"; }

# db 服务相关配置是否自洽：compose.yml 内建 MySQL / compose.db.yml 的 !override PostgreSQL、
# envs 嵌套、卷与 secret 声明、凭据内容。纯文本核对——不解析 compose、不连库、不依赖 docker。
check_internal_db() {
    local target="$1" db_env="$ROOT/envs/db.env" common="${2:-$ROOT/envs/common.env}"
    local block vol_block s vol name

    if [ "$target" = postgresql ]; then
        # db: !override 行带后缀，block_of 的「行尾即键名」匹配不了，单独 awk
        block="$(awk '
            !inside && $0 ~ /^  db:( !override)?[[:space:]]*$/ { inside = 1; next }
            inside && ($0 ~ /^[^[:space:]]/ || $0 ~ /^  [A-Za-z0-9_.-]+:/) { exit }
            inside { print }
        ' "$ROOT/compose.db.yml")"
        if [ -z "$block" ]; then
            cfg_error "compose.db.yml 缺少 db 服务（PostgreSQL 覆盖块）"
            return
        fi
        grep -qF 'db: !override' "$ROOT/compose.db.yml" \
            || cfg_error "compose.db.yml 的 db 服务必须用 'db: !override' 整体替换（逐键合并会残留 MySQL 的 volumes / ports / command）"
        has "$block" 'envs/db.env'                            || cfg_error "postgresql 覆盖块没加载 envs/db.env，库拿不到 POSTGRES_*"
        has "$block" '- db_user'                              || cfg_error "postgresql 覆盖块没挂 db_user secret，POSTGRES_USER_FILE 读不到"
        has "$block" '- db_password'                          || cfg_error "postgresql 覆盖块没挂 db_password secret"
        has "$block" 'postgres_data:/var/lib/postgresql/data' || cfg_error "postgresql 覆盖块的数据卷挂载点被改了"
        has "$block" '}:5432"'                                || cfg_error "postgresql 覆盖块的容器端口不是 5432"
        has "$block" 'pg_isready'                             || cfg_error "postgresql 覆盖块的 healthcheck 不是 pg_isready"
    else
        block="$(block_of "$ROOT/compose.yml" db)"
        if [ -z "$block" ]; then
            cfg_error "compose.yml 缺少内建的 db 服务（MySQL）"
            return
        fi
        has "$block" 'envs/db.env'                            || cfg_error "mysql 服务没加载 envs/db.env，库拿不到 MYSQL_*"
        has "$block" '- db_password'                          || cfg_error "mysql 服务没挂 db_password secret，MYSQL_ROOT_PASSWORD_FILE 读不到"
        has "$block" 'mysql_data:/var/lib/mysql'              || cfg_error "mysql 服务的数据卷挂载点被改了"
        has "$block" '}:3306"'                                || cfg_error "mysql 服务的容器端口不是 3306"
        has "$block" 'mysqladmin ping'                        || cfg_error "mysql 服务的 healthcheck 不是 mysqladmin ping"
        has "$block" 'mysql_init.sh'                          || cfg_error "mysql 服务没挂 mysql_init.sh（测试库授权）"
        has "$block" 'DJANGO_ENV'                             || cfg_error "mysql 服务缺 DJANGO_ENV（mysql_init.sh 据此判断 prod 跳过授权）"
    fi

    # 顶层 volumes / secrets 声明不会被覆盖文件继承，必须两套都在 compose.yml 里
    for s in postgres_data:network-ops-pgdata mysql_data:network-ops-mysqldata; do
        vol="${s%%:*}"; name="${s#*:}"
        vol_block="$(block_of "$ROOT/compose.yml" "$vol")"
        [ -n "$vol_block" ] || cfg_error "compose.yml 的 volumes 没声明 ${vol}"
        has "$vol_block" "name: $name" || cfg_error "compose.yml 的 ${vol} 名字应为 $name"
    done
    for s in db_user db_password django_secret_key; do
        vol_block="$(block_of "$ROOT/compose.yml" "$s")"
        [ -n "$vol_block" ] || cfg_error "compose.yml 的 secrets 没声明 $s"
        has "$vol_block" 'file:' || cfg_error "compose.yml 的 secrets.$s 没有 file: 源"
    done

    # envs/db.env：只给 *_FILE，且按后端嵌套到镜像认的名字
    if [ ! -f "$db_env" ]; then
        cfg_error "envs/db.env 不存在（容器凭据层）"
        return
    fi
    grep -qE '^DB_USER_FILE=/run/secrets/db_user$' "$db_env" || cfg_error "envs/db.env 的 DB_USER_FILE 应指向 /run/secrets/db_user"
    grep -qE '^DB_PASSWORD_FILE=/run/secrets/db_password$' "$db_env" || cfg_error "envs/db.env 的 DB_PASSWORD_FILE 应指向 /run/secrets/db_password"
    if grep -qE '^POSTGRES_USER=' "$db_env" || grep -qE '^POSTGRES_PASSWORD=' "$db_env"; then
        cfg_error "envs/db.env 不能同时给 POSTGRES_USER / POSTGRES_PASSWORD：与 *_FILE 冲突，官方 entrypoint 会直接退出"
    fi
    if grep -qE '^MYSQL_USER_FILE=' "$db_env"; then
        cfg_error "envs/db.env 不能给 MYSQL_USER_FILE：MySQL 镜像没有这个机制（用户名走 MYSQL_USER）"
    fi
    case "$target" in
        postgresql)
            grep -qF 'POSTGRES_USER_FILE=${DB_USER_FILE}' "$db_env" || cfg_error "envs/db.env 需要 POSTGRES_USER_FILE=\${DB_USER_FILE}"
            grep -qF 'POSTGRES_PASSWORD_FILE=${DB_PASSWORD_FILE}' "$db_env" || cfg_error "envs/db.env 需要 POSTGRES_PASSWORD_FILE=\${DB_PASSWORD_FILE}"
            ;;
        mysql)
            grep -qF 'MYSQL_PASSWORD_FILE=${DB_PASSWORD_FILE}' "$db_env" || cfg_error "envs/db.env 需要 MYSQL_PASSWORD_FILE=\${DB_PASSWORD_FILE}"
            grep -qF 'MYSQL_ROOT_PASSWORD_FILE=${DB_PASSWORD_FILE}' "$db_env" || cfg_error "envs/db.env 需要 MYSQL_ROOT_PASSWORD_FILE=\${DB_PASSWORD_FILE}"
            ;;
    esac

    # common.env：库名 / 账号只定义一次，镜像认的名字靠同文件嵌套
    local db_name db_user
    db_name="$(read_key "$common" DB_NAME)"
    db_user="$(read_key "$common" DB_USER)"
    [ -n "$db_name" ] || cfg_error "envs/common.env 的 DB_NAME 为空"
    [ -n "$db_user" ] || cfg_error "envs/common.env 的 DB_USER 为空"
    grep -qF 'POSTGRES_DB=${DB_NAME}' "$common" || cfg_error "envs/common.env 的 POSTGRES_DB 应嵌套 \${DB_NAME}"
    grep -qF 'MYSQL_DATABASE=${DB_NAME}' "$common" || cfg_error "envs/common.env 的 MYSQL_DATABASE 应嵌套 \${DB_NAME}"
    grep -qF 'MYSQL_USER=${DB_USER}' "$common" || cfg_error "envs/common.env 的 MYSQL_USER 应嵌套 \${DB_USER}"

    # 凭据内容与 DB_USER 对齐：PG 用文件的用户名建库，MySQL 用 MYSQL_USER 建账号
    if [ -s "$ROOT/envs/secrets/db_user" ]; then
        local sec_user
        sec_user="$(tr -d '\r\n' < "$ROOT/envs/secrets/db_user")"
        if [ -n "$sec_user" ] && [ "$sec_user" != "$db_user" ]; then
            warn "envs/secrets/db_user 与 envs/common.env 的 DB_USER 不一致：两种后端的建库账号会不同，应用可能连不上"
        fi
    fi
}

# 引擎链路：common.env 的 DB_ENGINE（Django 驱动）与 compose 侧结构各归各，检查不串档
check_chain() {
    local target="$1" common="${2:-$ROOT/envs/common.env}" other
    local expected="DB_ENGINE=${target}"

    grep -qF "$expected" "$common" \
        || cfg_error "envs/common.env 的 DB_ENGINE 应为 ${expected}（运行 ./scripts/switch-db.sh ${target} 同步）"

    for other in db gunicorn; do
        if grep -qE '^[[:space:]]*DB_ENGINE=' "$ROOT/envs/$other.env" 2>/dev/null; then
            warn "envs/$other.env 里出现 DB_ENGINE=，会干扰 common.env 的唯一连接点，建议删掉"
        fi
    done

    # 凭据只在容器里走 /run/secrets/*；缺了说明还没在部署机上生成，不是配置错误
    local missing="" s
    for s in db_user db_password; do
        [ -s "$ROOT/envs/secrets/$s" ] || missing="$missing $s"
    done
    [ -z "$missing" ] || warn "envs/secrets/ 缺少:$missing（容器部署需要，在部署机上生成：bash envs/secrets/generate.sh）"
}

# 后端链路 + 内置库一并检查（切换路径用；第二个参数是候选 common.env）
check_config() {
    check_chain "$1" "$2"
    check_internal_db "$1" "$2"
}

# 连接地址：切换后端不会改 DB_HOST / DB_PORT，提示清楚库在哪里（单一来源 common.env）
show_endpoints() {
    local target="$1" host port volume explicit_port
    host="$(read_key "$ROOT/envs/common.env" DB_HOST)"
    port="$(read_key "$ROOT/envs/common.env" DB_PORT)"

    if [ -z "$host" ]; then host=db; fi
    if [ -z "$port" ]; then port="$(default_port "$target")"; fi

    if [ "$host" = db ]; then
        case "$target" in
            mysql) volume=network-ops-mysqldata ;;
            postgresql) volume=network-ops-pgdata ;;
        esac
        info "应用连库 : $host:$port（内置 db 服务，数据卷 $volume）"
    else
        info "应用连库 : $host:$port（外部库或宿主本机，与本机数据卷无关）"
    fi

    # 显式写了 DB_PORT 时，切后端不会跟着改端口——最常见的连错库来源
    explicit_port="$(read_key "$ROOT/envs/common.env" DB_PORT)"
    [ -z "$explicit_port" ] || case "$explicit_port" in
        "$(default_port "$target")") ;;
        *) warn "envs/common.env 显式写了 DB_PORT=$explicit_port，与 ${target} 默认端口不一致，切换后端不会改它" ;;
    esac

    if [ "$host" != db ] && [ "$target" = mysql ]; then
        warn "目标是 MySQL 而应用连的是外部库 $host：确认那台库是 MySQL 8.0.17+，且里面是 MySQL 的表"
    fi
    if [ "$host" != db ] && [ "$target" = postgresql ]; then
        warn "目标是 PostgreSQL 而应用连的是外部库 $host：确认那台库是 PostgreSQL"
    fi
}

report() {
    local target="$1" image
    image="$(image_for "$target")"
    info ""
    info "引擎     : $target"
    info "镜像     : $image"
    if [ "$target" = postgresql ]; then
        info "部署     : docker compose -f compose.yml -f compose.db.yml up -d"
    else
        info "部署     : docker compose up -d        # MySQL 内建，无需 -f"
    fi
    info "宿主直跑 : ./scripts/deploy-host.sh deploy（进程环境仍可覆盖）"
    info "回滚     : ./scripts/switch-db.sh <另一个引擎>    # 内置库的旧卷仍在，外部库不受影响"
    show_endpoints "$target"
    if [ "$target" = mysql ]; then
        info ""
        warn "MySQL 侧要求 8.0.17+；DDL 不可回滚，迁移失败只能删库重建（见 handbook/deploy.md）"
    fi
}

main() {
    local target="" dry_run=0 check_only=0 arg
    for arg in "$@"; do
        case "$arg" in
            -h|--help) usage; return 0 ;;
            --dry-run) dry_run=1 ;;
            --check) check_only=1 ;;
            -*) die "未知参数: $arg（用 --help 看用法）" ;;
            *) [ -z "$target" ] || die "一次只能指定一个后端"; target="$arg" ;;
        esac
    done

    # 无参数：只给用法
    if [ "$#" -eq 0 ]; then
        usage
        return 0
    fi

    [ -f "$ENV_FILE" ] || die ".env 不存在：先 cp .example.env .env 再按需修改"
    [ -f "$COMMON_FILE" ] || die "envs/common.env 不存在：先 cp envs/example/*.env envs/"
    [ -z "$target" ] || target="$(normalize "$target")"

    local current
    current="$(read_key "$COMMON_FILE" DB_ENGINE)"
    [ -n "$current" ] || current=mysql

    # --check：只读自检 + 校验，逐项打印结果，发现问题全部列出来，不改文件
    if [ "$check_only" -eq 1 ]; then
        local backend="$current" before
        if [ -n "$target" ]; then backend="$target"; fi

        info "当前引擎 : DB_ENGINE=$current（common.env；$(image_for "$current")）"
        if [ "$backend" != "$current" ]; then
            info "目标引擎 : $backend（$(image_for "$backend")）"
        fi

        check_env_file "$ENV_FILE"

        before=$CFG_ERRORS
        info "引擎链路 :"
        check_chain "$backend"
        if [ "$CFG_ERRORS" -eq "$before" ]; then
            info "  通过：common.env 的 DB_ENGINE 与 compose 侧结构（内建 mysql / !override 覆盖）一致"
        fi

        before=$CFG_ERRORS
        info "内置库（$backend）："
        check_internal_db "$backend"
        if [ "$CFG_ERRORS" -eq "$before" ]; then
            info "  通过：服务定义 / 卷与 secret 声明 / envs 嵌套 / 凭据一致"
        fi

        info "连接地址 :"
        show_endpoints "$backend"

        info ""
        if [ "$ENV_ERRORS" -gt 0 ] || [ "$CFG_ERRORS" -gt 0 ]; then
            info "共 $ENV_ERRORS 处 .env 错误、$CFG_ERRORS 处配置错误、$ENV_WARNS 处提示（只报告，不改文件）"
            return 1
        fi
        info "全部通过（$backend）：数据库键、后端链路与内置库配置自洽（未写入，未连库；$ENV_WARNS 处提示）"
        return 0
    fi

    # 只给 --dry-run、没给后端：没有可做的事
    if [ -z "$target" ]; then
        usage
        return 0
    fi

    # 候选文件：改写 common.env 的 DB_ENGINE，检查通过才落盘（根 .env 不参与引擎选择）
    COMMON_TMP="$(mktemp "$ROOT/common.env.tmp.XXXXXX")"
    cp "$COMMON_FILE" "$COMMON_TMP"
    sed -i -E "s|^([[:space:]]*DB_ENGINE=)[^#[:space:]]*(.*)$|\1${target}\2|" "$COMMON_TMP"
    chmod --reference="$COMMON_FILE" "$COMMON_TMP" 2>/dev/null || true

    check_config "$target" "$COMMON_TMP"
    if [ "$CFG_ERRORS" -gt 0 ]; then
        die "配置检查未通过（配置错误 $CFG_ERRORS），envs/common.env 未改动"
    fi

    if cmp -s "$COMMON_FILE" "$COMMON_TMP"; then
        info "当前已经是 ${target}，无需改动"
        report "$target"
        return 0
    fi

    info "--- envs/common.env 改动 ---"
    diff -u --label envs/common.env --label envs/common.env.new "$COMMON_FILE" "$COMMON_TMP" || true

    if [ "$dry_run" -eq 1 ]; then
        info ""
        info "未写入（--dry-run）。去掉后即生效。"
        return 0
    fi

    mv "$COMMON_TMP" "$COMMON_FILE" || die "envs/common.env 写入失败；请重跑 ./scripts/switch-db.sh ${target} 修正"
    COMMON_TMP=""
    info ""
    info "已写入 $COMMON_FILE"
    report "$target"
}

main "$@"
