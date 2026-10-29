"""SQLite queue between the ALAS page and the macOS update worker."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class UpdateControl:
    def __init__(self, path=None):
        self.path = Path(path or Path(__file__).resolve().parents[2] / '.local-knowledge/control.sqlite3')

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.executescript('''CREATE TABLE IF NOT EXISTS requests(
                id INTEGER PRIMARY KEY,created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,
                state TEXT NOT NULL CHECK(state IN ('pending','running','success','failed')),error TEXT);
                CREATE TABLE IF NOT EXISTS worker(id INTEGER PRIMARY KEY CHECK(id=1),last_seen TEXT NOT NULL);''')
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def request(self):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT * FROM requests WHERE state IN ('pending','running') ORDER BY id DESC LIMIT 1").fetchone()
            if active:
                return dict(active)
            ident = db.execute("INSERT INTO requests(created_at,state) VALUES(?,'pending')", (self.now(),)).lastrowid
            return dict(db.execute('SELECT * FROM requests WHERE id=?', (ident,)).fetchone())

    def status(self):
        with self.connection() as db:
            row = db.execute('SELECT * FROM requests ORDER BY id DESC LIMIT 1').fetchone()
            worker = db.execute('SELECT last_seen FROM worker WHERE id=1').fetchone()
            return dict(request=dict(row) if row else None,worker_last_seen=worker[0] if worker else None)

    def claim(self):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR REPLACE INTO worker VALUES(1,?)', (self.now(),))
            if db.execute("SELECT 1 FROM requests WHERE state='running'").fetchone():
                return None
            row = db.execute("SELECT * FROM requests WHERE state='pending' ORDER BY id LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE requests SET state='running',started_at=? WHERE id=?", (self.now(),row['id']))
            return dict(db.execute('SELECT * FROM requests WHERE id=?',(row['id'],)).fetchone())

    def finish(self, ident, error=None):
        with self.connection() as db:
            changed = db.execute("UPDATE requests SET state=?,error=?,finished_at=? WHERE id=? AND state='running'",
                                 ('failed' if error else 'success',error,self.now(),ident)).rowcount
            if not changed:
                raise ValueError('No running update request with this ID')
            return dict(db.execute('SELECT * FROM requests WHERE id=?',(ident,)).fetchone())
