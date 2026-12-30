"""接码短信查询客户端（出站走 curl_cffi，由后端代理查询供应商）。

接码卡密形如 `手机号----查询URL`（例：`13527097093----https://api.k8sms.com/q/<token>`）。
查询 URL 自带鉴权 token，直接 GET；常规供应商返回纯文本：
- 无短信：形如「没有获取到有效短信，过期时间：2026-07-08 14:34:00」
- 有短信：短信全文（含验证码）

api.sms8.net/api/record 使用显式 JSON 适配，不向其他供应商放开 JSON。

URL 绝不暴露给客户端：仅后端解密后用于出站请求。
"""

from __future__ import annotations

import json
import ipaddress
import logging
import re
import socket
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import BoundedSemaphore
from urllib.parse import urlsplit, urlunsplit

from curl_cffi import CurlError, CurlOpt, ffi, lib, requests

logger = logging.getLogger(__name__)

# 真实接码卡密中手机号与查询 URL 的分隔符。
CARD_SEPARATOR = "----"

_NO_SMS_PATTERN = re.compile(
    r"^(?:(?:没有获取到|未获取到)(?:有效)?短信|暂无短信|无有效短信|无短信|等待短信|"
    r"no (?:valid )?(?:sms|messages?)\b|waiting for (?:sms|messages?)\b)", re.IGNORECASE,
)
_EXPIRED_PATTERN = re.compile(
    r"^(?:(?:错误|error)\s*[:：]\s*)?(?:(?:号码|卡密|查询链接|链接|token)\s*)?"
    r"(?:已过期|已失效|已到期)|^(?:number|link|token)\s+(?:has\s+)?expired\b", re.IGNORECASE,
)
_INVALID_PATTERN = re.compile(
    r"^(?:(?:错误|error)\s*[:：]\s*)?(?:"
    r"(?:号码|卡密|查询链接|链接|token|密钥|凭证).{0,8}(?:不存在|无效|错误)|"
    r"鉴权失败|认证失败|权限不足|invalid\s+(?:token|key|link)|"
    r"(?:token|key|link)\s+(?:is\s+)?invalid|unauthorized|forbidden)", re.IGNORECASE,
)
_ERROR_PATTERN = re.compile(
    r"^(?:error\b|failed\b|service unavailable\b|internal server error\b|"
    r"bad gateway\b|gateway timeout\b|too many requests\b|access denied\b|"
    r"系统错误|系统异常|服务器错误|服务器异常|请求失败|请求过于频繁|接口异常)", re.IGNORECASE,
)
_HTML_PATTERN = re.compile(r"<!doctype\b|</?[a-z][^>]*>", re.IGNORECASE)
_EXPIRY_PATTERN = re.compile(r"(?:过期|到期)时间\s*[:：]\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_BEIJING = timezone(timedelta(hours=8))
_MAX_TEXT_LENGTH = 16_000
# 此上限小于客户请求的 30 秒超时；多次尝试共享同一个预算。
_MAX_REQUEST_SECONDS = 25
_DNS_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sms-dns")
_DNS_SLOTS = BoundedSemaphore(4)

# 有标签的验证码优先提取，避免把订单号、日期和错误编号当作验证码。
_CODE_VALUE = r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,8})(?![A-Za-z0-9/:-])"
_CODE_LABEL = r"(?:verification\s+code|security\s+code|one[- ]time\s+(?:code|password)|验证(?:代码|码)|校验码|动态码|otp|code)"
_LABEL_BEFORE_CODE = re.compile(
    _CODE_LABEL + r"\s*(?:(?:is|为|是)\s*)?[:：=]?\s*[\[【(（]?\s*(?:G-)?" + _CODE_VALUE,
    re.IGNORECASE,
)
_LABEL_AFTER_CODE = re.compile(
    _CODE_VALUE + r"\s*(?:is\s+your|[为是](?:您|你)?的?)\s*(?:Google\s*)?" + _CODE_LABEL, re.IGNORECASE,
)
_BARE_CODE = re.compile(r"[0-9]{4,8}")
# 展示和去重仍使用原文；仅在识别时统一全角字符并移除短信常见的方向/零宽标记。
_SMS_FORMAT_MARKS = dict.fromkeys(map(ord, "\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"))
_GOOGLE_LOCALIZED_CODE = re.compile(
    r"^G-([0-9]{6})(?![A-Za-z0-9/:-])\s+(?:"
    r"(?:est votre|es tu|es su|é seu|é o seu)\s+(?:code|código)\s+(?:de\s+)?(?:validation|vérification|verificación|verificação)\s+(?:d[eo]\s+)?Google\b|"
    r"(?:adalah kode verifikasi|là mã xác minh)\s+Google\b"
    r")", re.IGNORECASE,
)


