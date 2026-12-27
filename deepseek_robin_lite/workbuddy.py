"""WorkBuddy profile sign-in for the single-user web UI, separate from model access."""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

_API = "https://www.workbuddy.cn/openapi/v2"
_SCOPE = "user.profile.readable"
_PATH = "/api/workbuddy"
_CALLBACK = _PATH + "/callback"
_COOKIE = "robin_workbuddy_login"
_TTL = 600
_MAX_NAME = 128
_MAX_URL = 4096
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_INVALID = "授权链接无效或已过期。请在发起登录的浏览器中重试。"
_FAILED = "未能获取 WorkBuddy 个人资料。请检查应用配置及授权后重试。"


class _Completion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    url: str = Field(min_length=1, max_length=_MAX_URL)


@dataclass
class _Attempt:
    state: str
    owner: str
    expires: float

    def matches(self, state: str, owner: str) -> bool:
        if not state or not state.isascii() or not owner.isascii() or monotonic() >= self.expires:
            return False
        return secrets.compare_digest(self.state, state) and secrets.compare_digest(self.owner, owner)


def _valid_redirect(uri: str) -> bool:
    # An HTTPS URL is only compared with the pasted address. Robin never fetches it.
    if not uri.isascii() or re.search(r"[\s\\?#@\x00-\x1f\x7f]", uri):
        return False
    try:
        parts = urlsplit(uri)
        if not parts.hostname or parts.port == 0:
            return False
    except ValueError:
        return False
    if uri.startswith("https://"):
        return bool(parts.path and re.fullmatch(r"[a-zA-Z0-9.-]+(?::\d{1,5})?", parts.netloc))
    return bool(re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\]):\d{1,5}" + _CALLBACK, uri))


def _profile(client_id: str, secret: str, redirect_uri: str, code: str) -> tuple[str, float]:
    # Only these two calls can see OAuth credentials; never follow a redirect or forward a token.
    with httpx.Client(timeout=15, trust_env=False, follow_redirects=False,
                      headers={"Accept": "application/json"}) as client:
        grant = client.post(_API + "/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": client_id, "client_secret": secret,
        }).raise_for_status().json()
        if not isinstance(grant, dict) or grant.get("token_type") != "Bearer" or grant.get("scope") != _SCOPE:
            raise ValueError
        token, ttl = grant.get("access_token"), grant.get("expires_in")
        if not isinstance(token, str) or not token or type(ttl) is not int or ttl <= 0:
            raise ValueError
        expires = monotonic() + ttl
        profile = client.get(_API + "/user/profile", headers={
            "Authorization": f"Bearer {token}",
        }).raise_for_status().json()
    name = profile.get("nickname") if isinstance(profile, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= _MAX_NAME or not name.isprintable():
        raise ValueError
    if any(isinstance(s, str) and s and s in name for s in (token, grant.get("refresh_token"), secret, code)):
        raise ValueError
    return name.strip(), expires


def install(app: FastAPI) -> None:
    """Register behind Robin's local-origin and X-Robin middleware."""
    client_id = os.getenv("ROBIN_WORKBUDDY_CLIENT_ID", "").strip()
    secret = os.getenv("ROBIN_WORKBUDDY_CLIENT_SECRET", "").strip()
    redirect = os.getenv("ROBIN_WORKBUDDY_REDIRECT_URI", "").strip()
    configured = bool(client_id and secret and secret not in client_id and secret not in redirect
                      and _valid_redirect(redirect))
    manual = redirect.startswith("https://")
    lock = Lock()
    pending: _Attempt | None = None
    profile: tuple[str, float] | None = None

    @app.get(_PATH)
    def status():
        nonlocal profile
        with lock:
            if profile and monotonic() >= profile[1]:
                profile = None
            return {"configured": configured, "nickname": profile[0] if profile else None,
                    "redirect_uri": redirect if configured else None}

    @app.post(_PATH + "/login")
    def login(request: Request, response: Response):
        nonlocal pending
        if not configured:
            raise HTTPException(400, "请先在服务端配置 WorkBuddy 的应用 ID、密钥和回调地址。")
        if not manual and redirect != str(request.base_url).rstrip("/") + _CALLBACK:
            raise HTTPException(400, "访问地址与 WorkBuddy 登记的回调地址不一致。请检查主机名和端口。")
        attempt = _Attempt(secrets.token_urlsafe(32), secrets.token_urlsafe(32), monotonic() + _TTL)
        with lock:
            pending = attempt
        response.set_cookie(_COOKIE, attempt.owner, max_age=_TTL, httponly=True, samesite="lax", path=_PATH)
        return {"url": _API + "/authorize?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect,
            "scope": _SCOPE, "state": attempt.state,
        })}

    def exchange(request: Request, pasted_url: str | None = None) -> None:
        nonlocal pending, profile
        if not configured or manual != (pasted_url is not None):
            raise HTTPException(400, _INVALID)
        url = pasted_url if pasted_url is not None else str(request.url)
        target, _, query = url.partition("?")
        if target != redirect or "#" in url or len(url) > _MAX_URL:
            raise HTTPException(400, _INVALID)
        params = parse_qs(query, keep_blank_values=True)
        if len(params.get("state", [])) != 1:
            raise HTTPException(400, _INVALID)
        state = params["state"][0]
        owner = request.cookies.get(_COOKIE, "")
        with lock:
            attempt = pending
            if not attempt or not attempt.matches(state, owner):
                raise HTTPException(400, _INVALID)
            # Consume before I/O. A concurrent logout or newer login invalidates this attempt.
            attempt.state = ""
        codes = params.get("code", [])
        if "error" in params or len(codes) != 1 or not re.fullmatch(r"[!-~]+", codes[0]):
            raise HTTPException(400, _INVALID)
        try:
            result = _profile(client_id, secret, redirect, codes[0])
        except (httpx.HTTPError, ValueError, OverflowError):
            raise HTTPException(502, _FAILED) from None
        with lock:
            if pending is not attempt or monotonic() >= min(attempt.expires, result[1]):
                raise HTTPException(400, _INVALID)
            pending = None
            profile = result

    @app.get(_CALLBACK)
    def callback(request: Request):
        # Keep the code out of the final address bar and all rendered content.
        if not request.url.query and not manual and status()["nickname"]:
            return PlainTextResponse("WorkBuddy 登录成功。可以关闭此页并返回 Robin。", headers=_PRIVATE)
        if request.url.query in {"result=invalid", "result=failed"}:
            message = _FAILED if request.url.query == "result=failed" else _INVALID
            return PlainTextResponse(message, status_code=400, headers=_PRIVATE)
        try:
            exchange(request)
        except HTTPException as exc:
            result = "failed" if exc.detail == _FAILED else "invalid"
            return RedirectResponse(_CALLBACK + "?result=" + result, status_code=303, headers=_PRIVATE)
        response = RedirectResponse(_CALLBACK, status_code=303, headers=_PRIVATE)
        response.delete_cookie(_COOKIE, path=_PATH)
        return response

    @app.post(_PATH + "/complete")
    def complete(request: Request, body: _Completion, response: Response):
        exchange(request, body.url)
        response.delete_cookie(_COOKIE, path=_PATH)
        return {"ok": True}

    @app.post(_PATH + "/logout")
    def logout(response: Response):
        nonlocal profile, pending
        with lock:
            profile = pending = None
        response.delete_cookie(_COOKIE, path=_PATH)
        return {"ok": True}
