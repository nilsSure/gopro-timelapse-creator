#!/usr/bin/env python3
"""Build a reproducible sequence index from scan.py's photos table."""
import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median

INTERVALS = (0.5, 1, 2, 5, 10, 30, 60)

def timestamp(value):
    try:
        return datetime.strptime(value.rstrip('Z'), '%Y:%m:%d %H:%M:%S')
    except (ValueError, AttributeError):
        return None

def delta(a, b, field='camera_time'):
    x, y = timestamp(a[field]), timestamp(b[field])
    return (y-x).total_seconds() if x and y else None

def step(a, b):
    n = b['frame_number'] - a['frame_number']
    if n < 0 and b['directory_number'] > a['directory_number'] and a['frame_number'] >= 9900 and b['frame_number'] <= 100:
        n += 9999  # GoPro counters normally run 0001..9999
    return n

def estimate(rows):
    samples = []
    for i in range(0, len(rows)-1, 20):
        window = rows[i:i+21]
        steps = [step(a,b) for a,b in zip(window,window[1:])]
        elapsed = delta(window[0], window[-1])
        if elapsed is not None and elapsed > 0 and all(n == 1 for n in steps) and len(steps) >= 4:
            samples.append(elapsed/len(steps))
    if not samples:
        return None, None, 'unknown'
    raw = median(samples)
    nearest = min(INTERVALS, key=lambda x: abs(x-raw))
    interval = nearest if abs(nearest-raw) <= max(.12, nearest*.1) else raw
    confidence = 'high' if len(samples)>=3 and sum(abs(s-interval)<=max(.12,interval*.1) for s in samples)/len(samples)>=.8 else 'low'
    return interval, round(raw,4), confidence

def split(rows):
    interval, _, _ = estimate(rows)
    parts = [[rows[0]]]
    for a,b in zip(rows,rows[1:]):
        n, dt = step(a,b), delta(a,b)
        # Conservative split: keep missing frames if elapsed time is plausible.
        if n <= 0 or (dt is not None and (dt < 0 or dt > max(120, (interval or 60)*max(n,1)*5))):
            parts.append([])
        parts[-1].append(b)
    return parts

def summarize(sid, rows, fps):
    interval, raw, confidence = estimate(rows)
    orientations = Counter(r['orientation'] for r in rows)
    orientation = next(iter(orientations)) if len(orientations)==1 else None
    dimensions = {(r['height'],r['width']) if r['orientation'] in (5,6,7,8) else (r['width'],r['height']) for r in rows}
    width,height = next(iter(dimensions)) if len(dimensions)==1 else (None,None)
    missing = sum(max(0,step(a,b)-1) for a,b in zip(rows,rows[1:]))
    gaps = sum(1 for a,b in zip(rows,rows[1:]) if (d:=delta(a,b)) is not None and interval is not None and abs(d-interval*step(a,b))>max(2,interval*2))
    gps = [r['gps_time'] for r in rows if timestamp(r['gps_time'])]
    flags = []
    if missing: flags.append('missing_counter_values')
    if gaps: flags.append('timing_anomalies')
    if orientation is None or orientation not in range(1,9): flags.append('orientation_review')
    if len(dimensions)>1: flags.append('mixed_dimensions')
    if confidence!='high': flags.append('interval_review')
    return dict(sequence_id=sid,prefix=rows[0]['prefix'],frame_count=len(rows),capture_interval=interval,interval_estimate=raw,interval_confidence=confidence,capture_duration=delta(rows[0],rows[-1]),video_seconds=round(len(rows)/fps,3),camera_start=rows[0]['camera_time'],camera_end=rows[-1]['camera_time'],gps_start=gps[0] if gps else None,gps_end=gps[-1] if gps else None,gps_coverage=round(100*len(gps)/len(rows),2),first_directory=rows[0]['directory_number'],last_directory=rows[-1]['directory_number'],first_frame=rows[0]['frame_number'],last_frame=rows[-1]['frame_number'],orientation=orientation,orientation_counts=dict(orientations),width=width,height=height,missing_frames=missing,timing_anomalies=gaps,flags=flags)

