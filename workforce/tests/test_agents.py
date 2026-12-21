import json
import io
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from workforce import agents

class WorkforceTests(unittest.TestCase):
    def test_seven_distinct_roles(self):
        self.assertEqual(len(agents.ROLES), 7)
        self.assertEqual(set(agents.ROLES), set(agents.START))

    def test_no_arbitrary_network_reads(self):
        for url in ("http://en.wikipedia.org", "https://127.0.0.1/",
                    "https://example.com/", "https://169.254.169.254/"):
            self.assertIn("blocked", agents.docs(url))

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
                    patch.object(agents, "config", return_value=providers), patch.object(agents, "_last_request", 0), \
                    patch.object(agents, "OPENER") as opener:
                from urllib.error import HTTPError
                opener.open.side_effect = [HTTPError("https://api.groq.com", 429, "limited", {}, None), Response(response)]
                self.assertEqual(agents.complete([{"role": "user", "content": "hello"}]), "ok")
                self.assertEqual(opener.open.call_count, 2)
                conn = agents.db()
                rows = conn.execute("SELECT provider,requests,tokens,failures FROM provider_usage ORDER BY provider").fetchall()
                self.assertEqual([tuple(r) for r in rows], [("first", 1, 733, 1), ("second", 1, 9, 0)])
                conn.close()

    def test_worker_command_poller_can_be_stopped(self):
        with patch.object(agents, "config"), patch.object(agents.time, "sleep", side_effect=KeyboardInterrupt), \
                patch.object(agents, "STATE", Path(tempfile.mkdtemp())), patch.object(agents, "DB", Path(tempfile.mkdtemp()) / "db.sqlite3"):
            agents.run_worker(1)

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
                    patch.object(agents, "config", return_value=[provider]), patch.object(agents, "_last_request", 0), \
                    patch.object(agents, "OPENER") as opener:
                conn = agents.db()
                day = agents.datetime.now(agents.timezone.utc).date().isoformat()
                conn.execute("INSERT INTO provider_usage(provider,day,requests,tokens) VALUES(?,?,1,0)", ("first", day))
                conn.commit(); conn.close()
                with self.assertRaisesRegex(RuntimeError, "no eligible free provider"):
                    agents.complete([{"role": "user", "content": "do not call"}])
                opener.open.assert_not_called()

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
