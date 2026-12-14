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


from dotenv import load_dotenv

load_dotenv()


class Archive:
    """팀 계정·공고 자료·종료 회차 스냅샷·WAV 녹음을 로컬 SQLite와 파일 디렉터리에 보관한다.

    입력: root(보관 루트 경로) / 출력: 계정별 격리 조회·저장 메서드를 제공하는 Archive 인스턴스.
    출처: README.md "팀 계정으로 연습 기록 보관하기".
    """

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
        """트랜잭션이 적용된 SQLite 연결 컨텍스트를 연다. 입력: 없음 / 출력: sqlite3.Connection."""
        db = sqlite3.connect(self.root / "archive.sqlite3", timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create_user(self, name, password):
        """scrypt 해시로 새 팀 계정을 등록한다. 중복 계정은 ValueError를 발생시킨다.

        입력: name(계정명), password(비밀번호 평문) / 출력: 없음.
        """
        if not name.strip() or not password:
            raise ValueError("계정명과 비밀번호가 필요합니다.")
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
        try:
            with self.db() as db:
                db.execute("INSERT INTO users VALUES(?,?,?)", (name, salt, digest))
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"이미 존재하는 계정명입니다: {name}") from exc

    def login(self, name, password):
        """계정 비밀번호를 검증하고 8시간 유효한 Bearer 토큰을 발급한다.

        입력: name(계정명), password(비밀번호) / 출력: 세션 토큰 문자열 또는 실패 시 None.
        """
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
        """만료되지 않은 토큰의 소유 계정명을 조회한다.

        입력: token(Bearer 토큰 문자열) / 출력: 계정명 또는 None.
        """
        with self.db() as db:
            row = db.execute("SELECT owner FROM tokens WHERE digest=? AND expires>?",
                             (token_hash(token), time.time())).fetchone()
            return row[0] if row else None

    def save_file(self, data):
        """PDF 또는 WAV 바이너리를 파일 디렉터리에 저장한다.

        입력: data(파일 바이트) / 출력: 생성된 파일명(UUID hex).
        """
        name = uuid4().hex
        (self.files / name).write_bytes(data)
        return name

    def material(self, owner, mid):
        """특정 계정 소유의 연습 자료 1건을 조회한다.

        입력: owner(계정명), mid(자료 ID) / 출력: sqlite3.Row 또는 None.
        """
        with self.db() as db:
            return db.execute("SELECT * FROM materials WHERE id=? AND owner=?", (mid, owner)).fetchone()

    def run(self, owner, sid):
        """특정 계정 소유의 연습 회차 1건을 조회한다.

        입력: owner(계정명), sid(회차 ID) / 출력: sqlite3.Row 또는 None.
        """
        with self.db() as db:
            return db.execute("SELECT * FROM runs WHERE id=? AND owner=?", (sid, owner)).fetchone()

    def finish(self, owner, sid, snapshot):
        """음성 답변 녹음 업로드 여부를 확인한 뒤 종료 회차 스냅샷을 저장한다.

        입력: owner(계정명), sid(회차 ID), snapshot(면접 기록 dict) / 출력: 없음(누락 시 ValueError).
        """
        with self.db() as db:
            recorded = {r[0] for r in db.execute("SELECT answer FROM recordings WHERE run=?", (sid,))}
            if any(a["input_mode"] == "voice" and a["answer_id"] not in recorded for a in snapshot["answers"]):
                raise ValueError("녹음 업로드를 완료한 후 다시 종료하세요.")
            db.execute("UPDATE runs SET finished=?,snapshot=? WHERE owner=? AND id=? AND finished IS NULL",
                       (int(time.time()), json.dumps(snapshot, ensure_ascii=False), owner, sid))

    def discard_run(self, owner: str, sid: str) -> bool:
        """종료되지 않은 회차의 DB 행과 업로드된 녹음 파일을 삭제한다.

        입력: owner(계정명), sid(회차 ID)
        출력: 삭제했으면 True, 해당 계정의 회차가 없으면 False(이미 종료된 회차면 ValueError).
        출처: PR #11 리뷰 4번(중단 시 고아 회차 정리).
        """
        with self.db() as db:
            row = db.execute("SELECT finished FROM runs WHERE id=? AND owner=?", (sid, owner)).fetchone()
            if not row:
                return False
            if row["finished"] is not None:
                raise ValueError("이미 종료된 회차는 삭제할 수 없습니다.")
            files = [r[0] for r in db.execute("SELECT file FROM recordings WHERE run=?", (sid,))]
            db.execute("DELETE FROM recordings WHERE run=?", (sid,))
            db.execute("DELETE FROM runs WHERE id=? AND owner=? AND finished IS NULL", (sid, owner))
        for name in files:
            (self.files / name).unlink(missing_ok=True)
        return True

    def delete_material(self, owner: str, mid: str) -> list[str] | None:
        """계정 소유의 연습 자료와 연결된 회차·녹음·파일을 DB와 디스크에서 삭제한다."""
        with self.db() as db:
            material = db.execute("SELECT pdf FROM materials WHERE id=? AND owner=?", (mid, owner)).fetchone()
            if not material:
                return None
            run_ids = [r[0] for r in db.execute("SELECT id FROM runs WHERE material=? AND owner=?", (mid, owner))]
            files = [material["pdf"]] if material["pdf"] else []
            for sid in run_ids:
                files.extend(r[0] for r in db.execute("SELECT file FROM recordings WHERE run=?", (sid,)))
                db.execute("DELETE FROM recordings WHERE run=?", (sid,))
            db.execute("DELETE FROM runs WHERE material=? AND owner=?", (mid, owner))
            db.execute("DELETE FROM materials WHERE id=? AND owner=?", (mid, owner))
        for name in files:
            (self.files / name).unlink(missing_ok=True)
        return run_ids


def token_hash(token):
    """Bearer 토큰 원문을 저장하지 않기 위해 SHA-256 다이제스트로 변환한다. 입력: token / 출력: hex 문자열."""
    return hashlib.sha256(token.encode()).hexdigest()


@lru_cache
def store(root):
    """보관 루트별 Archive 싱글턴을 캐시한다. 입력: root 경로 / 출력: Archive."""
    return Archive(root)


def archive():
    """환경 변수 INTERVIEW_DATA_DIR가 설정된 경우 Archive 인스턴스를 반환한다. 입력: 없음 / 출력: Archive 또는 None."""
    root = os.getenv("INTERVIEW_DATA_DIR")
    return store(root) if root else None


if __name__ == "__main__":
    if len(sys.argv) != 2 or archive() is None:
        sys.exit("INTERVIEW_DATA_DIR를 설정하고 python -m core.archive 계정명 으로 실행하세요.")
    try:
        archive().create_user(sys.argv[1], getpass.getpass("비밀번호: "))
    except ValueError as exc:
        sys.exit(str(exc))
