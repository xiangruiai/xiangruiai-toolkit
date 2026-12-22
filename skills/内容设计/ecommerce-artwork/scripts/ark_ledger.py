"""Private, durable quotes and per-request receipts for arkgen.

One process at a time may plan or write results for a home. Worker threads
share the connection only for short, serialized, synchronous transactions.
No credentials, authorization codes, image bytes or download URLs are stored.
"""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import contextmanager

import recognize


class ArkError(Exception):
    """A message safe to display to the caller."""


QUOTE_TTL = 3600


def private_dir():
    return recognize.home() / "ark"


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def fingerprint(data):
    return digest(json.dumps(data, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _private_fd(path, readonly=False):
    flags = os.O_RDONLY if readonly else os.O_CREAT | os.O_RDWR
    if path.is_symlink():
        raise ArkError("账本或锁文件不能是符号链接。")
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ArkError("账本或锁文件必须为独立普通文件。")
        if not readonly and hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def _process_lock(path, readonly):
    fd = _private_fd(path, readonly)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBRLCK if readonly else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ArkError("同一数据目录中有方舟任务正在运行，未开始新任务。") from exc
        yield
    finally:
        os.close(fd)


@contextmanager
def open_ledger(readonly=False):
    directory = private_dir()
    database = directory / "ledger.sqlite3"
    if directory.is_symlink():
        raise ArkError("私有账本目录不能是符号链接。")
    if readonly and not database.is_file():
        raise ArkError("尚无可核验的方舟账本。")
    if not readonly:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            directory.chmod(0o700)
    with _process_lock(directory / "ledger.lock", readonly):
        os.close(_private_fd(database, readonly))
        if any((directory / (database.name + s)).is_symlink() for s in ("-journal", "-wal", "-shm")):
            raise ArkError("私有账本的临时文件不能是符号链接。")
        url = database.as_uri() + ("?mode=ro" if readonly else "?mode=rw")
        db = sqlite3.connect(url, uri=True, check_same_thread=False)
        try:
            if not readonly:
                db.execute("PRAGMA synchronous=FULL")
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS quotes (
                        code_hash TEXT PRIMARY KEY, binding TEXT NOT NULL,
                        cap TEXT, expires INTEGER NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS requests (
                        id TEXT PRIMARY KEY, action TEXT NOT NULL, target TEXT NOT NULL,
                        state TEXT NOT NULL, started INTEGER NOT NULL,
                        attempts INTEGER NOT NULL, estimate REAL NOT NULL,
                        receipt TEXT NOT NULL, resolution TEXT
                    );
                    CREATE TABLE IF NOT EXISTS review_batches (
                        id TEXT PRIMARY KEY, data TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS by_action ON requests(action, state);
                    CREATE INDEX IF NOT EXISTS by_target ON requests(target, state);
                    CREATE INDEX IF NOT EXISTS by_state ON requests(state);
                """)
            yield Ledger(db)
        finally:
            db.close()


class Ledger:
    def __init__(self, db):
        self.db = db
        self.lock = threading.Lock()

    def issue(self, binding, cap):
        code = "ark-" + secrets.token_hex(16)
        now = int(time.time())
        with self.lock, self.db:
            self.db.execute("DELETE FROM quotes WHERE expires <= ?", (now,))
            self.db.execute("INSERT INTO quotes VALUES (?,?,?,?)",
                            (digest(code.encode()), binding, cap, now + QUOTE_TTL))
        return code

    def consume(self, code, binding, cap):
        with self.lock, self.db:
            deleted = self.db.execute(
                "DELETE FROM quotes WHERE code_hash=? AND binding=? AND expires>? "
                "AND (cap IS NULL OR cap=?)",
                (digest(code.encode()), binding, int(time.time()), cap))
            if deleted.rowcount != 1:
                raise ArkError("确认码已用、已过期或与账号、参数、文件、预算或报价不符。请重新 --dry-run。")
            # Independently generated previews of the same work cannot be replayed.
            self.db.execute("DELETE FROM quotes WHERE binding=?", (binding,))

    def candidates(self, action, target=None):
        sql = "SELECT receipt FROM requests WHERE action=? AND state='done'"
        params = (action,)
        if target is not None:
            sql += " AND target=?"
            params += (target,)
        for (receipt,) in self.db.execute(sql + " ORDER BY rowid DESC", params):
            yield json.loads(receipt)

    def save_batch(self, data, *, first=False):
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
        with self.lock, self.db:
            if first:
                self.db.execute("INSERT INTO review_batches VALUES (?,?)", (data["id"], raw))
            elif self.db.execute("UPDATE review_batches SET data=? WHERE id=?", (raw, data["id"])).rowcount != 1:
                raise ArkError("找不到本次分批处理记录。")

    def load_batch(self, batch_id):
        row = self.db.execute("SELECT data FROM review_batches WHERE id=?", (batch_id,)).fetchone()
        if not row:
            raise ArkError("找不到本机批次，请核实编号和原处理设备。")
        data = json.loads(row[0])
        if not isinstance(data, dict) or data.get("id") != batch_id:
            raise ArkError("本机批次记录异常。")
        return data

    def prior_sources(self, wanted):
        """Use the primary photo, not prompt or output name, across upgrades.

        Legacy receipts keep hashes inside JSON. Check normalized upload hashes
        too. A matching reference in slot 2 is not a purchase of that product.
        """
        if not wanted:
            return
        sql = ("SELECT state, receipt FROM requests WHERE state IN ('done','pending','billed') "
               "ORDER BY rowid DESC")
        for state, raw in self.db.execute(sql):
            record = json.loads(raw)
            source = (record.get("input_sha256") or [None])[0]
            sent = (record.get("upload_sha256") or [None])[0]
            if source in wanted or sent in wanted:
                yield source, sent, state, record

    def pending(self):
        rows = self.db.execute(
            "SELECT id, action, target, started, attempts, estimate, receipt "
            "FROM requests WHERE state='pending' ORDER BY rowid")
        for item_id, action, target, started, attempts, estimate, receipt in rows:
            record = json.loads(receipt)
            yield {"id": item_id, "action": action, "output": target,
                   "provider_request_id": record.get("provider_request_id"),
                   "started_unix": started, "requests": attempts, "row": record["row"],
                   "model": record["model"], "pre_estimate_cny": estimate,
                   "cost_estimate_cny": None, "error": record.get("error", "提交后中断，待核对账单。")}

    def billed(self):
        return {row[0] for row in self.db.execute(
            "SELECT DISTINCT action FROM requests WHERE state='billed'")}

    def begin(self, action, target, estimate, receipt):
        with self.lock, self.db:
            self.db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,NULL)",
                            (receipt["id"], action, str(target), "pending", int(time.time()),
                             1, estimate, json.dumps(receipt, ensure_ascii=False)))

    def retry(self, item_id):
        with self.lock, self.db:
            self.db.execute("UPDATE requests SET attempts=attempts+1 WHERE id=? AND state='pending'",
                            (item_id,))

    def finish(self, action, target, record):
        raw = json.dumps(record, ensure_ascii=False, allow_nan=False)
        with self.lock, self.db:
            if record.get("reused"):
                self.db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,NULL)",
                                (record["id"], action, str(target), "done",
                                 int(time.time()), 0, 0, raw))
            else:
                state = "done" if record["ok"] else ("pending" if record["pending"] else "rejected")
                self.db.execute("UPDATE requests SET state=?, receipt=? WHERE id=?",
                                (state, raw, record["id"]))

    def reconcile(self, item_id, outcome, evidence):
        if outcome not in ("not-billed", "billed") or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", evidence):
            raise ArkError("请按方舟侧实际核查结果填写状态和非敏感回执编号。")
        # Store just a fingerprint. Never copy free-form billing details or secrets.
        resolution = json.dumps({"time": int(time.time()), "evidence_sha256": digest(evidence.encode())})
        with self.lock, self.db:
            result = self.db.execute("UPDATE requests SET state=?, resolution=? "
                                     "WHERE id=? AND state='pending'", (outcome, resolution, item_id))
            if result.rowcount != 1:
                raise ArkError("未找到此待核记录，或它已经处理。")
        return {"ok": True, "id": item_id, "outcome": outcome, "requests": 0,
                "note": "仅登记核对结果，不发请求。核清账单后仅按新的明确处理指令继续。"}
