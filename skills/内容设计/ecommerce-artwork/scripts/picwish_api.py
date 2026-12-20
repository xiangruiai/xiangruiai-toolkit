"""PicWish CN. Only the API origin sees the key. Never log response texts or result URLs."""

import base64
import http.client
import hashlib
import json
import os
import re
import secrets
import ssl
import threading
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

HOST = "techsz.aoscdn.com"
MAX_BYTES = 64 * 1024 * 1024
KEYCHAIN_SERVICE = b"cn.picwish.api.ecommerce-artwork"
KEYCHAIN_ACCOUNT = b"default"
ID = re.compile(r"[a-zA-Z0-9_-]{1,160}")
# OSS hosts are intentionally narrow. A new host requires review, never another POST.
OSS_HOST = re.compile(r"wxtech(?:sz|hk)\.oss-cn-(?:shenzhen|hongkong)\.aliyuncs\.com")


class Issue(Exception):
    """Safe to show. Never put HTTP bodies, headers or signed URLs here."""


def keychain_key():
    from credentials import MISSING, system_secret

    secret = system_secret()
    if not secret:
        raise Issue(MISSING)
    return secret


def validate_key(secret):
    if not re.fullmatch(r"[A-Za-z0-9._-]{10,256}", secret):
        raise Issue("API Key 格式无效。请通过隐藏输入框重新配置。")
    return secret


def api_key():
    return validate_key(os.environ.get("PICWISH_API_KEY") or keychain_key())


def points(value):
    try:
        number = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise Issue("Invalid points.") from None
    if not number.is_finite() or number < 0 or number > 10**12 or number.as_tuple().exponent < -8:
        raise Issue("Invalid points.")
    return number


def decimal_text(value):
    return format(value, "f")


def form_data(fields, uploads):
    boundary = "picwish-" + secrets.token_hex(18)
    parts = []
    for name, value in fields.items():
        parts.append(
            (
                '--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                % (boundary, name, value)
            ).encode()
        )
    for name, (extension, content) in uploads.items():
        mime = {"jpg": "jpeg", "png": "png", "webp": "webp"}[extension]
        parts += [
            (
                '--%s\r\nContent-Disposition: form-data; name="%s"; filename="upload.%s"'
                "\r\nContent-Type: image/%s\r\n\r\n" % (boundary, name, extension, mime)
            ).encode(),
            content,
            b"\r\n",
        ]
    parts.append(("--%s--\r\n" % boundary).encode())
    return "multipart/form-data; boundary=" + boundary, b"".join(parts)


def check_response(obj):
    if not isinstance(obj, dict) or obj.get("status") != 200 or "data" not in obj:
        code = obj.get("status") if isinstance(obj, dict) else None
        raise Issue("API status %s." % (code if type(code) is int else "unknown"))
    return obj["data"]


def url_parts(url):
    # json.loads already handles ordinary escapes. A few gateways escape twice.
    s = url.replace(r"\u0026", "&").replace("&amp;", "&")
    if len(s) > 8192 or any(c.isspace() or ord(c) < 32 for c in s):
        raise Issue("Malformed result link.")
    try:
        u = urlsplit(s)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username is not None
            or u.password is not None
            or u.port not in (None, 443)
            or u.fragment
            or not (
                OSS_HOST.fullmatch(u.hostname)
                or u.hostname in {"techsz.aoscdn.com", "qncdn.aoscdn.com", "wxtechsz.aoscdn.com"}
            )
        ):
            raise Issue("Unverified result origin. Keep the task ID and inspect provider documentation.")
        return u.hostname, u.path + ("?" + u.query if u.query else "")
    except ValueError:
        raise Issue("Malformed result link.") from None


