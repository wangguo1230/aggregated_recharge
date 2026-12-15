"""使用真实 curl_cffi、回环代理和本地 TLS 验证连接参数，不访问供应商。"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import socketserver
import ssl
import tempfile
import threading
import unittest
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from askwhy_recharge import sms_client
from askwhy_recharge.sms_client import SmsApiError, fetch_sms_text


@contextmanager
def local_proxy(tls=False, body_text="验证码 654321", content_type="text/plain", hostname="sms.example.invalid"):
    observed = {"connect": [], "requests": [], "sni": []}
    with tempfile.TemporaryDirectory(prefix="sms-tls-test-") as directory:
        context = None
        ca = Path(directory) / "ca.pem"
        if tls:
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
            now = datetime.now(timezone.utc)
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
                .sign(key, hashes.SHA256()))
            ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            key_file = Path(directory) / "key.pem"
            key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(ca), str(key_file))
            context.set_servername_callback(lambda connection, name, ctx: observed["sni"].append(name))

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.connection.settimeout(5)
                observed["connect"].append(self.rfile.readline().decode().strip())
                while self.rfile.readline().strip(): pass
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                connection = self.connection
                if context:
                    try:
                        connection = context.wrap_socket(connection, server_side=True)
                    except ssl.SSLError:
                        return
                stream = connection.makefile("rb") if context else self.rfile
                try:
                    request = stream.readline().decode().strip()
                    if not request: return
                    headers = []
                    while line := stream.readline().strip():
                        headers.append(line.decode())
                    observed["requests"].append((request, headers))
                    body = body_text.encode()
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + content_type.encode() + b"; charset=utf-8\r\nConnection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                except OSError:
                    # 客户端拒绝测试证书后可能在 TLS 握手完成与 HTTP 发送之间断开。
                    if not context: raise
                finally:
                    if context:
                        stream.close()
                        connection.close()


        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
        server = Server(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}", observed, str(ca)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class SmsRealTransportTests(unittest.TestCase):
    def test_http_proxy_connects_to_pinned_ip_and_preserves_host(self):
        with local_proxy() as (proxy, observed, _), \
             patch("askwhy_recharge.sms_client._resolve_public_address", return_value="93.184.216.34"), \
             patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}):
            result = fetch_sms_text("http://sms.example.invalid/private-token", proxy=proxy, timeout=5, retry_attempts=1)
        self.assertEqual(result, "验证码 654321")
        self.assertEqual(observed["connect"], ["CONNECT 93.184.216.34:80 HTTP/1.1"])
        self.assertEqual(observed["requests"][0][0], "GET /private-token HTTP/1.1")
        self.assertIn("Host: sms.example.invalid", observed["requests"][0][1])

    def test_https_proxy_preserves_sni_and_verifies_original_hostname(self):
        real_get = sms_client.requests.get
        with local_proxy(tls=True) as (proxy, observed, ca), \
             patch("askwhy_recharge.sms_client._resolve_public_address", return_value="93.184.216.34"), \
             patch("askwhy_recharge.sms_client.requests.get", side_effect=lambda url, **kw: real_get(url, verify=ca, **kw)):
            result = fetch_sms_text("https://sms.example.invalid/private-token", proxy=proxy, timeout=5, retry_attempts=1)
        self.assertEqual(result, "验证码 654321")
        self.assertEqual(observed["connect"], ["CONNECT 93.184.216.34:443 HTTP/1.1"])
        self.assertEqual(observed["sni"], ["sms.example.invalid"])
        self.assertIn("Host: sms.example.invalid", observed["requests"][0][1])

    def test_https_proxy_rejects_certificate_for_another_hostname(self):
        real_get = sms_client.requests.get
        with local_proxy(tls=True) as (proxy, observed, ca), \
             patch("askwhy_recharge.sms_client._resolve_public_address", return_value="93.184.216.34"), \
             patch("askwhy_recharge.sms_client.requests.get", side_effect=lambda url, **kw: real_get(url, verify=ca, **kw)):
            with self.assertRaises(SmsApiError) as error:
                fetch_sms_text("https://other.example.invalid/private-token", proxy=proxy, timeout=5, retry_attempts=1)
        self.assertEqual(error.exception.code, "SUPPLIER_UNAVAILABLE")
        self.assertEqual(observed["sni"], ["other.example.invalid"])
        self.assertEqual(observed["requests"], [])
