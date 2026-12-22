#!/usr/bin/env python3
"""Shared Gmail helpers for monitor alert emails."""

from __future__ import annotations

import ipaddress
import json
import os
import smtplib
import socket
import ssl
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RECIPIENTS_FILE = Path(
    os.getenv(
        "MONITOR_ALERT_RECIPIENTS_FILE",
        ROOT / ".cursor" / "automation" / "alert_recipients.txt",
    )
)
GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465
# Cursor / Clash-style fake-ip range; TLS to these hosts EOF on SMTP.
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def sender_credentials() -> tuple[str, str]:
    email = os.environ.get("UANALYZE_EMAIL") or os.environ.get("CB_ALERT_EMAIL")
    password = (os.environ.get("GMAIL_APP_PASSWORD") or "").replace(" ", "")
    if not email or not password:
        raise RuntimeError("缺少 UANALYZE_EMAIL / GMAIL_APP_PASSWORD，無法寄送 Email")
    return email, password


def resolve_recipients(sender: str | None = None) -> list[str]:
    """Return unique recipients: sender + MONITOR_ALERT_EMAILS + recipients file."""
    emails: list[str] = []

    def add(addr: str) -> None:
        addr = addr.strip()
        if addr and "@" in addr and addr.lower() not in {e.lower() for e in emails}:
            emails.append(addr)

    if sender:
        add(sender)
    else:
        add(os.environ.get("UANALYZE_EMAIL") or os.environ.get("CB_ALERT_EMAIL") or "")

    for part in (os.environ.get("MONITOR_ALERT_EMAILS") or "").split(","):
        add(part)

    if RECIPIENTS_FILE.exists():
        for line in RECIPIENTS_FILE.read_text(encoding="utf-8").splitlines():
            add(line.split("#", 1)[0])

    if not emails:
        raise RuntimeError("沒有可寄送的收件人")
    return emails


def _is_fake_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in _FAKE_IP_NET
    except ValueError:
        return False


def resolve_smtp_ip(hostname: str = GMAIL_SMTP_HOST) -> str:
    """Resolve SMTP host, bypassing fake-IP DNS via DNS-over-HTTPS if needed."""
    try:
        ip = socket.getaddrinfo(hostname, GMAIL_SMTP_PORT, type=socket.SOCK_STREAM)[0][4][0]
        if ip and not _is_fake_ip(ip):
            return ip
    except OSError:
        pass
    for url in (
        f"https://dns.google/resolve?name={hostname}&type=A",
        f"https://cloudflare-dns.com/dns-query?name={hostname}&type=A",
    ):
        try:
            req = urllib.request.Request(url, headers={"accept": "application/dns-json"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
            for ans in data.get("Answer") or []:
                if ans.get("type") != 1 or not ans.get("data"):
                    continue
                ip = str(ans["data"])
                addr = ipaddress.ip_address(ip)
                if addr.is_global and not _is_fake_ip(ip):
                    return ip
        except Exception:
            continue
    return hostname


class SniSMTP_SSL(smtplib.SMTP_SSL):
    """SMTP_SSL that connects to connect_ip while verifying hostname via SNI."""

    def __init__(self, host: str, port: int = 465, *args, connect_ip: str | None = None, **kwargs):
        self._connect_ip = connect_ip
        super().__init__(host, port, *args, **kwargs)

    def _get_socket(self, host: str, port: int, timeout):
        raw = socket.create_connection((self._connect_ip or host, port), timeout)
        context = self.context if self.context is not None else ssl.create_default_context()
        return context.wrap_socket(raw, server_hostname=host)


def gmail_smtp(timeout: int = 60) -> smtplib.SMTP_SSL:
    """Open Gmail SMTP_SSL, using DoH when local DNS returns a fake IP."""
    ip = resolve_smtp_ip()
    ctx = ssl.create_default_context()
    return SniSMTP_SSL(
        GMAIL_SMTP_HOST,
        GMAIL_SMTP_PORT,
        timeout=timeout,
        context=ctx,
        connect_ip=ip,
    )
