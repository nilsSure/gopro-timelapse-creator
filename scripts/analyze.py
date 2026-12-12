#!/usr/bin/env python3
"""Resumable, read-only JPEG analysis; metrics are in 8-bit intensity units."""
import argparse
import sqlite3
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import cv2
import numpy as np
from tqdm import tqdm

SCHEMA = '''CREATE TABLE IF NOT EXISTS frame_analysis (
 path TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
 config TEXT NOT NULL, width INTEGER, height INTEGER, brightness REAL,
 median_brightness REAL, contrast REAL, sharpness REAL, black_ratio REAL,
 white_ratio REAL, red_mean REAL, green_mean REAL, blue_mean REAL,
 p01 REAL, p05 REAL, p50 REAL, p95 REAL, p99 REAL,
 is_dark INTEGER, is_black INTEGER, is_bright INTEGER, is_blurry INTEGER,
 error TEXT, analyzed_at TEXT NOT NULL
)'''

def analyze(job, root, args, config):
    path, size, mtime = job
    stamp = datetime.now(timezone.utc).isoformat()
    try:
        p = (root / path).resolve()
        if not p.is_relative_to(root): raise ValueError('Path outside input root')
        st = p.stat()
        if (st.st_size, st.st_mtime_ns) != (size, mtime): raise ValueError('File changed since scan; rerun scan.py')
        im = cv2.imread(str(p), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        if im is None: raise ValueError('JPEG decode failed')
        h,w = im.shape[:2]
        scale = min(args.width/w, args.height/h, 1.0)
        im = cv2.resize(im,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(im,cv2.COLOR_BGR2GRAY)
        mean = float(gray.mean()); contrast = float(gray.std())
        sharp = float(cv2.Laplacian(gray,cv2.CV_64F).var())
        black = float(np.mean(gray <= 12)); white = float(np.mean(gray >= 245))
        b,g,r = map(float,cv2.mean(im)[:3])
        q = list(map(float,np.percentile(gray,[1,5,50,95,99])))
        st = p.stat()
        if (st.st_size,st.st_mtime_ns)!=(size,mtime): raise ValueError('File changed during analysis')
        return (path,size,mtime,config,w,h,mean,q[2],contrast,sharp,black,white,r,g,b,*q,int(mean<35),int(black>=.95),int(white>=.50),int(sharp<40),None,stamp)
    except (OSError,ValueError,cv2.error) as e:
        return (path,size,mtime,config,*([None]*20),str(e),stamp)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',default='/metadata/timelapse.db'); p.add_argument('--input',default='/input')
    p.add_argument('--sequence',action='append',help='Logical sequence ID; repeat to select multiple')
    p.add_argument('--workers',type=int,default=8); p.add_argument('--batch',type=int,default=250)
    p.add_argument('--width',type=int,default=800); p.add_argument('--height',type=int,default=600)
    p.add_argument('--force',action='store_true'); p.add_argument('--dry-run',action='store_true')
    a=p.parse_args()
    if min(a.workers,a.batch,a.width,a.height)<1: p.error('Numeric options must be positive')
    root=Path(a.input).resolve()
    if not root.is_dir() or not Path(a.db).is_file(): p.error('Input directory or database missing')
    cv2.setNumThreads(1)
    config=json.dumps({'version':1,'width':a.width,'height':a.height,'opencv':cv2.__version__},sort_keys=True)
    with sqlite3.connect(a.db) as c:
        ids={r[0] for r in c.execute('SELECT logical_id FROM logical_sequences')}
        if a.sequence and set(a.sequence)-ids: p.error('Unknown logical IDs: '+str(set(a.sequence)-ids))
        where=' WHERE f.logical_id IN ('+','.join('?' for _ in a.sequence)+')' if a.sequence else ''
        jobs=c.execute('SELECT p.path,p.size_bytes,p.mtime_ns FROM logical_sequence_frames f JOIN photos p ON p.path=f.path'+where+' ORDER BY f.logical_id,f.frame_index',a.sequence or []).fetchall()
        exists=c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='frame_analysis'").fetchone()
        known={} if a.force or not exists else {r[0]:r[1:] for r in c.execute('SELECT path,size_bytes,mtime_ns,config,error FROM frame_analysis')}
        pending=[j for j in jobs if known.get(j[0])!=(j[1],j[2],config,None)]
        print(f'Selected: {len(jobs):,} | Cached: {len(jobs)-len(pending):,} | Pending: {len(pending):,}')
        if a.dry_run: return
        c.execute(SCHEMA); c.commit()
        errors=0
        with ThreadPoolExecutor(max_workers=a.workers) as pool, tqdm(total=len(pending),unit='frame') as bar:
            for i in range(0,len(pending),a.batch):
                rows=list(pool.map(lambda j: analyze(j,root,a,config),pending[i:i+a.batch]))
                with c: c.executemany('INSERT OR REPLACE INTO frame_analysis VALUES ('+','.join(['?']*26)+')',rows)
                errors+=sum(r[-2] is not None for r in rows); bar.update(len(rows))
        print(f'Analyzed: {len(pending):,} | Errors: {errors:,} | Database: {a.db}')
        if errors: raise SystemExit(1)

if __name__=='__main__': main()
