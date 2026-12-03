from __future__ import annotations

from typing import Any

import httpx

from .config import settings


class ProviderError(RuntimeError):
    pass


def _url(path: str) -> str:
    if not settings.sub2api_base_url:
        raise ProviderError("尚未配置 SUB2API_BASE_URL")
    return f"{settings.sub2api_base_url.rstrip('/')}/{path.lstrip('/')}"


def _headers() -> dict[str, str]:
    if not settings.sub2api_api_key:
        raise ProviderError("尚未配置 SUB2API_API_KEY")
    return {
        "Authorization": f"Bearer {settings.sub2api_api_key}",
        "Content-Type": "application/json",
    }


async def submit_video_generation(payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=20)) as client:
        response = await client.post(_url("videos/generations"), headers=_headers(), json=payload)
    if response.is_error:
        raise ProviderError(_provider_error(response))
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError(f"Sub2API 返回了无法解析的响应：{response.text[:500]}") from exc
    if not data.get("request_id"):
        raise ProviderError(f"Sub2API 响应中没有 request_id：{str(data)[:500]}")
    return data


async def submit_video_edit(payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=20)) as client:
        response = await client.post(_url("videos/edits"), headers=_headers(), json=payload)
    if response.is_error:
        raise ProviderError(_provider_error(response))
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError(f"Sub2API 返回了无法解析的响应：{response.text[:500]}") from exc
    if not data.get("request_id"):
        raise ProviderError(f"Sub2API 响应中没有 request_id：{str(data)[:500]}")
    return data


async def get_video_status(request_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(45, connect=15)) as client:
        response = await client.get(_url(f"videos/{request_id}"), headers={"Authorization": f"Bearer {settings.sub2api_api_key}"})
    if response.is_error:
        raise ProviderError(_provider_error(response))
    try:
        return response.json()
    except ValueError as exc:
        raise ProviderError(f"视频状态响应无法解析：{response.text[:500]}") from exc


def _provider_error(response: httpx.Response) -> str:
    try:
        body = response.json()
        error = body.get("error", body)
        if isinstance(error, dict):
            message = error.get("message") or error.get("detail") or str(error)
        else:
            message = str(error)
    except ValueError:
        message = response.text[:700]
    return f"Sub2API 请求失败（HTTP {response.status_code}）：{message}"
