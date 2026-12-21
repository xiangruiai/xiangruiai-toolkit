"""User-local dependencies, image decoding and path portability. Python 3.9+."""

import atexit
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from picwish_api import Issue

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"


def home():
    custom = os.environ.get("ECOMMERCE_ARTWORK_HOME")
    if custom:
        base = Path(custom).expanduser()
        if not base.is_absolute():
            raise Issue("ECOMMERCE_ARTWORK_HOME must be an absolute, private directory.")
        return base.resolve()
    # Some hosts maintain a shared, user-owned runtime alongside their skills.
    managed = SKILL.parent.parent / ".runtime" / "skills" / SKILL.name
    if SKILL.parent.name == "skills" and managed.is_dir():
        return managed
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return root / "ecommerce-artwork"


def child_env():
    env = os.environ.copy()
    for name in ("PICWISH_API_KEY", "NODE_OPTIONS", "NODE_PATH", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(name, None)
    env["ECOMMERCE_ARTWORK_HOME"] = str(home())
    return env


def desktop():
    if os.name == "nt":
        dest = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 16, None, 0, dest) == 0 and dest.value:
            return Path(dest.value)
    if sys.platform.startswith("linux") and shutil.which("xdg-user-dir"):
        p = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, timeout=10, env=child_env())
        path = Path(os.fsdecode(p.stdout).strip())
        if p.returncode == 0 and path.is_absolute() and path != Path.home():
            return path
    return Path.home() / "Desktop"


def relative(path, root):
    source = Path(path).resolve()
    base = Path(root).resolve()
    try:
        return os.path.relpath(source, base)
    except ValueError:  # Different drive letters on Windows.
        return str(source)


def node_path():
    node = shutil.which("node")
    if not node:
        raise Issue("缺少 Node.js。请安装带 npm 的 Node.js 22 或 24，再运行 setup。")
    return node


def engine_info():
    node = node_path()
    script = (
        "const {sharp}=require('./compose.cjs');"
        "sharp({create:{width:8,height:8,channels:4,background:'#ffffff'}})"
        ".png().toBuffer().then(()=>console.log(JSON.stringify({node:process.versions.node,"
        "sharp:sharp.versions.sharp,arch:process.arch,platform:process.platform})))"
    )
    run = subprocess.run(
        [node, "-e", script], cwd=SCRIPTS, capture_output=True, env=child_env(), timeout=25
    )
    if run.returncode:
        return None
    info = json.loads(run.stdout)
    return (
        info
        if info["sharp"] == json.loads((SKILL / "package.json").read_bytes())["dependencies"]["sharp"]
        else None
    )


def setup_engine(install=False):
    node = node_path()
    ver = subprocess.check_output([node, "-p", "process.versions.node"], timeout=12, env=child_env())
    if tuple(map(int, ver.decode().strip().split(".")[:2])) < (20, 9):
        raise Issue("Node.js 版本过旧。请使用 Node.js 22 或 24。")
    info = engine_info()
    if info:
        return {**info, "installed_now": False}
    if not install:
        raise Issue("缺少匹配的 sharp，先运行 ecommerce.py setup。")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise Issue("缺少 npm。请使用包含 npm 的 Node.js 安装包。")
    lock = (SKILL / "package-lock.json").read_bytes()
    for name, entry in json.loads(lock)["packages"].items():
        if name and (
            not entry.get("resolved", "").startswith("https://registry.npmjs.org/")
            or not entry.get("integrity", "").startswith("sha512-")
        ):
            raise Issue("依赖来源或校验信息与发布版不符。")
    base = home() / "runtime"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = base / hashlib.sha256(lock).hexdigest()[:16]
    with tempfile.TemporaryDirectory(dir=base, prefix="setup-") as temp:
        stage = Path(temp) / "node"
        stage.mkdir(mode=0o700)
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(SKILL / name, stage / name)
        cmd = [
            npm,
            "ci",
            "--ignore-scripts",
            "--include=optional",
            "--no-audit",
            "--no-fund",
            "--registry=https://registry.npmjs.org",
            "--fetch-retries=2",
        ]
        run = subprocess.run(cmd, cwd=stage, env=child_env(), capture_output=True, timeout=300)
        if run.returncode:
            raise Issue("安装 sharp 失败。检查 npm 网络、磁盘和平台支持后重新执行 setup。")
        probe = subprocess.run(
            [node, "-e", "require('sharp')"], cwd=stage, env=child_env(), capture_output=True, timeout=25
        )
        if probe.returncode:
            raise Issue("无法加载本机的 sharp 二进制文件。检查 Node 架构和可选依赖。")
        if not target.exists():
            stage.rename(target)
        elif not engine_info():
            raise Issue("同版本运行时损坏。请保留工作记录，单独修复 runtime 目录。")
    info = engine_info()
    if not info:
        raise Issue("安装后无法加载 sharp。请检查运行时目录。")
    return {**info, "installed_now": True}


class Inspector:
    """A single local sharp worker per process. Length-framed binary stdin, small JSON stdout."""

    def __init__(self):
        self.process = None
        self.gate = threading.Lock()

    def close(self):
        p, self.process = self.process, None
        if not p:
            return
        try:
            p.stdin.close()
            p.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()
            p.wait()
        finally:
            p.stdout.close()

    def query(self, data, output=False):
        if not 0 < len(data) <= 64 * 1024 * 1024:
            raise Issue("Empty or oversized file.")
        with self.gate:
            if self.process is None or self.process.poll() is not None:
                self.close()
                self.process = subprocess.Popen(
                    [node_path(), str(SCRIPTS / "inspect.cjs")],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=child_env(),
                )
            p = self.process
            try:
                p.stdin.write(struct.pack(">IB", len(data), int(output)))
                p.stdin.write(data)
                p.stdin.flush()
                result = json.loads(p.stdout.readline(2048))
            except (OSError, ValueError):
                self.close()
                raise Issue("图片解码器不可用。先运行 doctor 检查环境。") from None
            if "error" in result:
                raise Issue(result["error"])
            return result


worker = Inspector()
atexit.register(worker.close)


_cache = OrderedDict()
_cache_lock = threading.Lock()


def inspect(data, output=False):
    # Hold only metadata between quoting, validating and rendering, never source bytes.
    key = hashlib.sha256(data).digest(), output
    with _cache_lock:
        if key not in _cache:
            _cache[key] = worker.query(data, output)
            if len(_cache) > 8192:
                _cache.popitem(last=False)
        return _cache[key].copy()
