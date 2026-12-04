"""可选真实 PostgreSQL 并发回归，自建临时实例，绝不使用业务数据库。

SMS_RUN_POSTGRES_TESTS=1 uv run --no-project --with-editable ./backend --with httpx \
    python -m unittest discover -s backend/tests -v
需要 PATH 中提供 initdb 与 pg_ctl；默认只运行不依赖 PostgreSQL 的测试。
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker

from askwhy_recharge import app as app_module
from askwhy_recharge.app import _lock_sms_mapping, create_app
from askwhy_recharge.crypto import FernetSecretCipher, fingerprint
from askwhy_recharge.db import Base, get_db_session, init_askwhy_db
from askwhy_recharge.models import SmsCardMappingModel, SmsReceiptModel, SmsReceiveRoundModel
from askwhy_recharge.settings import AskWhySettings


@unittest.skipUnless(os.environ.get("SMS_RUN_POSTGRES_TESTS") == "1", "设置 SMS_RUN_POSTGRES_TESTS=1 以运行临时 PostgreSQL 测试")
class SmsConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not all(shutil.which(command) for command in ("initdb", "pg_ctl")):
            raise unittest.SkipTest("临时 PostgreSQL 测试需要 initdb 与 pg_ctl")
        temporary = tempfile.TemporaryDirectory(prefix="sms-pg-", dir="/tmp")
        cls.addClassCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        data = directory / "data"
        sockets = directory / "sockets"
        sockets.mkdir()
        subprocess.run([
            "initdb", "-D", str(data), "-U", "sms_test", "--auth-local=trust",
            "--auth-host=reject", "--no-locale", "--encoding=UTF8",
        ], check=True, capture_output=True, text=True, timeout=30)
        subprocess.run([
            "pg_ctl", "-D", str(data), "-l", str(directory / "server.log"),
            "-o", f"-F -h '' -k {sockets} -p 55439", "-w", "start",
        ], check=True, capture_output=True, text=True, timeout=30)
        cls.addClassCleanup(lambda: subprocess.run(
            ["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop"],
            check=True, capture_output=True, text=True, timeout=30,
        ))
        url = URL.create(
            "postgresql+psycopg", username="sms_test", database="postgres",
            query={"host": str(sockets), "port": "55439"},
        )
        cls.engine = create_engine(url, connect_args={"options": "-c statement_timeout=5000 -c lock_timeout=5000"})
        cls.addClassCleanup(cls.engine.dispose)

    def setUp(self):
        Base.metadata.drop_all(self.engine)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = AskWhySettings(
            database_url="postgresql+psycopg://isolated/test",
            secret_key="sms-concurrency-test-secret",
            admin_token="sms-concurrency-admin-token",
        )
        with patch("askwhy_recharge.app.load_askwhy_settings", return_value=self.settings), \
             patch("askwhy_recharge.app.init_askwhy_db"):
            self.app = create_app()

        def isolated_session(request: Request):
            with self.sessions() as session:
                yield session

        self.app.dependency_overrides[get_db_session] = isolated_session
        cipher = FernetSecretCipher(self.settings.secret_key)
        card = "+15550001111----https://sms.example.invalid/query/test"
        with self.sessions() as session:
            row = SmsCardMappingModel(
                external_code="SM-TESTA-00001", external_code_norm="SMTESTA00001",
                real_card_encrypted=cipher.encrypt(card),
                real_card_fingerprint=fingerprint(card, self.settings.secret_key),
                phone="+15550001111", status="active", note="isolated test",
            )
            session.add(row)
            session.commit()
            self.row_id = row.id

    def request(self, method, path, payload=None):
        with TestClient(self.app) as client:
            response = client.request(
                method, f"/api/sms/admin{path}", json=payload,
                headers={"Authorization": f"Bearer {self.settings.admin_token}"},
            )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def assert_one_fresh_code(self):
        with self.sessions() as session:
            rows = session.query(SmsCardMappingModel).order_by(SmsCardMappingModel.id).all()
            self.assertEqual(len(rows), 2)
            self.assertEqual([row.status for row in rows], ["reissued", "active"])
            self.assertNotEqual(rows[0].external_code, rows[1].external_code)

    def test_existing_postgres_table_receives_online_period_index(self):
        index = next(index for index in SmsReceiveRoundModel.__table__.indexes if index.name == "ix_sms_round_created")
        index.drop(bind=self.engine)
        with patch("askwhy_recharge.db._ensure_engine_current"), patch("askwhy_recharge.db.get_engine", return_value=self.engine):
            init_askwhy_db()
            init_askwhy_db()
        self.assertIn("ix_sms_round_created", {item["name"] for item in inspect(self.engine).get_indexes("sms_receive_rounds")})
        self.assertEqual(self.request("GET", "/statistics?period=7d")["period"], "7d")

    def test_two_simultaneous_reissues_create_only_one_new_code(self):
        gate = threading.Barrier(2, timeout=5)

        def synchronize_reads(connection, cursor, statement, parameters, context, executemany):
            if "FOR UPDATE" in statement:
                gate.wait()

        event.listen(self.engine, "before_cursor_execute", synchronize_reads)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(self.request, "POST", f"/mappings/{self.row_id}/reissue", {}) for _ in range(2)]
                results = [future.result(timeout=10) for future in futures]
        finally:
            event.remove(self.engine, "before_cursor_execute", synchronize_reads)
        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assert_one_fresh_code()

    def test_simultaneous_imports_create_one_mapping_for_the_same_resource(self):
        gate = threading.Barrier(2, timeout=5)

        def synchronize_imports(connection, cursor, statement, parameters, context, executemany):
            if "pg_advisory_xact_lock" in statement:
                gate.wait()

        event.listen(self.engine, "before_cursor_execute", synchronize_imports)
        payload = {"realCards": ["+15550003333----https://sms.example.invalid/new-resource"]}
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(self.request, "POST", "/mappings/import", payload) for _ in range(2)]
                results = [future.result(timeout=10) for future in futures]
        finally:
            event.remove(self.engine, "before_cursor_execute", synchronize_imports)
        self.assertTrue(all(result["ok"] for result in results))
        self.assertEqual(sum(result["created"] for result in results), 1)
        self.assertEqual(results[0]["results"][0]["externalCode"], results[1]["results"][0]["externalCode"])
        with self.sessions() as session:
            self.assertEqual(session.query(SmsCardMappingModel).filter_by(phone="+15550003333").count(), 1)

    def race_against_held_reissue(self, method, path, payload):
        locked = threading.Event()
        competing_query = threading.Event()
        release = threading.Event()
        original = app_module._unique_external_code

        def hold_reissue(*args, **kwargs):
            locked.set()
            if not release.wait(5):
                raise AssertionError("reissue release timed out")
            return original(*args, **kwargs)

        def notice_query(connection, cursor, statement, parameters, context, executemany):
            if "sms_card_mappings" in statement:
                competing_query.set()

        with patch("askwhy_recharge.app._unique_external_code", side_effect=hold_reissue):
            with ThreadPoolExecutor(max_workers=2) as executor:
                reissue = executor.submit(self.request, "POST", f"/mappings/{self.row_id}/reissue", {})
                try:
                    self.assertTrue(locked.wait(5), "reissue did not obtain its lock")
                    event.listen(self.engine, "before_cursor_execute", notice_query)
                    competing = executor.submit(self.request, method, path, payload)
                    self.assertTrue(competing_query.wait(5), "competing request did not query the row")
                    with self.assertRaises(FutureTimeout):
                        competing.result(timeout=0.15)
                finally:
                    release.set()
                    if event.contains(self.engine, "before_cursor_execute", notice_query):
                        event.remove(self.engine, "before_cursor_execute", notice_query)
                self.assertTrue(reissue.result(timeout=10)["ok"])
                return competing.result(timeout=10)

    def test_enable_cannot_resurrect_a_concurrently_reissued_old_code(self):
        result = self.race_against_held_reissue("PATCH", f"/mappings/{self.row_id}", {"status": "active"})
        self.assertFalse(result["ok"])
        self.assert_one_fresh_code()

    def test_batch_enable_cannot_resurrect_a_concurrently_reissued_old_code(self):
        result = self.race_against_held_reissue("POST", "/mappings/batch", {"ids": [self.row_id], "action": "enable"})
        self.assertEqual(result["affected"], 0)
        self.assert_one_fresh_code()

    def test_delete_waits_for_reissue_and_keeps_the_new_code(self):
        result = self.race_against_held_reissue("DELETE", f"/mappings/{self.row_id}", None)
        self.assertTrue(result["ok"])
        with self.sessions() as session:
            rows = session.query(SmsCardMappingModel).all()
            self.assertEqual(len(rows), 1)
            self.assertNotEqual(rows[0].id, self.row_id)
            self.assertEqual(rows[0].status, "active")

    def test_lock_refreshes_a_stale_identity_map(self):
        with self.sessions() as stale:
            old = stale.get(SmsCardMappingModel, self.row_id)
            self.assertEqual(old.status, "active")
            self.assertTrue(self.request("POST", f"/mappings/{self.row_id}/reissue", {})["ok"])
            self.assertEqual(old.status, "active")
            refreshed = _lock_sms_mapping(stale, self.row_id)
            self.assertEqual(refreshed.status, "reissued")

    def test_overlapping_batches_lock_in_the_same_order(self):
        with self.sessions() as session:
            row = SmsCardMappingModel(
                external_code="SM-TESTB-00002", external_code_norm="SMTESTB00002",
                real_card_encrypted="unused", real_card_fingerprint="other-test",
                phone="+15550002222", status="active", note="isolated test",
            )
            session.add(row)
            session.commit()
            second_id = row.id
        gate = threading.Barrier(2, timeout=5)

        def synchronize_batches(connection, cursor, statement, parameters, context, executemany):
            if "FOR UPDATE" in statement:
                gate.wait()

        event.listen(self.engine, "before_cursor_execute", synchronize_batches)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(self.request, "POST", "/mappings/batch", {"ids": [self.row_id, second_id], "action": "enable"})
                second = executor.submit(self.request, "POST", "/mappings/batch", {"ids": [second_id, self.row_id], "action": "disable"})
                self.assertEqual(first.result(timeout=10)["affected"], 2)
                self.assertEqual(second.result(timeout=10)["affected"], 2)
        finally:
            event.remove(self.engine, "before_cursor_execute", synchronize_batches)
        with self.sessions() as session:
            self.assertEqual(len({row.status for row in session.query(SmsCardMappingModel).all()}), 1)

    def _fetch_round(self, round_id, expected_ok=True):
        with TestClient(self.app) as client:
            response = client.post("/api/sms/fetch", json={"cardCode": "SM-TESTA-00001", "roundId": str(round_id)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ok"], expected_ok)
        return response.json()

    def test_same_round_concurrent_results_are_idempotent(self):
        gate = threading.Barrier(2, timeout=5)
        round_id = uuid4()

        def simultaneous_sms(*args, **kwargs):
            gate.wait()
            return "验证码 654321"

        with patch("askwhy_recharge.app.fetch_sms_text", side_effect=simultaneous_sms), ThreadPoolExecutor(max_workers=2) as executor:
            results = [future.result(timeout=10) for future in [executor.submit(self._fetch_round, round_id) for _ in range(2)]]
        self.assertTrue(all(result["isNew"] for result in results))
        with self.sessions() as session:
            self.assertEqual(session.query(SmsReceiptModel).count(), 1)
            row = session.query(SmsReceiveRoundModel).one()
            self.assertEqual(row.outcome, "code")
            self.assertEqual(row.poll_count, 2)
        summary = self.request("GET", "/statistics")["summary"]
        self.assertEqual(summary["codeRounds"], 1)
        self.assertEqual(summary["evaluatedRounds"], 1)
        self.assertIsInstance(summary["successRate"], (int, float))
        self.assertEqual(summary["successRate"], 100)

    def test_different_rounds_do_not_count_the_same_sms_twice(self):
        gate = threading.Barrier(2, timeout=5)

        def simultaneous_sms(*args, **kwargs):
            gate.wait()
            return "验证码 654321"

        with patch("askwhy_recharge.app.fetch_sms_text", side_effect=simultaneous_sms), ThreadPoolExecutor(max_workers=2) as executor:
            results = [future.result(timeout=10) for future in [executor.submit(self._fetch_round, uuid4()) for _ in range(2)]]
        self.assertEqual(sum(result["isNew"] for result in results), 1)
        with self.sessions() as session:
            self.assertEqual(session.query(SmsReceiptModel).count(), 1)
            self.assertEqual(session.query(SmsReceiveRoundModel).filter_by(outcome="code").count(), 1)
            self.assertEqual(session.query(SmsReceiveRoundModel).filter_by(outcome="pending").count(), 1)

    def test_cancel_during_network_query_does_not_record_round_success(self):
        entered, release = threading.Event(), threading.Event()
        round_id = uuid4()

        def delayed_sms(*args, **kwargs):
            entered.set()
            if not release.wait(5): raise AssertionError("network release timed out")
            return "验证码 654321"

        with patch("askwhy_recharge.app.fetch_sms_text", side_effect=delayed_sms), ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(self._fetch_round, round_id, False)
            try:
                self.assertTrue(entered.wait(5))
                with TestClient(self.app) as client:
                    response = client.post("/api/sms/round/finish", json={"cardCode": "SM-TESTA-00001", "roundId": str(round_id)})
                    self.assertEqual(response.json()["outcome"], "cancelled")
            finally:
                release.set()
            future.result(timeout=10)
        summary = self.request("GET", "/statistics")["summary"]
        self.assertEqual(summary["codeRounds"], 0)
        self.assertEqual(summary["evaluatedRounds"], 0)
        self.assertEqual(summary["cancelledRounds"], 1)

    def test_dashboard_sections_share_one_snapshot_during_new_receipt(self):
        read, release = threading.Event(), threading.Event()

        def hold_summary(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().startswith("SELECT count(*) AS total,"):
                read.set()
                if not release.wait(5): raise AssertionError("statistics snapshot release timed out")

        event.listen(self.engine, "after_cursor_execute", hold_summary)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(self.request, "GET", "/statistics")
                try:
                    self.assertTrue(read.wait(5))
                    with patch("askwhy_recharge.app.fetch_sms_text", return_value="验证码 654321"):
                        self._fetch_round(uuid4())
                finally:
                    release.set()
                result = future.result(timeout=10)
        finally:
            event.remove(self.engine, "after_cursor_execute", hold_summary)
        self.assertEqual(result["summary"]["receivedNumbers"], 0)
        self.assertEqual(result["items"][0]["uniqueCodeCount"], 0)
        self.assertEqual(self.request("GET", "/statistics")["summary"]["receivedNumbers"], 1)


if __name__ == "__main__":
    unittest.main()
