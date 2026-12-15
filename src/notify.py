"""低电量消息推送：企业微信群机器人 / Server酱 / PushPlus / 自定义 Webhook。

仅依赖标准库。对外提供两类接口：

* :func:`build_request` / :func:`send_request`：把「拼请求」与「发请求」拆开，
  供 CLI 的 ``--dry-run`` 预览在不联网的情况下复用同一套载荷构造逻辑；
* :func:`send_push`：高层封装，统一返回 ``(成功与否, 说明文本)``。
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, Tuple

DEFAULT_TITLE = "One's Member G1 电量"
HTTP_TIMEOUT = 8


class PushConfigError(ValueError):
    """推送配置不完整或不合法。"""

    code = "PUSH_INVALID"


class PushDisabledError(PushConfigError):
    code = "PUSH_DISABLED"


class PushTargetMissingError(PushConfigError):
    code = "PUSH_NOT_CONFIGURED"


class PushProviderError(PushConfigError):
    code = "UNSUPPORTED_PROVIDER"


@dataclass(frozen=True)
class PushRequest:
    """一次已构造好、尚未发送的 HTTP 请求。"""

    provider: str
    url: str
    body: bytes
    content_type: str


# (target, text, title) -> (url, body, content_type)
Builder = Callable[[str, str, str], Tuple[str, bytes, str]]


def _json_body(payload: dict) -> Tuple[bytes, str]:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json"


def _form_body(fields: dict) -> Tuple[bytes, str]:
    return urllib.parse.urlencode(fields).encode("utf-8"), "application/x-www-form-urlencoded"


def _build_wecom(target: str, text: str, title: str) -> Tuple[str, bytes, str]:
    body, content_type = _json_body({"msgtype": "text", "text": {"content": text}})
    return target, body, content_type


def _build_serverchan(target: str, text: str, title: str) -> Tuple[str, bytes, str]:
    url = target if target.startswith("http") else f"https://sctapi.ftqq.com/{target}.send"
    body, content_type = _form_body({"title": title, "desp": text})
    return url, body, content_type


def _build_pushplus(target: str, text: str, title: str) -> Tuple[str, bytes, str]:
    body, content_type = _json_body(
        {"token": target, "title": title, "content": text, "template": "txt"})
    return "https://www.pushplus.plus/send", body, content_type


def _build_webhook(target: str, text: str, title: str) -> Tuple[str, bytes, str]:
    body, content_type = _json_body({"text": text})
    return target, body, content_type


BUILDERS: Dict[str, Builder] = {
    "wecom": _build_wecom,            # target = 群机器人 Webhook 完整地址
    "serverchan": _build_serverchan,  # target = SendKey 或完整地址
    "pushplus": _build_pushplus,      # target = token
    "custom": _build_webhook,         # target = 任意接收 JSON POST 的地址，body: {"text": ...}
}
# 兼容旧名字（外部脚本 / 文档中按 provider 清单引用）
PROVIDERS = BUILDERS


def resolve_push(push_cfg: dict, require_enabled: bool = True) -> Tuple[str, str]:
    """校验推送配置并返回 ``(provider, target)``，不合法时抛出 :class:`PushConfigError`。"""
    if require_enabled and not push_cfg.get("enabled"):
        raise PushDisabledError("未启用推送")
    target = str(push_cfg.get("target") or "").strip()
    if not target:
        raise PushTargetMissingError("未配置推送地址")
    provider = str(push_cfg.get("provider") or "wecom").strip().lower()
    if provider not in BUILDERS:
        raise PushProviderError(f"不支持的推送服务: {provider}")
    return provider, target


def build_request(push_cfg: dict, text: str, title: str = DEFAULT_TITLE,
                  require_enabled: bool = True) -> PushRequest:
    """按配置构造推送请求，但不发送（纯函数，可离线预览）。"""
    provider, target = resolve_push(push_cfg, require_enabled=require_enabled)
    url, body, content_type = BUILDERS[provider](target, text, title)
    return PushRequest(provider=provider, url=url, body=body, content_type=content_type)


def redact_target(provider: str, target: str) -> str:
    """把 target 中的密钥 / token 替换为 ``***``，用于日志与 dry-run 预览。"""
    target = str(target or "").strip()
    if provider in ("serverchan", "pushplus") and not target.startswith("http"):
        return "***"
    parts = urllib.parse.urlsplit(target)
    if not parts.scheme or not parts.netloc:
        return "***"
    netloc = parts.netloc
    if "@" in netloc:
        netloc = "***@" + netloc.rsplit("@", 1)[1]
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    redacted_query = urllib.parse.urlencode([(key, "***") for key, _ in query], safe="*")
    path = parts.path
    if provider == "serverchan":
        path = "/***" + (".send" if path.endswith(".send") else "")
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, redacted_query, ""))


def describe_request(request: PushRequest) -> dict:
    """把请求转成可安全写入 JSON / 日志的预览（URL 与 body 中的 token 已脱敏）。"""
    raw = request.body.decode("utf-8", "replace")
    try:
        parsed_body = json.loads(raw)
    except ValueError:
        parsed_body = raw
    if isinstance(parsed_body, dict) and "token" in parsed_body:
        parsed_body = dict(parsed_body)
        parsed_body["token"] = "***"
    return {
        "provider": request.provider,
        "url": redact_target(request.provider, request.url),
        "content_type": request.content_type,
        "body": parsed_body,
    }


def _post(url: str, body: bytes, content_type: str) -> str:
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": content_type, "User-Agent": "MouseBatteryTray"})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        return response.read().decode("utf-8", "replace")[:200]


def send_request(request: PushRequest) -> str:
    """发送已构造的请求，返回响应摘要；网络 / HTTP 错误直接抛出。"""
    return _post(request.url, request.body, request.content_type)


def send_push(push_cfg: dict, text: str, title: str = DEFAULT_TITLE) -> Tuple[bool, str]:
    """按配置发送一条推送消息。"""
    try:
        request = build_request(push_cfg, text, title)
    except PushConfigError as exc:
        return False, str(exc)
    try:
        return True, send_request(request)
    except Exception as exc:                # 网络错误 / HTTP 错误都返回给调用方提示
        return False, str(exc)
