"""Standard-library SQLite reader, compatible with ALAS Python 3.7."""
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


class KnowledgeBase:
    def __init__(self, path=None):
        default = Path(__file__).resolve().parents[2] / '.local-knowledge' / 'alas_knowledge.sqlite3'
        self.path = Path(path or os.environ.get('ALAS_KNOWLEDGE_DB', default)).resolve()

    @contextmanager
    def connection(self):
        # A new connection for each call sees atomic publication immediately.
        db = sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def status(self):
        with self.connection() as db:
            active = dict(db.execute('SELECT * FROM snapshots WHERE active=1').fetchone() or {})
            counts = {name: db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
                      for name, table in [('entries', 'current_entries'), ('pending', 'verification_queue'),
                                          ('confirmed', 'confirmed_recommendations')]}
            latest = db.execute('SELECT attempted_at,successful_check_at,result,error,network_checked FROM sync_runs ORDER BY network_checked DESC,id DESC LIMIT 1').fetchone()
            return dict(version=active, last_sync=dict(latest) if latest else None, **counts)

    @staticmethod
    def decode(row):
        result = dict(row)
        for key in list(result):
            if key.endswith('_json'):
                value = result.pop(key)
                result[key[:-5]] = json.loads(value) if value is not None else None
        result['execution_ready'] = False
        return result

    def boards(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute('''SELECT c.page_id,c.title,c.image_date,c.page_modified_at,
                (SELECT COUNT(*) FROM entries e WHERE e.version=c.version AND e.page_id=c.page_id) AS entries
                FROM charts c JOIN snapshots s ON s.version=c.version AND s.active=1 ORDER BY c.page_id''')]

    def lookup(self, equipment, include_previous=False):
        """Find a canonical ID or exact name. Historical advice is explicit opt-in."""
        with self.connection() as db:
            rows = db.execute('''SELECT * FROM confirmed_recommendations
                                 WHERE object_id=? OR name=? ORDER BY page_id,entry_id''',
                              (equipment, equipment)).fetchall()
            confirmed = [self.decode(row) for row in rows]
            for row in confirmed:
                row['is_current'] = True
            pending = [self.decode(row) for row in db.execute(
                '''SELECT v.* FROM verification_queue v WHERE object_id=? OR name=? OR label_ocr=?
                   OR EXISTS (SELECT 1 FROM candidates c JOIN equipment q ON q.object_id=c.object_id
                              WHERE c.version=v.version AND c.page_id=v.page_id AND c.entry_id=v.entry_id
                              AND (c.object_id=? OR q.name=?))
                   ORDER BY page_id,entry_id''', (equipment, equipment, equipment, equipment, equipment))]
            previous = []
            if include_previous:
                # Old conclusions remain available as dated evidence, never active advice.
                for row in db.execute('''SELECT d.version,d.page_id,d.entry_id,d.object_id,q.name,
                     c.image_date,c.image_sha256,c.source_url,d.conditions_json,d.evidence_json,d.reason,
                     d.decided_at FROM decisions d JOIN snapshots s ON s.version=d.version AND s.active=0
                     JOIN charts c ON c.version=d.version AND c.page_id=d.page_id
                     JOIN equipment q ON q.object_id=d.object_id
                     WHERE d.identity_confirmed=1 AND d.conditions_confirmed=1 AND d.rejected=0
                     AND (d.object_id=? OR q.name=?) ORDER BY s.built_at DESC,d.page_id,d.entry_id''',
                                      (equipment, equipment)):
                    item = self.decode(row)
                    item['is_current'] = False
                    previous.append(item)
            return dict(equipment=equipment, confirmed=confirmed, pending=pending, previous=previous,
                        execution_ready=False)

    def pending(self, limit=20):
        if limit < 1:
            raise ValueError('limit must be positive')
        with self.connection() as db:
            return [self.decode(row) for row in db.execute(
                'SELECT * FROM verification_queue ORDER BY page_id,entry_id LIMIT ?', (limit,))]
