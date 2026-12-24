# SPDX-FileCopyrightText: 2026 KDE Agents Usage contributors
# SPDX-License-Identifier: MIT

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "package/contents/code/agent-usage-json"
COLLECTOR = ROOT / "package/contents/code/claude-statusline-collector"


def load_helper_module():
    loader = importlib.machinery.SourceFileLoader("helper_module", str(HELPER))
    spec = importlib.util.spec_from_loader("helper_module", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def run_helper(home: Path, providers: str, extra_env=None):
    env = os.environ.copy()
    env.pop("AGENT_USAGE_CLAUDE_NETWORK", None)
    env.pop("AGENT_USAGE_CODEX_NETWORK", None)
    env["HOME"] = str(home)
    env["XDG_CACHE_HOME"] = str(home / ".cache")
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_DATA_HOME"] = str(home / ".local/share")
    env["AGENT_USAGE_PROVIDERS"] = providers
    # Keep secret-tool away from the developer's real wallet.
    env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        ["python3", str(HELPER)], env=env, text=True, capture_output=True,
        timeout=5, check=True,
    )
    return json.loads(result.stdout)


class HelperTests(unittest.TestCase):
    def test_claude_network_access_is_off_by_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            credentials = home / ".claude/.credentials.json"
            credentials.parent.mkdir(parents=True)
            credentials.write_text(json.dumps({
                "claudeAiOauth": {"accessToken": "synthetic-not-a-real-token"}
            }), encoding="utf-8")
            claude = run_helper(home, "claude")["providers"][0]
            self.assertFalse(claude["available"])
            self.assertIn("optional Anthropic request", claude["error"])
            self.assertFalse((home / ".cache/kde-agents-usage/claude-api.json").exists())

    def test_claude_api_cache_is_ignored_without_network_opt_in(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / ".claude").mkdir()
            cache = home / ".cache/kde-agents-usage/claude-api.json"
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({
                "collected_at": int(time.time()),
                "usage": {"five_hour": {"used_percent": 18, "resets_at": 4102444800}},
            }), encoding="utf-8")
            claude = run_helper(home, "claude")["providers"][0]
            self.assertFalse(claude["available"])
            self.assertEqual([], claude["windows"])

    def test_claude_api_request_identifies_as_claude_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            credentials = home / ".claude/.credentials.json"
            credentials.parent.mkdir(parents=True)
            credentials.write_text(json.dumps({
                "claudeAiOauth": {"accessToken": "synthetic-not-a-real-token"}
            }), encoding="utf-8")

            received = {}

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    received["agent"] = self.headers.get("User-Agent", "")
                    body = json.dumps({
                        "five_hour": {"utilization": 53.0,
                                      "resets_at": "2099-01-01T00:00:00.194819+00:00"},
                        "seven_day": {"utilization": 5.0,
                                      "resets_at": "2099-01-07T00:00:00+00:00"},
                        "seven_day_opus": None,
                    }).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            server = HTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                module = load_helper_module()
                module.CLAUDE_API = f"http://127.0.0.1:{server.server_port}/api/oauth/usage"
                module.HOME = home
                module.CACHE_DIR = home / ".cache/kde-agents-usage"
                env = {"HOME": str(home), "PATH": "", "AGENT_USAGE_CLAUDE_NETWORK": "1"}
                with mock.patch.dict(os.environ, env, clear=True):
                    result = module.collect_claude()
            finally:
                server.shutdown()
            self.assertEqual("claude-code/" + module.CLAUDE_FALLBACK_VERSION, received.get("agent"))
            self.assertTrue(result["available"])
            self.assertEqual("oauth", result["source"])
            self.assertEqual([53.0, 5.0], [item["used_percent"] for item in result["windows"]])

    def run_claude_with_expired_token(self, home, token_status=200, lock=None):
        credentials = home / ".claude/.credentials.json"
        credentials.parent.mkdir(parents=True)
        credentials.write_text(json.dumps({
            "claudeAiOauth": {
                "accessToken": "synthetic-expired-token",
                "refreshToken": "synthetic-refresh-token",
                "expiresAt": int(time.time() - 3600) * 1000,
                "scopes": ["user:inference", "user:profile"],
                "subscriptionType": "pro",
            },
            "otherField": "kept",
        }), encoding="utf-8")
        if lock:
            (home / lock).mkdir()

        received = {"usage_tokens": []}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                received["refresh"] = json.loads(self.rfile.read(length))
                received["refresh_agent"] = self.headers.get("User-Agent", "")
                body = json.dumps({
                    "access_token": "synthetic-fresh-token",
                    "refresh_token": "synthetic-rotated-refresh",
                    "expires_in": 28800,
                }).encode()
                self.send_response(token_status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                received["usage_tokens"].append(self.headers.get("Authorization", ""))
                body = json.dumps({"five_hour": {"utilization": 12.0,
                                                 "resets_at": "2099-01-01T00:00:00Z"}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            module = load_helper_module()
            module.CLAUDE_API = f"http://127.0.0.1:{server.server_port}/api/oauth/usage"
            module.CLAUDE_TOKEN_API = f"http://127.0.0.1:{server.server_port}/v1/oauth/token"
            module.HOME = home
            module.CACHE_DIR = home / ".cache/kde-agents-usage"
            env = {"HOME": str(home), "PATH": "", "AGENT_USAGE_CLAUDE_NETWORK": "1"}
            with mock.patch.dict(os.environ, env, clear=True):
                result = module.collect_claude()
        finally:
            server.shutdown()
            server.server_close()
        return result, received, json.loads(credentials.read_text(encoding="utf-8"))

    def test_claude_expired_token_is_renewed_and_shared_with_claude_code(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            result, received, stored = self.run_claude_with_expired_token(home)
            self.assertTrue(result["available"])
            self.assertEqual(["Bearer synthetic-fresh-token"], received["usage_tokens"])
            self.assertEqual("refresh_token", received["refresh"]["grant_type"])
            self.assertEqual("synthetic-refresh-token", received["refresh"]["refresh_token"])
            self.assertEqual("user:inference user:profile", received["refresh"]["scope"])
            self.assertTrue(received["refresh_agent"].startswith("axios/"))
            oauth = stored["claudeAiOauth"]
            self.assertEqual("synthetic-fresh-token", oauth["accessToken"])
            self.assertEqual("synthetic-rotated-refresh", oauth["refreshToken"])
            self.assertGreater(oauth["expiresAt"], time.time() * 1000)
            self.assertEqual("pro", oauth["subscriptionType"])
            self.assertEqual("kept", stored["otherField"])
            self.assertEqual(0o600, (home / ".claude/.credentials.json").stat().st_mode & 0o777)
            self.assertFalse((home / ".claude/.oauth_refresh.lock").exists())
            self.assertFalse((home / ".claude.lock").exists())

    def test_claude_failed_renewal_keeps_credentials_and_explains(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            result, received, stored = self.run_claude_with_expired_token(home, token_status=400)
            self.assertFalse(result["available"])
            self.assertIn("expired", result["error"])
            self.assertEqual([], received["usage_tokens"])
            self.assertEqual("synthetic-expired-token", stored["claudeAiOauth"]["accessToken"])

    def test_claude_renewal_waits_for_a_running_claude_code_refresh(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            result, received, stored = self.run_claude_with_expired_token(
                home, lock=".claude/.oauth_refresh.lock")
            self.assertFalse(result["available"])
            self.assertNotIn("refresh", received)
            self.assertEqual("synthetic-refresh-token", stored["claudeAiOauth"]["refreshToken"])
            self.assertTrue((home / ".claude/.oauth_refresh.lock").exists())

    def test_status_line_cache_excludes_unrelated_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["XDG_CACHE_HOME"] = str(home / ".cache")
            payload = {
                "account": "synthetic-account-id",
                "usage": {
                    "plan": "pro",
                    "five_hour": {
                        "used_percent": 12,
                        "resets_at": "2099-01-01T00:00:00Z",
                        "private_field": "synthetic-private-value",
                    },
                    "private_field": "synthetic-private-value",
                },
            }
            subprocess.run(
                ["python3", str(COLLECTOR)], env=env, input=json.dumps(payload),
                text=True, capture_output=True, timeout=5, check=True,
            )
            cache_path = home / ".cache/kde-agents-usage/claude-statusline.json"
            cache_text = cache_path.read_text(encoding="utf-8")
            cache = json.loads(cache_text)
            self.assertNotIn("synthetic-private-value", cache_text)
            self.assertNotIn("synthetic-account-id", cache_text)
            self.assertEqual({"plan", "five_hour"}, set(cache["usage"]))
            self.assertEqual(0o600, cache_path.stat().st_mode & 0o777)

    def test_codex_reads_real_rate_limit_event(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            session = home / ".codex/sessions/2026/09/04/session.jsonl"
            session.parent.mkdir(parents=True)
            event = {
                "timestamp": "2026-09-04T12:00:00Z",
                "payload": {
                    "type": "token_count",
                    "rate_limits": {
                        "primary": {"used_percent": 12, "resets_at": 4102444800},
                        "secondary": {"used_percent": 34, "resets_at": 4102444800},
                        "plan_type": "plus",
                    },
                },
            }
            session.write_text(json.dumps(event) + "\n", encoding="utf-8")
            report = run_helper(home, "codex")
            codex = report["providers"][0]
            self.assertTrue(codex["available"])
            self.assertEqual(codex["plan"], "plus")
            self.assertEqual([12.0, 34.0], [item["used_percent"] for item in codex["windows"]])

    def test_codex_weekly_only_primary_in_local_session(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            session = home / ".codex/sessions/session.jsonl"
            session.parent.mkdir(parents=True)
            session.write_text(json.dumps({"payload": {"rate_limits": {
                "primary": {"used_percent": 30, "window_minutes": 10080,
                            "resets_at": int(time.time()) + 3600},
                "secondary": None,
            }}}) + "\n", encoding="utf-8")
            windows = run_helper(home, "codex")["providers"][0]["windows"]
            self.assertEqual(["7d"], [item["key"] for item in windows])

    def test_codex_account_windows_follow_duration(self):
        helper = load_helper_module()
        weekly = {"usedPercent": 30, "windowDurationMins": 10080}
        short = {"usedPercent": 15, "windowDurationMins": 300}
        for primary, secondary, expected in [
            (weekly, None, [("7d", "7 days")]),
            (short, weekly, [("5h", "5 hours"), ("7d", "7 days")]),
            (short, None, [("5h", "5 hours")]),
        ]:
            with self.subTest(expected=expected):
                result = helper.codex_from_snapshot(
                    {"primary": primary, "secondary": secondary}, "Codex account")
                self.assertEqual(expected, [(w["key"], w["label"]) for w in result["windows"]])

    def test_codex_live_query_replaces_stale_session_after_external_reset(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            session = home / ".codex/sessions/2026/09/04/session.jsonl"
            session.parent.mkdir(parents=True)
            session.write_text(json.dumps({
                "timestamp": "2026-09-04T12:00:00Z",
                "payload": {"rate_limits": {
                    "primary": {"used_percent": 99, "resets_at": 4102444800},
                    "secondary": {"used_percent": 72, "resets_at": 4102444800},
                    "plan_type": "plus",
                }},
            }) + "\n", encoding="utf-8")

            binary = home / "bin/codex"
            binary.parent.mkdir()
            binary.write_text("""#!/usr/bin/env python3
import json
import sys
for line in sys.stdin:
    request = json.loads(line)
    if request.get(\"id\") == 1:
        print(json.dumps({\"id\": 1, \"result\": {}}), flush=True)
    elif request.get(\"id\") == 2:
        print(json.dumps({
            \"id\": 2,
            \"result\": {
                \"rateLimits\": {\"primary\": {\"usedPercent\": 80}},
                \"rateLimitsByLimitId\": {\"codex\": {
                    \"primary\": {\"usedPercent\": 2, \"resetsAt\": 4102445800},
                    \"secondary\": {\"usedPercent\": 0, \"resetsAt\": 4102446800},
                    \"planType\": \"plus\"
                }}
            }
        }), flush=True)
""", encoding="utf-8")
            binary.chmod(0o755)

            codex = run_helper(home, "codex", {
                "AGENT_USAGE_CODEX_NETWORK": "1",
                "PATH": str(binary.parent) + os.pathsep + os.environ.get("PATH", ""),
            })["providers"][0]
            self.assertTrue(codex["available"])
            self.assertEqual("Codex account", codex["source"])
            self.assertEqual([2.0, 0.0], [item["used_percent"] for item in codex["windows"]])

    def test_opencode_does_not_invent_a_percentage(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / ".config/opencode").mkdir(parents=True)
            opencode = run_helper(home, "opencode")["providers"][0]
            self.assertFalse(opencode["available"])
            self.assertEqual([], opencode["windows"])

    def test_opencode_reads_provider_export(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            path = home / ".config/kde-agents-usage/opencode.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({
                "rate_limits": {
                    "primary": {"used_percent": 25, "resets_at": 4102444800}
                }
            }), encoding="utf-8")
            opencode = run_helper(home, "opencode")["providers"][0]
            self.assertTrue(opencode["available"])
            self.assertEqual(25.0, opencode["windows"][0]["used_percent"])

    def test_ollama_without_key_stays_unavailable(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            ollama = run_helper(home, "ollama")["providers"][0]
            self.assertFalse(ollama["available"])
            self.assertEqual([], ollama["windows"])
            self.assertIn("API key", ollama["error"])
            self.assertTrue(ollama["needs_setup"])

    def test_ollama_reads_key_from_secret_service(self):
        module = load_helper_module()
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs.get("input")))
            return subprocess.CompletedProcess(command, 0, "synthetic-not-a-real-key\n", "")

        with tempfile.TemporaryDirectory() as temporary:
            env = {"HOME": temporary, "XDG_CONFIG_HOME": temporary}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(module.subprocess, "run", side_effect=fake_run):
                self.assertEqual("synthetic-not-a-real-key", module.ollama_api_key())
        self.assertEqual(["secret-tool", "lookup", *module.OLLAMA_SECRET], calls[0][0])

    def test_ollama_current_plan_shows_included_credit(self):
        module = load_helper_module()
        windows = module.ollama_windows({
            "included": {
                "balance_usd": 72.5,
                "allowance_usd": 100,
                "period": {"from": "2100-01-01T00:00:00Z", "until": "2100-02-01T00:00:00Z"},
            },
            "purchased": {"balance_usd": 25},
        })
        self.assertEqual([{"key": "$", "label": "Included credit", "used_percent": 27.5,
                           "resets_at": 4105123200}], windows)

    def test_ollama_rejected_key_asks_for_a_new_one(self):
        module = load_helper_module()
        rejected = module.urllib.error.HTTPError(module.OLLAMA_API, 401, "Unauthorized", {}, None)
        with tempfile.TemporaryDirectory() as temporary:
            module.CACHE_DIR = Path(temporary)
            with mock.patch.object(module, "ollama_api_key", return_value="synthetic-not-a-real-key"), \
                    mock.patch.object(module, "fetch_ollama", side_effect=rejected):
                result = module.collect_ollama()
        self.assertFalse(result["available"])
        self.assertTrue(result["needs_setup"])
        self.assertIn("rejected", result["error"])

    def test_storing_ollama_key_keeps_it_out_of_arguments(self):
        module = load_helper_module()
        calls = []
        stored = {}

        def fake_run(command, **kwargs):
            calls.append(command)
            if command[0] == "kdialog":
                return subprocess.CompletedProcess(command, 0, "synthetic-not-a-real-key\n", "")
            if command[1] == "store":
                stored["key"] = kwargs.get("input")
                return subprocess.CompletedProcess(command, 0, "", "")
            return subprocess.CompletedProcess(command, 0, stored.get("key", ""), "")

        with mock.patch.object(module.shutil, "which", return_value="/usr/bin/secret-tool"), \
                mock.patch.object(module.subprocess, "run", side_effect=fake_run), \
                mock.patch("sys.stdout") as stdout:
            module.manage_ollama_key("store")
        self.assertEqual("synthetic-not-a-real-key", stored["key"])
        self.assertTrue(all("synthetic-not-a-real-key" not in " ".join(command) for command in calls))
        stdout.write.assert_any_call("stored")

    def test_ollama_reads_key_file_and_network_response(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            key_path = home / ".config/kde-agents-usage/ollama-key"
            key_path.parent.mkdir(parents=True)
            key_path.write_text("synthetic-not-a-real-key\n", encoding="utf-8")

            received = {}

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    body = json.dumps({
                        "included": {
                            "session": {"remaining_percent": 82.8,
                                        "resets_at": "2100-01-01T00:00:00Z"},
                            "weekly": {"remaining_percent": 87.9,
                                       "resets_at": "2100-01-04T00:00:00Z"},
                        },
                        "purchased": {"balance_usd": 0},
                    }).encode()
                    received["auth"] = self.headers.get("Authorization", "")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass

            server = HTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                module = load_helper_module()
                module.OLLAMA_API = f"http://127.0.0.1:{server.server_port}/api/balance"
                module.HOME = home
                module.CACHE_DIR = home / ".cache/kde-agents-usage"
                env = {
                    "HOME": str(home),
                    "XDG_CONFIG_HOME": str(home / ".config"),
                    "XDG_CACHE_HOME": str(home / ".cache"),
                }
                with mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(module, "secret_ollama_key", return_value=None):
                    result = module.collect_ollama()
            finally:
                server.shutdown()
            self.assertEqual("Bearer synthetic-not-a-real-key", received.get("auth"))
            self.assertTrue(result["available"])
            self.assertEqual("ollama.com", result["source"])
            self.assertEqual([17.2, 12.1], [item["used_percent"] for item in result["windows"]])
            self.assertEqual([4102444800, 4102704000], [item["resets_at"] for item in result["windows"]])
            cache = json.loads((home / ".cache/kde-agents-usage/ollama-usage.json").read_text())
            self.assertNotIn("synthetic-not-a-real-key", json.dumps(cache))

    def test_ollama_uses_fresh_cache_and_never_stores_the_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            cache = home / ".cache/kde-agents-usage/ollama-usage.json"
            cache.parent.mkdir(parents=True)
            cache.write_text(json.dumps({
                "collected_at": 4102444800,
                "windows": [
                    {"key": "5h", "label": "5 hours", "used_percent": 40.0, "resets_at": 4102444800},
                    {"key": "7d", "label": "7 days", "used_percent": 20.0, "resets_at": None},
                ],
            }), encoding="utf-8")
            key_path = home / ".config/kde-agents-usage/ollama-key"
            key_path.parent.mkdir(parents=True)
            key_path.write_text("synthetic-not-a-real-key\n", encoding="utf-8")
            original = cache.read_text(encoding="utf-8")
            module = load_helper_module()
            module.OLLAMA_API = "http://127.0.0.1:1/api/balance"
            module.HOME = home
            module.CACHE_DIR = cache.parent
            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_CACHE_HOME": str(home / ".cache"),
                "OLLAMA_API_KEY": "synthetic-not-a-real-key",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                with mock.patch.object(time, "time", return_value=4102444900):
                    result = module.collect_ollama()
            self.assertTrue(result["available"])
            self.assertEqual("ollama.com cache", result["source"])
            self.assertEqual([40.0, 20.0], [item["used_percent"] for item in result["windows"]])
            self.assertEqual(original, cache.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
