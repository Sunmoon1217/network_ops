"""autotask（工单 / 巡检）的 HTTP 客户端：**只采集，不落库**。

原样保留旧项目的接口地址；工单 DTO 用 ``ExtraModel(extra="allow")`` 透传外部额外
字段（前端表格要 zhixing / shijian / status），不再只拷 case_no / title / shenqing。
"""

from collections.abc import Callable
from typing import Any, TypeVar

from django.core.exceptions import ImproperlyConfigured
from httpx2 import AsyncClient
from pydantic import BaseModel

from core.integrations.config import aload_autotask_config

from .schemas import Case, CaseResp, Inspect, InspectResp, LineFlow, LineFlowResp, Slb, SlbResp

T = TypeVar("T")


async def _config() -> dict:
    """连接配置来自 ``core.IntegrationConfig``（system=autotask，见 config.py）。"""
    cfg = await aload_autotask_config()
    if not cfg["enabled"]:
        raise ImproperlyConfigured("autotask 未配置：请在后台「外部连接配置」中添加 autotask/default 并填写地址")
    return cfg


async def ensure_configured() -> dict:
    """采集前的前置校验：未配置直接报错，避免被逐接口异常吞掉。"""
    return await _config()


async def _get_json(path: str, label: str, *, timeout: float | None = None, allow_empty: bool = False) -> Any:
    """GET ``{base_url}/{path}`` → 响应 JSON；非 200（或非 allow_empty 时返回空）直接报错。

    ``timeout`` 是单接口覆盖值（秒），不给则用连接配置的 timeout。
    """
    cfg = await _config()
    url = f"{cfg['base_url']}/{path}"
    async with AsyncClient(timeout=cfg["timeout"]) as client:
        response = await client.get(url, timeout=timeout or cfg["timeout"])
        if response.status_code != 200:
            raise RuntimeError(f"{label}接口 HTTP {response.status_code}: {url}")

        data = response.json()
        if not data and not allow_empty:
            raise RuntimeError(f"{label}接口返回空数据: {url}")
        return data


async def _fetch_list(path: str, label: str, resp_model: type[BaseModel], map_item: Callable[[Any], T], *, timeout: float | None = None) -> list[T]:
    """列表型接口公共流程：取 ``message`` 数组 → 逐条校验 → 映射成目标 DTO。"""
    data = await _get_json(path, label, timeout=timeout, allow_empty=True)
    rows = data.get("message", [])
    if not rows:
        raise RuntimeError(f"{label}接口返回空数据")
    return [map_item(resp_model.model_validate(item)) for item in rows]


async def fetch_case():
    """拉取网络工单列表（中文响应字段映射成 Case DTO）。"""

    def to_case(resp: CaseResp) -> Case:
        return Case.model_validate(
            {
                **resp.model_dump(),
                "case_no": resp.gongdanhao,
                "title": resp.gongdan_title,
                "shenqing": resp.gongdan_appli,
            }
        )

    return await _fetch_list("devices/search-network-gongdan/", "工单", CaseResp, to_case)


async def fetch_inspect():
    """拉取设备巡检结果列表（CPU / 内存均值与峰值）。"""

    def to_inspect(resp: InspectResp) -> Inspect:
        return Inspect(
            name=resp.name,
            cpu_avg=resp.cpu_avg,
            cpu_max=resp.cpu_max,
            memory_avg=resp.memory_avg,
            memory_max=resp.memory_max,
        )

    return await _fetch_list("devices/device-inspect/", "巡检", InspectResp, to_inspect, timeout=300)


async def fetch_line_flow():
    """专线巡检：返回 (专线路数, 波分数)；线数对应旧项目的 message 条目数。

    空 body 不算错，``LineFlowResp`` 带默认值，缺字段时采到全 0。
    """
    data = await _get_json("devices/line-flow/", "专线巡检", timeout=300, allow_empty=True)
    resp = LineFlowResp.model_validate(data)
    return LineFlow(lines=len(resp.message), wdm=resp.bofen_number)


async def fetch_slb():
    """千云 SLB 概数：实例数 + 监听数。"""
    data = await _get_json("qianyun/get-slb-info/", "SLB", timeout=120)
    resp = SlbResp.model_validate(data)
    return Slb(instance=resp.slb_number, listener=resp.licencer_number)


async def fetch_device_display_info(mgt_ip: str) -> dict:
    """按管理地址查设备展示信息（常用命令）；返回接口原始 JSON，由调用方按字段取用。"""
    cfg = await _config()
    url = f"{cfg['base_url']}/devices/device-display-info/"
    # 外部接口字段原样拼写为 distination_ip，不要纠正
    payload = {"distination_ip": mgt_ip, "config": "command"}
    async with AsyncClient(timeout=cfg["timeout"]) as client:
        response = await client.post(url, json=payload)
        if response.status_code != 200:
            raise RuntimeError(f"设备展示信息接口 HTTP {response.status_code}: {url}")
        return response.json()
