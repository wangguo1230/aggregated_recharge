"""批次文件格式解析，全部使用虚构资源。"""
import unittest

from askwhy_recharge.sms_client import SmsApiError, split_card, validate_query_url
from askwhy_recharge.sms_import import parse_import_cards


class CardImportParsingTests(unittest.TestCase):
    def test_complete_batch_uses_header_ignores_footer_and_preserves_order(self):
        records=[f'555000{i:04d}|https://token.sms666.top/api/get_sms?token=example-{i}' for i in range(125)]
        text='\ufeff国家区号：+1\r\n'+'\r\n'.join(records)+'\r\n\r\n本组万能链接：https://token.sms666.top/group/example\r\n'
        batch=parse_import_cards([text])
        self.assertEqual(len(batch.cards),125)
        self.assertEqual(batch.ignored_lines,2)
        self.assertEqual([phone for phone,url in batch.cards],[f'+1555000{i:04d}' for i in range(125)])
        self.assertTrue(all(validate_query_url(url)==url for phone,url in batch.cards))

    def test_full_international_and_north_american_country_prefix_not_doubled(self):
        batch=parse_import_cards(['国家区号: +1','5550001111|https://sms.example.invalid/a','15550001111|https://sms.example.invalid/b','+15550001111----https://sms.example.invalid/c'])
        self.assertEqual([x[0] for x in batch.cards],['+15550001111']*3)

    def test_country_context_is_ordered_and_local_to_one_batch(self):
        batch=parse_import_cards(['国家区号：+1','5550001111|https://sms.example.invalid/a','国家区号：+44','7700900123|https://sms.example.invalid/b','国家区号：+1','5550002222|https://sms.example.invalid/c'])
        self.assertEqual([x[0] for x in batch.cards],['+15550001111','+447700900123','+15550002222'])
        self.assertEqual(parse_import_cards(['5550001111|https://sms.example.invalid/a']).cards[0][0],'5550001111')

    def test_first_separator_is_used_when_url_contains_another_separator(self):
        for row in ('5550001111|https://sms.example.invalid/query/example----value','5550001111----https://sms.example.invalid/query/example|value'):
            self.assertEqual(split_card(row)[0],'5550001111')
            self.assertTrue(split_card(row)[1].startswith('https://sms.example.invalid/'))

    def test_unknown_lines_are_visible_as_invalid_records_not_silently_dropped(self):
        batch=parse_import_cards(['国家区号：+1','unexpected vendor explanation','本组万能链接：https://sms.example.invalid/group'])
        self.assertEqual(batch.ignored_lines,2)
        self.assertEqual(batch.cards,[('','')])

    def test_500_resource_limit_excludes_metadata_but_rejects_501(self):
        metadata=['国家区号：+1','本组万能链接：https://sms.example.invalid/group']
        records=['5550001111|https://sms.example.invalid/a']*500
        self.assertEqual(len(parse_import_cards(metadata+records).cards),500)
        with self.assertRaises(SmsApiError):parse_import_cards(metadata+records+records[:1])
        with self.assertRaises(SmsApiError):parse_import_cards(['x'*(2*1024*1024+1)])