class SmsApiError(RuntimeError):
    """接码查询异常（网络/解析层面）。"""

    def __init__(self, message: str, code: str = "SUPPLIER_ERROR") -> None:
        super().__init__(message)
        self.code = code


def split_card(real_card: str) -> tuple[str, str]:
    """拆解真实接码卡密为 (手机号, 查询URL)；格式非法返回 ("", "")。"""

    text = str(real_card or "").strip().lstrip("\ufeff").strip()
    parts = re.split(r"----|\|", text, maxsplit=1)
    if len(parts) != 2:
        return "", ""
    phone, url = parts
    url = url.strip().lstrip("\ufeff").strip().rstrip("\\").rstrip()
    # 只恢复协议分隔符的粘贴转义；不删除主机、路径、参数内部的反斜杠。
    url = re.sub(r"^(https?)\\?:(?:\\?/){2}", lambda match: match.group(1).lower() + "://", url, flags=re.IGNORECASE)
    return phone.strip(), url


def _is_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not ip.is_global or ip.is_multicast:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in ipaddress.IPv6Network("64:ff9b:1::/48"):
            return False
        if ip in ipaddress.IPv6Network("64:ff9b::/96") and not ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF).is_global:
            return False
        embedded = ip.ipv4_mapped or ip.sixtofour
        if embedded and not embedded.is_global:
            return False
        if ip.teredo and not all(part.is_global for part in ip.teredo):
            return False
    return True


def validate_query_url(url: str) -> str:
    """验证并规范化 HTTP(S) 查询地址；不在导入阶段进行网络请求。"""

    target = str(url or "").strip()
    try:
        parsed = urlsplit(target)
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (
            not target or len(target) > 2048 or any(ord(char) <= 32 or char.isspace() for char in target)
            or "\\" in target or parsed.scheme not in ("http", "https")
            or not host or parsed.username is not None or parsed.password is not None or parsed.fragment
            or parsed.port not in (None, 80, 443)
            or host == "localhost" or host.endswith((".localhost", ".local", ".internal"))
        ):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if not re.fullmatch(r"[a-z0-9.-]+", host):
                raise ValueError
        else:
            if not _is_public_address(host):
                raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if parsed.port is not None:
            authority += f":{parsed.port}"
        return urlunsplit((parsed.scheme, authority, parsed.path or "/", parsed.query, ""))
    except (ValueError, UnicodeError):
        raise SmsApiError("查询地址必须为不含账号、片段或内网目标的 HTTP(S) 公网地址（80/443 端口）", "SUPPLIER_INVALID") from None


def _resolve_public_address(host: str, port: int, timeout: float) -> str:
    if not _DNS_SLOTS.acquire(blocking=False):
        raise SmsApiError("接码查询繁忙，请稍后重试", "SUPPLIER_UNAVAILABLE")
    try:
        future = _DNS_POOL.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except RuntimeError:
        _DNS_SLOTS.release()
        raise SmsApiError("接码查询暂时不可用，请稍后重试", "SUPPLIER_UNAVAILABLE") from None
    future.add_done_callback(lambda _: _DNS_SLOTS.release())
    try:
        records = future.result(timeout=min(3, max(0.001, timeout)))
    except (OSError, FutureTimeout):
        future.cancel()
        raise SmsApiError("接码供应商地址暂时无法解析，请稍后重试", "SUPPLIER_UNAVAILABLE") from None
    addresses = sorted({record[4][0] for record in records})
    if not addresses or not all(_is_public_address(address) for address in addresses):
        raise SmsApiError("接码查询地址指向非公网目标，请联系管理员", "SUPPLIER_INVALID")
    return addresses[0]


