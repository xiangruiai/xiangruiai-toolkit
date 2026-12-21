#!/usr/bin/env python3
"""Install just this skill. Run from the checked-out ecommerce-artwork directory."""

import argparse
import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
NAME = "ecommerce-artwork"
FILES = [
    "SKILL.md",
    "LICENSE",
    "README.md",
    "install.py",
    "package.json",
    "package-lock.json",
    "agents/openai.yaml",
    "references/commands.md",
    "references/quality.md",
    "references/picwish.md",
    "scripts/artwork.py",
    "scripts/batch.cjs",
    "scripts/compose.cjs",
    "scripts/credentials.py",
    "scripts/ecommerce.py",
    "scripts/edges.cjs",
    "scripts/inspect.cjs",
    "scripts/inventory.py",
    "scripts/matte.cjs",
    "scripts/normalize.cjs",
    "scripts/picwish_api.py",
    "scripts/pricing.py",
    "scripts/retouch.cjs",
    "scripts/runtime.py",
    "scripts/scarf.py",
    "scripts/scarf_vision.swift",
    "tests/fixtures.cjs",
    "tests/test_offline.py",
    "tests/test_workflow.py",
]


def folder(args):
    if args.dest:
        return args.dest.expanduser().resolve()
    if args.agent == "claude":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills"
    if args.agent == "gemini":
        return Path.home() / ".gemini" / "skills"
    default = Path.home() / ".agents" / "skills"
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "skills"
    # Reuse a previous host-native installation instead of registering twice.
    if not (default / NAME).exists() and ((codex / NAME).exists() or (codex / NAME).is_symlink()):
        return codex
    return default


def previous_version(location):
    # Match the complete original public release. Never replace a local fork.
    files = {}
    for p in location.rglob("*"):
        if p.is_symlink() or (not p.is_dir() and not p.is_file()):
            return False
        if p.is_file():
            if p.stat().st_size > 1000000:
                return False
            files[p.relative_to(location).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf8")).hexdigest() == (
        "6237d49f0edc380a82945d1dcbbb1deb3151a19d5ba1761a6654b6904ec1dd00"
    )


def install(base, *, upgrade=False, backups=None):
    for item in FILES:
        src = SOURCE / item
        if not src.is_file() or src.is_symlink() or SOURCE not in src.resolve().parents:
            raise ValueError("安装源不完整或包含链接。请重新取得该目录。")
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    dest = base / NAME
    if dest.is_symlink():
        raise ValueError("已有由其他安装器管理的链接。请通过原安装器检查版本。")
    replacing = False
    if dest.exists():
        if any(
            not (dest / i).is_file()
            or (dest / i).is_symlink()
            or (dest / i).read_bytes() != (SOURCE / i).read_bytes()
            for i in FILES
        ):
            if not upgrade or not previous_version(dest):
                raise ValueError("已有不同版本。请先保留本地修改并核对版本，未覆盖任何文件。")
            replacing = True
        else:
            return dest, False
    with tempfile.TemporaryDirectory(dir=base, prefix=".install-") as stage:
        tmp = Path(stage) / NAME
        tmp.mkdir(mode=0o700)
        for item in FILES:
            new = tmp / item
            new.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / item, new)
            if new.read_bytes() != (SOURCE / item).read_bytes():
                raise ValueError("安装文件校验未通过。")
        saved = None
        if replacing:
            if dest.is_symlink() or not previous_version(dest):
                raise ValueError("旧版本在安装期间发生变化，已停止升级。")
            saved = Path(tempfile.mkdtemp(dir=base.parent, prefix=".ecommerce-backup-")) / NAME
            dest.rename(saved)
        try:
            if dest.exists() or dest.is_symlink():
                raise ValueError("目标目录已出现。请重新运行以核对版本。")
            tmp.rename(dest)
        except BaseException:
            if saved and not dest.exists() and not dest.is_symlink():
                saved.rename(dest)
            raise
        if saved and backups is not None:
            backups.append(str(saved))
    return dest, True


def command(dest, *args):
    p = subprocess.run(
        [sys.executable, "-B", str(dest / "scripts" / "ecommerce.py"), *args], stdout=subprocess.PIPE
    )
    if p.returncode:
        sys.stdout.buffer.write(p.stdout)
        raise SystemExit(p.returncode)
    return json.loads(p.stdout)


class InstallParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "安装参数无效。请使用 --help 查看用法。不要在命令行传递密钥。\n")


def main():
    parser = InstallParser(description=__doc__, allow_abbrev=False)
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--agent", choices=["codex", "claude", "gemini"])
    where.add_argument("--dest", type=Path, help="Exact parent directory for a local host's skills.")
    parser.add_argument(
        "--upgrade", action="store_true", help="Back up and upgrade an unchanged first public release."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--prompt", action="store_true", help="Open masked local input if the key is missing."
    )
    mode.add_argument(
        "--skip-key-check", action="store_true", help="Offline credential-free installation test."
    )
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.version_info < (3, 9):
        raise SystemExit("需要 Python 3.9 或更高版本。")
    os.umask(0o077)
    try:
        backups = []
        dest, created = install(folder(args), upgrade=args.upgrade, backups=backups)
        result = command(dest, "setup", *(["--skip-key-check"] if args.skip_key_check else []))
        result.update(
            location=str(dest),
            new_install=created and not backups,
            previous_version_backup=backups,
            discovery="请在新对话里确认宿主已发现电商美工。",
        )
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if args.prompt and not result.get("key_configured"):
            print(json.dumps(command(dest, "auth", "--gui"), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        if isinstance(exc, ValueError) and type(exc) is ValueError:
            print(str(exc), file=sys.stderr)
        else:
            print("安装环境异常，请检查目录权限、依赖和脚本版本。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
