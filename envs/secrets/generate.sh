#!/bin/bash
# 生成 secrets 文件到 envs/secrets/（db_user / db_password / django_secret_key）。
# db 凭据默认沿用 .env 的值（避免已有数据卷密码被改）；--random 生成随机密码；
# django_secret_key 没有「沿用旧值」语义：缺文件即生成随机密钥，已存在则跳过（保持稳定）。--force 覆盖。
# 凭据语义与轮换注意见 envs/secrets/README.md 与 handbook/deploy.md。

set -eu

cd "$(dirname "$0")/../.."   # 切到项目根：.env 在根、密钥在 envs/secrets/

SECRETS_DIR=envs/secrets
MODE=from-env
FORCE=0

usage() {
    cat <<'EOF'
生成 secrets 文件（db_user / db_password / django_secret_key）

用法：
  bash envs/secrets/generate.sh            # 默认：db 凭据沿用 .env 现有值；django_secret_key 缺失时生成
  bash envs/secrets/generate.sh --random   # db 凭据生成随机强密码（只适用于全新的数据卷）
  bash envs/secrets/generate.sh --force    # 覆盖已存在的文件（django_secret_key 换新即全员 session 失效）
EOF
}

for arg in "$@"; do
    case "$arg" in
        --random) MODE=random ;;
        --force) FORCE=1 ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            echo "未知参数：$arg（用 --help 看用法）" >&2
            exit 2
            ;;
    esac
done

# 从 .env 取值（简化解析：行内注释、行尾空格、成对引号、$$ → $；复杂密码请手工建文件）
env_value() {
    [ -f .env ] || return 0
    sed -n "s/^$1=//p" .env | tail -n 1 |
        sed -e 's/[[:space:]]#.*$//' -e 's/[[:space:]]*$//' \
            -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/" -e 's/\$\$/\$/g'
}

random_secret() {
    # 只取字母数字：避免各类 cfg/URL 里再出现转义问题；长度作第一个参数（默认 32）
    tr -dc 'A-Za-z0-9' < /dev/urandom | head -c "${1:-32}"
}

write_secret() {
    name=$1
    value=$2
    path="$SECRETS_DIR/$name"
    if [ -e "$path" ] && [ "$FORCE" -ne 1 ]; then
        echo "跳过 $path（已存在；要覆盖加 --force）"
        return 0
    fi
    printf '%s\n' "$value" > "$path"
    chmod 600 "$path"
    echo "已写入 $path"
}

umask 077
mkdir -p "$SECRETS_DIR"

user=$(env_value DB_USER)
[ -n "$user" ] || user=netops

if [ "$MODE" = random ]; then
    password=$(random_secret)
    echo "使用随机密码（请确认数据卷是新的，或之后进库 ALTER USER 改密码）"
else
    password=$(env_value DB_PASSWORD)
    [ -n "$password" ] || password=netops_password
    echo "沿用 .env 里的 DB_USER / DB_PASSWORD（没有就用默认值）"
fi

write_secret db_user "$user"
write_secret db_password "$password"
write_secret django_secret_key "$(random_secret 50)"

cat <<'EOF'

下一步：
  docker compose up -d db            # 首次部署：数据卷会按这份凭据初始化
  docker compose up -d --build app worker
查看（可选）：cat envs/secrets/db_password
EOF
