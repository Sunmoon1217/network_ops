"""Zabbix API 客户端：进程级单例 + 懒创建 + 并发安全，结果校验成 ``schemas.py`` 的 DTO。

扩展方法只有「调官方 API → 校验 → 实例化」三步，编排留在 ingest 的 ``queries.py``。
用法、生命周期与覆写禁忌见 handbook/integrations.md「Zabbix 这条链」。
"""

import asyncio
import logging
from typing import Any, TypeVar

from aiohttp import ClientSession, ClientTimeout
from django.core.exceptions import ImproperlyConfigured
from pydantic import BaseModel
from zabbix_utils.aioapi import AsyncZabbixAPI

from core.integrations.config import aload_zabbix_config
from core.integrations.errors import IntegrationConnectionError

from .schemas import ZAPIAlert, ZAPIEvent, ZAPIGroup, ZAPIHistory, ZAPIHost, ZAPIItem, ZAPIProblem, ZAPITrigger

T = TypeVar("T", bound=BaseModel)

logger = logging.getLogger(__name__)

# 有限固化：只固定「保证 DTO 必填字段能取到」的输出口径，过滤条件仍由调用方按官方 API 给
_ITEM_PARAMS: dict[str, Any] = {
    "output": ["itemid", "name", "key_", "lastvalue", "lastclock"],
    "selectHosts": ["hostid", "host", "name"],  # 带出主机，供 ZAPIItem.hosts 实例化
}
_HISTORY_PARAMS: dict[str, Any] = {"output": "extend"}  # 保证 itemid / clock / value
_TRIGGER_PARAMS: dict[str, Any] = {
    "selectHosts": ["hostid", "host", "name"],
    "output": ["triggerid", "description", "opdata", "priority", "status", "value", "state", "error", "lastchange"],
}
_PROBLEM_PARAMS: dict[str, Any] = {"output": "extend", "object": 0}  # 只取触发器类问题
_EVENT_PARAMS: dict[str, Any] = {"output": "extend"}
_ALERT_PARAMS: dict[str, Any] = {"output": "extend"}


class TypedZabbixAPI(AsyncZabbixAPI):
    """官方 API 的薄封装：``<object>_get`` = 一次官方 ``<object>.get`` + 结果校验实例化。

    两条硬约束（对照 zabbix_utils 2.0.2 的 aioapi.py 实测）：
        1. **不覆写** ``__init__`` / ``login`` / ``logout``：父类构造会做同步版本探测，
           登录态与 session 存在 name-mangled 私有属性里，动了就破坏单例生命周期；
        2. **不覆写** ``__getattr__``：父类对**任意**未知属性都返回 ``APIObject``（连拼错的
           属性名都不会抛 AttributeError），动态分派不能被截断；扩展方法因此统一叫
           ``<object>_get``，避开 ``item`` / ``history`` / ``trigger`` 等动态对象名。

    ``_objects`` 是唯一的校验出口：result 必须是列表，逐条 ``model_validate``；
    失败原样抛（pydantic ``ValidationError`` 带字段信息），不降级成空结果。
    """

    @staticmethod
    def _objects(result: Any, model: type[T], method: str) -> list[T]:
        """校验 result 形态并逐条实例化成 DTO。"""
        if not isinstance(result, list):
            raise TypeError(f"{method} 的 result 不是列表，实际为 {type(result).__name__}")
        return [model.model_validate(row) for row in result]

    async def hostgroup_get(self, **params: Any) -> list[ZAPIGroup]:
        """官方 ``hostgroup.get`` → ``list[ZAPIGroup]``；参数原样透传。"""
        return self._objects(await self.hostgroup.get(**params), ZAPIGroup, "hostgroup.get")

    async def host_get(self, **params: Any) -> list[ZAPIHost]:
        """官方 ``host.get`` → ``list[ZAPIHost]``；参数原样透传。"""
        return self._objects(await self.host.get(**params), ZAPIHost, "host.get")

    async def item_get(self, **params: Any) -> list[ZAPIItem]:
        """官方 ``item.get`` → ``list[ZAPIItem]``；固化 output / selectHosts。"""
        return self._objects(await self.item.get(**(params | _ITEM_PARAMS)), ZAPIItem, "item.get")

    async def history_get(self, **params: Any) -> list[ZAPIHistory]:
        """官方 ``history.get`` → ``list[ZAPIHistory]``；固化 output=extend。"""
        return self._objects(await self.history.get(**(params | _HISTORY_PARAMS)), ZAPIHistory, "history.get")

    async def trigger_get(self, **params: Any) -> list[ZAPITrigger]:
        """官方 ``trigger.get`` → ``list[ZAPITrigger]``；固化 output / selectHosts。"""
        return self._objects(await self.trigger.get(**(params | _TRIGGER_PARAMS)), ZAPITrigger, "trigger.get")

    async def problem_get(self, **params: Any) -> list[ZAPIProblem]:
        """官方 ``problem.get`` → ``list[ZAPIProblem]``；固化 output=extend / object=0。"""
        return self._objects(await self.problem.get(**(params | _PROBLEM_PARAMS)), ZAPIProblem, "problem.get")

    async def event_get(self, **params: Any) -> list[ZAPIEvent]:
        """官方 ``event.get`` → ``list[ZAPIEvent]``；固化 output=extend。"""
        return self._objects(await self.event.get(**(params | _EVENT_PARAMS)), ZAPIEvent, "event.get")

    async def alert_get(self, **params: Any) -> list[ZAPIAlert]:
        """官方 ``alert.get`` → ``list[ZAPIAlert]``；固化 output=extend。"""
        return self._objects(await self.alert.get(**(params | _ALERT_PARAMS)), ZAPIAlert, "alert.get")


