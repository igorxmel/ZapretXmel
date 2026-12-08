"""Проверка HTTP-границы прототипа."""

from __future__ import annotations

import http.client

import pytest

from app.ui.web_demo import DemoServer


@pytest.fixture
def demo():
    calls = []

    def call(action, payload):
        calls.append((action, payload))
        return {"accepted": True}

    server = DemoServer({}, call)
    server.start()
    try:
        yield server, calls
    finally:
        server.close()


def request(server, method, path, headers=None, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    try:
        connection.request(method, path, headers=headers or {}, body=body)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def test_api_requires_session_key(demo):
    server, calls = demo
    assert request(server, "GET", "/api/v1/state") == 401
    assert calls == []


def test_rejects_external_origin_and_host(demo):
    server, calls = demo
    auth = {"Authorization": f"Bearer {server.token}"}
    assert request(server, "GET", "/api/v1/state", {**auth, "Host": "example.test"}) == 403
    assert request(server, "POST", "/api/v1/set-proxy", auth) == 403
    assert request(
        server, "POST", "/api/v1/set-proxy", {**auth, "Origin": "https://example.test"}
    ) == 403
    assert calls == []


def test_only_known_commands_with_json_reach_controller(demo):
    server, calls = demo
    headers = {
        "Authorization": f"Bearer {server.token}",
        "Origin": server.origin,
        "Content-Type": "application/json",
    }
    assert request(server, "POST", "/api/v1/set-proxy", headers, "[]") == 400
    assert request(server, "POST", "/api/v1/unknown", headers, "{}") == 404
    assert request(server, "POST", "/api/v1/set-proxy", headers, '{"enabled":true}') == 200
    assert calls == [("set-proxy", {"enabled": True})]


def test_desktop_ticket_works_only_once(demo):
    from tools.webview_demo import claim

    server, _ = demo
    headers = {"Origin": server.origin, "Authorization": f"Bearer {server.token}"}
    assert request(server, "POST", "/api/v1/claim-session", headers) == 401
    assert claim(str(server.server_port), server.launch_ticket) == (
        f"{server.origin}/#{server.token}", {},
    )
    with pytest.raises(ValueError):
        claim(str(server.server_port), server.launch_ticket)


def test_desktop_claim_can_carry_and_load_caption_icons(demo):
    from tools.webview_demo import claim, load_caption_icons

    server, _ = demo
    # Для декодирования в WebView в этом тесте достаточно заголовка PNG.
    image = bytes.fromhex(
        "89504e470d0a1a0a0000000d494844520000001000000010080600000000000000"
    )
    for name in ("close", "minimize", "maximize", "restore"):
        server.routes[f"/{name}.png"] = ("image/png", image)
    server.titlebar = {
        "background": "#223044", "foreground": "#F8FAFC", "button": "#2E445F",
        "accent": "#87C9FF", "radius": 10,
        "icons": {name: f"{name}.png" for name in ("close", "minimize", "maximize", "restore")},
    }
    url, style = claim(str(server.server_port), server.launch_ticket)
    assert style == server.titlebar
    assert load_caption_icons(url, style) == {name: image for name in style["icons"]}
    assert load_caption_icons(url, {"icons": {"close": "../close.png"}}) == {}
    assert load_caption_icons(url, {"icons": {"close": "https://example.com/close.png"}}) == {}
    server.routes["/close.png"] = ("image/png", image + bytes(32 * 1024))
    assert load_caption_icons(url, {"icons": {"close": "close.png"}}) == {}


def test_expired_desktop_ticket_is_rejected(demo):
    from tools.webview_demo import claim

    server, _ = demo
    server.launch_deadline = 0
    with pytest.raises(ValueError):
        claim(str(server.server_port), server.launch_ticket)


def test_only_the_desktop_host_can_report_window_lifetime(demo):
    from tools.webview_demo import claim, host_status

    server, _ = demo
    assert not host_status(server.server_port, server.launch_ticket, "ping")
    claim(str(server.server_port), server.launch_ticket)
    assert not host_status(server.server_port, server.token, "ping")
    assert not host_status(server.server_port, server.token, "closed")
    assert not host_status(server.server_port, server.token, "return")
    assert not server.host_return.is_set()
    assert server.host_seen == 0
    assert not server.host_closed.is_set()

    assert host_status(server.server_port, server.launch_ticket, "ping")
    assert server.host_seen > 0
    assert host_status(server.server_port, server.launch_ticket, "closed")
    assert server.host_closed.is_set()
    assert host_status(server.server_port, server.launch_ticket, "return")
    assert server.host_return.is_set()


def test_preferences_require_session_key_and_are_read_only(demo):
    server, calls = demo
    path = "/api/v1/preferences"
    auth = {"Authorization": f"Bearer {server.token}", "Origin": server.origin}

    assert request(server, "GET", path) == 401
    assert request(server, "POST", path, auth, "{}") == 404
    assert request(server, "GET", path, auth) == 200
    assert calls == [("preferences", {})]


def test_only_native_host_can_report_an_overload(demo):
    from tools.webview_demo import claim, host_status

    server, _ = demo
    claim(str(server.server_port), server.launch_ticket)
    assert not host_status(server.server_port, server.token, "high-load")
    assert not server.host_fault
    assert host_status(server.server_port, server.launch_ticket, "high-load")
    assert server.host_fault


def test_cpu_watch_requires_sustained_load_and_counts_children(monkeypatch):
    from types import SimpleNamespace

    from tools import webview_demo

    now = 0.0
    spent = 0.0

    class Process:
        def __init__(self, pid):
            self.pid = pid

        def children(self, *, recursive):
            assert recursive
            return [Process(2)]

        def create_time(self):
            return 0.0

        def cpu_times(self):
            return SimpleNamespace(user=spent / 2, system=0.0)

    monkeypatch.setattr(webview_demo.psutil, "Process", Process)
    monkeypatch.setattr(webview_demo, "monotonic", lambda: now)
    watch = webview_demo.CpuWatch(1)
    assert not watch.overloaded()
    now, spent = 10.0, 10.0
    assert not watch.overloaded()
    now += 1
    assert not watch.overloaded()
    for _ in range(24):
        now += 1
        spent += 1
        assert not watch.overloaded()
    now += 1
    spent += 1
    assert watch.overloaded()


def test_preview_fixtures_isolated_state_and_no_real_install():
    from app.ui.shell_fixture import FixtureApi
    from app.ui.web_demo import ApiError

    session = FixtureApi()
    assert session.call("capabilities", {})["fixture"]
    state = session.call("state", {})
    assert state["core"] and state["proxyInstalled"] and state["proxy"]
    session.call("set-proxy", {"enabled": False})
    assert not session.call("state", {})["proxy"]
    assert FixtureApi().call("state", {})["proxy"]
    with pytest.raises(ApiError):
        session.call("install-core", {})


def test_overload_can_close_only_after_sustained_idle_background_load():
    from tools.webview_demo import LoadGuard

    load = LoadGuard()
    load.hot.set()
    assert not load.observe(minimized=False, media_idle=True, now=0)
    assert not load.observe(minimized=False, media_idle=True, now=30)
    assert not load.observe(minimized=True, media_idle=True, now=31)
    assert not load.observe(minimized=True, media_idle=False, now=45)
    assert not load.observe(minimized=True, media_idle=True, now=46)
    assert not load.observe(minimized=True, media_idle=True, now=60)
    load.hot.clear()
    assert not load.observe(minimized=True, media_idle=True, now=61)
    load.hot.set()
    assert not load.observe(minimized=True, media_idle=True, now=62)
    assert load.observe(minimized=True, media_idle=True, now=77)