SCHEMA = '''CREATE TABLE IF NOT EXISTS sequences (
 sequence_id TEXT PRIMARY KEY, prefix TEXT NOT NULL, frame_count INTEGER NOT NULL,
 capture_interval REAL, interval_estimate REAL, interval_confidence TEXT,
 capture_duration REAL, video_seconds REAL, camera_start TEXT, camera_end TEXT,
 gps_start TEXT, gps_end TEXT, gps_coverage REAL, first_directory INTEGER,
 last_directory INTEGER, first_frame INTEGER, last_frame INTEGER, orientation INTEGER,
 orientation_counts TEXT, width INTEGER, height INTEGER, missing_frames INTEGER,
 timing_anomalies INTEGER, flags TEXT);
CREATE TABLE IF NOT EXISTS sequence_frames (
 sequence_id TEXT NOT NULL REFERENCES sequences(sequence_id), frame_index INTEGER NOT NULL,
 path TEXT NOT NULL UNIQUE REFERENCES photos(path), PRIMARY KEY(sequence_id,frame_index));
CREATE TABLE IF NOT EXISTS merge_candidates (
 left_id TEXT NOT NULL REFERENCES sequences(sequence_id), right_id TEXT NOT NULL REFERENCES sequences(sequence_id),
 camera_gap REAL, counter_step INTEGER, PRIMARY KEY(left_id,right_id));'''

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',default='/metadata/timelapse.db')
    p.add_argument('--manifest',default='/metadata/sequences.json')
    p.add_argument('--fps',type=float,default=30)
    p.add_argument('--dry-run',action='store_true')
    args=p.parse_args()
    if not 0 < args.fps <= 240: p.error('fps must be > 0 and <= 240')
    if not Path(args.db).is_file(): p.error('database does not exist')
    with sqlite3.connect(args.db) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        groups=defaultdict(list)
        excluded=0
        for r in db.execute("SELECT *, json_extract(metadata_json,'$.Orientation') AS orientation FROM photos ORDER BY directory_number,frame_number,path"):
            if r['error'] or not re.fullmatch(r'G\d{3}',r['prefix'] or '') or r['directory_number'] is None or r['frame_number'] is None:
                excluded+=1; continue
            groups[r['prefix']].append(r)
        sequences=[]; mappings=[]; boundaries=[]
        for prefix, rows in groups.items():
            parts=split(rows)
            for i,part in enumerate(parts,1):
                sid=prefix if len(parts)==1 else f'{prefix}_{i:02d}'
                s=summarize(sid,part,args.fps)
                sequences.append(s); boundaries.append((s,part[0],part[-1]))
                mappings.extend((sid,i,r['path']) for i,r in enumerate(part))
        boundaries.sort(key=lambda x:(x[1]['directory_number'],x[1]['frame_number']))
        candidates=[]
        for (a,_,last),(b,first,_) in zip(boundaries,boundaries[1:]):
            dt=delta(last,first); n=step(last,first)
            if a['prefix']!=b['prefix'] and dt is not None and 0<=dt<=max(2,a['capture_interval'] or 0,b['capture_interval'] or 0) and a['orientation']==b['orientation'] and a['orientation'] is not None:
                candidates.append(dict(left_id=a['sequence_id'],right_id=b['sequence_id'],camera_gap=dt,counter_step=n))
        manifest=dict(fps=args.fps,excluded_photos=excluded,total_frames=len(mappings),sequences=sequences,merge_candidates=candidates)
        if not args.dry_run:
            db.executescript(SCHEMA)
            with db:
                for table in ('logical_sequence_frames','logical_sequence_members','logical_sequences','merge_candidates','sequence_frames','sequences'):
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                        db.execute(f'DELETE FROM {table}')
                for s in sequences:
                    values={k:json.dumps(v) if isinstance(v,(dict,list)) else v for k,v in s.items()}
                    db.execute(f"INSERT INTO sequences ({','.join(values)}) VALUES ({','.join(':'+k for k in values)})",values)
                db.executemany('INSERT INTO sequence_frames VALUES (?,?,?)',mappings)
                db.executemany('INSERT INTO merge_candidates VALUES (:left_id,:right_id,:camera_gap,:counter_step)',candidates)
            out=Path(args.manifest); out.parent.mkdir(parents=True,exist_ok=True)
            tmp=out.with_suffix(out.suffix+'.tmp'); tmp.write_text(json.dumps(manifest,indent=2),encoding='utf-8'); tmp.replace(out)
        print(f'Sequences: {len(sequences)} | Frames: {len(mappings)} | Excluded: {excluded} | Merge candidates: {len(candidates)}')
        for s in sequences:
            print(f"{s['sequence_id']:10} {s['frame_count']:6} frames  interval={s['capture_interval']}  orientation={s['orientation']}  flags={','.join(s['flags']) or '-'}")
        for c in candidates: print('Possible merge:',c)
        if args.dry_run: print('Dry run: no changes written.')

if __name__=='__main__': main()
