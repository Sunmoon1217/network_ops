#!/bin/bash
# 切换环境档位（dev / prod）：同步改写 envs/common.env 与根 .env 的 DJANGO_ENV 行
# （宿主 load_dotenv 与 compose 插值两个来源，杜绝漂移），并做只读自检。
# 切 prod 时校验必填配置（SECRET_KEY / ALLOWED_HOSTS / DB / Redis / 凭据文件），
# 检查不通过不落盘。守卫矩阵见 handbook/settings.md；部署形态见 envs/README.md。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"
COMMON_FILE="$ROOT/envs/common.env"
TMP=""
COMMON_TMP=""
CFG_ERRORS=0
CFG_WARNS=0

cleanup() {
    if [ -n "$TMP" ] && [ -f "$TMP" ]; then rm -f "$TMP"; fi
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
  ./scripts/switch-env.sh dev | prod        # 同步改写 envs/common.env 与根 .env 的 DJANGO_ENV
  ./scripts/switch-env.sh prod --dry-run    # 只显示两个文件的改动与校验结果，不写文件
  ./scripts/switch-env.sh --check           # 只读自检：档位、prod 必填项、旧文件残留

  --check 只报告问题、不改文件；有错误时退出码 1。
档位取值: dev（默认）| prod
EOF
}

# 读某个 env 文件里某个键的值：去行内注释、去引号与空白
read_key() {
    local file="$1" key="$2"
    sed -nE "s|^[[:space:]]*${key}=(.*)$|\1|p" "$file" 2>/dev/null \
        | tail -n 1 \
        | sed -E 's/(^|[[:space:]]+)#.*$//' \
        | sed -E 's/[[:space:]]+$//; s/^["'"'"']//; s/["'"'"']$//'
}

cfg_error() { CFG_ERRORS=$((CFG_ERRORS + 1)); info "  错误: $*"; }
cfg_warn() { CFG_WARNS=$((CFG_WARNS + 1)); info "  提示: $*"; }

normalize() {
    case "$1" in
        dev|development) printf 'dev\n' ;;
        prod|production) printf 'prod\n' ;;
        *) die "不支持的环境档位: $1（只接受 dev / prod）" ;;
    esac
}

# 检查旧分层残留文件（env 合并后这两个文件不应再存在）
check_legacy_files() {
    local f
    for f in "$ROOT/envs/container.env" "$ROOT/envs/host.env"; do
        if [ -f "$f" ]; then
            cfg_warn "存在旧分层文件 $(basename "$f")：env 已合并进 common.env，把里面的现场值搬过去后删除"
        fi
    done
}

