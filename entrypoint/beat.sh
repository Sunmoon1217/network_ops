#!/bin/sh
# beat 容器入口：先刷一次链路缓存、补投一次采集，再启动 celery beat（DatabaseScheduler）。
# 补投原因（interval 条目首轮要等满周期）与调度自检见 handbook/deploy.md；参数原样追加给 celery beat。
# 调度存 DB（django_celery_beat）：启动时把 CELERY_BEAT_SCHEDULE 自动 UPSERT 进 DB 调度表，
# 之后以 DB 为准（页面改动触发增量同步）；pidfile 仍在 /tmp（/app 只读）。

set -e

python manage.py refresh_link_cache || echo "警告：启动时链路缓存刷新失败，beat 继续启动（下个周期重试）" >&2

python manage.py collect_dashboard || echo "警告：启动时大屏采集投递失败，beat 继续启动（首个周期会重试）" >&2

python manage.py shell -c "from django_celery_beat.models import PeriodicTask; from netops.celery import app; print('[beat] 代码调度条目:', sorted(app.conf.beat_schedule)); print('[beat] DB 调度表现有:', PeriodicTask.objects.count(), '条')" \
    || echo "警告：beat 调度自检失败（表未迁移或 DB 不可达，不影响代码侧调度）" >&2

exec celery -A netops beat \
    --loglevel="${CELERY_LOGLEVEL:-info}" \
    --scheduler=django_celery_beat.schedulers:DatabaseScheduler \
    --pidfile=/tmp/celerybeat.pid \
    "$@"
