"""Grafana HTTP 客户端：列出 dashboard 与面板，供数据可视化页的编辑器拉取选项。

只读代理：用实例配置的 ``base_url`` + service account token 调 Grafana 开放 API，
不做缓存与重试（编辑器低频调用）。连接配置解析见 ``core/integrations/config.py``。
"""

from __future__ import annotations

from typing import Any

import requests


class GrafanaError(RuntimeError):
    """Grafana API 调用失败（网络 / 认证 / 非预期响应）。"""


def _get(cfg: dict[str, Any], path: str, params: dict[str, str] | None = None) -> Any:
    url = f"{cfg['base_url'].rstrip('/')}{path}"
    headers = {"Authorization": f"Bearer {cfg['token']}"} if cfg.get("token") else {}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=cfg.get("timeout", 30))
    except requests.RequestException as exc:
        raise GrafanaError(f"Grafana 请求失败：{exc}") from exc
    if resp.status_code != 200:
        raise GrafanaError(f"Grafana 返回 {resp.status_code}：{resp.text[:200]}")
    return resp.json()


def list_dashboards(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """全部 dashboard 的 ``{uid, title}``；一次拉全（Grafana search 默认 5000 条上限）。"""
    data = _get(cfg, "/api/search", {"type": "dash-db", "limit": "5000"})
    return [{"uid": item["uid"], "title": item["title"]} for item in data if item.get("uid")]


def get_dashboard_panels(cfg: dict[str, Any], uid: str) -> list[dict[str, Any]]:
    """dashboard 内全部面板的 ``{id, title, type}``；旧版 row 容器内的嵌套面板拍平。"""
    data = _get(cfg, f"/api/dashboards/uid/{uid}")
    panels = data.get("dashboard", {}).get("panels") or []
    result = []
    for panel in panels:
        children = panel.get("panels")
        if children:
            result.extend({"id": p["id"], "title": p.get("title", ""), "type": p.get("type", "")} for p in children)
        else:
            result.append({"id": panel["id"], "title": panel.get("title", ""), "type": panel.get("type", "")})
    return result
