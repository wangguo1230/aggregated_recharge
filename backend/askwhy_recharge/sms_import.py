"""接码导入文本解析：说明行、区号上下文和资源行统一处理。"""

from dataclasses import dataclass
import re

from .sms_client import SmsApiError, split_card


@dataclass
class CardImportBatch:
    cards: list[tuple[str, str]]
    ignored_lines: int = 0


def parse_import_cards(values: list[str]) -> CardImportBatch:
    if sum(len(value) for value in values) > 2 * 1024 * 1024:
        raise SmsApiError("导入文本不能超过 2 MB")
    batch = CardImportBatch([])
    country = ""
    for value in values:
        for raw in value.splitlines():
            line = raw.strip().lstrip("\ufeff").strip()
            if not line:
                continue
            header = re.fullmatch(r"国家区号\s*[:：]\s*(\+[1-9][0-9]{0,2})", line)
            if header:
                country = header.group(1)
                batch.ignored_lines += 1
                continue
            if re.fullmatch(r"本组万能链接\s*[:：]\s*https?://\S+", line):
                batch.ignored_lines += 1
                continue
            phone, url = split_card(line)
            if country and phone.isascii() and phone.isdigit():
                # 北美 11 位完整号码已有国家码；10 位本地号码才需要补 1。
                phone = "+" + phone if country == "+1" and len(phone) == 11 and phone.startswith("1") else country + phone
            batch.cards.append((phone, url))
            if len(batch.cards) > 500:
                raise SmsApiError("单次最多导入 500 条号码，请分批提交")
    return batch