@contextmanager
def _connection_options(rule: str, proxy: str):
    # curl_cffi 不会将 CONNECT_TO 的 Python 列表转成 curl_slist。
    # 同步 requests.get 关闭其 Curl 句柄后，才释放这份原生列表。
    entries = lib.curl_slist_append(ffi.NULL, rule.encode("ascii"))
    if entries == ffi.NULL:
        raise SmsApiError("接码服务暂时异常，请联系管理员", "SMS_CLIENT_ERROR")
    try:
        yield {
            CurlOpt.CONNECT_TO: entries,
            CurlOpt.PROXY: proxy.encode("utf-8"),
            CurlOpt.NOPROXY: b"",  # 配置代理不受环境 NO_PROXY 绕过。
        }
    finally:
        lib.curl_slist_free_all(entries)


def _is_sms8_url(url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https" and (parsed.hostname or "").lower().rstrip(".") == "api.sms8.net"
        and parsed.port in (None, 443) and parsed.path == "/api/record"
        and parsed.username is None and parsed.password is None and not parsed.fragment
    )


def fetch_sms_text(
    url: str,
    *,
    proxy: str = "",
    timeout: int = 30,
    retry_attempts: int = 2,
    retry_interval_seconds: float = 1.5,
) -> str:
    """接受纯文本或已适配供应商的 JSON；重试共享预算，不输出查询 URL。"""

    target = validate_query_url(url)
    proxies = {"http": proxy, "https": proxy} if proxy else None
    attempts = min(3, max(1, int(retry_attempts)))
    deadline = time.monotonic() + min(_MAX_REQUEST_SECONDS, max(1, timeout))
    parsed = urlsplit(target)
    sms8 = _is_sms8_url(target)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    address = _resolve_public_address(host, port, deadline - time.monotonic())
    target_host = f"[{host}]" if ":" in host else host
    target_address = f"[{address}]" if ":" in address else address
    # 固定已检查的公网 IP，避免 DNS 二次解析；保留原始 Host、SNI 和证书验证。
    # HTTP 代理也会使用指向该 IP 的 CONNECT 隧道：
    # https://curl.se/libcurl/c/CURLOPT_CONNECT_TO.html
    connection_rule = f"{target_host}:{port}:{target_address}:{port}"
    last_error = SmsApiError("接码供应商暂时无法连接，请稍后重试", "SUPPLIER_UNAVAILABLE")
    for attempt in range(1, attempts + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        started = time.monotonic()
        try:
            with _connection_options(connection_rule, proxy) as curl_options:
                response = requests.get(
                    target,
                    headers={"Accept": "application/json" if sms8 else "text/plain"},
                    proxies=proxies,
                    curl_options=curl_options,
                    timeout=remaining,
                    allow_redirects=False,
                )
        except SmsApiError:
            raise
        except (CurlError, OSError) as exc:
            # 异常字符串可能包含带鉴权 token 的 URL，仅记录异常类型。
            logger.warning("接码请求异常 attempt=%s/%s type=%s", attempt, attempts, type(exc).__name__)
        except Exception as exc:  # 参数或程序异常不伪装成供应商断网，也不重试。
            logger.error("接码客户端内部异常 type=%s", type(exc).__name__)
            raise SmsApiError("接码服务暂时异常，请联系管理员", "SMS_CLIENT_ERROR") from None
        else:
            elapsed = round(time.monotonic() - started, 3)
            logger.info("接码请求完成 status=%s %ss", response.status_code, elapsed)
            if response.status_code in (401, 403):
                raise SmsApiError("接码供应商鉴权失败，请联系管理员", "SUPPLIER_UNAUTHORIZED")
            if response.status_code in (404, 410):
                raise SmsApiError("接码查询地址已失效，请联系管理员", "SUPPLIER_INVALID")
            if 200 <= response.status_code < 300:
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                allowed_types = ("text/plain", "application/json") if sms8 else ("text/plain",)
                if content_type and content_type not in allowed_types:
                    raise SmsApiError("接码供应商返回了非短信响应，请稍后重试", "SUPPLIER_BAD_RESPONSE")
                text = response.text or ""
                if len(text) > _MAX_TEXT_LENGTH:
                    raise SmsApiError("接码供应商响应过长，请联系管理员", "SUPPLIER_BAD_RESPONSE")
                return text
            last_error = SmsApiError("接码供应商暂时不可用，请稍后重试", "SUPPLIER_UNAVAILABLE")
            if response.status_code != 429 and response.status_code < 500:
                raise last_error
        if attempt < attempts:
            delay = min(max(0, retry_interval_seconds), max(0, deadline - time.monotonic()))
            if delay:
                time.sleep(delay)
    raise last_error


def parse_sms(text: str, *, now: datetime | None = None, supplier_url: str = "") -> dict:
    sms8 = bool(supplier_url and _is_sms8_url(supplier_url))
    try:
        if sms8:
            return _parse_sms8(text, now=now)
        return _parse_text_sms(text, now=now)
    except SmsApiError as exc:
        if exc.code == "SUPPLIER_BAD_RESPONSE":
            # 仅记录结构特征；不保存短信、验证码、手机号、URL 或供应商 token。
            sample = str(text or "")[:_MAX_TEXT_LENGTH + 1]
            logger.warning(
                "接码响应无法解析 adapter=%s length=%s html=%s structured=%s google=%s label=%s format_marks=%s",
                "sms8" if sms8 else "text", len(sample), bool(_HTML_PATTERN.search(sample)),
                sample.lstrip("\ufeff \r\n\t").startswith(("{", "[")),
                bool(re.search(r"\bGoogle\b", sample, re.IGNORECASE)),
                bool(re.search(_CODE_LABEL, sample, re.IGNORECASE)),
                any(ord(char) in _SMS_FORMAT_MARKS for char in sample),
            )
        raise


def _parse_supplier_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise SmsApiError("接码供应商时间格式异常，请联系管理员", "SUPPLIER_BAD_RESPONSE") from None
    return parsed.replace(tzinfo=_BEIJING) if parsed.tzinfo is None else parsed


def _parse_sms8(text: str, *, now: datetime | None = None) -> dict:
    if len(text) > _MAX_TEXT_LENGTH:
        raise SmsApiError("接码供应商响应过长，请联系管理员", "SUPPLIER_BAD_RESPONSE")
    try:
        payload = json.loads(text.strip().lstrip("\ufeff"))
    except (ValueError, TypeError):
        raise SmsApiError("接码供应商响应格式异常，请联系管理员", "SUPPLIER_BAD_RESPONSE") from None
    if not isinstance(payload, dict) or type(payload.get("code")) is not int or not isinstance(payload.get("msg"), str):
        raise SmsApiError("接码供应商响应格式异常，请联系管理员", "SUPPLIER_BAD_RESPONSE")
    message = payload["msg"].strip()
    # msg 仅用于识别错误，绝不拼进短信正文或直接返回给客户。
    if _EXPIRED_PATTERN.search(message) or re.search(r"已过期|已到期|\bexpired\b", message, re.IGNORECASE):
        raise SmsApiError("接码号码已过期，请联系管理员", "SUPPLIER_EXPIRED")
    if _INVALID_PATTERN.search(message) or re.search(
        r"(?:token|key|credential|link|参数|卡密|凭证|链接|号码).{0,30}(?:不存在|无效|为空|错误|失效|not exist|not found|missing|invalid)|unauthorized|forbidden",
        message, re.IGNORECASE,
    ):
        raise SmsApiError("接码查询凭证无效，请联系管理员", "SUPPLIER_INVALID")
    if payload["code"] != 0:
        raise SmsApiError("接码供应商暂时不可用，请稍后重试", "SUPPLIER_UNAVAILABLE")
    data = payload.get("data")
    if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in ("code", "expired_date")):
        raise SmsApiError("接码供应商响应格式异常，请联系管理员", "SUPPLIER_BAD_RESPONSE")
    current = now or datetime.now(_BEIJING)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_BEIJING)
    if _parse_supplier_time(data["expired_date"]) <= current:
        raise SmsApiError("接码号码已过期，请联系管理员", "SUPPLIER_EXPIRED")
    # code_time 是元数据，不进入正文；供应商改变其时间表示不会改变短信指纹。
    content = data["code"].strip()
    if re.fullmatch(r"[A-Za-z0-9]{4,8}", content) and any(char.isdigit() for char in content):
        return {"hasSms": True, "code": content, "content": content}
    return _parse_text_sms(content, now=current, allow_unsigned=True)


