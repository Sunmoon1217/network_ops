#!/bin/sh
# beat 容器入口：先同步系统配置、播种调度、刷一次链路缓存、补投一次采集，再启动 celery beat（DatabaseScheduler）。
# 补投原因（interval 条目首轮要等满周期）与调度自检见 handbook/deploy.md；参数原样追加给 celery beat。
# 调度存 DB（django_celery_beat）：条目由 seed_periodic_tasks 播种（只在缺失时创建，之后以 DB
# 为准，页面上改过的间隔与开关不会被还原）；pidfile 仍在 /tmp（/app 只读）。

set -e

python manage.py sync_config || echo "警告：系统配置同步失败，beat 继续启动（运行级配置回落默认值）" >&2

python manage.py seed_periodic_tasks || echo "警告：调度播种失败，beat 继续启动（沿用 DB 现有条目）" >&2

python manage.py refresh_link_cache || echo "警告：启动时链路缓存刷新失败，beat 继续启动（下个周期重试）" >&2

python manage.py collect_dashboard || echo "警告：启动时大屏采集投递失败，beat 继续启动（首个周期会重试）" >&2

python manage.py shell -c "from django_celery_beat.models import PeriodicTask; print('[beat] DB 调度条目:', sorted(PeriodicTask.objects.values_list('name', flat=True)))" \
    || echo "警告：beat 调度自检失败（表未迁移或 DB 不可达，不影响已播种调度）" >&2

exec celery -A netops beat \
    --loglevel="${CELERY_LOGLEVEL:-info}" \
    --scheduler=django_celery_beat.schedulers:DatabaseScheduler \
    --pidfile=/tmp/celerybeat.pid \
    "$@"
