#!/usr/bin/env python3
"""Review dataset-specific merge candidates; no approvals in source code."""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DDL = '''CREATE TABLE IF NOT EXISTS merge_decisions (
 left_id TEXT NOT NULL, right_id TEXT NOT NULL,
 candidate_fingerprint TEXT NOT NULL,
 decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
 reviewed_at TEXT NOT NULL,
 PRIMARY KEY(left_id,right_id,candidate_fingerprint))'''

def candidates(conn):
    # Fingerprint ordered membership, file identity and metadata, not just IDs.
    hashes = {}
    result = []
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='merge_decisions'").fetchone()
    for left,right,gap,step in conn.execute('SELECT left_id,right_id,camera_gap,counter_step FROM merge_candidates ORDER BY left_id,right_id'):
        for sid in (left,right):
            if sid not in hashes:
                h = hashlib.sha256()
                for row in conn.execute('SELECT f.frame_index,p.path,p.size_bytes,p.mtime_ns,p.metadata_json FROM sequence_frames f JOIN photos p ON p.path=f.path WHERE f.sequence_id=? ORDER BY f.frame_index',(sid,)):
                    h.update(json.dumps(tuple(row),ensure_ascii=False).encode()); h.update(b'\n')
                hashes[sid]=h.hexdigest()
        fp=hashlib.sha256(json.dumps([left,right,gap,step,hashes[left],hashes[right]]).encode()).hexdigest()
        old=conn.execute('SELECT decision FROM merge_decisions WHERE left_id=? AND right_id=? AND candidate_fingerprint=?',(left,right,fp)).fetchone() if exists else None
        result.append((left,right,gap,step,fp,old[0] if old else 'pending'))
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',default='/metadata/timelapse.db')
    p.add_argument('--sheets',default='/previews/contact_sheets_raw/merges')
    g=p.add_mutually_exclusive_group(required=True)
    for flag in ('list','interactive','approve-all','reject-all'): g.add_argument('--'+flag,action='store_true')
    for flag in ('approve','reject','reset'): g.add_argument('--'+flag,nargs=2,metavar=('LEFT','RIGHT'))
    a=p.parse_args()
    if not Path(a.db).is_file(): p.error('Database not found')
    with sqlite3.connect(a.db) as c:
        c.execute('BEGIN' if a.list else 'BEGIN IMMEDIATE')
        rows=candidates(c)
        if not a.list: c.execute(DDL)
        def save(row,decision):
            l,r,_,_,fp,_=row
            if decision=='pending': c.execute('DELETE FROM merge_decisions WHERE left_id=? AND right_id=? AND candidate_fingerprint=?',(l,r,fp))
            else: c.execute('INSERT OR REPLACE INTO merge_decisions VALUES (?,?,?,?,?)',(l,r,fp,decision,datetime.now(timezone.utc).isoformat()))
            print(f'{l} -> {r}: {decision}')
        if a.list:
            for l,r,gap,step,fp,status in rows: print(f'{l} -> {r} | gap={gap} | step={step} | {status}')
        elif a.interactive:
            for i,row in enumerate(rows,1):
                l,r,gap,step,_,status=row
                print(f'\n{i}/{len(rows)} {l} -> {r} | gap={gap} | step={step} | {status}\nSheet: {Path(a.sheets)/f"{l}_{r}.jpg"}')
                while True:
                    try: choice=input('[A]pprove [R]eject [S]kip [P]ending [Q]uit: ').strip().lower()
                    except (EOFError,KeyboardInterrupt): choice='q'
                    if choice in ('a','r','s','p','q'): break
                if choice=='q': break
                if choice!='s': save(row,{'a':'approved','r':'rejected','p':'pending'}[choice])
        elif a.approve_all or a.reject_all:
            for row in rows:
                if row[-1]=='pending': save(row,'approved' if a.approve_all else 'rejected')
        else:
            pair=a.approve or a.reject or a.reset
            row=next((r for r in rows if list(r[:2])==pair),None)
            if row is None: p.error('Not a current merge candidate')
            save(row,'approved' if a.approve else 'rejected' if a.reject else 'pending')
        current=candidates(c)
        print(' | '.join(f'{s}: {sum(r[-1]==s for r in current)}' for s in ('pending','approved','rejected')))

if __name__=='__main__': main()