class Client:
    """One scheduler per batch. All authenticated calls share a conservative 2 QPS limit."""

    def __init__(self, key):
        self._secret = key
        # Private reconciliation marker only. Never send this value as an API field.
        self.account_ref = hashlib.sha256(b"ecommerce-artwork:picwish:" + key.encode("ascii")).hexdigest()
        self._gate = threading.Lock()
        self._next = 0.0
        self._context = ssl.create_default_context()

    def throttle(self, deadline):
        with self._gate:
            now = time.monotonic()
            if self._next >= deadline:
                raise Issue("Polling limit reached. Resume with GET only.")
            if now < self._next:
                time.sleep(self._next - now)
            self._next = time.monotonic() + 0.53

    def _request(self, method, host, path, body=None, headers=None, *, deadline=None):
        # http.client does not follow redirects or retry a POST on a broken connection.
        deadline = deadline or time.monotonic() + 75
        tries = 1 if method == "POST" else 4
        for attempt in range(tries):
            if host == HOST:
                self.throttle(deadline)
            left = deadline - time.monotonic()
            if left <= 0:
                raise Issue("Time limit reached. Resume with GET only.")
            conn = http.client.HTTPSConnection(host, timeout=min(left, 35), context=self._context)
            delay = 2**attempt
            try:
                conn.request(method, path, body=body, headers=headers or {})
                response = conn.getresponse()
                status = response.status
                if status == 200:
                    buf = response.read(MAX_BYTES + 1)
                    if len(buf) > MAX_BYTES:
                        raise Issue("Oversized response.")
                    return buf
                if status not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                    raise Issue("HTTP %d." % status)
                hint = response.getheader("Retry-After", "")
                if re.fullmatch(r"\d{1,6}", hint):
                    delay = max(delay, int(hint))
                if status == 429 and host == HOST:
                    with self._gate:
                        self._next = max(self._next, time.monotonic() + delay)
            except (OSError, http.client.HTTPException, UnicodeError, ValueError) as exc:
                if attempt == tries - 1 or isinstance(exc, ssl.SSLCertVerificationError):
                    raise Issue("Connection failed (%s)." % type(exc).__name__) from None
            finally:
                conn.close()
            if time.monotonic() + delay >= deadline:
                raise Issue("Query deadline reached. Keep the existing task.")
            time.sleep(delay)
        raise Issue("Request failed.")

    def _api(self, method, path, form=None, deadline=None):
        headers = {"X-API-KEY": self._secret, "Accept": "application/json"}
        payload = None
        if form:
            headers["Content-Type"], payload = form
        body = self._request(method, HOST, path, payload, headers, deadline=deadline)
        try:
            return check_response(json.loads(body, parse_float=Decimal))
        except (ValueError, UnicodeError):
            raise Issue("Invalid API response.") from None

    def balance(self):
        entries = self._api("GET", "/api/customers/package-credits")
        if not isinstance(entries, list):
            raise Issue("Unknown balance format.")
        rows, total = [], Decimal(0)
        for row in entries:
            if not isinstance(row, dict) or "remaining_credits" not in row:
                raise Issue("Unknown credit package format.")
            remaining = points(row["remaining_credits"])
            total += remaining
            expiry = str(row.get("expires_at", ""))
            rows.append(
                {
                    "remaining": decimal_text(remaining),
                    "expires_at": expiry if re.fullmatch(r"[0-9 :T+Z-]{10,35}", expiry) else None,
                }
            )
        return {"total": decimal_text(total), "packages": rows}

    def create(self, endpoint, form):
        obj = self._api("POST", "/api/tasks/" + endpoint, form)
        task = obj.get("task_id") if isinstance(obj, dict) else None
        if not isinstance(task, str) or not ID.fullmatch(task) or self._secret in task:
            raise Issue("Create outcome unknown. Do not resubmit.")
        return task

    def poll(self, endpoint, task, timeout):
        if not isinstance(task, str) or not ID.fullmatch(task):
            raise Issue("Invalid saved task id.")
        deadline = time.monotonic() + timeout
        while time.monotonic() + 1 < deadline:
            time.sleep(1)
            obj = self._api("GET", "/api/tasks/" + endpoint + "/" + task, deadline=deadline)
            if not isinstance(obj, dict) or obj.get("task_id", task) != task:
                raise Issue("Task id mismatch.")
            state = obj.get("state")
            if type(state) is not int:
                raise Issue("Missing numeric state.")
            if state == 1 or state < 0:
                return obj
        raise Issue("Polling timeout. Resume this task with GET only.")

    def result_bytes(self, value):
        if not isinstance(value, str) or not value or self._secret in value:
            raise Issue("Missing or invalid result.")
        if value.startswith(("https:", "http:")):
            host, path = url_parts(value)
            return self._request("GET", host, path)  # never send API credentials to storage
        encoded = re.sub(r"^data:image/(?:png|jpe?g|webp);base64,", "", value, count=1)
        try:
            return base64.b64decode(encoded, validate=True)
        except (ValueError, UnicodeError):
            raise Issue("Invalid image encoding.") from None
