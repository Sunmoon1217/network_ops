"""阿里云 ASAPI 动作探活：现场排障专用，绕开采集链路逐个动作直连网关。

网关侧「action 未注册」「网关不可达」「SDK 调用入口不对」在传输层都只表现为 read timed out，
只能把变量逐个摊开试：动作、方法、调用入口、超时、原始应答。命令只发读接口、不写库。

    manage.py probe_aliyun_api --list                           # 列名称表全部动作
    manage.py probe_aliyun_api --group slb --timeout 8          # 探某产品全部动作
    manage.py probe_aliyun_api --api slb.list --call do_action   # 换 SDK 入口对比（复现超时）
    manage.py probe_aliyun_api --api slb.list --method GET       # 换请求方法对比
    manage.py probe_aliyun_api --api vpc.route_tables --param VpcId=vpc-1 --raw

退出码：至少一个动作通 = 0，全部失败 = 1。
"""

import json
import sys
import time
from typing import Any

from aliyunsdkasapi.AsapiRequest import AsapiRequest
from aliyunsdkasapi.ASClient import ASClient
from django.core.management.base import BaseCommand, CommandError

from core.integrations.aliyun.client import ApiSpec, aliyunapi
from core.integrations.aliyun.response import unwrap_asapi_payload
from core.integrations.config import load_aliyun_config


def flat_specs() -> dict[str, ApiSpec]:
    """名称表摊平成 ``产品.动作`` -> ``ApiSpec``。"""
    return {f"{product}.{name}": spec for product, group in vars(aliyunapi).items() for name, spec in vars(group).items()}


class Command(BaseCommand):
    help = "阿里云 ASAPI 逐动作探活（只读排障；全部失败退出码 1）"

    def add_arguments(self, parser):
        parser.add_argument("--account", default="prod", help="IntegrationConfig 的 instance 名（默认 prod）")
        parser.add_argument("--list", action="store_true", help="列出名称表全部动作后退出")
        parser.add_argument("--api", action="append", help="名称表项，形如 slb.list（可重复）")
        parser.add_argument("--group", help="探某产品的全部动作：ecs / vpc / slb")
        parser.add_argument("--method", choices=("GET", "POST"), help="显式覆盖请求方法；不给就用 SDK 默认 GET（名称表的 method 只是记录）")
        parser.add_argument("--param", action="append", default=[], help="业务参数 K=V（可重复，RegionId 缺省自动注入）")
        parser.add_argument("--call", choices=("do_request", "do_action"), default="do_request", help="SDK 入口：do_request=ASCM 口径（生产用），do_action=旧口径（网关不认）")
        parser.add_argument("--timeout", type=int, help="覆盖配置的超时秒数（排障建议 8）")
        parser.add_argument("--raw", action="store_true", help="打印应答前 300 字节")

    def handle(self, *args, **options):
        specs = flat_specs()
        if options["list"]:
            for key, spec in specs.items():
                self.stdout.write(f"{key:30} {spec.product:<5} {spec.version:<12} {spec.action:<46} {spec.method}")
            return

        targets = self._pick(specs, options)
        cfg = load_aliyun_config()
        if not cfg["enabled"]:
            raise CommandError("阿里云未配置：后台「外部连接配置」中 system=aliyun 的行需要 region 与 AK/SK")
        endpoint = (cfg["endpoints"].get("Asapi") or "").strip()
        if not endpoint:
            raise CommandError("缺少 ASAPI 网关地址：system=aliyun 行的 endpoints 里填 Asapi")
        account = options["account"]
        acc = cfg["accounts"].get(account) or {}
        if not acc.get("access_key_id") or not acc.get("access_key_secret"):
            raise CommandError(f"账号 {account} 未配置 AK/SK（配置里的账号：{', '.join(cfg['accounts']) or '无'}）")

        timeout = options["timeout"] or cfg["timeout"]
        client = ASClient(accessKeyId=acc["access_key_id"], accessKeySecret=acc["access_key_secret"], regionId=cfg["region"], timeout=timeout, verify=False)
        client.setSdkSource("network_ops")
        # 不手动置 sign_with_asapi：--call do_request 时 SDK 自己置 1，do_action 停在默认 0 复现旧行为

        params = self._params(options)
        params.setdefault("RegionId", cfg["region"])
        self.stdout.write(f"账号 {account}  区域 {cfg['region']}  网关 {endpoint}  超时 {timeout}s  入口 {options['call']}")

        passed = 0
        for key in targets:
            spec = specs[key]
            ok, elapsed, detail = self._probe(client, endpoint, spec, params, options)
            passed += ok
            self.stdout.write(f"{'✓' if ok else '✗'} {key:26} {spec.action:<46} {elapsed:>6}ms  {detail}")

        if not passed:
            self.stdout.write("全部失败：--raw 看网关原始应答，--method 换方法，--call do_action 对比 SDK 入口，--timeout 8 缩短等待")
            sys.exit(1)

    def _pick(self, specs: dict[str, ApiSpec], options) -> list[str]:
        """按 ``--api`` / ``--group`` 选出要探的名称表键。"""
        if options["api"]:
            unknown = [key for key in options["api"] if key not in specs]
            if unknown:
                raise CommandError(f"名称表里没有 {', '.join(unknown)}（形如 slb.list，用 --list 查看全部）")
            return list(options["api"])
        if options["group"]:
            picked = [key for key in specs if key.startswith(f"{options['group']}.")]
            if not picked:
                raise CommandError(f"名称表里没有产品 {options['group']}（可选：{'、'.join(sorted({key.split('.')[0] for key in specs}))}）")
            return picked
        raise CommandError("要探哪些动作？给 --api slb.list（可重复）或 --group slb，或 --list 看名称表")

    def _params(self, options) -> dict[str, Any]:
        """解析 ``--param K=V`` 列表。"""
        params: dict[str, Any] = {}
        for item in options["param"]:
            key, sep, value = item.partition("=")
            if not sep or not key.strip():
                raise CommandError(f"--param 需要 K=V 形式：{item}")
            params[key.strip()] = value.strip()
        return params

    def _probe(self, client: ASClient, endpoint: str, spec: ApiSpec, params: dict, options) -> tuple[bool, int, str]:
        """发一次请求，结果压成 ``(是否通过, 耗时毫秒, 一行摘要)``；任何异常都不外抛。"""
        request = AsapiRequest(product=spec.product, version=spec.version, action_name=spec.action, asapi_gateway=endpoint)
        if options["method"]:
            request.set_method(options["method"])  # 不给就保持 SDK 默认 GET
        for name, value in params.items():
            request.add_query_param(name, value)
        send = client.do_request if options["call"] == "do_request" else client.do_action_with_exception
        started = time.perf_counter()
        try:
            response = send(request)
        except Exception as exc:
            return False, int((time.perf_counter() - started) * 1000), f"{type(exc).__name__}: {exc}"
        elapsed = int((time.perf_counter() - started) * 1000)
        if options["raw"]:
            self.stdout.write(f"    应答：{str(response)[:300]}")
        if not response:
            return False, elapsed, "空应答（do_request 不抛传输异常，超时与连接失败都只表现为空应答）"
        try:
            payload = unwrap_asapi_payload(json.loads(response), action=spec.action)
        except ValueError:
            return False, elapsed, f"应答不是 JSON：{str(response)[:120]}"
        except RuntimeError as exc:
            return False, elapsed, str(exc)
        return True, elapsed, f"{len(payload)} 个字段：{', '.join(sorted(payload)[:6])}"
