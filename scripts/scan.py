import argparse
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from tqdm import tqdm

TAGS = ['DateTimeOriginal','SubSecTimeOriginal','CreateDate','GPSDateTime','ImageWidth','ImageHeight','Orientation','ExposureTime','ISO','WhiteBalance','ColorSpace','Model','SerialNumber','Software']
SCHEMA = '''CREATE TABLE IF NOT EXISTS photos (
 path TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
 directory_number INTEGER, prefix TEXT, frame_number INTEGER,
 camera_time TEXT, gps_time TEXT, width INTEGER, height INTEGER,
 metadata_json TEXT NOT NULL, error TEXT
); CREATE INDEX IF NOT EXISTS photos_prefix ON photos(prefix, directory_number, frame_number);'''

def scan(args):
    root = Path(args.input).resolve()
    if not root.is_dir():
        raise SystemExit(f'Input directory missing: {root}')
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.executescript(SCHEMA)
        known = {p:(s,m,e) for p,s,m,e in conn.execute('SELECT path,size_bytes,mtime_ns,error FROM photos')}
        pending = []
        total = skipped = 0
        for folder, dirs, names in os.walk(root):
            dirs.sort()
            for name in sorted(names):
                if Path(name).suffix.lower() not in ('.jpg','.jpeg'): continue
                p = Path(folder)/name
                st = p.stat()
                rel = p.relative_to(root).as_posix()
                total += 1
                if known.get(rel) == (st.st_size,st.st_mtime_ns,None):
                    skipped += 1
                else: pending.append((p,rel,st))
        print(f'Found {total:,} JPEGs; unchanged {skipped:,}; pending {len(pending):,}')
        errors = 0
        with tqdm(total=len(pending), unit='photo') as bar:
            for start in range(0,len(pending),args.batch):
                batch = pending[start:start+args.batch]
                cmd = ['exiftool','-json','-n','-fast2','-charset','filename=UTF8'] + ['-'+t for t in TAGS] + [str(p) for p,_,_ in batch]
                result = subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',errors='replace')
                try:
                    records = {r['SourceFile']:r for r in json.loads(result.stdout)}
                except (ValueError, KeyError, TypeError) as exc:
                    raise RuntimeError(f'ExifTool batch failed: {result.stderr}') from exc
                rows = []
                for p,rel,st in batch:
                    r = records.get(str(p),{})
                    error = r.get('Error') or (None if r else 'No ExifTool record')
                    if not error and not r.get('ImageWidth'): error = 'Missing image dimensions'
                    now = p.stat()
                    if (now.st_size,now.st_mtime_ns)!=(st.st_size,st.st_mtime_ns): error = 'File changed during scan'
                    errors += bool(error)
                    match = re.fullmatch(r'(G\d{3}|GOPR)(\d{4})',p.stem,re.I)
                    d = re.fullmatch(r'(\d{3})GOPRO',p.parent.name,re.I)
                    rows.append((rel,st.st_size,st.st_mtime_ns,int(d[1]) if d else None,match[1].upper() if match else None,int(match[2]) if match else None,r.get('DateTimeOriginal'),r.get('GPSDateTime'),r.get('ImageWidth'),r.get('ImageHeight'),json.dumps(r,ensure_ascii=False),error))
                with conn:
                    conn.executemany('INSERT OR REPLACE INTO photos VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',rows)
                bar.update(len(batch))
        print(f'Scan complete. New/updated: {len(pending):,}; errors: {errors:,}')
        print('Database:',db)
        print('Indexed rows:',conn.execute('SELECT count(*) FROM photos').fetchone()[0])

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--input',default='/input')
    parser.add_argument('--db',default='/metadata/timelapse.db')
    parser.add_argument('--batch',type=int,default=250)
    args = parser.parse_args()
    if not 1 <= args.batch <= 1000: parser.error('--batch must be between 1 and 1000')
    scan(args)