def _parse_text_sms(text: str, *, now: datetime | None = None, allow_unsigned: bool = False) -> dict:
    """解析接码响应文本，返回 {hasSms, code, content}。

    已知等待状态返回空结果；错误、过期和无法识别的响应抛出脱敏异常。
    纯文本协议无法验证任意正文是否来自短信，因此只接受明确验证码或短信格式。
    """

    content = str(text or "").strip().lstrip("\ufeff").strip()
    empty = {"hasSms": False, "code": "", "content": ""}
    if not content:
        return empty
    matching_text = unicodedata.normalize("NFKC", content).translate(_SMS_FORMAT_MARKS)
    if not matching_text.strip():
        return empty
    if len(content) > _MAX_TEXT_LENGTH or _HTML_PATTERN.search(matching_text):
        raise SmsApiError("接码供应商返回了非短信响应，请稍后重试", "SUPPLIER_BAD_RESPONSE")
    try:
        structured = json.loads(matching_text)
    except (ValueError, TypeError):
        pass
    else:
        if isinstance(structured, (dict, list)):
            raise SmsApiError("接码供应商返回了非短信响应，请稍后重试", "SUPPLIER_BAD_RESPONSE")

    status_text = re.sub(
        r"^(?:【[^】\r\n]+】|\[\d{4}-\d{2}-\d{2}[T ][\d:.+ -]+\]|\[(?:error|错误|失败)\])\s*",
        "", matching_text, flags=re.IGNORECASE,
    )
    if _EXPIRED_PATTERN.search(status_text):
        raise SmsApiError("接码号码已过期，请联系管理员", "SUPPLIER_EXPIRED")
    if _INVALID_PATTERN.search(status_text):
        raise SmsApiError("接码查询凭证无效，请联系管理员", "SUPPLIER_INVALID")
    if _ERROR_PATTERN.search(status_text) or re.match(
        r"^(?:【(?:错误|失败)】|\[(?:error|错误|失败)\])", content, re.IGNORECASE,
    ):
        raise SmsApiError("接码供应商暂时不可用，请稍后重试", "SUPPLIER_UNAVAILABLE")
    if _NO_SMS_PATTERN.search(status_text):
        expiry = _EXPIRY_PATTERN.search(status_text)
        if expiry:
            try:
                expires_at = datetime.strptime(expiry.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=_BEIJING)
            except ValueError:
                raise SmsApiError("接码供应商有效期格式异常，请联系管理员", "SUPPLIER_BAD_RESPONSE") from None
            current = now or datetime.now(_BEIJING)
            if current.tzinfo is None:
                current = current.replace(tzinfo=_BEIJING)
            if expires_at <= current:
                raise SmsApiError("接码号码已过期，请联系管理员", "SUPPLIER_EXPIRED")
        return empty

    code = ""
    for pattern in (_LABEL_BEFORE_CODE, _LABEL_AFTER_CODE, _GOOGLE_LOCALIZED_CODE):
        match = pattern.search(matching_text)
        if match and any(char.isdigit() for char in match.group(1)):
            code = match.group(1)
            break
    if not code and _BARE_CODE.fullmatch(matching_text):
        code = matching_text

    # 带短信签名或供应商时间戳的非验证码短信可以展示，但不猜测其中的数字。
    has_sms_format = bool(re.match(r"^(?:【[^】\r\n]+】|\[\d{4}-\d{2}-\d{2}[T ])", content))
    if not code and not has_sms_format and not allow_unsigned:
        raise SmsApiError("接码供应商响应无法识别，请联系管理员", "SUPPLIER_BAD_RESPONSE")
    return {"hasSms": True, "code": code, "content": content}
