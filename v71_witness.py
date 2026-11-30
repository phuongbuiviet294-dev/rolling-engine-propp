"""Read-only prospective observation of a frozen V71 replay. No wager API."""
import hashlib, json, sqlite3, time
from pathlib import Path

START_DAY = 90  # D1-D89 already inspected; not an independent validation set.

def digest(numbers):
    return hashlib.sha256(','.join(str(int(x)) for x in numbers).encode()).hexdigest()

def update(path, build, days, seq, pending=None):
    """days maps DaySeq to contiguous Number lists. Only current frontier can OPEN.
    Settlement requires unchanged prefix; historical predictions never synthesized.
    Caller must verify source and Cambodia date before calling.
    """
    seq = int(seq)
    nums = days[seq]
    r = len(nums)
    if seq < START_DAY:
        return []
    if not 1 <= r <= 288:
        raise ValueError('invalid frontier')
    if any(type(x) is not int or not 1 <= x <= 12 for x in nums):
        raise ValueError('invalid Number')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=10) as db:
        db.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS events (day INTEGER, open_r INTEGER, prefix TEXT NOT NULL, prediction INTEGER NOT NULL, observed_at REAL NOT NULL, result INTEGER, settled_prefix TEXT, settled_at REAL, PRIMARY KEY(day,open_r))')
        db.execute('BEGIN IMMEDIATE')
        old = db.execute("SELECT value FROM meta WHERE key='build'").fetchone()
        if old and old[0] != build:
            raise ValueError('build changed; keep original database, use a new study')
        db.execute("INSERT OR IGNORE INTO meta VALUES ('build',?)", (build,))
        last = db.execute("SELECT value FROM meta WHERE key='frontier'").fetchone()
        if last:
            old_d, old_r, old_hash = json.loads(last[0])
            old_nums = days.get(old_d)
            if (seq,r) < (old_d,old_r) or old_nums is None or len(old_nums)<old_r or digest(old_nums[:old_r]) != old_hash:
                raise ValueError('source rollback or revision; study suspended')
        for d,op,prefix,g,result,settled_prefix in db.execute('SELECT day,open_r,prefix,prediction,result,settled_prefix FROM events').fetchall():
            a = days.get(d)
            if a is None or len(a)<op or digest(a[:op]) != prefix:
                raise ValueError('observed prefix missing/revised; study suspended')
            if result is not None:
                if len(a)<op+1 or digest(a[:op+1]) != settled_prefix:
                    raise ValueError('settled Number revised; study suspended')
            elif len(a)>=op+1:
                actual=(a[op]-1)//3+1
                db.execute('UPDATE events SET result=?,settled_prefix=?,settled_at=? WHERE day=? AND open_r=?', (int(actual==g),digest(a[:op+1]),time.time(),d,op))
        if pending is not None:
            op=int(pending['open_round']); g=int(pending['group'])
            if not (180<=r<288 and op==r and 1<=g<=4 and pending['status']=='PENDING' and pending['play_action']=='BET'):
                raise ValueError('invalid prospective candidate')
            key=(seq,r)
            old_event=db.execute('SELECT prefix,prediction FROM events WHERE day=? AND open_r=?',key).fetchone()
            if old_event and old_event!=(digest(nums),g):
                raise ValueError('same-frontier forecast changed; study suspended')
            db.execute('INSERT OR IGNORE INTO events(day,open_r,prefix,prediction,observed_at) VALUES(?,?,?,?,?)',(*key,digest(nums),g,time.time()))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('frontier',?)",(json.dumps([seq,r,digest(nums)]),))
        return db.execute('SELECT day,open_r,observed_at,result,settled_at FROM events ORDER BY day,open_r').fetchall()
