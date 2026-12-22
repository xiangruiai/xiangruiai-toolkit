"""Read an Ark key through a local hidden prompt. Never print it or use argv."""
import getpass
import os
import shutil
import subprocess
import sys
import warnings

REMINDER = "请在本机隐藏输入框配置你有权使用的火山方舟 API Key。无需把密钥发到聊天。仅保存本地配置，不会为验密钥而生图。"


class PromptCancelled(ValueError):
    """The operator dismissed the local dialog. Do not immediately reopen it."""


def can_prompt():
    """Only offer automatic prompts in a local desktop session."""
    if any(os.environ.get(k) for k in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT", "CI")):
        return False
    if sys.platform == "darwin":
        return os.access("/usr/bin/osascript", os.X_OK)
    if os.name == "nt":
        return os.environ.get("SESSIONNAME", "").lower() != "services" and bool(shutil.which("powershell.exe"))
    return bool((os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("zenity"))


def run_hidden(cmd, data=None):
    env = os.environ.copy()
    for name in ("ARK_API_KEY", "ECOMMERCE_ARK_KEY_FILE", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(name, None)
    try:
        return subprocess.run(cmd, input=data, capture_output=True, env=env, timeout=240)
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("系统输入框或凭据服务不可用，未显示密钥。") from None


def prompt(gui=False, stdin=False):
    title = "电商美工 · 火山方舟"
    message = "请粘贴火山方舟 API Key。仅保存到本机，不上传图片或收费。取消可稍后配置。"
    submit = "保存到本机"
    if stdin:
        if sys.stdin.isatty():
            raise ValueError("标准输入只用于宿主秘密管道。交互输入请使用隐藏输入框。")
        raw = sys.stdin.buffer.read(1027)
        if len(raw) > 1026 or len(raw.strip()) > 1024:
            raise ValueError("密钥长度超限，未保存。")
        return raw.decode("ascii", "replace").strip()
    if not gui:
        if not sys.stdin.isatty():
            raise ValueError("当前没有交互终端。请使用 auth --gui 或宿主的秘密变量。")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                return getpass.getpass(f"{title} API Key（隐藏输入） ").strip()
            except (getpass.GetPassWarning, EOFError, OSError):
                raise ValueError("未获得隐藏输入，请使用 auth --gui。") from None
    if sys.platform == "darwin":
        script = (
            f'text returned of (display dialog "{message}" default answer "" with hidden answer '
            f'buttons {{"取消", "{submit}"}} default button "{submit}" cancel button "取消" '
            f'with title "{title}")'
        )
        p = run_hidden(["/usr/bin/osascript", "-e", script])
    elif os.name == "nt":
        # The fixed script contains UI logic only. Input stays in an anonymous pipe.
        ps = """
Add-Type -AssemblyName System.Windows.Forms
$f = New-Object System.Windows.Forms.Form
$f.Text = '@TITLE@'
$f.Width = 450
$f.Height = 177
$f.StartPosition = 'CenterScreen'
$f.TopMost = $true
$l = New-Object System.Windows.Forms.Label
$l.SetBounds(14,12,410,36)
$l.Text = '@MESSAGE@'
$t = New-Object System.Windows.Forms.TextBox
$t.SetBounds(14,54,400,24)
$t.UseSystemPasswordChar = $true
$b = New-Object System.Windows.Forms.Button
$b.Text = '@SUBMIT@'
$b.SetBounds(300,90,116,30)
$b.DialogResult = [System.Windows.Forms.DialogResult]::OK
$f.AcceptButton = $b
$f.Controls.AddRange(@($l,$t,$b))
if ($f.ShowDialog() -eq 'OK') { [Console]::Out.Write($t.Text) } else { exit 1 }
"""
        ps = ps.replace("@TITLE@", title).replace("@MESSAGE@", message).replace("@SUBMIT@", submit)
        p = run_hidden(["powershell.exe", "-NoProfile", "-STA", "-Command", ps])
    elif shutil.which("zenity"):
        p = run_hidden(
            [
                "zenity",
                "--entry",
                "--hide-text",
                "--title=" + title,
                "--text=" + message,
                "--ok-label=" + submit,
            ]
        )
    else:
        raise ValueError("没有本地输入窗口。请在交互终端运行 auth 或使用宿主的秘密变量。")
    if p.returncode:
        cancelled = b"-128" in p.stderr if sys.platform == "darwin" else p.returncode == 1 and not p.stderr
        if not cancelled:
            raise ValueError("本机隐藏输入框不可用。请稍后在本地终端运行 auth。")
    if p.returncode or not p.stdout.strip():
        raise PromptCancelled("已取消输入。没有更改现有密钥。")
    return p.stdout.decode("ascii", "replace").strip()
