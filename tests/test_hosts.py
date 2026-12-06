"""Файл hosts, который программа не может открыть.

Прав администратора бывает мало: hosts закрывает антивирус или с файла сняты
права. Раздел «Обновления» от этого падал при каждом открытии — у человека на
0.2.7 так было пять раз за вечер.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core import hosts


@pytest.fixture
def hosts_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "hosts"
    path.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    monkeypatch.setattr(hosts, "hosts_path", lambda: path)
    monkeypatch.setattr(hosts.paths, "backups_dir", lambda: tmp_path / "backups")
    monkeypatch.setattr(hosts, "flush_dns", lambda: None)
    return path


def _lock(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", refuse)
    monkeypatch.setattr(Path, "write_text", refuse)


def test_locked_file_does_not_break_status(hosts_file, monkeypatch) -> None:
    _lock(monkeypatch)

    state = hosts.status()

    assert not state.readable
    assert not state.managed


def test_locked_file_explains_itself_on_remove(hosts_file, monkeypatch) -> None:
    _lock(monkeypatch)

    with pytest.raises(hosts.HostsLocked, match="антивирус"):
        hosts.remove()


def test_locked_file_explains_itself_on_apply(hosts_file, monkeypatch) -> None:
    _lock(monkeypatch)

    with pytest.raises(hosts.HostsLocked):
        hosts.apply("0.0.0.0 example.com")


def test_section_round_trip(hosts_file) -> None:
    assert hosts.apply("1.2.3.4 a.example\n1.2.3.5 b.example") == 2

    state = hosts.status()
    assert state.readable and state.managed and state.managed_lines == 2

    assert hosts.remove()
    assert hosts_file.read_text(encoding="utf-8").strip() == "127.0.0.1 localhost"


def test_ai_dns_leaves_existing_hosts_and_flowseal_untouched(hosts_file) -> None:
    hosts_file.write_text("127.0.0.1 localhost\n8.8.8.8 claude.ai\n", encoding="utf-8")
    hosts.apply("1.1.1.1 example.org")

    count = hosts.apply(
        "9.9.9.9 chatgpt.com\n8.8.4.4 claude.ai", hosts.AI_MARKERS, skip_existing=True
    )
    assert count == 1
    assert hosts.ai_enabled()
    assert "8.8.4.4 claude.ai" not in hosts_file.read_text(encoding="utf-8")
    assert hosts.remove(hosts.AI_MARKERS)
    assert not hosts.ai_enabled()
    assert hosts.status().managed
    assert "8.8.8.8 claude.ai" in hosts_file.read_text(encoding="utf-8")


def test_unclosed_section_cannot_remove_other_lines(hosts_file) -> None:
    original = hosts_file.read_text(encoding="utf-8")
    original += hosts.AI_MARKERS[0] + "\n8.8.8.8 example.org"
    hosts_file.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError, match="Повреждены маркеры"):
        hosts.remove(hosts.AI_MARKERS)
    assert hosts_file.read_text(encoding="utf-8") == original


def test_ai_dns_skips_private_and_unrelated_hosts() -> None:
    from app.core import ai_dns

    assert ai_dns.candidates(
        "127.0.0.1 chatgpt.com\n224.0.0.1 claude.ai\n"
        "8.8.8.8 CHATGPT.COM. unrelated.example\n8.8.8.8 chatgpt.com\n"
        "1.1.1.1 claude.ai # gemini.google.com\n1.1.1.1 not-claude.ai"
    ) == {"chatgpt.com": ["8.8.8.8"], "claude.ai": ["1.1.1.1"]}
