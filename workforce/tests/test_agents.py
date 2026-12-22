import json
import io
import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch
from workforce import agents
from workforce.gateway_catalogue import catalogue_candidates

class WorkforceTests(unittest.TestCase):
    def test_seven_distinct_roles(self):
        self.assertEqual(len(agents.ROLES), 7)
        self.assertEqual(set(agents.ROLES), set(agents.START))

    def test_no_arbitrary_network_reads(self):
        for url in ("http://en.wikipedia.org", "https://127.0.0.1/",
                    "https://example.com/", "https://169.254.169.254/"):
            self.assertIn("blocked", agents.docs(url))

    def test_gateway_reader_extracts_html_with_two_mib_limit(self):
        class Response(io.BytesIO):
            status = 200
            def __init__(self, data):
                super().__init__(data)
                self.headers = Message()
                self.headers["Content-Type"] = "text/html; charset=utf-8"
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        with patch.object(agents.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]), \
                patch.object(agents, "OPENER") as opener:
            opener.open.return_value = Response(
                b"<html><script>do not read</script><nav>nav words</nav><main><p>free models</p>"
                b"<p>no API key; 200 requests per hour per IP</p></main></html>")
            page = json.loads(agents.gateway_docs("https://kilo.ai/docs/gateway/authentication"))
            self.assertIn("free models no API key; 200 requests per hour per IP", page["text"])
            self.assertNotIn("do not read", page["text"])
            self.assertNotIn("nav words", page["text"])
            self.assertEqual(page["content_type"], "text/html")
            opener.open.assert_called_once()

            opener.reset_mock()
            opener.open.return_value = Response(b"x" * (agents.GATEWAY_DOC_MAX_BYTES + 1))
            too_large = agents.gateway_docs("https://kilo.ai/docs/gateway/authentication")
            self.assertIn("2 MiB", too_large)
            self.assertEqual(opener.open.call_args.kwargs["timeout"], agents.GATEWAY_DOC_TIMEOUT)

    def test_gateway_reader_keeps_ssrf_and_domain_checks(self):
        with patch.object(agents, "OPENER") as opener, patch.object(agents.socket, "getaddrinfo") as resolve:
            self.assertIn("blocked", agents.gateway_docs("https://127.0.0.1/private"))
            self.assertIn("blocked", agents.gateway_docs("https://unrelated.example/terms"))
            opener.open.assert_not_called()
            resolve.assert_not_called()

    def test_gateway_reader_strips_fragment_before_request_and_keeps_host_check(self):
        class Response(io.BytesIO):
            status = 200
            def __init__(self):
                super().__init__(b"the official excerpt")
                self.headers = Message()
                self.headers["Content-Type"] = "text/plain; charset=utf-8"
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        with patch.object(agents.socket, "getaddrinfo",
                          return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]), \
                patch.object(agents, "OPENER") as opener:
            opener.open.return_value = Response()
            page = json.loads(agents.gateway_docs(
                "https://kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits"))
            self.assertEqual(page["url"],
                             "https://kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits")
            self.assertEqual(page["final_url"], "https://kilo.ai/docs/gateway/usage-and-billing")
            self.assertEqual(opener.open.call_args.args[0].full_url,
                             "https://kilo.ai/docs/gateway/usage-and-billing")
            self.assertIn("blocked", agents.gateway_docs(
                "https://unrelated.example/docs#free-model-rate-limits"))

    def test_gateway_reader_validates_each_redirect_and_allows_three(self):
        class Response(io.BytesIO):
            status = 200
            def __init__(self):
                super().__init__(b"<p>official final page</p>")
                self.headers = Message()
                self.headers["Content-Type"] = "text/html; charset=utf-8"
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        def redirect(source, target):
            headers = Message()
            headers["Location"] = target
            return agents.urllib.error.HTTPError(source, 301, "Moved", headers, None)
        start = "https://help.ovhcloud.com/start"
        hops = ["https://www.ovhcloud.com/one", "https://ovhcloud.com/two",
                "https://www.ovhcloud.com/final"]
        with patch.object(agents.socket, "getaddrinfo",
                          return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]) as resolve, \
                patch.object(agents, "OPENER") as opener:
            opener.open.side_effect = [redirect(start, hops[0]), redirect(hops[0], hops[1]),
                                       redirect(hops[1], hops[2]), Response()]
            page = json.loads(agents.gateway_docs(
                start, allowed_hosts={"help.ovhcloud.com", "www.ovhcloud.com", "ovhcloud.com"}))
            self.assertEqual(page["final_url"], hops[-1])
            self.assertEqual(page["redirect_count"], 3)
            self.assertEqual(opener.open.call_count, 4)
            self.assertEqual([call.args[0] for call in resolve.call_args_list],
                             ["help.ovhcloud.com", "www.ovhcloud.com", "ovhcloud.com", "www.ovhcloud.com"])

    def test_gateway_reader_blocks_redirect_outside_official_hosts_and_fourth_hop(self):
        def redirect(source, target):
            headers = Message()
            headers["Location"] = target
            return agents.urllib.error.HTTPError(source, 301, "Moved", headers, None)
        start = "https://help.ovhcloud.com/start"
        with patch.object(agents.socket, "getaddrinfo",
                          return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]) as resolve, \
                patch.object(agents, "OPENER") as opener:
            opener.open.side_effect = redirect(start, "https://unrelated.example/terms")
            self.assertIn("blocked: this is not an allowed", agents.gateway_docs(start))
            self.assertEqual(opener.open.call_count, 1)
            self.assertEqual(resolve.call_count, 1)

            resolve.reset_mock()
            opener.reset_mock()
            opener.open.side_effect = [redirect(start, "https://www.ovhcloud.com/one"),
                                       redirect("https://www.ovhcloud.com/one", "https://ovhcloud.com/two"),
                                       redirect("https://ovhcloud.com/two", "https://www.ovhcloud.com/three"),
                                       redirect("https://www.ovhcloud.com/three", "https://ovhcloud.com/four")]
            self.assertIn(f"more than {agents.GATEWAY_DOC_MAX_REDIRECTS}", agents.gateway_docs(start))
            self.assertEqual(opener.open.call_count, 4)
            self.assertEqual(resolve.call_count, 4)

    def test_gateway_reader_rechecks_ip_address_after_redirect(self):
        headers = Message()
        headers["Location"] = "https://www.ovhcloud.com/terms"
        redirect = agents.urllib.error.HTTPError(
            "https://help.ovhcloud.com/start", 301, "Moved", headers, None)
        with patch.object(agents.socket, "getaddrinfo", side_effect=[
                [(2, 1, 6, "", ("8.8.8.8", 443))],
                [(2, 1, 6, "", ("10.0.0.8", 443))]]) as resolve, \
                patch.object(agents, "OPENER") as opener:
            opener.open.side_effect = redirect
            result = agents.gateway_docs("https://help.ovhcloud.com/start")
            self.assertIn("non-public address", result)
            self.assertEqual(resolve.call_count, 2)
            opener.open.assert_called_once()

    def test_rate_limit_extraction_accepts_documented_unit_forms(self):
        kilo = next(p for p in catalogue_candidates(agents.ROOT) if p["name"] == "Kilo Code")
        ovh = {"name": "OVHcloud AI Endpoints"}
        free_excerpt = "the gateway allows unauthenticated access for free models only."
        rate_excerpt = "Free models share an IP-based request allowance."
        self.assertTrue(agents._fact_evidence_match(kilo, "freeTier", free_excerpt, free_excerpt)[0])
        self.assertFalse(agents._fact_evidence_match(kilo, "rateLimit", free_excerpt, free_excerpt)[0])
        self.assertTrue(agents._fact_evidence_match(kilo, "rateLimit", rate_excerpt, rate_excerpt)[0])
        self.assertFalse(agents._fact_evidence_match(
            kilo, "rateLimit", "200 requests per hour per IP", "200 requests per hour per IP")[0])
        for rate in ("2 RPM per IP per model", "2 requests per minute, per IP and per model",
                     "2 req/min by IP on each model"):
            self.assertTrue(agents._rate_limit_evidence_match(ovh["name"], rate))

    def test_keyed_provider_model_discovery_filters_paid_models_and_uses_env_key(self):
        class Response(io.BytesIO):
            status = 200
            def __init__(self, value):
                super().__init__(json.dumps(value).encode())
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        router = next(p for p in catalogue_candidates(agents.ROOT) if p["name"] == "OpenRouter")
        groq = next(p for p in catalogue_candidates(agents.ROOT) if p["name"] == "Groq")
        router_body = {"data": [
            {"id": "vendor/paid", "pricing": {"prompt": "0.01", "completion": "0.02"}},
            {"id": "vendor/free:free", "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "vendor/paid-but-zero-string", "pricing": {"prompt": "0.01", "completion": "0"}},
        ]}
        groq_body = {"data": [{"id": "retired/model"}, {"id": "openai/gpt-oss-120b"}]}
        with patch.object(agents.socket, "getaddrinfo",
                          return_value=[(2, 1, 6, "", ("8.8.8.8", 443))]), \
                patch.object(agents, "OPENER") as opener, \
                patch.dict("os.environ", {"OPENROUTER_API_KEY": "mock-router-secret",
                                            "GROQ_API_KEY": "mock-groq-secret"}):
            opener.open.return_value = Response(router_body)
            models, detail = agents._discover_openai_free_models(router)
            self.assertEqual(models, [{"id": "vendor/free:free", "free": True, "listed": True}])
            self.assertIn("1 current free-tier", detail)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer mock-router-secret")
            opener.reset_mock()
            opener.open.return_value = Response(groq_body)
            models, _ = agents._discover_openai_free_models(groq)
            self.assertEqual(models, [{"id": "openai/gpt-oss-120b", "free": True, "listed": True}])
            self.assertEqual(opener.open.call_args.args[0].get_header("Authorization"),
                             "Bearer mock-groq-secret")

    def test_approval_is_required(self):
        with patch.dict("os.environ", {"LLM_APPROVED_FOR_USE": "no"}):
            with self.assertRaises(RuntimeError):
                agents.config()

    def test_init_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(
                    agents, "DB", Path(tmp) / "db.sqlite3"):
                con = agents.db()
                self.assertEqual(len(agents.init(con)), 7)
                self.assertEqual(agents.init(con), [])
                self.assertEqual(len(agents.task_rows(con)), 7)
                researcher = next(row for row in agents.task_rows(con) if row["role"] == "researcher")
                self.assertIn("Germany", researcher["instruction"])
                self.assertIn("Gewerbe", researcher["instruction"])
                con.close()

    def test_only_allowed_json_actions(self):
        self.assertEqual(agents.action_json('{"action":"finish","result":"ok"}')["result"], "ok")
        with self.assertRaises(ValueError):
            agents.action_json('{"action":"shell","command":"rm -rf /"}')

    def test_gateway_fails_over_and_records_daily_usage(self):
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        response = json.dumps({"choices": [{"message": {"content": "ok"}}],
                               "usage": {"total_tokens": 9}}).encode()
        providers = [
            {"name": "first", "base_url": "https://api.groq.com/openai/v1", "model": "m1",
             "api_key_env": "", "daily_request_limit": 3, "daily_token_limit": 1000},
            {"name": "second", "base_url": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1", "model": "m2",
             "api_key_env": "", "daily_request_limit": 3, "daily_token_limit": 1000},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "config", return_value=providers), \
                    patch.object(agents, "OPENER") as opener:
                from urllib.error import HTTPError
                opener.open.side_effect = [HTTPError("https://api.groq.com", 429, "limited", {}, None), Response(response)]
                self.assertEqual(agents.complete([{"role": "user", "content": "hello"}]), "ok")
                self.assertEqual(opener.open.call_count, 2)
                conn = agents.db()
                rows = conn.execute("SELECT provider,requests,tokens,failures FROM provider_usage ORDER BY provider").fetchall()
                self.assertEqual([tuple(r) for r in rows], [("first", 1, 733, 1), ("second", 1, 9, 0)])
                conn.close()

    def test_kilo_allowance_signals_exhaust_provider_until_next_utc_day(self):
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        response = json.dumps({"choices": [{"message": {"content": "ok"}}],
                               "usage": {"total_tokens": 9}}).encode()
        kilo = {"name": "Kilo Code", "base_url": "https://ai-gateway.kilo.ai/api/v1",
                "model": "kilo-auto/free", "api_key_env": "", "daily_request_limit": 100,
                "daily_token_limit": 20000}
        backup = {"name": "backup", "base_url": "https://free.example/v1", "model": "m2",
                  "api_key_env": "", "daily_request_limit": 3, "daily_token_limit": 1000}
        from urllib.error import HTTPError
        from email.message import Message
        headers = Message()
        headers["x-should-retry"] = "false"
        limited = HTTPError("https://ai-gateway.kilo.ai/api/v1/chat/completions", 429,
                            "limited", headers, io.BytesIO(
                                b'{"error":{"code":"PROMOTION_MODEL_LIMIT_REACHED"}}'))
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "config", return_value=[kilo, backup]), \
                    patch.object(agents, "OPENER") as opener:
                opener.open.side_effect = [limited, Response(response)]
                self.assertEqual(agents.complete([{"role": "user", "content": "hello"}]), "ok")
                self.assertEqual(opener.open.call_count, 2)
                day = datetime.now(timezone.utc).date().isoformat()
                conn = agents.db()
                row = conn.execute("SELECT exhausted FROM provider_usage WHERE provider='Kilo Code' AND day=?",
                                   (day,)).fetchone()
                self.assertEqual(row[0], 1)
                conn.close()

                with patch.object(agents, "config", return_value=[kilo]):
                    with self.assertRaisesRegex(RuntimeError, "no eligible free provider"):
                        agents.complete([{"role": "user", "content": "do not retry"}])
                self.assertEqual(opener.open.call_count, 2)

    def test_kilo_no_retry_and_promotion_limit_signals_are_recognized(self):
        from urllib.error import HTTPError
        from email.message import Message
        kilo = {"name": "Kilo Code"}
        no_retry_headers = Message()
        no_retry_headers["x-should-retry"] = "false"
        no_retry = HTTPError("https://ai-gateway.kilo.ai/", 503, "rejected",
                             no_retry_headers, io.BytesIO(b"{}"))
        exhausted, reason = agents._provider_exhaustion_signal(kilo, error=no_retry)
        self.assertTrue(exhausted)
        self.assertIn("x-should-retry: false", reason)
        exhausted, reason = agents._provider_exhaustion_signal(
            kilo, payload={"error": {"code": "PROMOTION_MODEL_LIMIT_REACHED"}}, status=200)
        self.assertTrue(exhausted)
        self.assertEqual(reason, "PROMOTION_MODEL_LIMIT_REACHED")
        self.assertFalse(agents._provider_exhaustion_signal(
            kilo, headers=no_retry_headers, status=200)[0])

    def test_worker_command_poller_can_be_stopped(self):
        with patch.object(agents, "gateway_runtime_available", return_value=False), \
                patch.object(agents.time, "sleep", side_effect=KeyboardInterrupt), \
                patch.object(agents, "STATE", Path(tempfile.mkdtemp())), patch.object(agents, "DB", Path(tempfile.mkdtemp()) / "db.sqlite3"):
            agents.run_worker(1)

    def test_worker_waits_without_provider_and_leaves_employee_tasks_queued(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_runtime_available", return_value=False), \
                    patch.object(agents.time, "sleep", side_effect=KeyboardInterrupt):
                conn = agents.db()
                agents.init(conn)
                conn.close()
                agents.run_worker(1)
                conn = agents.db()
                rows = agents.task_rows(conn)
                conn.close()
                self.assertTrue(all(row["state"] == "queued" for row in rows))
                self.assertTrue(all(agents.employee_status(role, rows, False) == "waiting for provider"
                                    for role in agents.ROLES))
                first_role = next(iter(agents.ROLES))
                running = [{"role": first_role, "state": "running"}]
                self.assertEqual(agents.employee_status(first_role, running, False),
                                 "waiting for provider")

    def test_provider_cooldown_reason_and_remaining_time_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"):
                conn = agents.db()
                day = datetime.now(timezone.utc).date().isoformat()
                until = agents.time.time() + 85
                reason = "HTTP 429 indicates the shared provider allowance is exhausted"
                conn.execute("INSERT INTO provider_usage(provider,day,failures,cooldown_until,cooldown_reason) "
                             "VALUES(?,?,?,?,?)", ("Kilo Code", day, 1, until, reason))
                conn.commit()
                status = agents._provider_availability(conn, {
                    "name": "Kilo Code", "daily_request_limit": 100, "daily_token_limit": 20000,
                    "api_key_env": ""}, day)
                self.assertEqual(status["health"], "cooldown")
                self.assertEqual(status["cooldown_reason"], reason)
                self.assertGreaterEqual(status["remaining_seconds"], 84)
                self.assertLessEqual(status["remaining_seconds"], 86)
                conn.close()

    def test_existing_usage_database_migrates_cooldown_reason_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            database = state / "db.sqlite3"
            state.mkdir(parents=True, exist_ok=True)
            legacy = agents.sqlite3.connect(database)
            legacy.execute("CREATE TABLE provider_usage(provider TEXT NOT NULL,day TEXT NOT NULL,"
                           "requests INTEGER NOT NULL DEFAULT 0,tokens INTEGER NOT NULL DEFAULT 0,"
                           "failures INTEGER NOT NULL DEFAULT 0,cooldown_until REAL NOT NULL DEFAULT 0,"
                           "next_allowed_at REAL NOT NULL DEFAULT 0,exhausted INTEGER NOT NULL DEFAULT 0,"
                           "PRIMARY KEY(provider,day))")
            legacy.commit()
            legacy.close()
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", database):
                conn = agents.db()
                columns = {row[1] for row in conn.execute("PRAGMA table_info(provider_usage)")}
                self.assertIn("cooldown_reason", columns)
                conn.close()

    def test_worker_readiness_recovers_when_cooldown_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            provider = {"name": "Kilo Code", "model": "kilo-auto/free", "api_key_env": "",
                        "daily_request_limit": 100, "daily_token_limit": 20000}
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_providers", return_value=[provider]), \
                    patch.dict("os.environ", {"LLM_APPROVED_FOR_USE": "yes"}):
                conn = agents.db()
                day = datetime.now(timezone.utc).date().isoformat()
                conn.execute("INSERT INTO provider_usage(provider,day,cooldown_until,cooldown_reason) "
                             "VALUES(?,?,?,?)", ("Kilo Code", day, 1000, "temporary upstream outage"))
                conn.commit()
                conn.close()
                with patch.object(agents.time, "time", return_value=950):
                    self.assertFalse(agents.gateway_runtime_available())
                with patch.object(agents.time, "time", return_value=1001):
                    self.assertTrue(agents.gateway_runtime_available())

    def test_gateway_cooldown_preserves_task_and_does_not_send_another_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            provider = {"name": "Kilo Code", "model": "kilo-auto/free",
                        "base_url": "https://ai-gateway.kilo.ai/api/v1", "api_key_env": "",
                        "daily_request_limit": 100, "daily_token_limit": 20000}
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "config", return_value=[provider]), patch.object(agents, "OPENER") as opener:
                conn = agents.db()
                day = datetime.now(timezone.utc).date().isoformat()
                conn.execute("INSERT INTO provider_usage(provider,day,cooldown_until,cooldown_reason) "
                             "VALUES(?,?,?,?)", ("Kilo Code", day, agents.time.time() + 60,
                                                  "HTTP 429 indicates the shared provider allowance is exhausted"))
                conn.commit()
                with self.assertRaises(agents.ProviderUnavailable) as unavailable:
                    agents.complete([{"role": "user", "content": "small test"}])
                self.assertIn("shared provider allowance is exhausted", str(unavailable.exception))
                self.assertGreater(unavailable.exception.retry_at, agents.time.time())
                opener.open.assert_not_called()
                conn.close()

    def test_no_retry_response_sets_reasoned_cooldown_without_claiming_quota_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            provider = {"name": "Kilo Code", "model": "kilo-auto/free",
                        "base_url": "https://ai-gateway.kilo.ai/api/v1", "api_key_env": "",
                        "daily_request_limit": 100, "daily_token_limit": 20000}
            headers = Message()
            headers["x-should-retry"] = "false"
            response_error = agents.urllib.error.HTTPError(
                "https://ai-gateway.kilo.ai/api/v1/chat/completions", 503, "service unavailable",
                headers, io.BytesIO(b'{"error":"temporary upstream failure"}'))
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "config", return_value=[provider]), \
                    patch.object(agents, "OPENER") as opener:
                opener.open.side_effect = response_error
                conn = agents.db()
                with self.assertRaises(agents.ProviderUnavailable):
                    agents.complete([{"role": "user", "content": "small test"}])
                row = conn.execute("SELECT exhausted,cooldown_until,cooldown_reason FROM provider_usage "
                                   "WHERE provider='Kilo Code'").fetchone()
                self.assertEqual(row["exhausted"], 0)
                self.assertIn("x-should-retry: false", row["cooldown_reason"])
                self.assertIn("temporary upstream failure", row["cooldown_reason"])
                self.assertGreater(row["cooldown_until"], agents.time.time() + 290)
                opener.open.assert_called_once()
                conn.close()

    def test_temporary_gateway_unavailability_requeues_running_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_runtime_available", return_value=True), \
                    patch.object(agents, "perform", side_effect=agents.ProviderUnavailable(
                        "Kilo Code: HTTP 429; retry in 42s", agents.time.time() + 42)):
                conn = agents.db()
                task_id = agents.enqueue(conn, "researcher", "a test task")
                result = agents.run_one(conn)
                row = conn.execute("SELECT state,result FROM tasks WHERE id=?", (task_id,)).fetchone()
                self.assertEqual(result, (task_id, "queued"))
                self.assertEqual(row["state"], "queued")
                self.assertIn("HTTP 429; retry in 42s", row["result"])
                conn.close()

    def test_retry_only_requeues_failed_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"):
                conn = agents.db()
                failed_id = agents.enqueue(conn, "researcher", "failed test")
                queued_id = agents.enqueue(conn, "developer", "queued test")
                conn.execute("UPDATE tasks SET state='failed',result='retry me' WHERE id=?", (failed_id,))
                conn.commit()
                self.assertTrue(agents.retry_task(conn, failed_id))
                self.assertFalse(agents.retry_task(conn, failed_id))
                self.assertFalse(agents.retry_task(conn, queued_id))
                row = conn.execute("SELECT state,result FROM tasks WHERE id=?", (failed_id,)).fetchone()
                self.assertEqual(row["state"], "queued")
                self.assertIsNone(row["result"])
                conn.close()

    def test_dashboard_starts_without_inference_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "config", side_effect=AssertionError("dashboard must not configure inference")), \
                    patch.object(agents, "ThreadingHTTPServer") as server:
                agents.dashboard(object(), "127.0.0.1", 8765)
                server.assert_called_once()
                server.return_value.serve_forever.assert_called_once()

    def test_owner_approval_is_pending_then_resolved_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"):
                conn = agents.db()
                approval_id = agents.request_approval(conn, 1, "publish", "Publish a reviewed report")
                row = conn.execute("SELECT status FROM approvals WHERE id=?", (approval_id,)).fetchone()
                self.assertEqual(row[0], "pending")
                self.assertTrue(agents.resolve_approval(conn, approval_id, False, "owner-test"))
                self.assertFalse(agents.resolve_approval(conn, approval_id, True, "owner-test"))
                self.assertEqual(conn.execute("SELECT status FROM approvals WHERE id=?", (approval_id,)).fetchone()[0], "rejected")
                conn.close()

    def test_existing_queue_gets_initial_research_mission_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"):
                conn = agents.db()
                for role in agents.ROLES:
                    agents.enqueue(conn, role, "existing task")
                self.assertEqual(len(agents.init(conn)), 1)
                self.assertEqual(agents.init(conn), [])
                researcher = [row for row in agents.task_rows(conn) if row["role"] == "researcher"]
                self.assertEqual(len(researcher), 2)
                self.assertIn("Gewerbe", researcher[-1]["instruction"])
                conn.close()

    def test_gateway_hard_stops_at_daily_request_cap(self):
        provider = {"name": "first", "base_url": "https://api.groq.com/openai/v1", "model": "m1",
                    "api_key_env": "", "daily_request_limit": 1, "daily_token_limit": 1000}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "config", return_value=[provider]), \
                    patch.object(agents, "OPENER") as opener:
                conn = agents.db()
                day = agents.datetime.now(agents.timezone.utc).date().isoformat()
                conn.execute("INSERT INTO provider_usage(provider,day,requests,tokens) VALUES(?,?,1,0)", ("first", day))
                conn.commit(); conn.close()
                with self.assertRaisesRegex(RuntimeError, "no eligible free provider"):
                    agents.complete([{"role": "user", "content": "do not call"}])
                opener.open.assert_not_called()

    def test_gateway_rate_slot_is_durable_across_callers(self):
        provider = {"name": "OVHcloud AI Endpoints"}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"):
                conn = agents.db()
                day = datetime.now(timezone.utc).date().isoformat()
                agents._record_provider(conn, provider["name"], day, request=True)
                with patch.object(agents.time, "time", side_effect=[100, 100, 102, 102]), \
                        patch.object(agents.time, "sleep") as sleep:
                    agents._wait_for_provider_slot(conn, provider, day)
                    agents._wait_for_provider_slot(conn, provider, day)
                sleep.assert_called_once_with(33)
                row = conn.execute("SELECT next_allowed_at FROM provider_usage WHERE provider=? AND day=?",
                                   (provider["name"], day)).fetchone()
                self.assertEqual(row[0], 170)
                conn.close()

    def test_catalogue_discovers_keyless_first_and_verified_keyed_candidates(self):
        candidates = catalogue_candidates(agents.ROOT)
        self.assertEqual([x["name"] for x in candidates],
                         ["Kilo Code", "OVHcloud AI Endpoints", "Groq", "OpenRouter"])
        self.assertTrue(all(x["free"] and not x["terms_verified"]
                            and not x["availability_verified"] for x in candidates))
        self.assertEqual([x["name"] for x in candidates if x["keyless"]],
                         ["Kilo Code", "OVHcloud AI Endpoints"])
        self.assertTrue(all(x["free_source_url"].startswith("https://")
                            and x["rate_limit_source_url"].startswith("https://") for x in candidates))
        self.assertTrue(all(all(isinstance(source.get("quote"), str) and source["quote"]
                                for source in item["evidence_sources"])
                            for item in candidates))
        kilo = next(x for x in candidates if x["name"] == "Kilo Code")
        self.assertEqual(kilo["base_url"], "https://ai-gateway.kilo.ai/api/v1")
        self.assertEqual(kilo["model_list_url"], "https://ai-gateway.kilo.ai/api/v1/models")
        self.assertEqual(kilo["provider_quota"],
                         {"kind": "dynamic-shared-ip", "published_numeric_limit": None})
        self.assertEqual(kilo["source_date"], "2026-12-21")
        ovh = next(x for x in candidates if x["name"] == "OVHcloud AI Endpoints")
        self.assertEqual(ovh["source_date"], "2026-11-15")
        self.assertEqual(next(x for x in candidates if x["name"] == "OpenRouter")["api_key_env"],
                         "OPENROUTER_API_KEY")
        self.assertEqual(next(x for x in candidates if x["name"] == "Groq")["api_key_env"], "GROQ_API_KEY")
        self.assertTrue(agents.is_explicitly_free_kilo_model({"id": "openrouter/free"}))
        self.assertFalse(agents.is_explicitly_free_kilo_model({"id": "paid/model"}))
        self.assertFalse(agents.is_explicitly_free_kilo_model(
            {"id": "listed:model:free", "pricing": {"prompt": "0.01"}}))

    def test_gateway_discovery_and_generated_config_require_owner_eligibility(self):
        # These are the Kilo excerpts currently recorded from the official
        # authentication and free-model rate-limit pages in sources.json.
        kilo_free_excerpt = "the gateway allows unauthenticated access for free models only."
        kilo_rate_excerpt = "Free models share an IP-based request allowance."
        ovh = "Free anonymous tier (no API key, no signup): 2 requests per minute, per IP and per model."
        openrouter = next(x for x in catalogue_candidates(agents.ROOT) if x["name"] == "OpenRouter")
        groq = next(x for x in catalogue_candidates(agents.ROOT) if x["name"] == "Groq")
        def fake_docs(url, **kwargs):
            if url.endswith("/models"):
                rows = [
                    {"id": "paid-model", "pricing": {"prompt": "0.01", "completion": "0.02"}},
                    {"id": "vendor/available:free", "pricing": {"prompt": "0", "completion": "0"}},
                    {"id": "kilo-auto/free"},
                ]
                return json.dumps({"url": url, "text": json.dumps({"data": rows})})
            if "/authentication" in url:
                value = kilo_free_excerpt
            elif "usage-and-billing" in url:
                value = kilo_rate_excerpt
            elif "openrouter.ai" in url:
                value = ("If you're using a free model variant (with an ID ending in `:free`), "
                         "the following limits apply. Less than 10 | 20 | 50; 20 requests per minute "
                         "and 50 requests per day.")
            elif "billing-faqs" in url:
                value = "to upgrade from the free tier to the developer tier, you'll need to provide a valid payment method"
            elif "console.groq.com" in url:
                value = "openai/gpt-oss-120b 10 100 8K 200K"
            else:
                value = ovh
            return json.dumps({"url": url, "text": value})
        def fake_models(candidate):
            if candidate["name"] == "OpenRouter":
                return ([{"id": "google/gemma-4-26b-a4b-it:free", "free": True, "listed": True},
                         {"id": "nvidia/nemotron-3.5-lightning:free", "free": True, "listed": True}],
                        "mocked current free OpenRouter model list")
            return ([{"id": "openai/gpt-oss-120b", "free": True, "listed": True}],
                    "mocked current Groq free-tier model list")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "gateway_docs", side_effect=fake_docs), \
                    patch.object(agents, "_discover_openai_free_models", side_effect=fake_models), \
                    patch.object(agents, "_probe_keyless_provider", return_value=(True, "mock completion")), \
                    patch.dict("os.environ", {"LLM_APPROVED_FOR_USE": "yes",
                                                "OPENROUTER_API_KEY": "mock-openrouter-token",
                                                "GROQ_API_KEY": "mock-groq-token"}):
                report = agents.discover_gateway(probe=True)
                self.assertEqual(len(report["candidates"]), 4)
                self.assertTrue(all(x["terms_verified"] and x["availability_verified"]
                                    for x in report["candidates"]))
                kilo_report = next(x for x in report["candidates"] if x["name"] == "Kilo Code")
                self.assertEqual(kilo_report["evidence"]["free_access"]["quote"], kilo_free_excerpt)
                self.assertEqual(kilo_report["evidence"]["rate_limit"]["quote"], kilo_rate_excerpt)
                self.assertNotEqual(kilo_report["evidence"]["free_access"]["source_url"],
                                    kilo_report["evidence"]["rate_limit"]["source_url"])
                self.assertEqual(kilo_report["evidence"]["owner_eligibility"]["status"],
                                 "owner-review-required")
                for evidence_key in ("free_access", "rate_limit"):
                    evidence = kilo_report["evidence"][evidence_key]
                    self.assertRegex(evidence["document_sha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(kilo_report["model"], "kilo-auto/free")
                self.assertEqual([x["id"] for x in kilo_report["available_free_models"]],
                                 ["kilo-auto/free", "vendor/available:free"])
                self.assertEqual(kilo_report["provider_quota"],
                                 {"kind": "dynamic-shared-ip", "published_numeric_limit": None})
                self.assertEqual(kilo_report["local_cap"],
                                 {"requests_per_utc_day": 100, "tokens_per_utc_day": 20000})
                self.assertTrue(all(x["commercial_use"] == "owner-review-required" for x in report["candidates"]))
                with self.assertRaisesRegex(RuntimeError, "pass --confirm-eligibility"):
                    agents.approve_discovered_keyless_gateway(False)
                names = agents.approve_discovered_keyless_gateway(True)
                self.assertEqual(names, ["Kilo Code", "OVHcloud AI Endpoints", "Groq", "OpenRouter"])
                owner_evidence = json.loads((Path(tmp) / "gateway-owner-eligibility.json").read_text())
                self.assertEqual(len(owner_evidence), 4)
                self.assertTrue(all(x["owner_confirmed"] and x["decision"] == "approved"
                                    and set(x["reviewed_scopes"]) == {
                                        "commercial_terms", "age_region", "data_handling"}
                                    for x in owner_evidence))
                configured = json.loads((Path(tmp) / "gateway-providers.json").read_text())
                self.assertTrue(all(p["commercial_use_approved"] and p["age_eligibility_confirmed"]
                                    for p in configured))
                self.assertEqual({p["name"]: p["api_key_env"] for p in configured},
                                 {"Kilo Code": "", "OVHcloud AI Endpoints": "",
                                  "Groq": "GROQ_API_KEY", "OpenRouter": "OPENROUTER_API_KEY"})
                self.assertEqual([p["name"] for p in agents.config()], names)
                configured[0]["model"] = "some-paid-model"
                (Path(tmp) / "gateway-providers.json").write_text(json.dumps(configured))
                with self.assertRaisesRegex(RuntimeError, "currently listed free model"):
                    agents.gateway_providers()

    def test_gateway_discovery_tries_alternative_official_sources(self):
        candidate = next(p for p in catalogue_candidates(agents.ROOT) if p["name"] == "Kilo Code")
        first = "https://kilo.ai/docs/gateway/large-page"
        second = "https://www.kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits"
        third = "https://kilo.ai/docs/gateway/another-auth-page"
        free_excerpt = "the gateway allows unauthenticated access for free models only."
        rate_excerpt = "Free models share an IP-based request allowance."
        candidate["evidence_sources"] = [{"url": first, "fact": "freeTier", "quote": free_excerpt},
                                         {"url": second, "fact": "rateLimit", "quote": rate_excerpt},
                                         {"url": third, "fact": "freeTier", "quote": free_excerpt}]
        def fake_gateway_docs(url, **kwargs):
            if url == first:
                return "document too large for safe 2 MiB gateway reader"
            if url.endswith("/models"):
                return json.dumps({"url": url, "text": json.dumps({"data": [{"id": "kilo-auto/free"}]})})
            value = rate_excerpt if "usage-and-billing" in url else free_excerpt
            return json.dumps({"url": url, "text": value})
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), \
                    patch.object(agents, "catalogue_candidates", return_value=[candidate]), \
                    patch.object(agents, "gateway_docs", side_effect=fake_gateway_docs):
                report = agents.discover_gateway()
                item = report["candidates"][0]
                self.assertTrue(item["terms_verified"])
                self.assertEqual(item["terms_verification_method"], "automated-official-document")
                self.assertEqual(item["terms_sources_used"], [second, third])
                self.assertEqual(item["documentation_checks"][0]["status"],
                                 "document too large for safe 2 MiB gateway reader")

    def test_gateway_manual_evidence_can_recover_failed_fetch_without_auto_approval(self):
        free_quote = "the gateway allows unauthenticated access for free models only."
        rate_quote = "Free models share an IP-based request allowance."
        rate_url = "https://kilo.ai/docs/gateway/usage-and-billing#free-model-rate-limits"
        def fake_gateway_docs(url, **kwargs):
            if url.endswith("/models"):
                return json.dumps({"url": url, "text": json.dumps({"data": [{"id": "kilo-auto/free"}]})})
            return "document unavailable or blocked"
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), \
                    patch.object(agents, "gateway_docs", side_effect=fake_gateway_docs), \
                    patch.object(agents, "_probe_keyless_provider", return_value=(True, "mock completion")) as probe, \
                    patch.dict("os.environ", {"LLM_APPROVED_FOR_USE": "yes"}):
                with self.assertRaisesRegex(RuntimeError, "pass --confirm-official-source"):
                    agents.record_manual_gateway_evidence(
                        "Kilo Code", "https://kilo.ai/docs/gateway/authentication", free_quote, False,
                        fact="freeTier")
                with self.assertRaisesRegex(RuntimeError, "allowlisted official host"):
                    agents.record_manual_gateway_evidence(
                        "Kilo Code", "https://fake-kilo.example/terms", free_quote, True,
                        fact="freeTier")
                free = agents.record_manual_gateway_evidence(
                    "Kilo Code", "https://kilo.ai/docs/gateway/authentication", free_quote, True,
                    fact="freeTier")
                rate = agents.record_manual_gateway_evidence(
                    "Kilo Code", rate_url, rate_quote, True, fact="rateLimit")
                self.assertEqual(free["verification_method"], "manual-owner-review")
                self.assertEqual(rate["fact"], "rateLimit")
                report = agents.discover_gateway(probe=True)
                kilo = next(p for p in report["candidates"] if p["name"] == "Kilo Code")
                self.assertTrue(kilo["terms_verified"] and kilo["availability_verified"])
                self.assertEqual(kilo["terms_verification_method"], "manual-owner-review")
                self.assertEqual(kilo["evidence"]["free_access"]["fact"], "freeTier")
                self.assertEqual(kilo["evidence"]["rate_limit"]["fact"], "rateLimit")
                self.assertIn(rate_url, kilo["terms_sources_used"])
                self.assertEqual(probe.call_count, 1)
                with self.assertRaisesRegex(RuntimeError, "pass --confirm-eligibility"):
                    agents.approve_discovered_keyless_gateway(False)
                self.assertEqual(agents.approve_discovered_keyless_gateway(True), ["Kilo Code"])
                self.assertEqual([p["name"] for p in agents.gateway_providers()], ["Kilo Code"])

    def test_gateway_approval_rejects_stale_live_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            report = {"checked_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
                      "probe_requested": True, "candidates": []}
            (state / "gateway-discovery.json").write_text(json.dumps(report))
            with patch.object(agents, "STATE", state):
                with self.assertRaisesRegex(RuntimeError, "last 24 hours"):
                    agents.approve_discovered_keyless_gateway(True)

    def test_gateway_does_not_probe_when_official_source_is_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), \
                    patch.object(agents, "gateway_docs", return_value="document unavailable or blocked") as docs, \
                    patch.object(agents, "_probe_keyless_provider") as probe:
                report = agents.discover_gateway(probe=True)
                self.assertEqual(docs.call_count, 6)
                probe.assert_not_called()
                self.assertTrue(all(p["status"] == "official-source-unavailable"
                                    and p["terms_verified"] is False
                                    and p["availability_verified"] is False for p in report["candidates"]))
                with self.assertRaisesRegex(RuntimeError, "no candidate passed"):
                    agents.approve_discovered_keyless_gateway(True)

    def test_keyless_probe_sends_no_auth_header_and_counts_usage(self):
        class Response(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        reply = json.dumps({"model": "nvidia/nemotron-3.5-super-vl:free",
                            "choices": [{"message": {"role": "assistant", "content": "OK",
                                                        "reasoning": None, "reasoning_details": []},
                                         "finish_reason": "stop"}],
                            "usage": {"total_tokens": 63, "cost": 0}}).encode()
        provider = {"name": "Kilo Code", "base_url": "https://ai-gateway.kilo.ai/api/v1",
                    "model": "kilo-auto/free", "keyless": True, "free": True,
                    "daily_request_limit": 100, "daily_token_limit": 20000}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "OPENER") as opener:
                opener.open.return_value = Response(reply)
                details = {}
                self.assertEqual(agents._probe_keyless_provider(provider, diagnostics=details),
                                 (True, "non-empty unauthenticated chat completion verified"))
                request = opener.open.call_args.args[0]
                self.assertIsNone(request.get_header("Authorization"))
                self.assertEqual(request.full_url,
                                 "https://ai-gateway.kilo.ai/api/v1/chat/completions")
                payload = json.loads(request.data)
                self.assertEqual(payload["model"], "kilo-auto/free")
                self.assertEqual(payload["max_tokens"], 128)
                self.assertNotIn("max_completion_tokens", payload)
                self.assertNotIn("temperature", payload)
                self.assertEqual(set(payload), {"model", "messages", "max_tokens"})
                self.assertEqual(details["returned_model"], "nvidia/nemotron-3.5-super-vl:free")
                self.assertEqual(details["http_status"], 200)
                conn = agents.db()
                usage = conn.execute("SELECT requests,tokens,failures FROM provider_usage").fetchone()
                self.assertEqual(tuple(usage), (1, 63, 0))
                conn.close()

    def test_employee_inference_accepts_router_selected_reasoning_response(self):
        class Response(io.BytesIO):
            status = 200
            headers = Message()
            def __enter__(self): return self
            def __exit__(self, *args): self.close()
        reply = json.dumps({"model": "nvidia/nemotron-3.5-super-vl:free",
                            "choices": [{"message": {"role": "assistant", "content": "OK",
                                                        "reasoning": None, "reasoning_details": []},
                                         "finish_reason": "stop"}],
                            "usage": {"total_tokens": 63, "cost": 0}}).encode()
        provider = {"name": "Kilo Code", "base_url": "https://ai-gateway.kilo.ai/api/v1",
                    "model": "kilo-auto/free", "api_key_env": "", "daily_request_limit": 100,
                    "daily_token_limit": 20000}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agents, "STATE", Path(tmp)), \
                    patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "config", return_value=[provider]), \
                    patch.object(agents, "OPENER") as opener:
                opener.open.return_value = Response(reply)
                self.assertEqual(agents.complete([{"role": "user", "content": "Reply with OK"}]), "OK")
                request = opener.open.call_args.args[0]
                payload = json.loads(request.data)
                self.assertEqual(payload["model"], "kilo-auto/free")
                self.assertIn("max_tokens", payload)
                self.assertNotIn("temperature", payload)

    def test_keyless_probe_exposes_sanitized_http_diagnostics(self):
        from urllib.error import HTTPError
        provider = {"name": "Kilo Code", "base_url": "https://ai-gateway.kilo.ai/api/v1",
                    "model": "bad/model:free", "daily_request_limit": 100,
                    "daily_token_limit": 20000}
        headers = Message()
        headers["Content-Type"] = "application/json"
        raw = (b'{"error":{"code":"model_not_found","message":"Model not found; '
               b'Authorization: Bearer live-secret-123456789"}}')
        error = HTTPError("https://ai-gateway.kilo.ai/api/v1/chat/completions", 404,
                          "Not Found", headers, io.BytesIO(raw))
        with tempfile.TemporaryDirectory() as tmp:
            details = {}
            with patch.object(agents, "STATE", Path(tmp)), \
                    patch.object(agents, "DB", Path(tmp) / "db.sqlite3"), \
                    patch.object(agents, "OPENER") as opener:
                opener.open.side_effect = error
                ok, reason = agents._probe_keyless_provider(provider, diagnostics=details)
                self.assertFalse(ok)
                self.assertIn("HTTP 404", reason)
                self.assertEqual(details["http_status"], 404)
                self.assertEqual(details["exception_type"], "HTTPError")
                self.assertEqual(details["exception_message"], "Not Found")
                self.assertIn("model_not_found", details["response_excerpt"])
                self.assertIn("[REDACTED]", details["response_excerpt"])
                self.assertNotIn("live-secret-123456789", json.dumps(details))
                self.assertTrue(details["model_specific_failure"])
                self.assertFalse(details["provider_exhausted"])

    def test_diagnostic_selects_model_and_falls_back_after_model_specific_failure(self):
        models = ["kilo-auto/free", "nvidia/nemotron-3-ultra-550b-a55b:free",
                  "nvidia/nemotron-3.5-lightning:free", "prime-intellect/intellect-4:free"]
        def fake_docs(url, **kwargs):
            body = {"data": [{"id": model} for model in models]}
            return json.dumps({"url": url, "text": json.dumps(body)})
        calls = []
        def fake_probe(candidate, *, diagnostics=None):
            calls.append(candidate["model"])
            if candidate["model"] == models[0]:
                diagnostics.update({"http_status": 404, "model_specific_failure": True,
                                    "provider_exhausted": False,
                                    "response_excerpt": '{"error":{"code":"model_not_found"}}'})
                return False, "inference returned HTTP 404: model not found"
            diagnostics.update({"http_status": 200, "model_specific_failure": False,
                                "provider_exhausted": False, "response_excerpt": '{"choices":[...]}'})
            return True, "non-empty unauthenticated chat completion verified"
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), \
                    patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_docs", side_effect=fake_docs), \
                    patch.object(agents, "_probe_keyless_provider", side_effect=fake_probe):
                result = agents.diagnose_kilo_inference(
                    model_id=models[0], confirm_live_inference=True)
                self.assertTrue(result["inference_verified"])
                self.assertEqual(result["selected_model"], models[0])
                self.assertIn(calls[1], models[1:])
                self.assertEqual(result["model"], calls[1])
                self.assertEqual(calls, [models[0], calls[1]])
                self.assertEqual([x["model"] for x in result["model_attempts"]], calls)
                self.assertTrue(result["model_attempts"][0]["model_specific_failure"])
                self.assertFalse(result["production_enabled"])
                self.assertFalse((state / "gateway-providers.json").exists())

    def test_gateway_diagnostic_cli_accepts_model_id_alias(self):
        model = "prime-intellect/intellect-4:free"
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), \
                    patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents.sys, "argv", ["workforce", "gateway", "diagnose",
                                                       "--model-id", model,
                                                       "--confirm-live-inference"]), \
                    patch.object(agents, "diagnose_kilo_inference", return_value={
                        "inference_verified": True, "model": model}) as diagnose, \
                    patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(agents.main(), 0)
                diagnose.assert_called_once_with(model_id=model, confirm_live_inference=True)

    def test_diagnostic_does_not_try_another_model_after_provider_429(self):
        models = ["kilo-auto/free", "nvidia/nemotron-3.5-lightning:free"]
        def fake_docs(url, **kwargs):
            return json.dumps({"url": url, "text": json.dumps({"data": [{"id": x} for x in models]})})
        calls = []
        def limited_probe(candidate, *, diagnostics=None):
            calls.append(candidate["model"])
            diagnostics.update({"http_status": 429, "provider_exhausted": True,
                                "model_specific_failure": False,
                                "response_headers": {"x-should-retry": "false"},
                                "response_excerpt": '{"error":"PROMOTION_MODEL_LIMIT_REACHED"}'})
            return False, "HTTP 429; PROMOTION_MODEL_LIMIT_REACHED"
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), \
                    patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_docs", side_effect=fake_docs), \
                    patch.object(agents, "_probe_keyless_provider", side_effect=limited_probe):
                result = agents.diagnose_kilo_inference(confirm_live_inference=True)
                self.assertEqual(result["status"], "provider-allowance-exhausted")
                self.assertEqual(calls, [models[0]])
                self.assertEqual(len(result["model_attempts"]), 1)

    def test_diagnostic_obeys_no_retry_and_local_quota_before_model_fallback(self):
        models = ["kilo-auto/free", "nvidia/nemotron-3.5-lightning:free"]
        def fake_docs(url, **kwargs):
            return json.dumps({"url": url, "text": json.dumps({"data": [{"id": x} for x in models]})})
        for retry_status, expected_status in ((503, "provider-request-not-retryable"),):
            with self.subTest(status=retry_status), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                calls = []
                def no_retry_probe(candidate, *, diagnostics=None):
                    calls.append(candidate["model"])
                    diagnostics.update({"http_status": retry_status, "provider_exhausted": True,
                                        "model_specific_failure": False,
                                        "response_headers": {"x-should-retry": "false"}})
                    return False, "provider marked the response x-should-retry: false"
                with patch.object(agents, "STATE", state), \
                        patch.object(agents, "DB", state / "db.sqlite3"), \
                        patch.object(agents, "gateway_docs", side_effect=fake_docs), \
                        patch.object(agents, "_probe_keyless_provider", side_effect=no_retry_probe):
                    result = agents.diagnose_kilo_inference(confirm_live_inference=True)
                    self.assertEqual(result["status"], expected_status)
                    self.assertEqual(calls, [models[0]])

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            calls = []
            def model_not_found(candidate, *, diagnostics=None):
                calls.append(candidate["model"])
                diagnostics.update({"http_status": 404, "provider_exhausted": False,
                                    "model_specific_failure": True})
                return False, "HTTP 404: model not found"
            with patch.object(agents, "STATE", state), \
                    patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_docs", side_effect=fake_docs), \
                    patch.object(agents, "_probe_keyless_provider", side_effect=model_not_found), \
                    patch.object(agents, "_diagnostic_quota_available", return_value=False):
                result = agents.diagnose_kilo_inference(confirm_live_inference=True)
                self.assertEqual(result["status"], "model-specific-failure-local-quota-exhausted")
                self.assertEqual(calls, [models[0]])

    def test_standalone_live_diagnostic_does_not_enable_production(self):
        def fake_docs(url, **kwargs):
            self.assertTrue(url.endswith("/models"))
            body = {"data": [{"id": "paid/model", "pricing": {"prompt": "1"}},
                             {"id": "kilo-auto/free"}]}
            return json.dumps({"url": url, "text": json.dumps(body)})
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), patch.object(agents, "gateway_docs", side_effect=fake_docs), \
                    patch.object(agents, "_probe_keyless_provider", return_value=(True, "mock live inference")) as probe:
                with self.assertRaisesRegex(RuntimeError, "pass --confirm-live-inference"):
                    agents.diagnose_kilo_inference()
                result = agents.diagnose_kilo_inference(confirm_live_inference=True)
                self.assertTrue(result["inference_verified"])
                self.assertFalse(result["production_enabled"])
                self.assertFalse(result["production_config_written"])
                self.assertFalse((state / "gateway-providers.json").exists())
                self.assertFalse((state / "gateway-discovery.json").exists())
                self.assertTrue((state / "gateway-live-diagnostic.json").exists())
                probe.assert_called_once()

    def test_discord_requires_private_runtime_configuration(self):
        from workforce import discord_bot
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "DISCORD_BOT_TOKEN, DISCORD_GUILD_ID, and DISCORD_OWNER_ID"):
                discord_bot._settings()

    def test_discord_command_tree_builds_without_network_or_real_token(self):
        try:
            import discord  # noqa: F401
        except ImportError:
            self.skipTest("optional discord.py dependency is not installed in this interpreter")
        from workforce import discord_bot
        async def offline_start(client, token):
            self.assertEqual(token, "mock-token-not-real")
            raise RuntimeError("mock stop before network")
        with patch.dict("os.environ", {"DISCORD_BOT_TOKEN": "mock-token-not-real",
                                       "DISCORD_GUILD_ID": "123456", "DISCORD_OWNER_ID": "234567"}), \
                patch("discord.Client.start", new=offline_start), patch.object(agents, "run_worker"):
            with self.assertRaisesRegex(RuntimeError, "mock stop before network"):
                asyncio.run(discord_bot.run_discord(1))

    def test_continuous_worker_drains_seven_employee_queue_with_mock_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with patch.object(agents, "STATE", state), patch.object(agents, "DB", state / "db.sqlite3"), \
                    patch.object(agents, "gateway_runtime_available", return_value=True), \
                    patch.object(agents, "config", return_value=[{"name": "mock-free"}]), \
                    patch.object(agents, "complete", return_value='{"action":"finish","result":"mocked result"}'), \
                    patch.object(agents.time, "sleep", side_effect=KeyboardInterrupt):
                conn = agents.db()
                agents.init(conn)
                conn.close()
                agents.run_worker(1)
                conn = agents.db()
                rows = agents.task_rows(conn)
                conn.close()
                self.assertEqual(len(rows), 7)
                self.assertTrue(all(row["state"] == "done" for row in rows))

if __name__ == "__main__":
    unittest.main()
