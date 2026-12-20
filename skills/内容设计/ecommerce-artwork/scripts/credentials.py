"""Masked local entry and OS storage. No key on argv, in JSON, or in the skill directory."""

import ctypes as ct
import ctypes.util
import getpass
import os
import shutil
import subprocess
import sys
import warnings
from picwish_api import Issue, Client, KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, validate_key

KEY_PAGE = "https://picwish.cn/my-account?subRoute=api-key"
REMINDER = (
    "请在本机的隐藏输入框里填写你有权使用的佐糖 API Key。"
    "首次只查询余额，不上传图片。请勿把密钥发到群聊、工单或代码仓库。"
)
MISSING = "找不到可用的 API Key。请运行 ecommerce.py auth --gui 或用宿主的 PICWISH_API_KEY 秘密变量。"


def mac_secret(value=None):
    security = ct.CDLL(ctypes.util.find_library("Security"))
    cf = ct.CDLL(ctypes.util.find_library("CoreFoundation"))
    svc, usr = KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT
    params = (None, len(svc), svc, len(usr), usr)
    item, buf, size = ct.c_void_p(), ct.c_void_p(), ct.c_uint32()
    status = security.SecKeychainFindGenericPassword(
        *params,
        ct.byref(size) if value is None else None,
        ct.byref(buf) if value is None else None,
        ct.byref(item),
    )
    try:
        if value is None:
            if status == -25300:
                return None
            if status == 0:
                return ct.string_at(buf, size.value).decode("ascii")
        else:
            raw = value.encode("ascii")
            if status == -25300:
                status = security.SecKeychainAddGenericPassword(*params, len(raw), raw, None)
            elif status == 0:
                status = security.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)
            if status == 0:
                return None
        raise Issue("无法访问 macOS 钥匙串 (OSStatus %d)。请检查解锁与访问权限。" % status)
    finally:
        if buf:
            security.SecKeychainItemFreeContent(None, buf)
        if item:
            cf.CFRelease(item)


def windows_secret(value=None):
    from ctypes import wintypes as w

    class Credential(ct.Structure):
        _fields_ = [
            ("Flags", w.DWORD),
            ("Type", w.DWORD),
            ("TargetName", w.LPWSTR),
            ("Comment", w.LPWSTR),
            ("LastWritten", w.FILETIME),
            ("CredentialBlobSize", w.DWORD),
            ("CredentialBlob", ct.c_void_p),
            ("Persist", w.DWORD),
            ("AttributeCount", w.DWORD),
            ("Attributes", ct.c_void_p),
            ("TargetAlias", w.LPWSTR),
            ("UserName", w.LPWSTR),
        ]

    api = ct.WinDLL("Advapi32", use_last_error=True)
    service = KEYCHAIN_SERVICE.decode("ascii")
    ptr = ct.POINTER(Credential)
    api.CredReadW.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, ct.POINTER(ptr))
    api.CredWriteW.argtypes = (ptr, w.DWORD)
    api.CredFree.argtypes = (ct.c_void_p,)
    api.CredFree.restype = None
    if value is not None:
        raw = value.encode("utf-16-le")
        buf = ct.create_string_buffer(raw)
        record = Credential(
            Type=1,
            TargetName=service,
            UserName="default",
            Persist=2,
            CredentialBlobSize=len(raw),
            CredentialBlob=ct.addressof(buf),
        )
        if api.CredWriteW(ct.byref(record), 0):
            return None
    else:
        record = ptr()
        if api.CredReadW(service, 1, 0, ct.byref(record)):
            try:
                obj = record.contents
                return ct.string_at(obj.CredentialBlob, obj.CredentialBlobSize).decode("utf-16-le")
            finally:
                api.CredFree(record)
        if ct.get_last_error() == 1168:
            return None
    raise Issue("无法访问 Windows 凭据管理器。请检查本机账户权限。")


def run_hidden(cmd, data=None):
    env = os.environ.copy()
    env.pop("PICWISH_API_KEY", None)
    try:
        return subprocess.run(cmd, input=data, capture_output=True, env=env, timeout=240)
    except (OSError, subprocess.TimeoutExpired):
        raise Issue("系统输入框或凭据服务不可用，未显示密钥。") from None


