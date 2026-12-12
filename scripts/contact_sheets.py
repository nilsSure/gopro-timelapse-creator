#!/usr/bin/env python3
"""Generate orientation-corrected sequence and merge review sheets."""
import argparse
import math
import sqlite3
from pathlib import Path
from PIL import Image, ImageOps, ImageDraw, ImageFont


def sample(rows, count):
    n = min(len(rows), count)
    return [rows[round(i*(len(rows)-1)/(n-1))] for i in range(n)] if n > 1 else rows[:n]


def sheet(rows, title, subtitle, destination, root, columns, size, quality):
    font = ImageFont.load_default(size=18)
    small = ImageFont.load_default(size=14)
    pad, header, label = 12, 88, 52
    cell_h = size + label
    canvas = Image.new('RGB', (columns*(size+pad)+pad, header+math.ceil(len(rows)/columns)*(cell_h+pad)+pad), '#20242b')
    draw = ImageDraw.Draw(canvas)
    draw.text((pad,12), title, font=font, fill='white')
    draw.text((pad,42), subtitle, font=small, fill='#d1d5db')
    errors = 0
    for i, row in enumerate(rows):
        x = pad + i%columns*(size+pad)
        y = header + i//columns*(cell_h+pad)
        try:
            path = (root / row['path']).resolve()
            if not path.is_relative_to(root):
                raise ValueError('Path outside input root')
            with Image.open(path) as im:
                im.draft('RGB', (size*2,size*2))
                thumb = ImageOps.exif_transpose(im).convert('RGB')
                thumb.thumbnail((size,size), Image.Resampling.LANCZOS)
                canvas.paste(thumb,(x+(size-thumb.width)//2,y+(size-thumb.height)//2))
        except (OSError, ValueError) as exc:
            errors += 1
            print(f'ERROR {row["path"]}: {exc}')
            draw.rectangle((x,y,x+size-1,y+size-1),fill='#512a2a')
            draw.text((x+10,y+10),'IMAGE READ FAILED',font=font,fill='white')
        draw.text((x,y+size+4),f'{row["sequence_id"]} | Frame {row["frame_index"]+1:,} | {Path(row["path"]).name}',font=small,fill='white')
        draw.text((x,y+size+25),row['camera_time'] or 'Camera time unavailable',font=small,fill='#d1d5db')
    destination.parent.mkdir(parents=True,exist_ok=True)
    tmp = destination.with_suffix('.tmp')
    canvas.save(tmp,format='JPEG',quality=quality,subsampling=0)
    tmp.replace(destination)
    return errors


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db',default='/metadata/timelapse.db')
    p.add_argument('--input',default='/input')
    p.add_argument('--output',default='/previews/contact_sheets')
    p.add_argument('--samples',type=int,default=12)
    p.add_argument('--columns',type=int,default=4)
    p.add_argument('--size',type=int,default=480)
    p.add_argument('--quality',type=int,default=90)
    p.add_argument('--boundary',type=int,default=4)
    p.add_argument('--sequence',action='append',help='Only selected sequence IDs; omit for all')
    p.add_argument('--skip-merges',action='store_true')
    a=p.parse_args()
    if not (1<=a.samples<=100 and 1<=a.columns<=10 and 240<=a.size<=1000 and 1<=a.quality<=100 and 1<=a.boundary<=10): p.error('Invalid layout parameters')
    root=Path(a.input).resolve(); out=Path(a.output)
    if not root.is_dir() or not Path(a.db).is_file(): p.error('Input directory or database missing')
    db=sqlite3.connect(Path(a.db).resolve().as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    seqs={r['sequence_id']:r for r in db.execute('SELECT * FROM sequences ORDER BY sequence_id')}
    if a.sequence and set(a.sequence)-seqs.keys(): p.error('Unknown sequence ID')
    def frames(sid):
        return list(db.execute('SELECT sf.*, p.camera_time FROM sequence_frames sf JOIN photos p ON p.path=sf.path WHERE sf.sequence_id=? ORDER BY sf.frame_index',(sid,)))
    errors=total=0
    for sid in a.sequence or seqs:
        s=seqs[sid]; rows=sample(frames(sid),a.samples)
        if not rows: raise RuntimeError(f'Empty sequence {sid}')
        sub=f'{s["frame_count"]:,} frames | interval {s["capture_interval"]} s | EXIF {s["orientation"]} | {s["width"]} x {s["height"]} | video {s["video_seconds"]:.2f} s'
        errors+=sheet(rows,sid,sub,out/'sequences'/f'{sid}.jpg',root,a.columns,a.size,a.quality); total+=1
        print(f'Sequence {sid}: {len(rows)} samples')
    if not a.skip_merges:
        for m in db.execute('SELECT * FROM merge_candidates ORDER BY left_id,right_id'):
            l,r=m['left_id'],m['right_id']
            if a.sequence and not ({l,r}&set(a.sequence)): continue
            rows=frames(l)[-a.boundary:]+frames(r)[:a.boundary]
            errors+=sheet(rows,f'{l} -> {r}',f'Last frames of {l}, then first frames of {r} | camera gap {m["camera_gap"]} s | counter step {m["counter_step"]}',out/'merges'/f'{l}_{r}.jpg',root,a.boundary,a.size,a.quality); total+=1
            print(f'Merge {l} -> {r}: {len(rows)} samples')
    db.close()
    print(f'Generated {total} sheets | Image read errors: {errors} | Output: {out}')
    return int(errors>0)

if __name__=='__main__':
    raise SystemExit(main())
