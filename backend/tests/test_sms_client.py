"""覆盖供应商错误、短信格式与总超时预算，不访问真实供应商。"""

from datetime import datetime, timezone
from types import SimpleNamespace
import socket
import unittest
from unittest.mock import patch

from curl_cffi import Curl, CurlOpt, ffi

from askwhy_recharge.sms_client import SmsApiError, fetch_sms_text, parse_sms, validate_query_url


def response(status=200, text="验证码：654321", content_type="text/plain; charset=utf-8"):
    return SimpleNamespace(status_code=status, text=text, headers={"Content-Type": content_type})


class SmsParsingTests(unittest.TestCase):
    def test_chinese_verification_code_phrase_with_supplier_timestamps(self):
        content = "您的 OpenAI 验证代码是：012345  2026-12-30 14:28:38\n到期时间：2027-03-11 00:00:00"
        self.assertEqual(parse_sms(content), {"hasSms": True, "code": "012345", "content": content})
        for text in ("您的验证代码为：012345", "012345 是您的验证代码", "Your code:012345"):
            with self.subTest(text=text):
                self.assertEqual(parse_sms(text)["code"], "012345")

    def test_verification_code_request_ids_and_timestamp_only_text_are_not_codes(self):
        for text in ("验证代码请求编号 123456", "验证代码查询失败，错误编号 123456", "到期时间：2027-03-11 00:00:00"):
            with self.subTest(text=text), self.assertRaises(SmsApiError):
                parse_sms(text)

    def test_verification_label_wins_over_order_number_and_timestamp(self):
        cases = [
            ("[2026-06-09 21:35:10] 您的验证码是 654321", "654321"),
            ("订单编号 12345678，验证码 654321", "654321"),
            ("Your verification code is AB12CD", "AB12CD"),
            ("Your code:123456", "123456"),
            ("654321 is your verification code", "654321"),
            ("G-654321 is your Google verification code.", "654321"),
            ("G-012345 是您的 Google 验证码。", "012345"),
            ("G-123456 是你的Google验证码。请勿转发", "123456"),
            ("Your Google verification code is G-012345", "012345"),
            ("验证码：【012345】请勿泄露", "012345"),
            ("654321", "654321"),
        ]
        for text, code in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_sms(text), {"hasSms": True, "code": code, "content": text})

    def test_known_waiting_states_are_not_messages(self):
        for text in ("", "暂无短信", "No SMS available", "没有获取到有效短信，过期时间：2099-07-08 14:34:00"):
            with self.subTest(text=text):
                self.assertEqual(parse_sms(text), {"hasSms": False, "code": "", "content": ""})

    def test_unicode_formatting_and_fullwidth_codes_preserve_original_content(self):
        for text in (
            "\u200eG-\u2066012345\u2069 is your Google verification code.",
            "Ｇ－０１２３４５ 是您的 Google 验证码。",
            "Your verification code is \u200b012345",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_sms(text), {"hasSms": True, "code": "012345", "content": text})
        self.assertFalse(parse_sms("\u200e暂无短信")["hasSms"])

    def test_localized_google_templates_require_the_full_verification_phrase(self):
        for text in (
            "G-012345 est votre code de validation Google.",
            "G-012345 es tu código de verificación de Google.",
            "G-012345 é seu código de verificação do Google.",
            "G-012345 adalah kode verifikasi Google.",
            "G-012345 là mã xác minh Google.",
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_sms(text)["code"], "012345")
        for text in ("G-012345 Google request ID", "G-012345 Google", "Google request ID G-012345"):
            with self.subTest(text=text), self.assertRaises(SmsApiError):
                parse_sms(text)

    def test_normalization_does_not_turn_error_or_structured_bodies_into_codes(self):
        for text in (
            "\u200eError: code 123456", "＜html＞verification code 123456＜/html＞",
            '｛"code"："123456"｝', "\u200eInvalid token secret-token",
        ):
            with self.subTest(text=text), self.assertRaises(SmsApiError):
                parse_sms(text)

    def test_parse_diagnostics_never_log_body_code_phone_or_url(self):
        text = "Google request 012345 +15550001111 https://sms.invalid/?token=secret-token \u200e"
        with self.assertLogs("askwhy_recharge.sms_client", level="WARNING") as logs:
            with self.assertRaises(SmsApiError):
                parse_sms(text, supplier_url="https://sms.invalid/?token=secret-token")
        output = "\n".join(logs.output)
        for secret in (text, "012345", "15550001111", "sms.invalid", "secret-token"):
            self.assertNotIn(secret, output)
        self.assertIn("google=True", output)
        self.assertIn("format_marks=True", output)

    def test_supplier_errors_and_unknown_bodies_are_rejected(self):
        for text, code in [
            ("号码已过期，请续费", "SUPPLIER_EXPIRED"),
            ("【系统提示】号码已过期，请续费", "SUPPLIER_EXPIRED"),
            ("[ERROR] code:12345", "SUPPLIER_UNAVAILABLE"),
            ("Invalid token secret-token", "SUPPLIER_INVALID"),
            ("Service unavailable. request id 12345", "SUPPLIER_UNAVAILABLE"),
            ("<html>request id 12345</html>", "SUPPLIER_BAD_RESPONSE"),
            ('{"success":false,"code":12345}', "SUPPLIER_BAD_RESPONSE"),
            ("upstream request id 12345", "SUPPLIER_BAD_RESPONSE"),
            ("Google request ID G-123456", "SUPPLIER_BAD_RESPONSE"),
            ("HTTP500", "SUPPLIER_BAD_RESPONSE"),
            ("ERROR404", "SUPPLIER_BAD_RESPONSE"),
            ("没有获取到授权 token", "SUPPLIER_BAD_RESPONSE"),
            ("2099-07-08 14:34:00", "SUPPLIER_BAD_RESPONSE"),
            ("x" * 16001, "SUPPLIER_BAD_RESPONSE"),
        ]:
            with self.subTest(text=text[:80]):
                with self.assertRaises(SmsApiError) as error:
                    parse_sms(text)
                self.assertEqual(error.exception.code, code)
                self.assertNotIn("secret-token", str(error.exception))

    def test_expiry_in_waiting_response_uses_beijing_time(self):
        text = "没有获取到有效短信，过期时间：2026-12-04 12:00:00"
        self.assertFalse(parse_sms(text, now=datetime(2026, 12, 4, 3, 59, tzinfo=timezone.utc))["hasSms"])
        with self.assertRaises(SmsApiError) as error:
            parse_sms(text, now=datetime(2026, 12, 4, 4, 0, tzinfo=timezone.utc))
        self.assertEqual(error.exception.code, "SUPPLIER_EXPIRED")

    def test_non_code_sms_does_not_guess_numbers(self):
        for text in ("【服务提醒】您的服务已开通", "【订单】订单编号 12345678", "[2026-06-09 21:35:10] 您有一条新消息"):
            with self.subTest(text=text):
                self.assertEqual(parse_sms(text), {"hasSms": True, "code": "", "content": text})


