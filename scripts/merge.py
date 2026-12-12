#!/usr/bin/env python3
import argparse
import sqlite3
import json
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter

from review import candidates as reviewed_candidates
DDL = [
'''CREATE TABLE IF NOT EXISTS logical_sequences (logical_id TEXT PRIMARY KEY, gps_date TEXT, date_counter INTEGER NOT NULL, filename TEXT NOT NULL UNIQUE, frame_count INTEGER NOT NULL, capture_interval REAL, video_seconds REAL NOT NULL, gps_start TEXT)''',
'''CREATE TABLE IF NOT EXISTS logical_sequence_members (logical_id TEXT NOT NULL REFERENCES logical_sequences(logical_id), member_index INTEGER NOT NULL, sequence_id TEXT NOT NULL UNIQUE REFERENCES sequences(sequence_id), PRIMARY KEY(logical_id,member_index))''',
'''CREATE TABLE IF NOT EXISTS logical_sequence_frames (logical_id TEXT NOT NULL REFERENCES logical_sequences(logical_id), frame_index INTEGER NOT NULL, path TEXT NOT NULL UNIQUE REFERENCES photos(path), PRIMARY KEY(logical_id,frame_index))''']

def gps_parse(value):
    if not value: return None
    try:
        value = value.strip()
        if len(value)>10 and value[4]==':' and value[7]==':':
            value=value[:10].replace(':','-')+value[10:]
        dt=datetime.fromisoformat(value.replace('Z','+00:00'))
        if dt.tzinfo is None: dt=dt.replace(tzinfo=timezone.utc)
        dt=dt.astimezone(timezone.utc)
        return dt if dt.year>=1980 else None
    except (ValueError,TypeError,OverflowError): return None

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--db',default='/metadata/timelapse.db')
    p.add_argument('--fps',type=float,default=30)
    p.add_argument('--allow-pending',action='store_true')
    p.add_argument('--dry-run',action='store_true')
    p.add_argument('--backup',default='/metadata/timelapse-before-merge.db')
    a=p.parse_args()
    if not 0<a.fps<=240: p.error('Invalid FPS')
    if not Path(a.db).is_file(): p.error('Database not found')
    with sqlite3.connect(a.db) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('BEGIN IMMEDIATE' if not a.dry_run else 'BEGIN')
        seq={r[0]:(r[1],r[2]) for r in c.execute('SELECT sequence_id,frame_count,capture_interval FROM sequences ORDER BY sequence_id')}
        reviews=reviewed_candidates(c)
        pending=[(l,r) for l,r,_,_,_,status in reviews if status=='pending']
        if pending and not a.allow_pending: raise SystemExit(f'Unreviewed candidates: {pending}. Run review.py first.')
        approved=[(l,r) for l,r,_,_,_,status in reviews if status=='approved']
        if len(dict(approved))!=len(approved) or len({r for l,r in approved})!=len(approved): raise SystemExit('Conflicting approved merge edges')
        if not seq: raise SystemExit('No sequences')
        nxt=dict(approved); incoming=set(nxt.values()); seen=set(); plans=[]; counts=Counter(); allpaths=set()
        for start in seq:
            if start in incoming: continue
            members=[]; s=start
            while s:
                if s in seen or s not in seq: raise SystemExit('Invalid merge chain')
                seen.add(s); members.append(s); s=nxt.get(s)
            lid='_'.join(members); frames=[]; firstgps=None
            for s in members:
                rows=list(c.execute('SELECT f.path,p.gps_time FROM sequence_frames f JOIN photos p ON p.path=f.path WHERE f.sequence_id=? ORDER BY f.frame_index',(s,)))
                if len(rows)!=seq[s][0]: raise SystemExit(f'Frame count mismatch: {s}')
                for path,gps in rows:
                    if path in allpaths: raise SystemExit(f'Duplicate path: {path}')
                    allpaths.add(path); frames.append(path)
                    if firstgps is None: firstgps=gps_parse(gps)
            date=firstgps.date().isoformat() if firstgps else None
            counts[date]+=1; counter=counts[date]
            filename=f'{date or "unknown-date"}_{counter:03d}_{lid}.mp4'
            intervals={seq[s][1] for s in members}
            interval=next(iter(intervals)) if len(intervals)==1 else None
            plans.append((lid,date,counter,filename,len(frames),interval,len(frames)/a.fps,firstgps.isoformat() if firstgps else None,members,frames))
        if seen!=set(seq) or len(allpaths)!=c.execute('SELECT COUNT(*) FROM sequence_frames').fetchone()[0]: raise SystemExit('Incomplete frame coverage')
        for r in plans: print(f'{r[3]:55} {r[4]:6} frames')
        print(f'Logical sequences: {len(plans)} | Frames: {len(allpaths)} | Unknown dates: {counts[None]}')
        if a.dry_run: print('Dry run: no changes written'); return
        backup=Path(a.backup)
        if backup.resolve()==Path(a.db).resolve(): raise SystemExit('Backup must differ from source')
        if not backup.exists():
            with sqlite3.connect(a.db) as source, sqlite3.connect(backup) as dest: source.backup(dest)
            print(f'Backup: {backup}')
        else: print(f'Existing backup retained: {backup}')
        for ddl in DDL: c.execute(ddl)
        for table in ('logical_sequence_frames','logical_sequence_members','logical_sequences'): c.execute('DELETE FROM '+table)
        for r in plans:
            c.execute('INSERT INTO logical_sequences VALUES (?,?,?,?,?,?,?,?)',r[:8])
            c.executemany('INSERT INTO logical_sequence_members VALUES (?,?,?)',((r[0],i,s) for i,s in enumerate(r[8],1)))
            c.executemany('INSERT INTO logical_sequence_frames VALUES (?,?,?)',((r[0],i,path) for i,path in enumerate(r[9],1)))
        if c.execute('PRAGMA foreign_key_check').fetchone(): raise SystemExit('Foreign key check failed')
        c.commit(); print('Logical sequence tables saved.')

if __name__=='__main__': main()
