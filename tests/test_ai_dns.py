from pathlib import Path

import dns.message
import dns.rrset
import httpx
import pytest

from app.core import ai_dns, hosts


def test_collect_checks_all_sources_and_ignores_direct_google(monkeypatch):
    gemini = "gemini.google.com"
    hosts_used = []
    doh_used = []

    def load_hosts(source):
        hosts_used.append(source)
        return {gemini: ["142.251.153.2", "8.8.8.8"]}

    def query_doh(_client, source, domain):
        assert domain == gemini
        doh_used.append(source)
        return ["1.1.1.1"]

    monkeypatch.setattr(ai_dns, "_source_options", load_hosts)
    monkeypatch.setattr(ai_dns, "_query_doh", query_doh)

    assert ai_dns._collect(frozenset({gemini})) == {gemini: ["1.1.1.1", "8.8.8.8"]}
    assert sorted(hosts_used) == sorted(ai_dns.SOURCES)
    assert sorted(doh_used) == sorted(ai_dns.DOH_SOURCES)


def test_doh_accepts_only_public_ipv4_from_the_requested_chain():
    def handle(request):
        assert request.method == "POST"
        assert request.headers["Content-Type"] == "application/dns-message"
        query = dns.message.from_wire(request.content)
        assert query.question[0].name.to_text() == "chatgpt.com."
        answer = dns.message.make_response(query)
        answer.answer.extend((
            dns.rrset.from_text("chatgpt.com.", 10, "IN", "CNAME", "relay.example."),
            dns.rrset.from_text("relay.example.", 10, "IN", "A", "8.8.8.8", "192.168.1.1"),
            dns.rrset.from_text("unrelated.example.", 10, "IN", "A", "1.1.1.1"),
        ))
        return httpx.Response(200, content=answer.to_wire())

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        assert ai_dns._query_doh(client, ai_dns.DOH_SOURCES[0], "chatgpt.com") == ["8.8.8.8"]


def test_doh_failure_yields_no_candidates():
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        assert ai_dns._query_doh(client, ai_dns.DOH_SOURCES[0], "chatgpt.com") == []


@pytest.fixture
def isolated_hosts(tmp_path: Path, monkeypatch):
    path = tmp_path / "hosts"
    path.write_text("8.8.4.4 auth.openai.com\n", encoding="utf-8")
    monkeypatch.setattr(hosts, "hosts_path", lambda: path)
    monkeypatch.setattr(hosts.paths, "backups_dir", lambda: tmp_path / "backups")
    monkeypatch.setattr(hosts, "flush_dns", lambda: None)
    curl = tmp_path / "curl.exe"
    curl.touch()
    monkeypatch.setattr(ai_dns, "CURL", curl)
    return path


def test_enable_uses_alternatives_and_only_updates_passing_groups(isolated_hosts, monkeypatch):
    def collect(domains):
        assert "auth.openai.com" not in domains
        return {
            "chatgpt.com": ["1.1.1.1", "8.8.8.8"],
            "api.openai.com": ["8.8.8.8"],
            "claude.ai": ["1.1.1.1"],
            "api.anthropic.com": ["8.8.8.8"],
        }

    monkeypatch.setattr(ai_dns, "_collect", collect)
    monkeypatch.setattr(ai_dns, "_reachable", lambda _domain, address: address == "8.8.8.8")

    assert ai_dns.enable() == (2, ("chatgpt.com",))
    text = isolated_hosts.read_text(encoding="utf-8")
    assert "8.8.4.4 auth.openai.com" in text
    assert "8.8.8.8 chatgpt.com" in text and "8.8.8.8 api.openai.com" in text
    assert "anthropic.com" not in text and "claude.ai" not in text


def test_enable_leaves_hosts_unchanged_when_every_probe_fails(isolated_hosts, monkeypatch):
    previous = isolated_hosts.read_bytes()
    monkeypatch.setattr(ai_dns, "_collect", lambda _: {"chatgpt.com": ["1.1.1.1"]})
    monkeypatch.setattr(ai_dns, "_reachable", lambda *_: False)
    with pytest.raises(ValueError, match="HTTPS"):
        ai_dns.enable()
    assert isolated_hosts.read_bytes() == previous