class SmsTransportTests(unittest.TestCase):
    def setUp(self):
        resolver = patch("askwhy_recharge.sms_client._resolve_public_address", return_value="93.184.216.34")
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_http_errors_never_become_sms_and_permanent_failures_are_not_retried(self):
        for status in (302, 401, 403, 404, 410, 429, 500, 503):
            with self.subTest(status=status), patch(
                "askwhy_recharge.sms_client.requests.get",
                return_value=response(status, "<html>request id 12345, secret-token</html>"),
            ) as get, patch("askwhy_recharge.sms_client.time.sleep"):
                with self.assertRaises(SmsApiError) as error:
                    fetch_sms_text("https://sms.example.invalid/secret-token")
                self.assertNotIn("secret-token", str(error.exception))
                self.assertEqual(get.call_count, 2 if status == 429 or status >= 500 else 1)
                self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_successful_html_and_json_responses_are_rejected(self):
        for content_type in ("text/html", "application/json"):
            with self.subTest(content_type=content_type), patch(
                "askwhy_recharge.sms_client.requests.get", return_value=response(content_type=content_type),
            ):
                with self.assertRaises(SmsApiError) as error:
                    fetch_sms_text("https://sms.example.invalid/test")
                self.assertEqual(error.exception.code, "SUPPLIER_BAD_RESPONSE")

    def test_transient_http_error_can_recover(self):
        with patch("askwhy_recharge.sms_client.requests.get", side_effect=[response(503), response()]) as get:
            text = fetch_sms_text("https://sms.example.invalid/test", retry_interval_seconds=0)
        self.assertEqual(parse_sms(text)["code"], "654321")
        self.assertEqual(get.call_count, 2)

    def test_network_errors_do_not_leak_url_in_api_error_or_logs(self):
        with patch("askwhy_recharge.sms_client.requests.get", side_effect=OSError("https://sms.example.invalid/secret-token")), \
             self.assertLogs("askwhy_recharge.sms_client", level="WARNING") as logs:
            with self.assertRaises(SmsApiError) as error:
                fetch_sms_text("https://sms.example.invalid/secret-token", retry_interval_seconds=0)
        self.assertNotIn("secret-token", str(error.exception))
        self.assertNotIn("secret-token", "\n".join(logs.output))

    def test_retries_share_a_budget_smaller_than_browser_timeout(self):
        elapsed = [0.0]

        def slow_failure(*args, **kwargs):
            elapsed[0] += kwargs["timeout"]
            raise TimeoutError("a simulated slow supplier")

        with patch("askwhy_recharge.sms_client.time.monotonic", side_effect=lambda: elapsed[0]), \
             patch("askwhy_recharge.sms_client.requests.get", side_effect=slow_failure) as get:
            with self.assertRaises(SmsApiError):
                fetch_sms_text("https://sms.example.invalid/test", timeout=60, retry_attempts=10)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(elapsed[0], 25)

    def test_programming_errors_are_not_retried_or_reported_as_supplier_network_errors(self):
        with patch("askwhy_recharge.sms_client.requests.get", side_effect=TypeError("secret-token")) as get, \
             self.assertLogs("askwhy_recharge.sms_client", level="ERROR") as logs:
            with self.assertRaises(SmsApiError) as error:
                fetch_sms_text("https://sms.example.invalid/secret-token")
        self.assertEqual(error.exception.code, "SMS_CLIENT_ERROR")
        self.assertEqual(get.call_count, 1)
        self.assertNotIn("secret-token", str(error.exception))
        self.assertNotIn("secret-token", "\n".join(logs.output))


