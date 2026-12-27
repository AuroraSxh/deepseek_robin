"""Offline WorkBuddy authorization and profile checks using only synthetic values."""

from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from deepseek_robin_lite import web_api, workbuddy

_ORIGIN = "http://127.0.0.1:7860"
_PATH = "/api/workbuddy"
_REDIRECT = _ORIGIN + _PATH + "/callback"
_EXTERNAL = "https://partner.example.org/oauth/callback"
_GRANT = {"access_token": "demo-access", "refresh_token": "demo-refresh", "expires_in": 300,
          "token_type": "Bearer", "scope": "user.profile.readable"}


@pytest.fixture
def browser(monkeypatch):
    calls = []
    clock = [500.0]
    monkeypatch.setattr(workbuddy, "monotonic", lambda: clock[0])
    monkeypatch.setenv("ROBIN_WORKBUDDY_CLIENT_ID", "demo-client")
    monkeypatch.setenv("ROBIN_WORKBUDDY_CLIENT_SECRET", "demo-secret")

    def endpoint(req):
        calls.append(req)
        assert req.url.host == "www.workbuddy.cn"
        assert req.url.scheme == "https"
        if req.url.path == "/openapi/v2/token":
            return httpx.Response(200, json=_GRANT)
        assert req.url.path == "/openapi/v2/user/profile"
        return httpx.Response(200, json={"nickname": "示例用户", "avatar": "private-avatar"})

    client = httpx.Client

    def build(uri=_REDIRECT, upstream=endpoint):
        monkeypatch.setenv("ROBIN_WORKBUDDY_REDIRECT_URI", uri)
        monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(upstream), **kw))
        app = FastAPI()
        workbuddy.install(app)
        return TestClient(app, base_url=_ORIGIN)

    return build, calls, clock


def _start(client, redirect=_REDIRECT):
    response = client.post(_PATH + "/login")
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=lax" in response.headers["set-cookie"]
    url = response.json()["url"]
    assert url.split("?")[0] == "https://www.workbuddy.cn/openapi/v2/authorize"
    params = parse_qs(urlsplit(url).query)
    state = params.pop("state")[0]
    assert len(state) >= 32
    assert params == {"client_id": ["demo-client"], "scope": ["user.profile.readable"],
                      "response_type": ["code"], "redirect_uri": [redirect]}
    return redirect + "?" + urlencode({"state": state, "code": "demo-code"})


@pytest.mark.parametrize("uri", [
    "", "http://elsewhere.org/callback", "http://127.0.0.1:7860/other", _REDIRECT + "?key=hidden",
    _REDIRECT + "#hidden", "https://user:pass@partner.example.org/cb", "https://example.org:70000/",
    "https://example.org/hidden\npath", "https://example.org/demo-secret",
])
def test_invalid_configuration_is_never_exposed(browser, uri):
    build, calls, _ = browser
    client = build(uri)
    assert client.get(_PATH).json() == {"nickname": None, "configured": False, "redirect_uri": None}
    response = client.post(_PATH + "/login")
    assert response.status_code == 400
    assert "demo-secret" not in response.text
    assert not calls


def test_sign_in_and_expiry(browser):
    build, calls, clock = browser
    client = build()
    url = _start(client)
    response = client.get(url)
    assert response.is_success
    assert "登录成功" in response.text
    assert str(response.url) == _REDIRECT
    assert response.history[0].headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    grant, profile = calls
    assert grant.method == "POST"
    assert grant.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(grant.content.decode()) == {
        "code": ["demo-code"], "client_secret": ["demo-secret"], "client_id": ["demo-client"],
        "grant_type": ["authorization_code"], "redirect_uri": [_REDIRECT],
    }
    assert profile.method == "GET"
    assert profile.headers["authorization"] == "Bearer demo-access"
    assert client.get(_PATH).json() == {"configured": True, "redirect_uri": _REDIRECT, "nickname": "示例用户"}
    assert client.get(url).status_code == 400
    assert len(calls) == 2
    clock[0] += 300
    assert client.get(_PATH).json()["nickname"] is None


