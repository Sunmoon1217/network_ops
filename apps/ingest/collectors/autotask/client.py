"""autotask（工单 / 巡检）的 HTTP 客户端：**只采集，不落库**。

原样保留旧项目的接口地址；工单 DTO 用 ``ExtraModel(extra="allow")`` 透传外部额外
字段（前端表格要 zhixing / shijian / status），不再只拷 case_no / title / shenqing。
"""

from django.core.exceptions import ImproperlyConfigured
from httpx2 import AsyncClient

from core.integrations.config import aload_autotask_config

from .schemas import Case, CaseResp, Inspect, InspectResp


async def _config() -> dict:
    """连接配置来自 ``core.IntegrationConfig``（system=autotask，见 config.py）。"""
    cfg = await aload_autotask_config()
    if not cfg["enabled"]:
        raise ImproperlyConfigured("autotask 未配置：请在后台「外部连接配置」中添加 autotask/default 并填写地址")
    return cfg


async def ensure_configured() -> dict:
    """采集前的前置校验：未配置直接报错，避免被逐接口异常吞掉。"""
    return await _config()


async def fetch_case():
    results: list[Case] = []
    cfg = await _config()
    url = f"{cfg['base_url']}/devices/search-network-gongdan"
    async with AsyncClient(timeout=cfg["timeout"]) as client:
        response = await client.get(url)
        if response.status_code != 200:
            raise RuntimeError(f"工单接口 HTTP {response.status_code}: {url}")

        data = response.json().get("message", [])
        if not data:
            raise RuntimeError(f"工单接口返回空数据: {url}")

        for item in data:
            resp = CaseResp.model_validate(item)
            results.append(
                Case.model_validate(
                    {
                        **resp.model_dump(),
                        "case_no": resp.gongdanhao,
                        "title": resp.gongdan_title,
                        "shenqing": resp.gongdan_appli,
                    }
                )
            )

    return results


async def fetch_inspect():
    results: list[Inspect] = []
    cfg = await _config()
    url = f"{cfg['base_url']}/devices/device-inspect"
    async with AsyncClient(timeout=cfg["timeout"]) as client:
        response = await client.get(url, timeout=300)
        if response.status_code != 200:
            raise RuntimeError(f"巡检接口 HTTP {response.status_code}: {url}")

        data = response.json().get("message", [])
        if not data:
            raise RuntimeError(f"巡检接口返回空数据: {url}")

        for item in data:
            resp = InspectResp.model_validate(item)
            results.append(
                Inspect(
                    name=resp.name,
                    cpu_avg=resp.cpu_avg,
                    cpu_max=resp.cpu_max,
                    memory_avg=resp.memory_avg,
                    memory_max=resp.memory_max,
                )
            )

    return results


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


async def fetch_line():
    """线路接口旧项目未实现；返回空列表而不是 None，调用方无需特判。"""
    return []
