"""sms8 的显式协议适配与导入清洗；仅使用虚构 token。"""
from datetime import datetime, timezone
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from askwhy_recharge.sms_client import SmsApiError, fetch_sms_text, parse_sms, split_card, validate_query_url
from askwhy_recharge import sms_client
from test_sms_transport_integration import local_proxy

URL = 'https://api.sms8.net/api/record?token=example-token'
NOW = datetime(2026, 12, 15, 4, tzinfo=timezone.utc)


def envelope(content='', **changes):
    data = {'code': content, 'code_time': '', 'expired_date': '2027-03-11 00:00:00'}
    data.update(changes)
    return json.dumps({'code': 0, 'msg': 'success' if content else 'No verification code', 'data': data})


class PasteCleaningTests(unittest.TestCase):
    def test_scheme_escapes_bom_trailing_slash_and_unicode_whitespace(self):
        for value in (
            '\ufeff +19379369278 ---- https\\://api.sms8.net/api/record?token=example-token\\\u00a0',
            '+19379369278----https:\\/\\/api.sms8.net/api/record?token=example-token',
            '+19379369278----https\\:\\/\\/api.sms8.net/api/record?token=example-token\\',
            '+19379369278----'+URL,
        ):
            with self.subTest(value=value):
                phone, url = split_card(value)
                self.assertEqual(phone, '+19379369278')
                self.assertEqual(validate_query_url(url), URL)
                self.assertEqual(split_card(phone+'----'+url), (phone, url))

    def test_cleaning_does_not_strip_internal_backslashes_or_allow_private_targets(self):
        for value in (
            r'+19379369278----https\://127.0.0.1/path' + '\\',
            r'+19379369278----https\://api.sms8.net\@127.0.0.1/path' + '\\',
            r'+19379369278----https\://api.sms8.net/api/record?token=abc\def' + '\\',
            '+19379369278----https\\://api.sms8.net/api/record?token=abc\u00a0def\\',
        ):
            with self.subTest(value=value), self.assertRaises(SmsApiError):
                validate_query_url(split_card(value)[1])


class Sms8ParsingTests(unittest.TestCase):
    def parse(self, value):
        return parse_sms(value, supplier_url=URL, now=NOW)

    def test_waiting_does_not_extract_status_expiry_or_message_digits(self):
        payload=json.loads(envelope())
        payload['msg']='No verification code, request 123456'
        self.assertEqual(self.parse(json.dumps(payload)), {'hasSms':False,'code':'','content':''})

    def test_code_full_sms_alphanumeric_and_ordinary_message(self):
        for content, code in (
            ('012345', '012345'), ('AB12CD', 'AB12CD'),
            ('Your verification code is 654321', '654321'),
            ('【服务通知】订单编号 12345678', ''), ('Your subscription is active.', ''),
        ):
            with self.subTest(content=content):
                result=self.parse(envelope(content, code_time='2026-12-15 11:59:00'))
                self.assertEqual(result, {'hasSms':True,'code':code,'content':content})

    def test_expiry_uses_beijing_time_and_honors_explicit_offset(self):
        for expiry in ('2026-12-15 12:00:00', '2026-12-15T04:00:00Z', '2026-12-15T12:00:00+08:00'):
            with self.subTest(expiry=expiry), self.assertRaises(SmsApiError) as error:
                self.parse(envelope('123456',expired_date=expiry))
            self.assertEqual(error.exception.code,'SUPPLIER_EXPIRED')
        self.assertFalse(self.parse(envelope(expired_date='2026-12-15 12:00:01'))['hasSms'])

    def test_vendor_errors_never_become_sms_or_leak_vendor_message(self):
        for message, expected in (
            ('Token expired secret-token', 'SUPPLIER_EXPIRED'),
            ('卡密不存在 secret-token', 'SUPPLIER_INVALID'),
            ('参数不能为空 secret-token', 'SUPPLIER_INVALID'),
            ('Invalid token secret-token', 'SUPPLIER_INVALID'),
            ('System failure secret-token request 123456', 'SUPPLIER_UNAVAILABLE'),
        ):
            with self.subTest(message=message), self.assertRaises(SmsApiError) as error:
                self.parse(json.dumps({'code':123456,'msg':message,'data':None}))
            self.assertEqual(error.exception.code,expected)
            self.assertNotIn('secret-token',str(error.exception))

    def test_malformed_json_and_error_bodies_are_rejected(self):
        cases=['', '<html>123456</html>', '[]', 'null', '{}', '{', json.dumps({'code':False,'msg':'ok','data':json.loads(envelope())['data']})]
        for key,value in (('code',None),('code',123456),('code',[]),('expired_date',''),('expired_date','not-a-date')):
            cases.append(envelope(**{key:value}))
        cases.extend((envelope('<html>123456</html>'),envelope('{"code":123456}')))
        for value in cases:
            with self.subTest(value=value),self.assertRaises(SmsApiError) as error:
                self.parse(value)
            self.assertEqual(error.exception.code,'SUPPLIER_BAD_RESPONSE')

    def test_metadata_changes_do_not_change_sms_content_or_replay_identity(self):
        a=self.parse(envelope('123456',code_time='2026-12-15 11:59:00'))
        b=self.parse(envelope('123456',code_time='2026-12-15 11:59:01',expired_date='2027-04-11 00:00:00'))
        self.assertEqual(a,b)
        self.assertEqual(a,self.parse(envelope('123456',code_time=1797307140)))

    def test_json_is_not_enabled_for_other_domains_paths_or_plain_parser(self):
        for url in ('', 'https://api.sms8.net.evil.invalid/api/record', 'https://other.invalid/api/record', 'https://api.sms8.net/other', 'http://api.sms8.net/api/record'):
            with self.subTest(url=url),self.assertRaises(SmsApiError):
                parse_sms(envelope('123456'),supplier_url=url,now=NOW)

    def test_transport_accepts_json_only_for_exact_sms8_endpoint(self):
        response=SimpleNamespace(status_code=200,text=envelope(),headers={'Content-Type':'application/json;charset=utf-8'})
        with patch('askwhy_recharge.sms_client._resolve_public_address',return_value='93.184.216.34'),patch('askwhy_recharge.sms_client.requests.get',return_value=response) as get:
            self.assertEqual(fetch_sms_text(URL),envelope())
            self.assertEqual(get.call_args.kwargs['headers']['Accept'],'application/json')
            with self.assertRaises(SmsApiError):
                fetch_sms_text('https://other.invalid/api/record')

    def test_real_tls_json_response_preserves_host_and_extracts_only_data_code(self):
        real_get = sms_client.requests.get
        with local_proxy(tls=True, body_text=envelope('012345'), content_type='application/json', hostname='api.sms8.net') as (proxy, observed, ca), \
             patch('askwhy_recharge.sms_client._resolve_public_address', return_value='93.184.216.34'), \
             patch('askwhy_recharge.sms_client.requests.get', side_effect=lambda url, **kw: real_get(url, verify=ca, **kw)):
            text = fetch_sms_text(URL, proxy=proxy, timeout=5, retry_attempts=1)
        self.assertEqual(self.parse(text), {'hasSms':True,'code':'012345','content':'012345'})
        self.assertEqual(observed['sni'], ['api.sms8.net'])
        self.assertEqual(observed['connect'], ['CONNECT 93.184.216.34:443 HTTP/1.1'])
        self.assertIn('Host: api.sms8.net', observed['requests'][0][1])
