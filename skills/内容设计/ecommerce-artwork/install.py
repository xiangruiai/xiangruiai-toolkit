#!/usr/bin/env python3
"""Install just this skill. Run from the checked-out ecommerce-artwork directory."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
NAME = "ecommerce-artwork"
FILES = [
    "SKILL.md",
    "LICENSE",
    "README.md",
    "install.py",
    "requirements.txt",
    "agents/openai.yaml",
    "references/commands.md",
    "references/batches.md",
    "references/quality.md",
    "references/generation.md",
    "scripts/ecommerce.py",
    "scripts/finalize.py",
    "scripts/recognize.py",
    "scripts/arkgen.py",
    "scripts/ark_ledger.py",
    "scripts/credentials.py",
    "scripts/delivery.py",
    "scripts/pictures.py",
    "scripts/regions.py",
    "scripts/workflow.py",
    "scripts/briefs.py",
    "scripts/batches.py",
    "scripts/triage.py",
    "scripts/classify.swift",
    "tests/test_skill.py",
    "tests/test_arkgen.py",
    "tests/test_ark_safety.py",
    "tests/test_finalize.py",
    "tests/test_intake.py",
    "tests/test_delivery.py",
    "tests/test_workflow.py",
    "tests/test_batches.py",
]


def folder(args):
    if args.dest:
        return args.dest.expanduser().resolve()
    if args.agent == "workbuddy":
        return Path(os.environ.get("WORKBUDDY_HOME") or Path.home() / ".workbuddy") / "skills"
    if args.agent == "claude":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills"
    if args.agent == "gemini":
        return Path.home() / ".gemini" / "skills"
    default = Path.home() / ".agents" / "skills"
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "skills"
    if not (default / NAME).exists() and ((codex / NAME).exists() or (codex / NAME).is_symlink()):
        return codex
    return default


def install(base, *, upgrade=False, backups=None):
    for item in FILES:
        src = SOURCE / item
        if not src.is_file() or src.is_symlink() or SOURCE not in src.resolve().parents:
            raise ValueError("安装源不完整或包含链接。请重新取得该目录。")
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    dest = base / NAME
    if dest.is_symlink():
        try:
            target = dest.resolve(strict=True)
        except OSError:
            target = None
        if target is not None and target == SOURCE.resolve():
            return dest, False
        raise ValueError(
            "已有由其他安装器管理的链接，且未指向当前技能目录。请确认其指向或解除链接后再安装。"
        )
    replacing = False
    if dest.exists():
        if not dest.is_dir():
            raise ValueError("技能目标不是普通目录，请先核对。")
        if any(
            not (dest / i).is_file()
            or (dest / i).is_symlink()
            or (dest / i).read_bytes() != (SOURCE / i).read_bytes()
            for i in FILES
        ):
            if not upgrade:
                raise ValueError("已有不同版本。请先保留本地修改或加 --upgrade 备份后替换，未覆盖任何文件。")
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
    flags = ["-S"] if sys.flags.no_site else []
    p = subprocess.run(
        [sys.executable, "-B", *flags, str(dest / "scripts" / "ecommerce.py"), *args], stdout=subprocess.PIPE
    )
    if p.returncode not in (0, 1):
        sys.stdout.buffer.write(p.stdout)
        raise SystemExit(p.returncode)
    return json.loads(p.stdout)


class InstallParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "安装参数无效。请使用 --help 查看用法。\n")


def main():
    parser = InstallParser(description=__doc__, allow_abbrev=False)
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--agent", choices=["codex", "claude", "gemini", "workbuddy"])
    where.add_argument("--dest", type=Path, help="Exact parent directory for a local host's skills.")
    parser.add_argument("--upgrade", action="store_true", help="Back up an existing installed copy and replace it.")
    prompts = parser.add_mutually_exclusive_group()
    prompts.add_argument("--skip-key-check", action="store_true", help="仅检查代码和依赖，不读取凭据或弹窗")
    prompts.add_argument("--no-prompt", action="store_true", help="仅检查本机配置并提醒，不弹出密钥输入框")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.version_info < (3, 9):
        raise SystemExit("需要 Python 3.9 或更高版本。")
    os.umask(0o077)
    try:
        preflight = command(SOURCE, "setup", "--skip-key-check")
        if not preflight.get("ready"):
            print(json.dumps({**preflight, "new_install": False, "installed": False},
                             ensure_ascii=False, indent=2))
            return 1
        backups = []
        dest, created = install(folder(args), upgrade=args.upgrade, backups=backups)
        options = []
        if args.skip_key_check:
            options.append("--skip-key-check")
        elif not args.no_prompt:
            options.append("--prompt-key")
        result = command(dest, "setup", *options)
        result.update(
            location=str(dest), installed=result.get("ready", False),
            new_install=created and not backups,
            previous_version_backup=backups,
            discovery="请在新对话里确认宿主已发现电商美工。",
        )
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if not result["installed"]:
            return 1
    except (OSError, ValueError) as exc:
        if isinstance(exc, ValueError) and type(exc) is ValueError:
            print(str(exc), file=sys.stderr)
        else:
            print("安装环境异常，请检查目录权限、依赖和脚本版本。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
