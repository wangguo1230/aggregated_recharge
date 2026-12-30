"""统计口径、幂等、累计保留与公开接码接口集成。"""

from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from askwhy_recharge.app import create_app
from askwhy_recharge.crypto import FernetSecretCipher, fingerprint
from askwhy_recharge.db import Base, get_db_session
from askwhy_recharge.models import SmsCardMappingModel, SmsReceiptModel, SmsReceiveRoundModel
from askwhy_recharge.settings import AskWhySettings
from askwhy_recharge.sms_client import SmsApiError
from askwhy_recharge.sms_metrics import observation_outcome, success_rate
from askwhy_recharge.sms_statistics import SmsRoundError, begin_round, code_hash, finish_round, number_statistics, record_poll


NOW = datetime(2026, 12, 4, 4, tzinfo=timezone.utc)
WAITING = {"hasSms": False, "code": "", "content": ""}


def sms(content="验证码 654321", code="654321"):
    return {"hasSms": True, "code": code, "content": content}


class MetricDefinitionTests(unittest.TestCase):
    def test_waiting_duplicates_and_errors_are_distinct(self):
        self.assertEqual(observation_outcome(has_sms=False, has_code=False, is_new=False), "pending")
        self.assertEqual(observation_outcome(has_sms=True, has_code=True, is_new=False), "pending")
        self.assertEqual(observation_outcome(has_sms=True, has_code=True, is_new=True), "code")
        self.assertEqual(observation_outcome(has_sms=True, has_code=False, is_new=True), "pending")
        self.assertEqual(observation_outcome(has_sms=False, has_code=False, is_new=False, error_code="SUPPLIER_UNAVAILABLE"), "error")
        self.assertIsNone(success_rate(0, 0))
        self.assertEqual(success_rate(1, 3), 33.3)


class SmsStatisticsTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = AskWhySettings(database_url="postgresql+psycopg://unused/test", secret_key="statistics-test-secret", admin_token="statistics-admin-token")
        self.cipher = FernetSecretCipher(self.settings.secret_key)
        self.phones = {}
        with patch("askwhy_recharge.app.load_askwhy_settings", return_value=self.settings), patch("askwhy_recharge.app.init_askwhy_db"):
            self.app = create_app()

        def isolated_session():
            with self.sessions() as session:
                yield session

        self.app.dependency_overrides[get_db_session] = isolated_session
        self.client = TestClient(self.app)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.client.close)

    def phone(self, phone="+15550001111"):
        if phone not in self.phones:
            with self.sessions() as session:
                code = f"SM-STATS-{len(self.phones):05d}"
                real = f"{phone}----https://sms.example.invalid/query/{len(self.phones)}"
                row = SmsCardMappingModel(external_code=code, external_code_norm=code.replace("-", ""), phone=phone,
                    real_card_encrypted=self.cipher.encrypt(real), real_card_fingerprint=fingerprint(real, self.settings.secret_key), status="active", note="test")
                session.add(row)
                session.commit()
                self.phones[phone] = {"id": row.id, "code": code}
        return self.phones[phone]

    def begin(self, phone="+15550001111", *, legacy=False, at=NOW, round_id=None):
        mapping = self.phone(phone)
        with self.sessions() as session:
            return begin_round(session, mapping_id=mapping["id"], phone=phone, external_code_hash=code_hash(mapping["code"], self.settings.secret_key), round_id=None if legacy else round_id or uuid4(), now=at)

    def poll(self, round_id, parsed=None, *, at=NOW + timedelta(seconds=1), **kwargs):
        with self.sessions() as session:
            return record_poll(session, round_id, parsed=parsed, secret=self.settings.secret_key, now=at, **kwargs)

    def statistics(self, **kwargs):
        with self.sessions() as session:
            return number_statistics(session, now=kwargs.pop("now", NOW + timedelta(seconds=10)), **kwargs)

    def admin(self, path="/statistics", **params):
        return self.client.get(f"/api/sms/admin{path}", params=params, headers={"Authorization": f"Bearer {self.settings.admin_token}"})

    def test_inventory_without_observations_has_no_fake_success_rate(self):
        self.phone(); self.phone("+15550002222")
        result = self.statistics()
        self.assertEqual(result["summary"]["totalNumbers"], 2)
        self.assertEqual(result["summary"]["untestedNumbers"], 2)
        self.assertEqual(result["summary"]["receivedNumbers"], 0)
        self.assertIsNone(result["summary"]["successRate"])
        self.assertEqual(result["leaders"], [])
        self.assertTrue(all(row["status"] == "untested" for row in result["items"]))
        self.assertIsNone(result["items"][0]["successRate"])

    def test_many_polls_count_as_one_round_and_one_timeout(self):
        received = self.begin()
        for _ in range(28): self.poll(received, WAITING)
        self.poll(received, sms(), at=NOW + timedelta(seconds=30))
        timeout = self.begin()
        self.poll(timeout, WAITING)
        result = self.statistics(now=NOW + timedelta(seconds=121))
        row = result["items"][0]
        self.assertEqual(row["queryCount"], 30)
        self.assertEqual(row["evaluatedRounds"], 2)
        self.assertEqual(row["codeRounds"], 1)
        self.assertEqual(row["timeoutRounds"], 1)
        self.assertEqual(row["successRate"], 50)

    def test_errors_cancellation_and_pending_do_not_enter_success_denominator(self):
        received = self.begin(); self.poll(received, sms())
        errored = self.begin(); self.poll(errored, error_code="SUPPLIER_UNAVAILABLE")
        cancelled = self.begin(); self.poll(cancelled, WAITING)
        with self.sessions() as session:
            finish_round(session, cancelled, external_code_hash=code_hash(self.phone()["code"], self.settings.secret_key), reason="cancelled", now=NOW + timedelta(seconds=2))
        pending = self.begin(); self.poll(pending, WAITING)
        ordinary = self.begin(at=NOW - timedelta(seconds=120)); self.poll(ordinary, sms("【通知】服务已开通", ""), at=NOW - timedelta(seconds=119))
        summary = self.statistics()["summary"]
        self.assertEqual(summary["startedRounds"], 5)
        self.assertEqual(summary["evaluatedRounds"], 2)
        self.assertEqual(summary["successRate"], 50)
        self.assertEqual(summary["errorRounds"], 1)
        self.assertEqual(summary["cancelledRounds"], 1)
        self.assertEqual(summary["pendingRounds"], 1)
        self.assertEqual(summary["uniqueSmsCount"], 2)
        self.assertEqual(summary["uniqueCodeCount"], 1)

    def test_retryable_format_errors_expire_as_errors_without_lowering_number_success_rate(self):
        round_id = self.begin()
        result = self.poll(round_id, error_code="SUPPLIER_BAD_RESPONSE", retryable_error=True)
        self.assertEqual(result["roundOutcome"], "pending")
        summary = self.statistics(now=NOW + timedelta(seconds=121))["summary"]
        self.assertEqual((summary["errorRounds"], summary["cancelledRounds"], summary["evaluatedRounds"]), (1, 0, 0))
        self.assertIsNone(summary["successRate"])
        with self.sessions() as session:
            result = finish_round(session, round_id, external_code_hash=code_hash(self.phone()["code"], self.settings.secret_key), reason="timeout", now=NOW + timedelta(seconds=121))
        self.assertEqual(result, "error")

    def test_recovery_does_not_extend_deadline_or_reset_the_error_budget(self):
        round_id = self.begin()
        for _ in range(2):
            self.assertEqual(self.poll(round_id, error_code="SUPPLIER_BAD_RESPONSE", retryable_error=True)["roundOutcome"], "pending")
        self.poll(round_id, WAITING)
        self.assertEqual(self.poll(round_id, error_code="SUPPLIER_BAD_RESPONSE", retryable_error=True)["roundOutcome"], "error")
        another = self.begin()
        self.poll(another, error_code="SUPPLIER_BAD_RESPONSE", retryable_error=True)
        with self.sessions() as session:
            with self.assertRaises(SmsRoundError):
                begin_round(session, mapping_id=self.phone()["id"], phone="+15550001111", external_code_hash=code_hash(self.phone()["code"], self.settings.secret_key), round_id=another, now=NOW + timedelta(seconds=120))

    def test_ordinary_sms_waits_for_code_and_only_settles_at_deadline(self):
        round_id = self.begin()
        ordinary = self.poll(round_id, sms("【通知】服务开通", ""))
        self.assertEqual(ordinary["roundOutcome"], "pending")
        self.assertTrue(ordinary["isNew"])
        self.assertEqual(self.statistics()["summary"]["evaluatedRounds"], 0)
        self.assertEqual(self.poll(round_id, sms(), at=NOW + timedelta(seconds=30))["roundOutcome"], "code")
        self.assertEqual(self.statistics()["summary"]["codeRounds"], 1)
        sms_only = self.begin()
        self.poll(sms_only, sms("【通知】普通短信第二条", ""))
        item = self.statistics(now=NOW + timedelta(seconds=121))["items"][0]
        self.assertEqual(item["smsOnlyRounds"], 1)
        self.assertEqual(item["timeoutRounds"], 0)
        with self.sessions() as session:
            self.assertEqual(finish_round(session, sms_only, external_code_hash=code_hash(self.phone()["code"], self.settings.secret_key), reason="timeout", now=NOW + timedelta(seconds=121)), "sms")

    def test_periods_filter_round_start_and_first_receipt_without_losing_inventory(self):
        old = self.begin("+15550001111", at=NOW - timedelta(days=31))
        self.poll(old, sms("验证码 111111", "111111"), at=NOW - timedelta(days=31) + timedelta(seconds=1))
        month = self.begin("+15550002222", at=NOW - timedelta(days=15))
        self.poll(month, sms("验证码 222222", "222222"), at=NOW - timedelta(days=15) + timedelta(seconds=1))
        boundary = self.begin("+15550003333", at=NOW - timedelta(days=7))
        self.poll(boundary, sms(), at=NOW - timedelta(days=7) + timedelta(seconds=1))
        self.phone("+15550004444")
        for period, count in (("all", 3), ("30d", 2), ("7d", 1)):
            result = self.statistics(period=period, now=NOW, minimum=1)
            self.assertEqual(result["period"], period)
            self.assertEqual(result["summary"]["totalNumbers"], 4)
            self.assertEqual(result["summary"]["codeRounds"], count)
            self.assertEqual(result["summary"]["uniqueCodeCount"], count)
            self.assertEqual(result["summary"]["untestedNumbers"], 4-count)
            self.assertEqual(len(result["leaders"]), count)
            self.assertEqual(result["summary"]["trackingSince"], (NOW-timedelta(days=31)).isoformat())
        self.assertEqual(self.admin(period="30d").json()["period"], "30d")
        self.assertEqual(self.admin(period="invalid").status_code, 422)

    def test_receipt_crossing_period_boundary_has_disjoint_number_categories(self):
        start = NOW - timedelta(days=7, seconds=10)
        code_round = self.begin(at=start)
        self.poll(code_round, sms(), at=start+timedelta(seconds=20))
        sms_round = self.begin("+15550002222", at=start)
        self.poll(sms_round, sms("【通知】已开通", ""), at=start+timedelta(seconds=20))
        result = self.statistics(period="7d", now=NOW)
        self.assertEqual(result["summary"]["receivedNumbers"], 1)
        self.assertEqual(result["summary"]["noCodeNumbers"], 1)
        self.assertEqual(result["summary"]["untestedNumbers"], 0)
        self.assertEqual(result["summary"]["unobservedNumbers"], 0)
        self.assertEqual(result["summary"]["evaluatedRounds"], 0)
        self.assertEqual({row["status"] for row in result["items"]}, {"received", "no_code"})

    def test_error_breakdown_counts_records_by_last_error_and_respects_period(self):
        for code in ("SUPPLIER_EXPIRED", "SUPPLIER_INVALID", "SUPPLIER_UNAUTHORIZED", "SUPPLIER_UNAVAILABLE", "SUPPLIER_BAD_RESPONSE", "UNKNOWN"):
            self.poll(self.begin(), error_code=code)
        replay = self.begin()
        self.poll(replay, error_code="SUPPLIER_EXPIRED")
        self.poll(replay, error_code="SUPPLIER_BAD_RESPONSE")
        old = self.begin(at=NOW - timedelta(days=10))
        self.poll(old, error_code="SUPPLIER_EXPIRED", at=NOW-timedelta(days=10)+timedelta(seconds=1))
        result = self.statistics(period="7d")
        expected = {"expired": 1, "invalid": 2, "unavailable": 1, "bad_response": 2, "other": 1}
        self.assertEqual(result["summary"]["errorBreakdown"], expected)
        self.assertEqual(result["items"][0]["errorBreakdown"], expected)
        self.assertEqual(result["summary"]["errorRecords"], 7)
        self.assertEqual(result["summary"]["queryErrors"], 8)
        self.assertIsNone(result["summary"]["successRate"])

    def test_duplicate_sms_is_idempotent_but_same_round_retry_can_replay(self):
        first = self.begin()
        self.assertTrue(self.poll(first, sms())["isNew"])
        self.assertTrue(self.poll(first, sms())["isNew"])
        second = self.begin()
        self.assertFalse(self.poll(second, sms())["isNew"])
        result = self.statistics()
        self.assertEqual(result["summary"]["uniqueCodeCount"], 1)
        self.assertEqual(result["summary"]["codeRounds"], 1)
        self.assertEqual(result["summary"]["pendingRounds"], 1)
        self.assertTrue(self.poll(second, sms("验证码 123456", "123456"))["isNew"])
        self.assertEqual(self.statistics()["summary"]["uniqueCodeCount"], 2)
        self.assertEqual(self.statistics()["summary"]["codeRounds"], 2)

    def test_same_content_from_different_phone_is_separate_observation(self):
        self.poll(self.begin(), sms())
        self.poll(self.begin("+15550002222"), sms())
        self.assertEqual(self.statistics()["summary"]["uniqueCodeCount"], 2)
        self.assertEqual(self.statistics()["summary"]["receivedNumbers"], 2)

    def test_legacy_queries_record_observations_without_fabricated_round_rate(self):
        self.poll(self.begin(legacy=True), sms())
        self.poll(self.begin(legacy=True), sms())
        row = self.statistics()["items"][0]
        self.assertEqual(row["legacyQueries"], 2)
        self.assertEqual(row["uniqueCodeCount"], 1)
        self.assertEqual(row["evaluatedRounds"], 0)
        self.assertIsNone(row["successRate"])

    def test_early_timeout_is_not_trusted_and_unobserved_crash_is_excluded(self):
        observed = self.begin(); self.poll(observed, WAITING)
        unobserved = self.begin()
        with self.sessions() as session:
            outcome = finish_round(session, observed, external_code_hash=code_hash(self.phone()["code"], self.settings.secret_key), reason="timeout", now=NOW + timedelta(seconds=2))
        self.assertEqual(outcome, "pending")
        self.assertIsNone(self.statistics()["summary"]["successRate"])
        expired = self.statistics(now=NOW + timedelta(seconds=121))["summary"]
        self.assertEqual(expired["evaluatedRounds"], 1)
        self.assertEqual(expired["cancelledRounds"], 1)
        self.assertEqual(expired["successRate"], 0)

    def test_ranking_uses_minimum_samples_and_low_numbers_are_obvious(self):
        for index in range(3): self.poll(self.begin(), sms(f"验证码 {100000 + index}", str(100000 + index)))
        small = "+15550002222"; self.poll(self.begin(small), sms())
        low = "+15550003333"
        for _ in range(4): self.poll(self.begin(low), WAITING)
        self.phone("+15550004444")
        result = self.statistics(now=NOW + timedelta(seconds=121))
        self.assertEqual([row["phone"] for row in result["leaders"]], ["+15550001111"])
        self.assertEqual(result["leaders"][0]["successRate"], 100)
        self.assertEqual(result["summary"]["lowRateNumbers"], 1)
        self.assertEqual(result["summary"]["noCodeNumbers"], 1)
        self.assertEqual(result["attention"][0]["phone"], low)
        self.assertEqual(result["attention"][0]["status"], "low")
        self.assertEqual(len(self.statistics(now=NOW + timedelta(seconds=121), bucket="untested")["items"]), 1)
        self.assertEqual(len(self.statistics(now=NOW + timedelta(seconds=121), minimum=1)["leaders"]), 2)

    def test_statistics_filter_sort_pagination_and_global_summary(self):
        for index in range(5): self.phone(f"+1555000{index:04d}")
        self.poll(self.begin("+15550000000"), sms())
        first = self.statistics(limit=2, sort="codes")
        second = self.statistics(limit=2, offset=2, sort="codes")
        self.assertEqual(first["total"], 5)
        self.assertFalse({row["phone"] for row in first["items"]} & {row["phone"] for row in second["items"]})
        filtered = self.statistics(q="00000")
        self.assertEqual(filtered["summary"]["totalNumbers"], 5)
        self.assertEqual(self.statistics(q="%")["total"], 0)

    def test_statistics_never_store_sms_text_or_verification_code(self):
        content = "独有的敏感正文 验证码 987654"
        self.poll(self.begin(), sms(content, "987654"))
        with self.sessions() as session:
            receipt = session.query(SmsReceiptModel).one()
            self.assertEqual(len(receipt.content_hash), 64)
            self.assertNotIn("987654", receipt.content_hash)
            self.assertNotIn("独有的敏感正文", str(receipt.__dict__))
        payload = json.dumps(self.statistics(), ensure_ascii=False)
        self.assertNotIn(content, payload)
        self.assertNotIn("https://", payload)

    def test_public_round_ownership_and_cross_card_isolation(self):
        a, b = self.phone(), self.phone("+15550002222")
        round_id = str(uuid4())
        with patch("askwhy_recharge.app.fetch_sms_text", return_value="暂无短信") as fetch:
            self.assertTrue(self.client.post("/api/sms/fetch", json={"cardCode": a["code"], "roundId": round_id}).json()["ok"])
            rejected = self.client.post("/api/sms/fetch", json={"cardCode": b["code"], "roundId": round_id}).json()
            self.assertFalse(rejected["ok"])
            self.assertEqual(fetch.call_count, 1)
        rejected = self.client.post("/api/sms/round/finish", json={"cardCode": b["code"], "roundId": round_id}).json()
        self.assertFalse(rejected["ok"])
        self.assertEqual(self.client.post("/api/sms/fetch", json={"cardCode": a["code"], "roundId": "invalid"}).status_code, 422)

    def test_cancel_arriving_before_first_poll_blocks_late_fetch(self):
        mapping = self.phone(); round_id = str(uuid4())
        result = self.client.post("/api/sms/round/finish", json={"cardCode": mapping["code"], "roundId": round_id}).json()
        self.assertEqual(result["outcome"], "cancelled")
        with patch("askwhy_recharge.app.fetch_sms_text") as fetch:
            result = self.client.post("/api/sms/fetch", json={"cardCode": mapping["code"], "roundId": round_id}).json()
            self.assertFalse(result["ok"]); fetch.assert_not_called()
        statistics = self.admin().json()
        self.assertEqual(statistics["summary"]["evaluatedRounds"], 0)
        self.assertEqual(statistics["summary"]["unobservedNumbers"], 1)
        self.assertEqual(statistics["summary"]["untestedNumbers"], 0)
        self.assertEqual(statistics["items"][0]["status"], "no_result")

    def test_reissue_and_delete_preserve_phone_statistics(self):
        mapping = self.phone()
        self.poll(self.begin(), sms())
        headers = {"Authorization": f"Bearer {self.settings.admin_token}"}
        new_code = self.client.post(f'/api/sms/admin/mappings/{mapping["id"]}/reissue', json={}, headers=headers).json()["externalCode"]
        with patch("askwhy_recharge.app.fetch_sms_text", return_value="验证码 123456"):
            self.assertTrue(self.client.post("/api/sms/fetch", json={"cardCode": new_code, "roundId": str(uuid4())}).json()["ok"])
        rows = self.admin("/mappings").json()["items"]
        for row in rows: self.client.delete(f'/api/sms/admin/mappings/{row["id"]}', headers=headers)
        result = self.admin().json()
        self.assertEqual(result["summary"]["totalNumbers"], 1)
        self.assertEqual(result["summary"]["receivedNumbers"], 1)
        self.assertEqual(result["summary"]["uniqueCodeCount"], 2)
        self.assertEqual(result["items"][0]["activeMappings"], 0)
        self.assertEqual(result["items"][0]["codeRounds"], 2)

    def test_api_upstream_failure_is_separate_from_number_failure(self):
        mapping = self.phone()
        with patch("askwhy_recharge.app.fetch_sms_text", side_effect=SmsApiError("上游不可用", "SUPPLIER_UNAVAILABLE")):
            result = self.client.post("/api/sms/fetch", json={"cardCode": mapping["code"], "roundId": str(uuid4())}).json()
        self.assertFalse(result["ok"])
        summary = self.admin().json()["summary"]
        self.assertEqual(summary["errorRounds"], 1)
        self.assertEqual(summary["evaluatedRounds"], 0)
        self.assertIsNone(summary["successRate"])

    def test_disabling_a_mapping_cancels_its_active_round_without_failure(self):
        mapping = self.phone(); round_id = str(uuid4())
        with patch("askwhy_recharge.app.fetch_sms_text", return_value="暂无短信"):
            self.assertTrue(self.client.post("/api/sms/fetch", json={"cardCode": mapping["code"], "roundId": round_id}).json()["ok"])
        headers = {"Authorization": f"Bearer {self.settings.admin_token}"}
        self.client.patch(f'/api/sms/admin/mappings/{mapping["id"]}', json={"status": "disabled"}, headers=headers)
        summary = self.admin().json()["summary"]
        self.assertEqual(summary["cancelledRounds"], 1)
        self.assertEqual(summary["evaluatedRounds"], 0)
        self.assertIsNone(summary["successRate"])

    def test_revoking_inventory_does_not_rewrite_an_already_expired_round(self):
        mapping = self.phone(); rid = self.begin(at=NOW - timedelta(days=1000))
        self.poll(rid, WAITING, at=NOW - timedelta(days=1000) + timedelta(seconds=1))
        self.client.delete(f'/api/sms/admin/mappings/{mapping["id"]}', headers={"Authorization": f"Bearer {self.settings.admin_token}"})
        summary = self.admin().json()["summary"]
        self.assertEqual(summary["cancelledRounds"], 0)
        self.assertEqual(summary["evaluatedRounds"], 1)
        self.assertEqual(summary["successRate"], 0)


if __name__ == "__main__":
    unittest.main()
