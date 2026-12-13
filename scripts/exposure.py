#!/usr/bin/env python3
"""Plan conservative local exposure corrections from indexed frame statistics."""
import argparse, sqlite3, math, json
from pathlib import Path
from statistics import median


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',type=Path,default=Path('/metadata/timelapse.db'))
    p.add_argument('--sequence',action='append')
    p.add_argument('--window',type=int,default=21)
    p.add_argument('--strength',type=float,default=.6)
    p.add_argument('--max-ev',type=float,default=.5)
    p.add_argument('--dry-run',action='store_true')
    a=p.parse_args()
    if a.window<3 or a.window%2==0 or not 0<=a.strength<=1 or not 0<=a.max_ev<=2: p.error('Use odd window >=3, strength 0..1, max-ev 0..2')
    if not a.db.is_file(): p.error('Database missing')
    config=json.dumps(dict(version=1,window=a.window,strength=a.strength,max_ev=a.max_ev),sort_keys=True)
    with sqlite3.connect(a.db) as c:
        ids=[r[0] for r in c.execute('SELECT logical_id FROM logical_sequences ORDER BY logical_id')]
        if a.sequence and set(a.sequence)-set(ids): p.error('Unknown sequence')
        plans=[]
        for sid in ids:
            if a.sequence and sid not in a.sequence: continue
            rows=c.execute('''SELECT f.path,p.size_bytes,p.mtime_ns,a.brightness,a.p95,a.is_dark,a.is_black,a.is_bright,a.error,a.size_bytes,a.mtime_ns,a.analyzed_at FROM logical_sequence_frames f JOIN photos p ON p.path=f.path LEFT JOIN frame_analysis a ON a.path=f.path WHERE f.logical_id=? ORDER BY f.frame_index''',(sid,)).fetchall()
            if any(r[3] is None or r[8] is not None or r[1:3]!=r[9:11] for r in rows): raise RuntimeError(f'{sid}: missing or stale analysis; rerun analyze.py')
            valid=[not any(r[5:8]) and r[3]>=35 for r in rows]
            # Break neighborhoods at protected frames and large brightness jumps.
            groups=[]; start=0
            for i in range(len(rows)):
                if i and (not valid[i] or not valid[i-1] or abs(math.log2(max(rows[i][3],1)/max(rows[i-1][3],1)))>.65): start=i
                groups.append(start)
            result=[]; half=a.window//2
            for i,r in enumerate(rows):
                ev=0.; reason='protected'
                if valid[i]:
                    neighbors=[rows[j][3] for j in range(max(0,i-half),min(len(rows),i+half+1)) if valid[j] and groups[j]==groups[i]]
                    reason='insufficient_context'
                    if len(neighbors)>=5:
                        # Approximate linear-light EV from gamma-encoded luminance.
                        ev=max(-a.max_ev,min(a.max_ev,2.2*a.strength*math.log2(median(neighbors)/r[3])))
                        if ev>0: ev=min(ev,max(0.,2.2*math.log2(250/max(r[4],1))))
                        if abs(ev)<.025: ev=0.
                        reason='local_median'
                result.append((sid,r[0],ev,reason,config,r[1],r[2],r[11]))
            print(f'{sid}: {len(result)} frames, {sum(abs(r[2])>0 for r in result)} adjusted, {sum(r[3]=="protected" for r in result)} protected, EV {min((r[2] for r in result),default=0):+.3f} .. {max((r[2] for r in result),default=0):+.3f}')
            plans.extend(result)
        if a.dry_run: return
        with c:
            c.execute('CREATE TABLE IF NOT EXISTS exposure_plan (logical_id TEXT NOT NULL,path TEXT NOT NULL,ev REAL NOT NULL,reason TEXT NOT NULL,config TEXT NOT NULL,size_bytes INTEGER NOT NULL,mtime_ns INTEGER NOT NULL,analyzed_at TEXT NOT NULL,PRIMARY KEY(logical_id,path))')
            for sid in set(r[0] for r in plans): c.execute('DELETE FROM exposure_plan WHERE logical_id=?',(sid,))
            c.executemany('INSERT INTO exposure_plan VALUES (?,?,?,?,?,?,?,?)',plans)
        print(f'Saved {len(plans)} corrections to exposure_plan')
if __name__=='__main__': main()
