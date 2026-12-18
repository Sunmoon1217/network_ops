"""运行时运营旋钮的读取层（存 ``core.RuntimeSetting``，admin 维护）。

与 ``integrations/config.py`` 同一约定：只做「读库 + 归一」，**不做缓存**——消费方
每次调用现读，admin 改完下一轮调用即生效（app / worker / consumer / beat 全部进程）。
键是白名单（``SETTING_DEFAULTS``），未建行回落代码默认值；已知键都是整数口径，
admin 误存非整数值时也回落默认并告警，不让一次坏配置打断业务链路。
"""

from logging import getLogger

logger = getLogger(__name__)

#: 旋钮白名单与代码默认值（未建 DB 行时的回落值）
SETTING_DEFAULTS: dict[str, int] = {
    "ACCESS_FLOW_MAX_QUEUE": 500,
    "ACCESS_FLOW_MAX_DELIVERIES": 20,
    "DASHBOARD_LINK_WINDOW_HOURS": 3,
    "DASHBOARD_LINK_CACHE_TTL": 600,
}

#: 各键的运维口径说明（admin 编辑页展示）
SETTING_HELP: dict[str, str] = {
    "ACCESS_FLOW_MAX_QUEUE": "访问流背压阈值：Stream 未投递积压超过即重试让路；Stream maxlen = 4 × 此值",
    "ACCESS_FLOW_MAX_DELIVERIES": "访问流毒消息判死阈值：投递次数达标即 XACK+XDEL（必须大于监控告警线 10）",
    "DASHBOARD_LINK_WINDOW_HOURS": "大屏链路折线窗口（小时），改完下一轮缓存刷新生效",
    "DASHBOARD_LINK_CACHE_TTL": "大屏链路缓存 TTL（秒），应大于刷新周期，Zabbix 抖动时保留上一份",
}

SETTING_KEY_CHOICES = [(key, key) for key in SETTING_DEFAULTS]


def get_setting(key: str) -> int:
    """读运营旋钮的当前值：DB 行优先，未建行或值损坏回落代码默认值。

    每次调用现读（不缓存），调用方通常是任务 / consumer / 大屏刷新等低频入口；
    ``key`` 必须在 ``SETTING_DEFAULTS`` 里（消费方硬编码传入，不是外部输入）。
    """
    from core.models import RuntimeSetting

    default = SETTING_DEFAULTS[key]
    row = RuntimeSetting.objects.filter(key=key).first()
    if row is None:
        return default
    try:
        return int(row.value)
    except (TypeError, ValueError):
        logger.warning("运行时参数 %s 值非法（%r），回落默认值 %s", key, row.value, default)
        return default
