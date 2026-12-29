import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

GIFT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GIFT))

from hub import config, muse_gateway, proxy_relay  # noqa: E402
from hub.api import create_app  # noqa: E402
from hub.db import DB  # noqa: E402
from hub.providers import PROVIDERS  # noqa: E402
from hub.service import ApiError, Service  # noqa: E402


@pytest.fixture()
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "OUTPUTS", tmp_path / "outputs")
    monkeypatch.setattr("hub.service.DATA", tmp_path)
    monkeypatch.setattr("hub.service.OUTPUTS", tmp_path / "outputs")
    monkeypatch.setattr("hub.engine.OUTPUTS", tmp_path / "outputs")
    monkeypatch.setattr("hub.muse_gateway.DATA_DIR", tmp_path / "muse2api")
    return Service(DB(tmp_path / "hub.db"))


def test_only_muse_provider_present(svc):
    assert list(PROVIDERS.keys()) == ["muse2api"]
    provs = svc.providers()
    assert [p["provider"] for p in provs] == ["muse"]


@pytest.mark.parametrize("text,ok,port", [
    ("https://u:p@us1.example.com:89", True, 89),
    ("socks5://u:p@1.2.3.4:1080", True, 1080),
    ("nordvpn://u:p@us8245.nordvpn.com", True, 89),
    ("nordvpn://u:p@us.socks.nordhold.net", True, 1080),
    ("1.2.3.4:8080:user:pass", True, 8080),
    ("ftp://1.2.3.4:21", False, 0),
    ("us1.example.com", False, 0),
])
def test_proxy_formats(svc, text, ok, port):
    if not ok:
        with pytest.raises(ApiError) as e:
            svc.account_save("acc_muse", {"provider": "muse2api", "priority": 5, "max_concurrency": 1, "monthly_limit": 0, "secret": text})
        assert text not in str(e.value)
        return
    view = svc.account_save("acc_muse", {"provider": "muse2api", "priority": 5, "max_concurrency": 1, "monthly_limit": 0, "secret": text})
    assert view["has_secret"]
    assert urlsplit(proxy_relay.upstream()).port == port


def test_multi_proxy_saves_and_round_robins(svc):
    multi = "nordvpn://u:p@us8245.nordvpn.com\nsocks5://u:p@1.2.3.4:1080\nhttps://u:p@proxy3.example.com:443"
    svc.account_save("acc_muse", {"provider": "muse2api", "priority": 5, "max_concurrency": 1, "monthly_limit": 0, "secret": multi})
    lines = proxy_relay.parse_list(proxy_relay.upstream())
    assert len(lines) == 3
    picked = [proxy_relay._pick_upstream() for _ in range(4)]
    assert picked[0] != picked[1] != picked[2] and picked[3] == picked[0]


def test_accounts_gt_proxies_stops_excess_accounts(svc, monkeypatch):
    prov = PROVIDERS["muse2api"]
    monkeypatch.setattr(muse_gateway, "worth_starting", lambda: True)
    calls = []

    def fake_call(acc, method, path, body=None, timeout=60.0, params=None):
        calls.append((method, path, body))
        if method == "GET" and path == "/admin/accounts":
            return {"data": [
                {"id": "a1", "label": "Acc 1", "enabled": True, "status": "valid"},
                {"id": "a2", "label": "Acc 2", "enabled": True, "status": "valid"},
                {"id": "a3", "label": "Acc 3", "enabled": True, "status": "valid"},
            ], "capacity": {"video": 2}}
        return {"ok": True}

    monkeypatch.setattr(prov, "_call", fake_call)
    res = prov.sub_list({"id": "acc_muse", "secret": "socks5://1.2.3.4:1080\nhttps://5.6.7.8:89"})
    accs = res["accounts"]
    assert [a["enabled"] for a in accs] == [True, True, False]
    assert [a["proxy_slot"] for a in accs] == ["Proxy #1", "Proxy #2", "Đã dừng (thiếu proxy)"]
    assert ("PATCH", "/admin/accounts/a3", {"enabled": False}) in calls


def test_no_admin_auth_required_and_create_removed(svc):
    app = create_app(svc, start_engine=False)
    with TestClient(app, base_url="http://127.0.0.1:27900") as client:
        assert client.get("/health").json()["ok"] is True
        assert client.get("/admin/overview").status_code == 200
        assert client.get("/admin/accounts").status_code == 200
        assert client.post("/admin/jobs/video", json={"prompt": "x"}, headers={"X-Hub-UI": "1"}).status_code == 404
        assert client.get("/v1/providers").json()["providers"][0]["provider"] == "muse"