def test_bound_to_origin_browser_state_and_time(browser):
    build, calls, clock = browser
    assert build(_REDIRECT.replace("127.0.0.1", "localhost")).post(_PATH + "/login").status_code == 400
    client = build()
    url = _start(client)
    other = TestClient(client.app, base_url=_ORIGIN)
    assert other.get(url).status_code == 400
    assert client.get(url + "&code=duplicate").status_code == 400
    assert client.get(url).status_code == 400
    url = _start(client)
    assert client.get(url.replace("state=", "state=invalid")).status_code == 400
    assert client.post(_PATH + "/complete", json={"url": url}).status_code == 400
    assert client.get(url.replace("7860", "8080")).status_code == 400
    clock[0] += 600
    assert client.get(url).status_code == 400
    assert not calls


def test_web_middleware_allows_callback_navigation_only(browser, tmp_path):
    build, calls, _ = browser
    build()
    app = web_api.create_app(tmp_path / ".agent", tmp_path)
    client = TestClient(app, base_url=_ORIGIN)
    cross = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
    assert client.get(_PATH, headers=cross).status_code == 403
    assert client.post(_PATH + "/login").status_code == 403
    headers = {"X-Robin": "1", "Origin": _ORIGIN}
    assert client.post(_PATH + "/login", headers={**headers, **cross}).status_code == 403
    malformed = client.post(_PATH + "/complete", headers=headers, json={"url": ["demo-code"]})
    assert malformed.status_code == 422
    assert "demo-code" not in malformed.text
    uri = client.post(_PATH + "/login", headers=headers).json()["url"]
    state = parse_qs(urlsplit(uri).query)["state"][0]
    callback = _REDIRECT + "?code=demo-code&state=" + state
    assert client.get(callback, headers={**cross, "Sec-Fetch-Mode": "cors"}).status_code == 403
    assert not calls
    assert client.get(callback, headers=cross).is_success
    assert client.get(_PATH).json()["nickname"] == "示例用户"
    assert len(calls) == 2


def test_manual_https_and_logout(browser):
    build, calls, _ = browser
    client = build(_EXTERNAL)
    url = _start(client, _EXTERNAL)
    complete = _PATH + "/complete"
    assert client.get(url.replace(_EXTERNAL, _REDIRECT)).status_code == 400
    for altered in (url + "#unsafe", url.replace("partner.", "evil."), url.replace("/oauth", "/other")):
        assert client.post(complete, json={"url": altered}).status_code == 400
    assert not calls
    assert client.post(complete, json={"url": url}).json() == {"ok": True}
    assert parse_qs(calls[0].content.decode())["redirect_uri"] == [_EXTERNAL]
    assert client.get(_PATH).json()["nickname"] == "示例用户"
    assert client.post(_PATH + "/logout").json() == {"ok": True}
    assert client.get(_PATH).json()["nickname"] is None
    assert client.post(complete, json={"url": url}).status_code == 400


@pytest.mark.parametrize("failure", [
    httpx.Response(400, text="demo-secret"), httpx.Response(200, text="demo-access"),
    httpx.Response(302, headers={"Location": "https://example.org/demo-code"}),
    httpx.Response(200, json={**_GRANT, "scope": "user.task.invokable"}),
    httpx.Response(200, json={**_GRANT, "expires_in": 0}),
])
def test_exchange_errors_consume_state_and_hide_secrets(browser, failure):
    build, _, _ = browser
    calls = []

    def fail(req):
        calls.append(req)
        return failure

    client = build(upstream=fail)
    url = _start(client)
    response = client.get(url)
    assert response.status_code == 400
    assert "未能获取" in response.text
    assert "demo-" not in response.text + str(response.url)
    assert client.get(url).status_code == 400
    assert len(calls) == 1
    assert client.get(_PATH).json()["nickname"] is None


def test_logout_during_exchange_cancels_attempt(browser):
    build, _, _ = browser

    def logout(req):
        if req.method == "POST":
            return httpx.Response(200, json=_GRANT)
        assert client.post(_PATH + "/logout").is_success
        return httpx.Response(200, json={"nickname": "ignored"})

    client = build(upstream=logout)
    assert client.get(_start(client)).status_code == 400
    assert client.get(_PATH).json()["nickname"] is None