_zapi: TypedZabbixAPI | None = None
_zapi_loop: asyncio.AbstractEventLoop | None = None
_zapi_lock = asyncio.Lock()


async def get_zapi() -> TypedZabbixAPI:
    """取全局唯一的 TypedZabbixAPI，未创建（或已失效）时创建并登录。"""
    global _zapi, _zapi_loop

    async with _zapi_lock:
        loop = asyncio.get_running_loop()

        if _zapi is not None:
            if _zapi_loop is loop and not _zapi.client_session.closed:
                return _zapi
            await _dispose(_zapi)
            _zapi = None

        cfg = await aload_zabbix_config()
        if not cfg["enabled"]:
            raise ImproperlyConfigured("Zabbix 未配置：请在后台「外部连接配置」中添加 zabbix/default，并填写地址与至少一组凭据")

        # session 自己创建、自己关：不依赖库的 __internal_client（它只认 user/password
        # 登录后的 logout 才会关；token 登录或从未登录时没有公开的关闭出口）
        session = ClientSession(timeout=ClientTimeout(total=cfg["timeout"]))
        try:
            zapi = TypedZabbixAPI(url=cfg["base_url"], client_session=session)

            if cfg["token"]:
                await zapi.login(token=cfg["token"])
            else:
                await zapi.login(user=cfg["user"], password=cfg["password"])
        except Exception as exc:
            await _close_session(session)
            raise IntegrationConnectionError(f"Zabbix 连接失败：{type(exc).__name__}: {exc}") from None

        _zapi = zapi
        _zapi_loop = loop
        return _zapi


async def close_zapi() -> None:
    """登出并关闭单例，下次 get_zapi 会重建。幂等：无实例时直接返回。"""
    global _zapi, _zapi_loop

    async with _zapi_lock:
        if _zapi is None:
            return
        await _dispose(_zapi)
        _zapi = None
        _zapi_loop = None


async def _close_session(session: ClientSession) -> None:
    """尽力关闭 session；失败不阻断错误上抛。"""
    try:
        if not session.closed:
            await session.close()
    except Exception:  # 绑定的事件循环可能已关闭，交给 GC
        pass


async def _dispose(zapi: TypedZabbixAPI) -> None:
    """释放一个实例：先登出（回收服务端会话），再关 session；失败不阻断关闭。

    进程收尾（``worker_process_shutdown`` / ASGI shutdown）时，实例往往绑在一个**已经关闭**
    的事件循环上：此时 ``logout`` / ``close`` 都会抛 ``Event loop is closed``。一律吞掉——
    session 交给 GC，至少不会让收尾流程炸掉（这正是迁移前 ``close_zapi`` 无人调用的另一种
    失败形态：想关也关不掉）。
    """
    try:
        await zapi.logout()
    except Exception:  # 网络已断/会话已失效/循环已关时登出必然失败，忽略
        pass
    try:
        if not zapi.client_session.closed:
            await zapi.client_session.close()
    except Exception:  # 同上：绑定的 loop 已关闭时无法安全关闭
        logger.debug("关闭 Zabbix session 失败（绑定的事件循环可能已关闭），交给 GC")