def linux_secret(value=None):
    tool = shutil.which("secret-tool")
    if not tool:
        if value is None:
            return None
        raise Issue("此系统缺少 secret-tool，请使用桌面密钥库或宿主的秘密变量。")
    attrs = ["service", KEYCHAIN_SERVICE.decode(), "account", KEYCHAIN_ACCOUNT.decode()]
    if value is None:
        proc = run_hidden([tool, "lookup", *attrs])
        if proc.returncode == 0:
            return proc.stdout.decode("ascii").strip()
        if proc.returncode == 1 and not proc.stderr.strip():
            return None
    else:
        proc = run_hidden([tool, "store", "--label=Ecommerce Artwork API", *attrs], value.encode())
        if proc.returncode == 0:
            return None
    raise Issue("Linux Secret Service 无法访问，请解锁桌面密钥库或使用秘密变量。")


def system_secret(value=None):
    if sys.platform == "darwin":
        return mac_secret(value)
    if os.name == "nt":
        return windows_secret(value)
    return linux_secret(value)


def configured():
    env = os.environ.get("PICWISH_API_KEY")
    secret = env or system_secret()
    if not secret:
        return {"key_configured": False, "next": REMINDER, "key_page": KEY_PAGE}
    validate_key(secret)
    return {"key_configured": True, "source": "environment" if env else "os-vault"}


def prompt(gui=False, stdin=False):
    if stdin:
        if sys.stdin.isatty():
            raise Issue("标准输入只用于宿主秘密管道。交互输入请使用隐藏输入框。")
        return sys.stdin.buffer.read(1024).decode("ascii").strip()
    if not gui:
        if not sys.stdin.isatty():
            raise Issue("当前没有交互终端。请使用 auth --gui 或宿主的秘密变量。")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass("电商美工 · 佐糖 API Key（隐藏输入） ").strip()
            except (getpass.GetPassWarning, EOFError, OSError):
                raise Issue("未获得隐藏输入，请使用 auth --gui。") from None
    if sys.platform == "darwin":
        script = (
            'text returned of (display dialog "粘贴佐糖 API Key。仅向佐糖查询余额，'
            '验证成功后存入本机钥匙串。" default answer "" with hidden answer '
            'buttons {"取消", "验证并保存"} default button "验证并保存" cancel button "取消" '
            'with title "电商美工")'
        )
        p = run_hidden(["/usr/bin/osascript", "-e", script])
    elif os.name == "nt":
        # The fixed script contains UI logic only. Input stays in an anonymous pipe.
        ps = """
Add-Type -AssemblyName System.Windows.Forms
$f = New-Object System.Windows.Forms.Form
$f.Text = '电商美工'
$f.Width = 450
$f.Height = 177
$f.StartPosition = 'CenterScreen'
$f.TopMost = $true
$l = New-Object System.Windows.Forms.Label
$l.SetBounds(14,12,410,36)
$l.Text = '请输入佐糖 API Key。仅向佐糖查询余额，验证成功后存入 Windows 凭据管理器。'
$t = New-Object System.Windows.Forms.TextBox
$t.SetBounds(14,54,400,24)
$t.UseSystemPasswordChar = $true
$b = New-Object System.Windows.Forms.Button
$b.Text = '验证并保存'
$b.SetBounds(300,90,116,30)
$b.DialogResult = [System.Windows.Forms.DialogResult]::OK
$f.AcceptButton = $b
$f.Controls.AddRange(@($l,$t,$b))
if ($f.ShowDialog() -eq 'OK') { [Console]::Out.Write($t.Text) } else { exit 1 }
"""
        p = run_hidden(["powershell.exe", "-NoProfile", "-STA", "-Command", ps])
    elif shutil.which("zenity"):
        p = run_hidden(
            [
                "zenity",
                "--entry",
                "--hide-text",
                "--title=电商美工",
                "--text=佐糖 API Key（验证余额后存入桌面密钥库）",
            ]
        )
    else:
        raise Issue("没有本地输入窗口。请在交互终端运行 auth 或使用宿主的秘密变量。")
    if p.returncode or not p.stdout.strip():
        raise Issue("未完成输入。没有更改现有密钥。")
    return p.stdout.decode("ascii").strip()


def authorize(gui=False, stdin=False, replace=False):
    if os.environ.get("PICWISH_API_KEY"):
        raise Issue("正在用宿主的秘密变量。可直接验证，换号请在宿主中更新。")
    if system_secret() and not replace:
        raise Issue("已配置本机密钥。仅在明确要求换号时使用 --replace。")
    key = validate_key(prompt(gui, stdin))
    balance = Client(key).balance()
    system_secret(key)
    if system_secret() != key:
        raise Issue("未能验证本机密钥存储，请检查系统凭据管理器。")
    return {
        "key_configured": True,
        "source": "os-vault",
        "verified": True,
        "balance": balance["total"],
        "images_sent": 0,
        "new_credits": "0",
    }