# prod 必填项校验（与 settings/prod.py 的守卫矩阵一致；common 是候选内容）
check_prod_required() {
    local common="$1" key value file
    CFG_ERRORS=0

    info "prod 必填项检查："
    # DJANGO_SECRET_KEY(_FILE)
    value="$(read_key "$common" DJANGO_SECRET_KEY_FILE)"
    if [ -n "$value" ]; then
        case "$value" in
            /*) file="$value" ;;
            *) file="$ROOT/$value" ;;
        esac
        [ -s "$file" ] || cfg_error "DJANGO_SECRET_KEY_FILE=$value 指向的文件不存在或为空（bash envs/secrets/generate.sh）"
    else
        value="$(read_key "$common" DJANGO_SECRET_KEY)"
        [ -n "$value" ] || cfg_error "缺少 DJANGO_SECRET_KEY(_FILE)（bash envs/secrets/generate.sh 后在 common.env 凭据链段打开 DJANGO_SECRET_KEY_FILE）"
    fi

    # ALLOWED_HOSTS：非空且不含 *
    value="$(read_key "$common" DJANGO_ALLOWED_HOSTS)"
    if [ -z "$value" ]; then
        cfg_error "DJANGO_ALLOWED_HOSTS 为空（逗号分隔的域名/IP，例如 netops.example.com,10.0.0.5）"
    elif [ "$value" = "*" ] || printf '%s' "$value" | grep -qE '(^|,)[[:space:]]*\*[[:space:]]*(,|$)'; then
        cfg_error "DJANGO_ALLOWED_HOSTS=$value 含 '*'：生产必须写具体域名/IP"
    fi

    # DB / Redis 地址与凭据
    for key in DB_HOST REDIS_HOST; do
        [ -n "$(read_key "$common" "$key")" ] || cfg_error "$key 为空（全容器填 db/redis，宿主 app 填 127.0.0.1）"
    done
    value="$(read_key "$common" DB_PASSWORD_FILE)"
    if [ -n "$value" ]; then
        case "$value" in
            /*) file="$value" ;;
            *) file="$ROOT/$value" ;;
        esac
        [ -s "$file" ] || cfg_error "DB_PASSWORD_FILE=$value 指向的文件不存在或为空（bash envs/secrets/generate.sh）"
    else
        [ -n "$(read_key "$common" DB_PASSWORD)" ] || cfg_error "缺少 DB_PASSWORD(_FILE)（数据库凭据）"
    fi

    # secrets 目录自检（容器侧 compose secrets 与宿主相对路径共用同一份；*_FILE 已启用时上面已逐项报错）
    local missing="" s
    for s in db_user db_password django_secret_key; do
        [ -s "$ROOT/envs/secrets/$s" ] || missing="$missing $s"
    done
    [ -z "$missing" ] || cfg_warn "envs/secrets/ 缺少:$missing（容器部署需要；宿主 app 不走 *_FILE 可忽略。生成：bash envs/secrets/generate.sh）"
}

rewrite_django_env() {
    # 只替换 DJANGO_ENV= 行的值；根 .env 没有该行就补一行（compose 插值 ${DJANGO_ENV:-dev} 用）
    sed -i -E "s|^([[:space:]]*DJANGO_ENV=)[^#[:space:]]*(.*)$|\1${target}\2|" "$1"
    if ! grep -qE "^[[:space:]]*DJANGO_ENV=" "$1"; then
        printf '\n# settings 环境档位（./scripts/switch-env.sh 维护）：dev / prod\nDJANGO_ENV=%s\n' "$target" >> "$1"
    fi
}

main() {
    local target="" dry_run=0 check_only=0 arg
    for arg in "$@"; do
        case "$arg" in
            -h | --help) usage; return 0 ;;
            --dry-run) dry_run=1 ;;
            --check) check_only=1 ;;
            -*) die "未知参数: $arg（用 --help 看用法）" ;;
            *) [ -z "$target" ] || die "一次只能指定一个档位"; target="$arg" ;;
        esac
    done

    if [ "$#" -eq 0 ]; then
        usage
        return 0
    fi

    [ -f "$COMMON_FILE" ] || die "envs/common.env 不存在：先 cp envs/example/*.env envs/"
    [ -z "$target" ] || target="$(normalize "$target")"

    local current
    current="$(read_key "$COMMON_FILE" DJANGO_ENV)"
    [ -n "$current" ] || current=dev

    # --check：只读自检，逐项打印，不改文件
    if [ "$check_only" -eq 1 ]; then
        local backend="$current"
        [ -n "$target" ] && backend="$target"
        backend="$(normalize "$backend")"   # 拼错/旧值（如 container）直接拒绝并提示

        info "当前档位 : DJANGO_ENV=$current（common.env）"
        [ -f "$ENV_FILE" ] && info "根 .env  : DJANGO_ENV=$(read_key "$ENV_FILE" DJANGO_ENV)（compose 插值用）"

        check_legacy_files

        if [ "$backend" = "prod" ]; then
            check_prod_required "$COMMON_FILE"
        else
            info "dev 档位无必填项校验"
        fi

        info ""
        if [ "$CFG_ERRORS" -gt 0 ]; then
            info "共 $CFG_ERRORS 处错误、$CFG_WARNS 处提示（只报告，不改文件）"
            return 1
        fi
        info "全部通过（$backend）：$CFG_WARNS 处提示"
        return 0
    fi

    # 只给 --dry-run、没给档位：没有可做的事
    if [ -z "$target" ]; then
        usage
        return 0
    fi

    [ -f "$ENV_FILE" ] || die ".env 不存在：先 cp .example.env .env 再按需修改"

    # 候选文件：检查通过才落盘
    TMP="$(mktemp "$ROOT/.env.tmp.XXXXXX")"
    COMMON_TMP="$(mktemp "$ROOT/common.env.tmp.XXXXXX")"
    cp "$ENV_FILE" "$TMP"
    cp "$COMMON_FILE" "$COMMON_TMP"
    rewrite_django_env "$TMP"
    rewrite_django_env "$COMMON_TMP"
    chmod --reference="$ENV_FILE" "$TMP" 2>/dev/null || true
    chmod --reference="$COMMON_FILE" "$COMMON_TMP" 2>/dev/null || true

    check_legacy_files
    if [ "$target" = "prod" ]; then
        check_prod_required "$COMMON_TMP"
    fi
    if [ "$CFG_ERRORS" -gt 0 ]; then
        die "配置检查未通过（$CFG_ERRORS 处错误），两个文件都未改动"
    fi

    info "--- .env 改动 ---"
    diff -u --label .env --label .env.new "$ENV_FILE" "$TMP" || true
    info "--- envs/common.env 改动 ---"
    diff -u --label envs/common.env --label envs/common.env.new "$COMMON_FILE" "$COMMON_TMP" || true

    if [ "$dry_run" -eq 1 ]; then
        info ""
        info "未写入（--dry-run）。去掉后即生效。"
        return 0
    fi

    mv "$TMP" "$ENV_FILE"
    TMP=""
    mv "$COMMON_TMP" "$COMMON_FILE" || die "envs/common.env 写入失败；请重跑 ./scripts/switch-env.sh ${target} 修正"
    COMMON_TMP=""

    info ""
    info "已写入 $ENV_FILE 与 $COMMON_FILE（DJANGO_ENV=$target）"
    if [ "$target" = "prod" ]; then
        info "宿主部署：./scripts/deploy-host.sh deploy；容器部署：docker compose up -d code-init && docker compose up -d"
    fi
}

main "$@"
