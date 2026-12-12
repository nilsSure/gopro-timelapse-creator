#!/usr/bin/env python3
"""Resolve logical video dates without changing original metadata."""
import argparse
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone, date
from pathlib import Path
from statistics import median
from merge import gps_parse


def camera_parse(value):
    try:
        return datetime.fromisoformat(value[:10].replace(':','-')+value[10:]).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',default='/metadata/timelapse.db')
    p.add_argument('--dry-run',action='store_true')
    p.add_argument('--infer',action='store_true',help='Allow provisional dates from adjacent clock segments')
    p.add_argument('--max-gap-hours',type=float,default=12)
    modes=p.add_mutually_exclusive_group()
    modes.add_argument('--list-segments',action='store_true')
    modes.add_argument('--list',action='store_true')
    modes.add_argument('--set',nargs=2,metavar=('LOGICAL_ID','DATE'))
    modes.add_argument('--clear',metavar='LOGICAL_ID')
    a=p.parse_args()
    if not Path(a.db).is_file(): p.error('Database not found')
    if a.max_gap_hours<=0: p.error('Gap must be positive')
    with sqlite3.connect(a.db) as c:
        c.execute('BEGIN IMMEDIATE' if not (a.dry_run or a.list or a.list_segments) else 'BEGIN')
        ids=[r[0] for r in c.execute('SELECT logical_id FROM logical_sequences ORDER BY logical_id')]
        if not ids: p.error('Run merge.py first')
        c.execute('CREATE TABLE IF NOT EXISTS recording_dates (logical_id TEXT PRIMARY KEY, resolved_date TEXT, source TEXT NOT NULL, segment INTEGER, offset_seconds REAL)')
        old={r[0]:r[1] for r in c.execute("SELECT logical_id,resolved_date FROM recording_dates WHERE source='manual'") if r[0] in ids}
        if a.set:
            lid,d=a.set
            if lid not in ids: p.error('Unknown logical ID')
            try: old[lid]=date.fromisoformat(d).isoformat()
            except ValueError: p.error('Use YYYY-MM-DD')
        if a.clear:
            if a.clear not in ids: p.error('Unknown logical ID')
            old.pop(a.clear,None)
        segments=[]; info={}; previous=None
        for lid in ids:
            rows=[(camera_parse(t),gps_parse(g)) for t,g in c.execute('SELECT p.camera_time,p.gps_time FROM logical_sequence_frames f JOIN photos p ON p.path=f.path WHERE f.logical_id=? ORDER BY f.frame_index',(lid,))]
            times=[t for t,g in rows if t]; gps=[g for t,g in rows if g]
            offsets=[(g-t).total_seconds() for t,g in rows if t and g]
            start=times[0] if times else None; end=times[-1] if times else None
            broken=not times or len(times)!=len(rows) or any(b<a for a,b in zip(times,times[1:]))
            gap=(start-previous).total_seconds() if start and previous else None
            if not segments or broken or gap is None or gap<0 or gap>a.max_gap_hours*3600:
                segments.append([])
            segments[-1].append(lid)
            info[lid]=(start,gps,offsets,broken)
            previous=None if broken else end
        plans=[]; counts=Counter()
        for i,members in enumerate(segments,1):
            offsets=[o for lid in members for o in info[lid][2]]
            stable=len(offsets)>=3 and max(offsets)-min(offsets)<=2 and not any(info[lid][3] for lid in members)
            offset=median(offsets) if stable else None
            print(f'Segment {i}: {members[0]} .. {members[-1]} | GPS pairs={len(offsets)} | offset={offset} | stable={stable}')
            for lid in members:
                start,gps,_,_=info[lid]
                if lid in old: d,source=old[lid],'manual'
                elif gps: d,source=gps[0].date().isoformat(),'gps'
                elif a.infer and offset is not None and start:
                    d,source=(start+timedelta(seconds=offset)).date().isoformat(),'inferred'
                else: d,source=None,'unknown'
                plans.append((lid,d,source,i,offset))
        if a.list_segments: c.rollback(); return
        if a.list:
            for r in c.execute('SELECT logical_id,resolved_date,source FROM recording_dates ORDER BY logical_id'): print(*r)
            c.rollback(); return
        plans.sort(); names=[]
        for lid,d,source,i,offset in plans:
            counts[d]+=1; name=f'{d or "unknown-date"}_{counts[d]:03d}_{lid}.mp4'
            names.append((counts[d],name,lid)); print(f'{name:55} {source}')
        print('Sources:',dict(Counter(r[2] for r in plans)))
        if a.dry_run: c.rollback(); print('Dry run: no changes written'); return
        c.execute('DELETE FROM recording_dates')
        c.executemany('INSERT INTO recording_dates VALUES (?,?,?,?,?)',plans)
        c.execute("UPDATE logical_sequences SET filename='temporary-date-resolution-' || logical_id")
        c.executemany('UPDATE logical_sequences SET date_counter=?,filename=? WHERE logical_id=?',names)
        c.commit(); print('Dates and filenames saved; GPS metadata unchanged.')

if __name__=='__main__': main()
