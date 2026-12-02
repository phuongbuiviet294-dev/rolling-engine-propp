#!/usr/bin/env python3
"""Read-only V71.18.5 retrospective paper-audit verifier (Linux/POSIX).
Never creates, updates, or initializes a study. Does not expose predictions.
Local hashes do not prove independent timestamps or protect against joint rollback.
"""
import argparse, hashlib, json, math, os, sqlite3, sys, fcntl
from pathlib import Path
from contextlib import closing

def require(ok, message):
    if not ok:
        raise ValueError(message)

def sha(path):
    require(path.is_file(), 'database missing')
    require(not any(Path(str(path)+s).exists() for s in ('-wal','-journal')), 'unexpected SQLite journal')
    with path.open('rb') as f:
        h = hashlib.sha256()
        for chunk in iter(lambda:f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()

def verify(db_path, anchor_path):
    db_path, anchor_path = Path(db_path).resolve(), Path(anchor_path).resolve()
    require(db_path != anchor_path, 'database and anchor must differ')
    # Same lock as V71.18.5 writer; no creation of a missing lock file.
    with open(str(anchor_path)+'.lock', 'rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        anchor = json.loads(anchor_path.read_text())
        require(anchor.get('status') == 'ACTIVE', 'study is not ACTIVE: '+str(anchor.get('status')))
        require(anchor.get('version') == 1 and anchor.get('db') == str(db_path), 'study identity mismatch')
        fingerprint = sha(db_path)
        require(fingerprint == anchor.get('db_sha256'), 'database checksum mismatch')
        with closing(sqlite3.connect(db_path.as_uri()+'?mode=ro', uri=True, timeout=10)) as con:
            con.execute('PRAGMA query_only=ON')
            con.execute('BEGIN')
            require(con.execute('PRAGMA integrity_check').fetchall()==[('ok',)], 'SQLite integrity failed')
            meta={k:json.loads(v) for k,v in con.execute('SELECT key,value FROM meta')}
            require(meta.get('build') == anchor.get('build'), 'build mismatch')
            manifest={int(k):v for k,v in meta['manifest'].items()}
            day, r=meta['frontier']
            require(day>=92 and set(manifest)==set(range(1,day+1)), 'manifest DaySeq gap')
            require(manifest[day][0]==r, 'frontier length mismatch')
            require(all(type(n) is int and 1<=n<=288 and isinstance(h,str) and len(h)==64 for n,h in manifest.values()), 'invalid manifest')
            obs={ (d,op):(prefix,candidate,t) for d,op,prefix,candidate,t in con.execute('SELECT day,round,prefix,candidate,observed_at FROM observations') }
            events={ (d,op):(prefix,t,result,settled_prefix,st) for d,op,prefix,t,result,settled_prefix,st in con.execute('SELECT day,open_r,prefix,observed_at,result,settled_prefix,settled_at FROM events') }
            require((day,r) in obs and max(obs)==(day,r), 'frontier observation missing or inconsistent')
            require(all(92<=d<=day and 1<=op<=manifest[d][0] and flag in (0,1) and math.isfinite(t) for (d,op),(_,flag,t) in obs.items()), 'invalid observation')
            require(set(events)=={k for k,v in obs.items() if v[1]==1}, 'candidate/event mismatch')
            for (d,op),(prefix,t,result,settled_prefix,st) in events.items():
                require(180<=op<=287 and prefix==obs[d,op][0] and math.isfinite(t), 'event/frontier mismatch')
                if op < manifest[d][0]:
                    require(result in (0,1) and isinstance(settled_prefix,str) and len(settled_prefix)==64 and st is not None and math.isfinite(st) and st>=t, 'invalid settlement')
                else:
                    require(result is None and settled_prefix is None and st is None, 'premature settlement')
            rows=[]
            for d in range(92,day+1):
                eligible=max(0,min(287,manifest[d][0]-1)-179)
                observed=sum(1 for dd,op in obs if dd==d and 180<=op<=287 and op<manifest[d][0])
                settled=[e[2] for (dd,op),e in events.items() if dd==d and e[2] is not None]
                rows.append(dict(day=d,eligible_completed=eligible,observed_completed=observed,unobserved=eligible-observed,settled_forecasts=len(settled),wins=sum(settled)))
        require(sha(db_path)==fingerprint and json.loads(anchor_path.read_text())==anchor, 'study changed during verification')
        totals={k:sum(row[k] for row in rows) for k in ('eligible_completed','observed_completed','unobserved','settled_forecasts','wins')}
        n,k=totals['settled_forecasts'],totals['wins']
        totals['observed_accuracy']=k/n if n else None
        return {'status':'LOCAL_INTEGRITY_PASS','study_id':anchor['study_id'],'totals':totals,'days':rows,'settled_events':[[d,op,e[1],e[2],e[4]] for (d,op),e in sorted(events.items()) if e[2] is not None],'limitations':'Local integrity only; no independent timestamp proof, no proof against joint database/anchor rollback, no claim of predictive advantage.'}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('db');p.add_argument('anchor')
    args=p.parse_args()
    try: print(json.dumps(verify(args.db,args.anchor),indent=2))
    except Exception as e:
        print(json.dumps({'status':'FAIL','reason':str(e)},indent=2));return 1
    return 0
if __name__=='__main__':sys.exit(main())
