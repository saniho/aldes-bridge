#!/usr/bin/env python3
"""Tests des checks DNS du diagnostic (server.diagnostic)."""
import sys

sys.path.insert(0, "/home/ubuntu/aldes-bridge")

from server import diagnostic
from server.appstate import AppState
from server.events import EventBus

REAL_HOST = "aldesiotsuite.azure-devices.net"
AZURE_IP = "13.69.109.1"


def make_state(azure_ip=AZURE_IP):
    state = AppState(REAL_HOST, 8883, EventBus())
    state.set_azure_ip(azure_ip)
    return state


def patch_dns(monkeypatch, ip):
    monkeypatch.setattr(diagnostic.socket, "gethostbyname", lambda host: ip)


def test_is_bridge_ip_detects_private_and_loopback():
    assert diagnostic._is_bridge_ip("127.0.0.1")
    assert diagnostic._is_bridge_ip("192.168.1.90")
    assert diagnostic._is_bridge_ip("10.0.0.5")
    assert diagnostic._is_bridge_ip("172.16.4.2")
    assert diagnostic._is_bridge_ip("::1")
    assert not diagnostic._is_bridge_ip(AZURE_IP)
    assert not diagnostic._is_bridge_ip("pas-une-ip")


def test_dns_system_ok_when_same_as_azure(monkeypatch):
    """dnsmasq qui relaie vers Azure n'est pas une boucle, meme si l'IP == _azure_ip."""
    patch_dns(monkeypatch, AZURE_IP)
    check = diagnostic._check_dns_system(make_state())
    assert check["ok"] is True
    assert not check.get("warn")
    assert check["ip"] == AZURE_IP
    assert "bridge" not in check["detail"]


def test_dns_system_warns_on_bridge_loop(monkeypatch):
    patch_dns(monkeypatch, "192.168.1.90")
    check = diagnostic._check_dns_system(make_state())
    assert check["ok"] is False
    assert check["warn"] is True
    assert "boucle" in check["detail"]


def test_dns_system_warns_on_loopback(monkeypatch):
    patch_dns(monkeypatch, "127.0.0.1")
    check = diagnostic._check_dns_system(make_state())
    assert check["ok"] is False
    assert check["warn"] is True


def test_dns_system_ok_without_azure_ip(monkeypatch):
    patch_dns(monkeypatch, AZURE_IP)
    check = diagnostic._check_dns_system(make_state(azure_ip=None))
    assert check["ok"] is True


def test_dns_system_reports_error(monkeypatch):
    def boom(host):
        raise OSError("resolution impossible")

    monkeypatch.setattr(diagnostic.socket, "gethostbyname", boom)
    check = diagnostic._check_dns_system(make_state())
    assert check["ok"] is False
    assert "resolution impossible" in check["detail"]
