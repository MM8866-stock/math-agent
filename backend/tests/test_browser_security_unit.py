"""Unit checks only; these do not prove the proxy/socket deployment boundary."""

import base64
import hashlib

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.auth import browser_security as security


def request(headers=(), *, peer="127.0.0.1", method="POST"):
    return Request({
        "type": "http", "method": method, "path": "/api/v1/auth/login",
        "scheme": "http", "server": ("127.0.0.1", 8000),
        "client": (peer, 12345), "headers": [(k.encode(), v.encode()) for k, v in headers],
        "query_string": b"",
    })


@pytest.fixture
def local_settings(monkeypatch):
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)
    monkeypatch.setattr(security.settings, "ENV", "testing")


def good_headers():
    return [("host", "127.0.0.1:8000"), ("origin", "http://127.0.0.1:3000"), ("x-csrf-request", "1")]


def test_local_cookie_write_accepts_exact_origin_and_csrf(local_settings):
    security.require_csrf(request(good_headers()))


@pytest.mark.parametrize("headers,peer", [
    ([("host", "127.0.0.1:8000"), ("origin", "http://localhost:3000"), ("x-csrf-request", "1")], "127.0.0.1"),
    ([("host", "localhost:8000"), ("origin", "http://127.0.0.1:3000"), ("x-csrf-request", "1")], "127.0.0.1"),
    ([("host", "127.0.0.1:8000"), ("origin", "http://127.0.0.1:3000")], "127.0.0.1"),
    (good_headers() + [("origin", "http://evil.example")], "127.0.0.1"),
    (good_headers() + [("x-csrf-request", "1")], "127.0.0.1"),
    (good_headers(), "192.0.2.1"),
])
def test_cookie_write_rejects_nonlocal_or_ambiguous_headers(local_settings, headers, peer):
    with pytest.raises(HTTPException) as caught:
        security.require_csrf(request(headers, peer=peer))
    assert caught.value.status_code == 403


def test_missing_or_production_plain_http_origin_is_unavailable(local_settings, monkeypatch):
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_ORIGIN", "")
    with pytest.raises(HTTPException) as caught:
        security.ensure_browser_config(request(good_headers()))
    assert caught.value.status_code == 503
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(security.settings, "ENV", "production")
    assert security.browser_origin() is None


def test_ambiguous_cookie_and_any_authorization_fail_closed(local_settings):
    duplicate = request(good_headers() + [("cookie", "math_session=first; math_session=second")])
    assert security.session_cookie(duplicate) is None
    with pytest.raises(HTTPException) as caught:
        security.reject_authorization(request(good_headers() + [("authorization", "Bearer invalid")]))
    assert caught.value.status_code == 401


def encoded(label):
    return base64.urlsafe_b64encode(hashlib.sha256(label.encode()).digest()).decode().rstrip("=")


@pytest.fixture
def family_settings(local_settings, monkeypatch):
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_FAMILY_KEY", encoded("test-only-key"))


def test_family_derivation_is_stable_separate_and_binds_business_cookie(family_settings):
    installation = encoded("installation-one")
    headers = [("x-browser-installation", installation)]
    family_id, cookie = security.installation_family(request(headers))
    assert security.installation_family(request(headers)) == (family_id, cookie)
    assert cookie != installation
    assert family_id != hashlib.sha256(base64.urlsafe_b64decode(cookie + "=")).hexdigest()
    assert len(cookie) == 43 and len(family_id) == 64
    bound = request(headers + [("cookie", f"math_family={cookie}")])
    assert security.require_family(bound) == family_id
    assert security.family_id_from_cookie(request([("cookie", f"math_family={cookie}")])) == family_id
    assert security.session_cookie(bound) is None  # family is not an authentication session
    assert security.installation_family(request([("x-browser-installation", encoded("other"))])) != (family_id, cookie)


@pytest.mark.parametrize("headers", [
    [], [("x-browser-installation", "")],
    [("x-browser-installation", encoded("one") + "=")],
    [("x-browser-installation", "A" * 42 + "B")],  # noncanonical trailing bits
    [("x-browser-installation", encoded("one")), ("x-browser-installation", encoded("one"))],
])
def test_family_rejects_missing_ambiguous_noncanonical_installation(family_settings, headers):
    with pytest.raises(HTTPException) as caught:
        security.installation_family(request(headers))
    assert caught.value.status_code == 400


@pytest.mark.parametrize("value", ["", "short", "A" * 42 + "B", encoded("key") + "="])
def test_invalid_family_key_is_unavailable_not_fallback(family_settings, monkeypatch, value):
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_FAMILY_KEY", value)
    with pytest.raises(HTTPException) as caught:
        security.installation_family(request([("x-browser-installation", encoded("one"))]))
    assert caught.value.status_code == 503
    assert value not in caught.value.detail or value == ""


def test_cookie_mismatch_duplicates_and_key_rotation_invalidate_binding(family_settings, monkeypatch):
    header = [("x-browser-installation", encoded("one"))]
    family_id, cookie = security.installation_family(request(header))
    for cookies in [[], [("cookie", "math_family=" + encoded("wrong"))],
                    [("cookie", f"math_family={cookie}; math_family={cookie}")],
                    [("cookie", f"math_family={cookie}"), ("cookie", f"math_family={cookie}")]]:
        with pytest.raises(HTTPException) as caught:
            security.require_family(request(header + cookies))
        assert caught.value.status_code == 401
    bound = request(header + [("cookie", f"math_family={cookie}")])
    monkeypatch.setattr(security.settings, "BROWSER_AUTH_FAMILY_KEY", encoded("rotated-key"))
    with pytest.raises(HTTPException) as caught:
        security.require_family(bound)
    assert caught.value.status_code == 401
    assert security.family_id_from_cookie(bound) != family_id
