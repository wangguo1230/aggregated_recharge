"""接码独立化回归：路由、鉴权与号码资源生命周期；不连接业务数据库。"""

from dataclasses import replace
import csv
import io
import json
from types import SimpleNamespace
from uuid import uuid4
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from askwhy_recharge.app import create_app
from askwhy_recharge.crypto import FernetSecretCipher
from askwhy_recharge.db import Base, get_db_session, init_askwhy_db
from askwhy_recharge.models import SmsReceiveRoundModel, SmsCardMappingModel
from askwhy_recharge.settings import AskWhySettings


class SmsAppTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.settings = AskWhySettings(
            database_url="postgresql+psycopg://unused/test",
            secret_key="sms-isolated-test-secret",
            admin_token="sms-isolated-admin-token",
        )
        self.headers = {"Authorization": f"Bearer {self.settings.admin_token}"}
        self.real_card = "+15550001111----https://sms.example.invalid/query/test-token"
        self.client = TestClient(self.make_app())
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.client.close)

    def make_app(self, settings=None):
        with (
            patch("askwhy_recharge.app.load_askwhy_settings", return_value=settings or self.settings),
            patch("askwhy_recharge.app.init_askwhy_db"),
        ):
            app = create_app()

        def isolated_session():
            with self.sessions() as session:
                yield session

        app.dependency_overrides[get_db_session] = isolated_session
        return app

    def admin(self, method, path, **kwargs):
        return self.client.request(method, f"/api/sms/admin{path}", headers=self.headers, **kwargs)

    def import_card(self):
        response = self.admin("POST", "/mappings/import", json={"realCards": [self.real_card]})
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["created"], 1)
        return result["results"][0]["externalCode"]

    def test_only_sms_routes_and_model_are_registered(self):
        self.assertEqual(self.client.get("/api/sms/health").json(), {"ok": True, "service": "sms"})
        paths = self.client.get("/openapi.json").json()["paths"]
        self.assertTrue(paths)
        self.assertTrue(all(path.startswith("/api/sms/") for path in paths))
        for path in (
            "/api/askwhy/health", "/api/askwhy/admin/session",
            "/api/askwhy/exchange/create", "/api/gpt/card/verify",
            "/api/gpt/activate", "/api/vip/activate", "/api/gpt/admin/batches",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, json={}).status_code, 404)
        self.assertEqual(set(Base.metadata.tables), {"sms_card_mappings", "sms_receive_rounds", "sms_receipts"})

    def test_every_admin_operation_requires_authentication(self):
        operations = [
            ("POST", "/session", {}),
            ("GET", "/mappings", None),
            ("GET", "/statistics", None),
            ("GET", "/mappings/export", None),
            ("POST", "/mappings/import", {"realCards": [self.real_card]}),
            ("POST", "/mappings/lookup", {"externalCodes": ["SM-UNKNOWN"]}),
            ("PATCH", "/mappings/1", {"status": "active"}),
            ("POST", "/mappings/1/reissue", {}),
            ("DELETE", "/mappings/1", None),
            ("POST", "/mappings/batch", {"ids": [1], "action": "delete"}),
        ]
        for method, path, payload in operations:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, f"/api/sms/admin{path}", json=payload)
                self.assertEqual(response.status_code, 401)
        self.assertEqual(self.admin("POST", "/session", json={}).json(), {"ok": True})

    def test_missing_admin_token_disables_management(self):
        with TestClient(self.make_app(replace(self.settings, admin_token=""))) as client:
            response = client.post("/api/sms/admin/session", headers=self.headers, json={})
            self.assertEqual(response.status_code, 503)

    def test_import_verify_and_fetch_keep_supplier_url_private(self):
        code = self.import_card()
        with self.sessions() as session:
            row = session.query(SmsCardMappingModel).one()
            self.assertNotIn("test-token", row.real_card_encrypted)
            self.assertEqual(FernetSecretCipher(self.settings.secret_key).decrypt(row.real_card_encrypted), self.real_card)
        verify = self.client.post("/api/sms/card/verify", json={"cardCode": code.lower().replace("-", "")})
        self.assertEqual(verify.json()["card"], {"code": code, "phone": "+15550001111"})
        self.assertNotIn("test-token", verify.text)
        with patch("askwhy_recharge.app.fetch_sms_text", return_value="您的验证码是 654321") as fetch:
            response = self.client.post("/api/sms/fetch", json={"cardCode": code})
            self.assertTrue(response.json()["ok"])
            self.assertTrue(response.json()["hasSms"])
            self.assertEqual(response.json()["code"], "654321")
            self.assertNotIn("test-token", response.text)
            fetch.assert_called_once_with(
                self.real_card.split("----", 1)[1],
                proxy=self.settings.request_proxy,
                timeout=self.settings.request_timeout_seconds,
                retry_attempts=self.settings.request_retry_attempts,
            )

    def test_import_deduplication_lookup_and_search(self):
        code = self.import_card()
        result = self.admin("POST", "/mappings/import", json={
            "realCards": [self.real_card, self.real_card, "bad-format"],
        }).json()
        self.assertEqual([r["status"] for r in result["results"]], ["exists", "duplicate", "invalid"])
        lookup = self.admin("POST", "/mappings/lookup", json={
            "externalCodes": [code, code.lower(), "SM-UNKNOWN"],
        }).json()
        self.assertEqual(lookup["found"], 1)
        self.assertEqual(lookup["total"], 2)
        self.assertEqual(lookup["results"][0]["realCard"], self.real_card)
        self.assertEqual(self.admin("GET", "/mappings", params={"q": "5550001111"}).json()["count"], 1)

    def test_escaped_sms8_import_is_canonical_and_idempotent(self):
        plain = "+19379369278----https://api.sms8.net/api/record?token=example-token"
        escaped = "\ufeff +19379369278 ---- https\\://api.sms8.net/api/record?token=example-token\\\u00a0"
        result = self.admin("POST", "/mappings/import", json={"realCards":[escaped,plain]}).json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["created"],1)
        self.assertEqual(result["results"][1]["status"],"duplicate")
        with self.sessions() as session:
            row=session.query(SmsCardMappingModel).one()
            self.assertEqual(FernetSecretCipher(self.settings.secret_key).decrypt(row.real_card_encrypted),plain)
        again=self.admin("POST","/mappings/import",json={"realCards":[plain]}).json()
        self.assertEqual(again["created"],0)
        self.assertEqual(again["results"][0]["externalCode"],result["results"][0]["externalCode"])

    def test_sms8_full_fetch_waits_for_code_and_keeps_deduplicated_statistics(self):
        raw="+19379369278----https://api.sms8.net/api/record?token=example-token"
        imported=self.admin("POST","/mappings/import",json={"realCards":[raw]}).json()
        code=imported["results"][0]["externalCode"]
        rid=str(uuid4())
        def response(content):
            body={"code":0,"msg":"success","data":{"code":content,"code_time":"","expired_date":"2099-03-11 00:00:00"}}
            return SimpleNamespace(status_code=200,text=json.dumps(body),headers={"Content-Type":"application/json"})
        def poll(content, round_id=rid):
            with patch("askwhy_recharge.sms_client._resolve_public_address",return_value="93.184.216.34"),patch("askwhy_recharge.sms_client.requests.get",return_value=response(content)):
                return self.client.post("/api/sms/fetch",json={"cardCode":code,"roundId":round_id}).json()
        waiting=poll("")
        self.assertTrue(waiting["ok"])
        self.assertFalse(waiting["hasSms"])
        ordinary=poll("Your service is active.")
        self.assertTrue(ordinary["hasSms"])
        self.assertEqual(ordinary["code"],"")
        self.assertEqual(ordinary["roundOutcome"],"pending")
        received=poll("012345")
        self.assertEqual(received["code"],"012345")
        self.assertEqual(received["roundOutcome"],"code")
        self.assertTrue(poll("012345")["isNew"])
        self.assertFalse(poll("012345",str(uuid4()))["isNew"])
        stats=self.admin("GET","/statistics").json()["summary"]
        self.assertEqual(stats["codeRounds"],1)
        self.assertEqual(stats["uniqueCodeCount"],1)
        self.assertEqual(stats["uniqueSmsCount"],2)
        self.assertNotIn("example-token",json.dumps(received))
        self.assertNotIn('"data"',json.dumps(received))

    def test_pipe_batch_import_ignores_metadata_and_matches_canonical_reimports(self):
        records=[f"555000{i:04d}|https://token.sms666.top/api/get_sms?token=example-{i}" for i in range(125)]
        file_text="国家区号：+1\n"+"\n".join(records)+"\n\n本组万能链接：https://token.sms666.top/group/example"
        with patch("askwhy_recharge.sms_client.requests.get",side_effect=AssertionError("Import must not fetch supplier URLs")):
            result=self.admin("POST","/mappings/import",json={"realCards":[file_text]}).json()
        self.assertTrue(result["ok"])
        self.assertEqual((result["created"],result["total"],result["ignoredLines"]),(125,125,2))
        with self.sessions() as session:
            rows=session.query(SmsCardMappingModel).order_by(SmsCardMappingModel.id).all()
            self.assertEqual(len(rows),125)
            for i,row in enumerate(rows):
                self.assertEqual(row.phone,f"+1555000{i:04d}")
                self.assertEqual(FernetSecretCipher(self.settings.secret_key).decrypt(row.real_card_encrypted),f"+1555000{i:04d}----https://token.sms666.top/api/get_sms?token=example-{i}")
        again=self.admin("POST","/mappings/import",json={"realCards":["+15550000000----https://token.sms666.top/api/get_sms?token=example-0"]}).json()
        self.assertEqual(again["created"],0)
        self.assertEqual(again["results"][0]["externalCode"],result["results"][0]["externalCode"])

    def test_too_many_records_or_metadata_only_file_do_not_write_partial_data(self):
        for cards in (["国家区号：+1"]+[self.real_card]*501,["国家区号：+1","本组万能链接：https://sms.example.invalid/group"]):
            result=self.admin("POST","/mappings/import",json={"realCards":cards}).json()
            self.assertFalse(result["ok"])
            with self.sessions() as session:self.assertEqual(session.query(SmsCardMappingModel).count(),0)

    def test_supplier_failure_is_a_business_error_without_sms_content(self):
        code = self.import_card()
        with patch("askwhy_recharge.app.fetch_sms_text", return_value="<html>request id 12345 secret-token</html>"):
            result = self.client.post("/api/sms/fetch", json={"cardCode": code}).json()
        self.assertFalse(result["ok"])
        self.assertEqual(result["errorCode"], "SUPPLIER_BAD_RESPONSE")
        self.assertNotIn("content", result)
        self.assertNotIn("secret-token", str(result))

    def test_bad_response_can_recover_in_the_same_round_without_false_sms_or_success(self):
        code = self.import_card()
        payload = {"cardCode": code, "roundId": str(uuid4())}
        with patch("askwhy_recharge.app.fetch_sms_text", side_effect=["upstream request id 123456", "暂无短信", "G-012345 est votre code de validation Google."]):
            failed = self.client.post("/api/sms/fetch", json=payload).json()
            self.assertFalse(failed["ok"])
            self.assertTrue(failed["retryable"])
            summary = self.admin("GET", "/statistics").json()["summary"]
            self.assertEqual((summary["uniqueSmsCount"], summary["evaluatedRounds"], summary["queryErrors"]), (0, 0, 1))
            waiting = self.client.post("/api/sms/fetch", json=payload).json()
            self.assertTrue(waiting["ok"])
            self.assertFalse(waiting["hasSms"])
            received = self.client.post("/api/sms/fetch", json=payload).json()
        self.assertEqual((received["ok"], received["code"], received["roundOutcome"]), (True, "012345", "code"))
        summary = self.admin("GET", "/statistics").json()["summary"]
        self.assertEqual((summary["codeRounds"], summary["uniqueCodeCount"], summary["queryErrors"]), (1, 1, 1))

    def test_sms666_openai_chinese_code_is_received_once_without_using_timestamps_as_codes(self):
        self.real_card = "+15550001111----https://token.sms666.top/api/get_sms?token=example-token"
        code = self.import_card()
        content = "您的 OpenAI 验证代码是：012345  2026-12-30 14:28:38\n到期时间：2027-03-11 00:00:00"
        with patch("askwhy_recharge.app.fetch_sms_text", return_value=content):
            response = self.client.post("/api/sms/fetch", json={"cardCode": code, "roundId": str(uuid4())}).json()
            history = self.client.post("/api/sms/fetch", json={"cardCode": code, "roundId": str(uuid4())}).json()
        self.assertTrue(response["ok"])
        self.assertEqual((response["code"], response["content"], response["roundOutcome"]), ("012345", content, "code"))
        self.assertFalse(history["isNew"])
        summary = self.admin("GET", "/statistics").json()["summary"]
        self.assertEqual((summary["codeRounds"], summary["uniqueCodeCount"], summary["queryErrors"]), (1, 1, 0))

    def test_bad_response_recovery_is_bounded_and_does_not_change_legacy_queries(self):
        code = self.import_card()
        payload = {"cardCode": code, "roundId": str(uuid4())}
        with patch("askwhy_recharge.app.fetch_sms_text", return_value="upstream request id 123456") as fetch:
            results = [self.client.post("/api/sms/fetch", json=payload).json() for _ in range(3)]
            self.assertEqual([r["retryable"] for r in results], [True, True, False])
            self.assertFalse(self.client.post("/api/sms/fetch", json=payload).json()["ok"])
            self.assertEqual(fetch.call_count, 3)
            legacy = self.client.post("/api/sms/fetch", json={"cardCode": code}).json()
            self.assertFalse(legacy["retryable"])
        summary = self.admin("GET", "/statistics").json()["summary"]
        self.assertEqual((summary["errorRounds"], summary["evaluatedRounds"], summary["uniqueSmsCount"]), (1, 0, 0))

    def test_fetch_releases_its_transaction_and_rechecks_revocation(self):
        code = self.import_card()
        active_session = self.sessions()
        self.addCleanup(active_session.close)

        def use_session():
            yield active_session

        self.client.app.dependency_overrides[get_db_session] = use_session

        def revoke_during_network_call(*args, **kwargs):
            self.assertFalse(active_session.in_transaction())
            with self.sessions() as session:
                row = session.query(SmsCardMappingModel).one()
                row.status = "reissued"
                session.commit()
            return "验证码 654321"

        with patch("askwhy_recharge.app.fetch_sms_text", side_effect=revoke_during_network_call):
            result = self.client.post("/api/sms/fetch", json={"cardCode": code}).json()
        self.assertFalse(result["ok"])
        self.assertNotIn("content", result)
        self.assertFalse(active_session.in_transaction())

    def test_reimport_returns_current_code_instead_of_reissued_code(self):
        old_code = self.import_card()
        row_id = self.admin("GET", "/mappings").json()["items"][0]["id"]
        current_code = self.admin("POST", f"/mappings/{row_id}/reissue", json={}).json()["externalCode"]
        result = self.admin("POST", "/mappings/import", json={"realCards": [self.real_card]}).json()
        self.assertEqual(result["created"], 0)
        self.assertEqual(result["results"][0]["externalCode"], current_code)
        self.assertNotEqual(current_code, old_code)

    def test_invalid_import_items_and_equivalent_url_formatting(self):
        code = self.import_card()
        result = self.admin("POST", "/mappings/import", json={"realCards": [
            "+15550001111 ---- https://SMS.EXAMPLE.INVALID/query/test-token",
            "bad-phone----https://sms.example.invalid/test",
            "+15550002222----http://127.0.0.1/test",
            "+15550003333----ftp://sms.example.invalid/test",
        ]}).json()
        self.assertEqual([row["status"] for row in result["results"]], ["exists", "invalid", "invalid", "invalid"])
        self.assertEqual(result["results"][0]["externalCode"], code)

    def test_import_database_failure_rolls_back_prior_new_items(self):
        with patch("askwhy_recharge.app._unique_external_code", side_effect=[("SM-TESTA-00001", "SMTESTA00001"), SQLAlchemyError("simulated failure")]):
            result = self.admin("POST", "/mappings/import", json={"realCards": [
                self.real_card, "+15550002222----https://sms.example.invalid/other",
            ]}).json()
        self.assertFalse(result["ok"])
        self.assertIn("回滚", result["message"])
        with self.sessions() as session:
            self.assertEqual(session.query(SmsCardMappingModel).count(), 0)

    def test_paginated_list_and_full_filtered_csv_export(self):
        cipher = FernetSecretCipher(self.settings.secret_key)
        with self.sessions() as session:
            session.add_all([
                SmsCardMappingModel(
                    external_code=f"SM-PAGE-{index:05d}", external_code_norm=f"SMPAGE{index:05d}",
                    real_card_encrypted=cipher.encrypt(self.real_card), real_card_fingerprint=f"test-{index}",
                    phone="+15550001111" if index < 500 else "+15550002222", status="active", note="test",
                ) for index in range(505)
            ])
            session.commit()
        first = self.admin("GET", "/mappings").json()
        last = self.admin("GET", "/mappings", params={"offset": 500}).json()
        self.assertEqual(first["count"], 500)
        self.assertEqual(first["total"], 505)
        self.assertEqual(last["count"], 5)
        self.assertFalse({r["id"] for r in first["items"]} & {r["id"] for r in last["items"]})
        exported = self.admin("GET", "/mappings/export")
        rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 506)
        self.assertEqual(rows[0], ["原码", "映射后码"])
        self.assertEqual(rows[1][0], self.real_card)
        filtered = self.admin("GET", "/mappings/export", params={"q": "5550002222"})
        self.assertEqual(len(list(csv.reader(io.StringIO(filtered.content.decode("utf-8-sig"))))), 6)

    def test_disable_enable_reissue_and_old_code_revocation(self):
        code = self.import_card()
        row_id = self.admin("GET", "/mappings").json()["items"][0]["id"]
        for status, available in [("disabled", False), ("active", True)]:
            self.assertTrue(self.admin("PATCH", f"/mappings/{row_id}", json={"status": status}).json()["ok"])
            self.assertEqual(self.client.post("/api/sms/card/verify", json={"cardCode": code}).json()["ok"], available)
        new_code = self.admin("POST", f"/mappings/{row_id}/reissue", json={}).json()["externalCode"]
        self.assertNotEqual(new_code, code)
        self.assertFalse(self.client.post("/api/sms/card/verify", json={"cardCode": code}).json()["ok"])
        self.assertTrue(self.client.post("/api/sms/card/verify", json={"cardCode": new_code}).json()["ok"])
        self.assertFalse(self.admin("PATCH", f"/mappings/{row_id}", json={"status": "active"}).json()["ok"])
        self.assertFalse(self.admin("POST", f"/mappings/{row_id}/reissue", json={}).json()["ok"])
        self.assertEqual(self.admin("POST", "/mappings/batch", json={"ids": [row_id], "action": "enable"}).json()["affected"], 0)

    def test_batch_operations_and_delete_remain_available(self):
        code = self.import_card()
        row_id = self.admin("GET", "/mappings").json()["items"][0]["id"]
        for action, available in [("disable", False), ("enable", True)]:
            result = self.admin("POST", "/mappings/batch", json={"ids": [row_id], "action": action}).json()
            self.assertEqual(result["affected"], 1)
            self.assertEqual(self.client.post("/api/sms/card/verify", json={"cardCode": code}).json()["ok"], available)
        self.assertTrue(self.admin("DELETE", f"/mappings/{row_id}").json()["ok"])
        self.assertFalse(self.client.post("/api/sms/card/verify", json={"cardCode": code}).json()["ok"])

    def test_initialization_adds_period_index_to_existing_table_idempotently(self):
        index = next(index for index in SmsReceiveRoundModel.__table__.indexes if index.name == "ix_sms_round_created")
        index.drop(bind=self.engine)
        with patch("askwhy_recharge.db._ensure_engine_current"), patch("askwhy_recharge.db.get_engine", return_value=self.engine):
            init_askwhy_db()
            init_askwhy_db()
        self.assertIn("ix_sms_round_created", {item["name"] for item in inspect(self.engine).get_indexes("sms_receive_rounds")})

    def test_initialization_keeps_existing_unrelated_tables(self):
        # 更新应用不会隐式删除已有数据库中的历史表。
        legacy = Table("archived_business", MetaData(), Column("id", Integer, primary_key=True))
        legacy.create(self.engine)
        with (
            patch("askwhy_recharge.db._ensure_engine_current"),
            patch("askwhy_recharge.db.get_engine", return_value=self.engine),
        ):
            init_askwhy_db()
        self.assertEqual(set(inspect(self.engine).get_table_names()), {"sms_card_mappings", "sms_receive_rounds", "sms_receipts", "archived_business"})


if __name__ == "__main__":
    unittest.main()
