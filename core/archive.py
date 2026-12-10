"""Single-server interview archive. Run python -m core.archive USER to provision an account."""
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from uuid import uuid4


class Archive:
    def __init__(self, root):
        self.root = Path(root).expanduser()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.files = self.root / "files"
        self.files.mkdir(mode=0o700, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY, salt BLOB, digest BLOB);
                CREATE TABLE IF NOT EXISTS tokens(digest TEXT PRIMARY KEY, owner TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS materials(id TEXT PRIMARY KEY, owner TEXT, title TEXT,
                    role TEXT, description TEXT, version TEXT, pdf TEXT);
                CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, owner TEXT, material TEXT,
                    finished INTEGER, snapshot TEXT);
                CREATE TABLE IF NOT EXISTS recordings(run TEXT, answer TEXT, file TEXT, PRIMARY KEY(run,answer));
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.root / "archive.sqlite3", timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create_user(self, name, password):
        if not name.strip() or not password:
            raise ValueError("계정명과 비밀번호가 필요합니다.")
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
        with self.db() as db:
            db.execute("INSERT INTO users VALUES(?,?,?)", (name, salt, digest))

    def login(self, name, password):
        with self.db() as db:
            row = db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
            digest = hashlib.scrypt(password.encode(), salt=row["salt"] if row else bytes(16), n=16384, r=8, p=1)
            if not row or not hmac.compare_digest(row["digest"], digest):
                return None
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM tokens WHERE expires<=?", (time.time(),))
            db.execute("INSERT INTO tokens VALUES(?,?,?)", (token_hash(token), name, int(time.time())+28800))
            return token

    def owner(self, token):
        with self.db() as db:
            row = db.execute("SELECT owner FROM tokens WHERE digest=? AND expires>?",
                             (token_hash(token), time.time())).fetchone()
            return row[0] if row else None

    def save_file(self, data):
        name = uuid4().hex
        (self.files / name).write_bytes(data)
        return name

    def material(self, owner, mid):
        with self.db() as db:
            return db.execute("SELECT * FROM materials WHERE id=? AND owner=?", (mid, owner)).fetchone()

    def run(self, owner, sid):
        with self.db() as db:
            return db.execute("SELECT * FROM runs WHERE id=? AND owner=?", (sid, owner)).fetchone()

    def finish(self, owner, sid, snapshot):
        with self.db() as db:
            recorded = {r[0] for r in db.execute("SELECT answer FROM recordings WHERE run=?", (sid,))}
            if any(a["input_mode"] == "voice" and a["answer_id"] not in recorded for a in snapshot["answers"]):
                raise ValueError("녹음 업로드를 완료한 후 다시 종료하세요.")
            db.execute("UPDATE runs SET finished=?,snapshot=? WHERE owner=? AND id=? AND finished IS NULL",
                       (int(time.time()), json.dumps(snapshot, ensure_ascii=False), owner, sid))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


@lru_cache
def store(root):
    return Archive(root)


def archive():
    root = os.getenv("INTERVIEW_DATA_DIR")
    return store(root) if root else None


if __name__ == "__main__":
    if len(sys.argv) != 2 or archive() is None:
        sys.exit("INTERVIEW_DATA_DIR를 설정하고 python -m core.archive 계정명 으로 실행하세요.")
    archive().create_user(sys.argv[1], getpass.getpass("비밀번호: "))