class SmsUrlTests(unittest.TestCase):
    def test_unsafe_schemes_authorities_and_private_literals_are_rejected(self):
        for url in (
            "ftp://sms.example.invalid/test", "file:///etc/passwd", "http://127.0.0.1/test",
            "http://[::1]/test", "http://169.254.169.254/latest", "http://10.0.0.1/test",
            "http://[64:ff9b::7f00:1]/test", "http://[2002:7f00:1::]/test",
            "http://localhost/test", "http://service.internal/test", "http://sms.example.invalid:8080/test",
            "https://user:password@sms.example.invalid/test", "https://sms.example.invalid/test#fragment",
            "http://sms.example.invalid\\@127.0.0.1/", "https://sms.example.invalid/\nsecret",
        ):
            with self.subTest(url=url), self.assertRaises(SmsApiError):
                validate_query_url(url)
        self.assertEqual(validate_query_url("https://SMS.Example.Invalid/test"), "https://sms.example.invalid/test")

    def test_dns_private_or_mixed_targets_are_rejected_before_http(self):
        for addresses in (["127.0.0.1"], ["93.184.216.34", "10.0.0.1"], ["::1"]):
            records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses]
            with self.subTest(addresses=addresses), patch("askwhy_recharge.sms_client.socket.getaddrinfo", return_value=records), \
                 patch("askwhy_recharge.sms_client.requests.get") as get:
                with self.assertRaises(SmsApiError) as error:
                    fetch_sms_text("https://sms.example.invalid/test")
                self.assertEqual(error.exception.code, "SUPPLIER_INVALID")
                get.assert_not_called()

    def test_public_dns_is_pinned_and_environment_proxies_are_not_inherited(self):
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        rules = []
        def real_option_check(*args, **kwargs):
            options = kwargs["curl_options"]
            rules.append(ffi.string(options[CurlOpt.CONNECT_TO].data))
            curl = Curl()
            try:
                for option, value in options.items():
                    curl.setopt(option, value)
            finally:
                curl.close()
            self.assertEqual(options[CurlOpt.PROXY], b"")
            self.assertEqual(options[CurlOpt.NOPROXY], b"")
            return response()
        with patch("askwhy_recharge.sms_client.socket.getaddrinfo", return_value=records) as dns, \
             patch("askwhy_recharge.sms_client.requests.get", side_effect=real_option_check) as get:
            fetch_sms_text("https://sms.example.invalid/test")
        self.assertEqual(dns.call_count, 1)
        self.assertEqual(rules, [b"sms.example.invalid:443:93.184.216.34:443"])
        self.assertFalse(get.call_args.kwargs["allow_redirects"])


if __name__ == "__main__":
    unittest.main()
