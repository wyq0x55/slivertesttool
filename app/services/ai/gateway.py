"""Fixed, authenticated OpenAI-compatible transport for runtime calls and admin probes."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import config

_MAX_BYTES = 1024 * 1024
_MAX_PROBE_TIMEOUT = 20
_PROBE_MESSAGE = {"role": "user", "content": "Reply with OK."}


class ProbeError(RuntimeError):
    """Safe operator-facing diagnostic; upstream bodies/headers are never attached."""

    def __init__(self, code: str, message: str, http_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_PRIVATE_NETWORKS = tuple(ipaddress.ip_network(s) for s in
                          ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


def local_model_host(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return address.is_loopback or any(address in network for network in _PRIVATE_NETWORKS)


def open_request(request: urllib.request.Request, *, timeout: float):
    # Do not forward bearer credentials on redirects. Local models bypass the system proxy.
    handlers = [_NoRedirect()]
    if local_model_host(urlsplit(request.full_url).hostname or ""):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def request_for(cfg: dict, resource: str, body: dict | None = None) -> urllib.request.Request:
    base = config.base_url(cfg[config.KEY_API_BASE])
    return urllib.request.Request(
        base + "/" + resource,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Authorization": "Bearer " + cfg[config.KEY_API_KEY],
                 "Accept": "application/json", **({"Content-Type": "application/json"} if body is not None else {})},
        method="POST" if body is not None else "GET",
    )


def _http_error(status: int) -> ProbeError:
    hint = {
        401: "密钥无效或已过期。", 403: "当前密钥无权访问该接口或模型。",
        404: "请检查 Base URL、接口或模型 ID 是否正确。",
        429: "请求受到限流，或服务商配额不足。",
    }.get(status, "请核对服务商配置。")
    if 300 <= status < 400:
        hint = "为保护密钥未跟随重定向，请直接填写最终的 Base URL。"
    return ProbeError("AI_PROVIDER_HTTP_ERROR", f"模型服务返回 HTTP {status}：{hint}", status)


def _bad_reply() -> ProbeError:
    return ProbeError("AI_PROVIDER_INVALID_RESPONSE", "模型服务未返回有效的 OpenAI 兼容响应。")


def _json_request(cfg: dict, resource: str, body: dict | None = None) -> dict:
    req = request_for(cfg, resource, body)
    try:
        with open_request(req, timeout=max(1, min(cfg[config.KEY_TIMEOUT], _MAX_PROBE_TIMEOUT))) as resp:
            raw = resp.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise _bad_reply()
            payload = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        exc.close()
        raise _http_error(exc.code) from None
    except (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if isinstance(getattr(exc, "reason", exc), TimeoutError):
            raise ProbeError("AI_PROVIDER_TIMEOUT", "模型服务响应超时，请检查地址或稍后再试。") from None
        raise ProbeError("AI_PROVIDER_UNREACHABLE", "无法连接模型服务，请检查地址、网络和 TLS 证书。") from None
    except (ValueError, RecursionError):
        raise _bad_reply() from None
    if not isinstance(payload, dict) or "error" in payload:
        raise _bad_reply()
    return payload


def list_models(cfg: dict) -> dict:
    data = _json_request(cfg, "models").get("data")
    if not isinstance(data, list):
        raise _bad_reply()
    ids = set()
    for item in data:
        model = item.get("id") if isinstance(item, dict) else None
        if (not isinstance(model, str) or not model.strip() or len(model) > 255
                or re.search(r"[\x00-\x1f\x7f]", model) or config.contains_key(model, cfg[config.KEY_API_KEY])):
            raise _bad_reply()
        ids.add(model)
    return {"models": sorted(ids)}


def test_model(cfg: dict) -> dict:
    started = time.monotonic()
    # Only the standard required fields: gateways differ on token limit/temperature
    # parameters, especially reasoning models. Never send project or user content.
    payload = _json_request(cfg, "chat/completions", {
        "model": cfg[config.KEY_MODEL], "messages": [_PROBE_MESSAGE], "stream": False,
    })
    try:
        choice = payload["choices"][0]
        message = choice["message"]
        content = message["content"]
    except (IndexError, KeyError, TypeError):
        raise _bad_reply() from None
    if (message.get("role", "assistant") != "assistant"
            or not isinstance(content, str) or not content.strip()
            or choice.get("finish_reason") not in (None, "length", "stop")):
        raise _bad_reply()
    return {"model": cfg[config.KEY_MODEL], "elapsed_ms": round((time.monotonic() - started) * 1000)}
