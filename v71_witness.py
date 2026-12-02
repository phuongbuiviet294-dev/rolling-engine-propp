"""Prospective observation only. No wager API or future signal display."""
import hashlib, json, sqlite3, time
from pathlib import Path
from contextlib import closing

START_DAY = 92  # D1–D91 previously inspected; never backfill.

def digest(numbers):
    return hashlib.sha256(','.join(str(x) for x in numbers).encode()).hexdigest()

def _update_unanchored(path, build, days, seq, pending=None):
    if seq < START_DAY:
        return []
    if type(seq) is not int or set(days) != set(range(1, seq+1)):
        raise ValueError('history must contain all DaySeq 1..current')
    for d, a in days.items():
        if not 1 <= len(a) <= 288 or any(type(x) is not int or not 1 <= x <= 12 for x in a):
            raise ValueError(f'invalid Number or length D{d}')
    nums = days[seq]; r = len(nums)
    g = None
    if pending is not None:
        g = pending['group']
        if not (180 <= r < 288 and pending['open_round'] == r and type(g) is int and 1 <= g <= 4 and pending['status'] == 'PENDING' and pending['play_action'] == 'BET'):
            raise ValueError('invalid prospective candidate')
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS events (day INTEGER, open_r INTEGER, prefix TEXT NOT NULL, prediction INTEGER NOT NULL, observed_at REAL NOT NULL, result INTEGER, settled_prefix TEXT, settled_at REAL, PRIMARY KEY(day,open_r))')
        db.execute('CREATE TABLE IF NOT EXISTS observations (day INTEGER, round INTEGER, prefix TEXT NOT NULL, candidate INTEGER NOT NULL, observed_at REAL NOT NULL, PRIMARY KEY(day,round))')
        db.execute('BEGIN IMMEDIATE')
        def get(k):
            x=db.execute('SELECT value FROM meta WHERE key=?',(k,)).fetchone()
            return None if x is None else json.loads(x[0])
        def put(k,v):
            db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(k,json.dumps(v)))
        old_build=get('build'); last=get('frontier'); old_manifest=get('manifest')
        if old_build is not None and old_build != build:
            raise ValueError('build changed; study suspended')
        if last is not None:
            if (seq,r) < tuple(last): raise ValueError('source rollback; study suspended')
            for ds, (n,h) in old_manifest.items():
                d=int(ds); a=days.get(d,[])
                if len(a)<n or digest(a[:n])!=h or (d<last[0] and len(a)!=n):
                    raise ValueError(f'history revised D{d}; study suspended')
        old=db.execute('SELECT prefix,candidate FROM observations WHERE day=? AND round=?',(seq,r)).fetchone()
        sig=digest(nums)
        if old is not None and old!=(sig,int(g is not None)):
            raise ValueError('same-frontier observation changed; study suspended')
        for d,op,prefix,pred,result,settled_prefix in db.execute('SELECT day,open_r,prefix,prediction,result,settled_prefix FROM events').fetchall():
            a=days[d]
            if len(a)<op or digest(a[:op])!=prefix: raise ValueError('forecast prefix revised')
            if result is not None:
                if len(a)<op+1 or digest(a[:op+1])!=settled_prefix: raise ValueError('settled result revised')
            elif len(a)>=op+1:
                db.execute('UPDATE events SET result=?,settled_prefix=?,settled_at=? WHERE day=? AND open_r=?',(int((a[op]-1)//3+1==pred),digest(a[:op+1]),time.time(),d,op))
        if g is not None:
            old=db.execute('SELECT prefix,prediction FROM events WHERE day=? AND open_r=?',(seq,r)).fetchone()
            if old is not None and old!=(sig,g): raise ValueError('same-frontier forecast changed')
            db.execute('INSERT OR IGNORE INTO events(day,open_r,prefix,prediction,observed_at) VALUES(?,?,?,?,?)',(seq,r,sig,g,time.time()))
        db.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?)',(seq,r,sig,int(g is not None),time.time()))
        put('build',build); put('frontier',[seq,r]); put('manifest',{str(d):[len(a),digest(a)] for d,a in days.items()})
        return db.execute('SELECT day,open_r,observed_at,result,settled_at FROM events ORDER BY day,open_r').fetchall()

def coverage(path):
    """Only report completed frontiers; never reveal current candidate or Group."""
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute('BEGIN')
        m=json.loads(db.execute("SELECT value FROM meta WHERE key='manifest'").fetchone()[0])
        obs=db.execute('SELECT day,round,observed_at FROM observations ORDER BY day,round').fetchall()
        counts={}
        for d,r,t in obs:
            if 180<=r<=287 and r<int(m[str(d)][0]): counts[d]=counts.get(d,0)+1
        rows=[]
        for d in sorted(int(x) for x in m if int(x)>=START_DAY):
            n=max(0,min(287,int(m[str(d)][0])-1)-179)
            rows.append({'DaySeq':d,'Eligible completed frontiers':n,'Observed frontiers':counts.get(d,0),'Unobserved frontiers':n-counts.get(d,0)})
        return rows

# Independent continuity anchor. This guard protects paper evidence, not predictions.
import os, tempfile, contextlib, sys, uuid
import fcntl

def _anchor(path):
    return Path(os.environ.get('V71_PAPER_AUDIT_ANCHOR') or (str(path)+'.anchor.json')).resolve()

@contextlib.contextmanager
def _locked(anchor):
    if not anchor.parent.is_dir():
        raise ValueError('anchor parent missing; restore durable audit storage')
    with open(str(anchor)+'.lock','a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield

def _save(anchor, obj):
    fd, name = tempfile.mkstemp(prefix=anchor.name+'.', dir=anchor.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(obj,f,sort_keys=True); f.flush(); os.fsync(f.fileno())
        os.replace(name,anchor)
        dfd=os.open(anchor.parent,os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    finally:
        if os.path.exists(name): os.unlink(name)

def _hash_db(path):
    # Only support the default rollback journal, not a live WAL or hot journal.
    if any(Path(str(path)+suffix).exists() for suffix in ('-wal','-journal')):
        raise ValueError('unexpected SQLite journal; audit integrity cannot be verified')
    if not path.is_file(): raise ValueError('database missing; study suspended')
    with path.open('rb') as f:
        h=hashlib.sha256()
        for chunk in iter(lambda:f.read(65536),b''): h.update(chunk)
    return h.hexdigest()

def initialize(path):
    path=Path(path).resolve(); anchor=_anchor(path)
    if anchor==path: raise ValueError('anchor must differ from database')
    with _locked(anchor):
        if anchor.exists() or path.exists(): raise ValueError('study already exists; never reinitialize')
        _save(anchor,dict(version=1,study_id=str(uuid.uuid4()),status='NEW',db=str(path),created_at=time.time()))

def update(path, build, days, seq, pending=None):
    if seq < START_DAY: return []
    path=Path(path).resolve(); anchor=_anchor(path)
    if path==anchor: raise ValueError('anchor must differ from database')
    with _locked(anchor):
        if not anchor.is_file(): raise ValueError('audit anchor missing; restore backup or explicitly initialize a NEW study')
        a=json.loads(anchor.read_text(encoding='utf-8'))
        if a.get('status') not in ('NEW','ACTIVE'):
            raise ValueError('study suspended: '+str(a.get('reason',a.get('status'))))
        try:
            if a.get('version')!=1 or a.get('db')!=str(path): raise ValueError('study identity mismatch')
            if a['status']=='NEW':
                if path.exists(): raise ValueError('unexpected database before first observation')
            else:
                if a.get('build')!=build: raise ValueError('build/environment changed')
                if _hash_db(path)!=a.get('db_sha256'): raise ValueError('database changed or rolled back')
            # Crash between DB commit and anchor commit leaves INFLIGHT; never silently resume.
            a.update(status='INFLIGHT',build=build,attempted_at=time.time())
            _save(anchor,a)
            records=_update_unanchored(path,build,days,seq,pending)
            a.update(status='ACTIVE',db_sha256=_hash_db(path),last_verified_at=time.time())
            _save(anchor,a)
            return records
        except Exception as exc:
            a.update(status='SUSPENDED',reason=str(exc),suspended_at=time.time())
            _save(anchor,a)
            raise

if __name__=='__main__':
    if len(sys.argv)!=3 or sys.argv[1]!='init':
        raise SystemExit('Usage: python v71_witness.py init /durable/path/new_study.sqlite3')
    initialize(sys.argv[2]); print('NEW paper audit initialized; no history backfilled.')
