"""Global AI connection tests with real HTTP against a disposable loopback provider."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from app.services.ai import config, gateway, provider
from test_ai_api import _admin, _login

SETTINGS = "/api/v1/ai/settings"
KEY = "synthetic-key-for-settings-tests"
MODEL = "fixture/chat"


@pytest.fixture
def upstream():
    calls = []
    state = {"status": 200, "reply": None, "location": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def handle_api(self):
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n)) if n else None
            calls.append((self.command, self.path, self.headers.get("Authorization"), body))
            reply = state["reply"]
            if reply is None:
                reply = ({"data": [{"id": "alternate"}, {"id": MODEL}, {"id": MODEL}]}
                         if self.command == "GET" else
                         {"choices": [{"message": {"role": "assistant", "content": "OK"}}]})
            data = json.dumps(reply).encode()
            self.send_response(state["status"])
            if state["location"]:
                self.send_header("Location", state["location"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = handle_api

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls, state
        finally:
            server.shutdown()
            thread.join(2)


def test_unsaved_and_saved_connection_end_to_end(client, upstream):
    base, calls, state = upstream
    headers = _login(client, _admin(client))
    draft = {"ai_api_base": base + "/", "ai_api_key": KEY}
    r = client.post(SETTINGS + "/models", json=draft, headers=headers)
    assert r.status_code == 200, r.json
    assert r.json["data"] == {"models": ["alternate", MODEL]}
    assert client.get(SETTINGS, headers=headers).json["data"]["ai_api_key"] == "***unset***"
    assert calls == [("GET", "/v1/models", "Bearer " + KEY, None)]

    draft["ai_model"] = MODEL
    r = client.post(SETTINGS + "/test", json=draft, headers=headers)
    assert r.status_code == 200 and r.json["data"]["model"] == MODEL
    assert r.json["data"]["elapsed_ms"] >= 0
    assert calls[-1] == ("POST", "/v1/chat/completions", "Bearer " + KEY, {
        "model": MODEL, "messages": [{"role": "user", "content": "Reply with OK."}], "stream": False})
    assert client.get(SETTINGS).json["data"]["ai_model"] == ""
    r = client.put(SETTINGS, json=draft, headers=headers)
    assert r.status_code == 200 and KEY not in r.get_data(as_text=True)
    assert r.json["data"]["ai_api_key"] == "***set***" and r.json["data"]["ai_api_base"] == base
    assert len(calls) == 2  # Save is separate from the test.
    assert client.post(SETTINGS + "/test", json={"ai_api_key": ""}, headers=headers).status_code == 200
    assert calls[-1][2] == "Bearer " + KEY
    assert client.put(SETTINGS, json={"ai_api_key": "***set***", "ai_model": "manual-id"}, headers=headers).status_code == 200
    with client.application.app_context():
        assert provider.chat([{"role": "user", "content": "synthetic runtime request"}]) == "OK"
    assert calls[-1][-1]["model"] == "manual-id" and calls[-1][2] == "Bearer " + KEY


def test_changed_destination_never_inherits_saved_or_environment_key(client, monkeypatch, upstream):
    base, calls, state = upstream
    for k, v in {"API_BASE": base, "API_KEY": KEY, "MODEL": MODEL}.items():
        monkeypatch.setenv("SILVERTOOL_AI_" + k, v)
    headers = _login(client, _admin(client))
    for path in ("", "/models", "/test"):
        method = client.put if not path else client.post
        for change in [{"ai_api_base": base + "/another"}, {"ai_api_base": base + "/another", "ai_api_key": "***set***"}]:
            r = method(SETTINGS + path, json=change, headers=headers)
            assert r.status_code == 400 and r.json["error"]["code"] == "AI_KEY_REQUIRED_FOR_NEW_URL"
    assert not calls
    saved = client.get(SETTINGS).json["data"]
    assert saved == {"ai_api_base": base, "ai_api_key": "***set***", "ai_model": MODEL, "ai_timeout": 120}
    assert client.post(SETTINGS + "/models", json={"ai_api_base": base + "/another", "ai_api_key": "second"}, headers=headers).status_code == 200
    assert calls[0][2] == "Bearer second"
    assert client.get(SETTINGS).json["data"] == saved


@pytest.mark.parametrize("value", ["file:///tmp/list", "https://u:p@site.test/v1",
                                   "http://host/v1?q=k", "http://host/v1#frag", "http://bad:65536",
                                   "https://host/path\\other", "https://host/v1/models", ""])
def test_malformed_base_is_rejected(value):
    with pytest.raises(config.SettingsError):
        config.base_url(value)


@pytest.mark.parametrize(("status", "result", "expected"), [
    (200, {"choices": []}, "AI_PROVIDER_INVALID_RESPONSE"),
    (200, {"choices": [{"message": {"content": "  "}}]}, "AI_PROVIDER_INVALID_RESPONSE"),
    (200, {"error": {"message": KEY}}, "AI_PROVIDER_INVALID_RESPONSE"),
    (401, {"message": KEY}, "AI_PROVIDER_HTTP_ERROR"),
    (403, {"message": KEY}, "AI_PROVIDER_HTTP_ERROR"),
    (404, {"message": KEY}, "AI_PROVIDER_HTTP_ERROR"),
    (429, {"message": KEY}, "AI_PROVIDER_HTTP_ERROR"),
])
def test_failed_model_probe_safe_and_never_saves(upstream, status, result, expected):
    base, calls, state = upstream
    state.update(status=status, reply=result)
    with pytest.raises(gateway.ProbeError) as exc:
        gateway.test_model({config.KEY_API_BASE: base, config.KEY_API_KEY: KEY,
                            config.KEY_MODEL: MODEL, config.KEY_TIMEOUT: 1})
    assert exc.value.code == expected and KEY not in str(exc.value)
    assert len(calls) == 1


def test_discovery_rejects_redirect_without_second_request(upstream):
    base, calls, state = upstream
    state.update(status=302, location=base + "/other")
    with pytest.raises(gateway.ProbeError) as exc:
        gateway.list_models({config.KEY_API_BASE: base, config.KEY_API_KEY: KEY, config.KEY_TIMEOUT: 1})
    assert exc.value.http_status == 302
    assert len(calls) == 1


def test_auth_csrf_and_validation_block_network(client, app_ctx, upstream):
    from app.extensions import db
    from app.models import LMUser

    base, calls, state = upstream
    draft = {"ai_api_base": base, "ai_api_key": KEY, "ai_model": MODEL}
    assert client.post(SETTINGS + "/models", json=draft).status_code in {401, 403}
    with app_ctx.app_context():
        user = LMUser(username="viewer", display_name="Viewer", is_system_admin=False)
        db.session.add(user)
        db.session.commit()
        uid = user.id
    non_admin = _login(client, uid)
    for path in ("", "/models", "/test"):
        method = client.put if not path else client.post
        assert method(SETTINGS + path, json=draft, headers=non_admin).status_code == 403
    headers = _login(client, _admin(client))
    for suffix in ("/models", "/test"):
        assert client.post(SETTINGS + suffix, json=draft).status_code == 403
        for bad in ([], None, {**draft, "ai_timeout": 0}, {**draft, "ai_api_key": "bad\r\nkey"}):
            assert client.post(SETTINGS + suffix, json=bad, headers=headers).status_code == 400
    assert not calls


def test_provider_must_not_return_key_in_model_names(upstream):
    base, calls, state = upstream
    state["reply"] = {"data": [{"id": "suggested-" + KEY}]}
    with pytest.raises(gateway.ProbeError) as exc:
        gateway.list_models({config.KEY_API_BASE: base, config.KEY_API_KEY: KEY, config.KEY_TIMEOUT: 1})
    assert KEY not in str(exc.value)


def test_legacy_secret_bearing_values_are_not_echoed(client, monkeypatch):
    for k, v in {"API_BASE": "https://user:password@provider.example/v1",
                 "API_KEY": KEY, "MODEL": "accidentally-" + KEY}.items():
        monkeypatch.setenv("SILVERTOOL_AI_" + k, v)
    hdr = _login(client, _admin(client))
    r = client.get(SETTINGS, headers=hdr)
    assert r.json["data"]["ai_api_key"] == "***set***"
    assert not r.json["data"]["ai_api_base"] and not r.json["data"]["ai_model"]
    assert KEY not in r.get_data(as_text=True) and "password" not in r.get_data(as_text=True)
