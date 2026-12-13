#!/usr/bin/env python3
import argparse, sqlite3, json, hashlib, io
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import cv2
import numpy as np
from PIL import Image, ImageOps, ImageDraw
from tqdm import tqdm

ANGLES=(0,90,180,270) # clockwise correction
MODEL='ViT-B-32-quickgelu'
PROMPTS=['an upright photograph with the correct orientation','a correctly oriented photograph of a scene','an upside down photograph','a sideways photograph rotated by ninety degrees']

def main():
    p=argparse.ArgumentParser(description='Sample and review coarse orientation predictions; never modify originals')
    p.add_argument('--db',default='/metadata/timelapse.db'); p.add_argument('--input',default='/input'); p.add_argument('--output',default='/previews/orientation'); p.add_argument('--sequence',action='append'); p.add_argument('--stride',type=int,default=30); p.add_argument('--batch',type=int,default=256); p.add_argument('--workers',type=int,default=8); p.add_argument('--margin',type=float,default=.02); p.add_argument('--force',action='store_true'); p.add_argument('--dry-run',action='store_true')
    a=p.parse_args()
    if a.stride<1 or a.batch<4 or a.batch%4 or a.workers<1 or a.margin<0: p.error('invalid stride, batch, workers or margin; batch must be divisible by 4')
    db=sqlite3.connect(a.db)
    q='''SELECT f.logical_id,f.frame_index,f.path,p.size_bytes,p.mtime_ns,a.is_black,a.error FROM logical_sequence_frames f JOIN photos p ON p.path=f.path LEFT JOIN frame_analysis a ON a.path=f.path'''
    rows=db.execute(q+' ORDER BY f.logical_id,f.frame_index').fetchall()
    if a.sequence:
        missing=set(a.sequence)-{r[0] for r in rows}
        if missing: p.error(f'Unknown sequences: {sorted(missing)}')
        rows=[r for r in rows if r[0] in a.sequence]
    counts={}; selected=[]
    for r in rows:
        n=counts.get(r[0],0); counts[r[0]]=n+1
        if n%a.stride==0: selected.append(r)
    print(f'Selected {len(selected):,} sampled frames; black {sum(r[5]==1 for r in selected):,}; stride {a.stride}')
    if a.dry_run: return
    import torch, open_clip, importlib.metadata
    if not torch.cuda.is_available(): raise RuntimeError('CUDA unavailable')
    cv2.setNumThreads(1)
    config=hashlib.sha256(json.dumps([MODEL,PROMPTS,'fp16','letterbox-v1',importlib.metadata.version('open_clip_torch')]).encode()).hexdigest()
    db.execute('''CREATE TABLE IF NOT EXISTS orientation_predictions(path TEXT PRIMARY KEY, config TEXT NOT NULL, size_bytes INTEGER, mtime_ns INTEGER, scores TEXT, rotation INTEGER, margin REAL, status TEXT NOT NULL, error TEXT)''')
    model,_,preprocess=open_clip.create_model_and_transforms(MODEL,pretrained='openai',cache_dir='/models/openclip',device='cuda',precision='fp16'); model.eval()
    with torch.inference_mode():
        t=torch.nn.functional.normalize(model.encode_text(open_clip.get_tokenizer(MODEL)(PROMPTS).cuda()).float(),dim=-1)
    def prepare(r):
        try:
            path=Path(a.input)/r[2]; st=path.stat()
            if (st.st_size,st.st_mtime_ns)!=(r[3],r[4]): raise ValueError('File changed since scan')
            im=cv2.imread(str(path),cv2.IMREAD_REDUCED_COLOR_4|cv2.IMREAD_IGNORE_ORIENTATION)
            if im is None: raise ValueError('JPEG decode failed')
            im=Image.fromarray(cv2.cvtColor(im,cv2.COLOR_BGR2RGB))
            return [preprocess(ImageOps.pad(im.rotate(-angle,expand=True),(224,224),color=(127,127,127))) for angle in ANGLES],None
        except Exception as e: return None,str(e)
    cached={r[0]:r[1:] for r in db.execute('SELECT path,config,size_bytes,mtime_ns,status FROM orientation_predictions')}
    pending=[]
    for r in selected:
        if r[5] is None or r[6]: raise RuntimeError(f'Missing or failed frame analysis: {r[2]}')
        if r[5]: continue
        if not a.force and cached.get(r[2])==(config,r[3],r[4],'predicted'): continue
        pending.append(r)
    print(f'Pending GPU predictions: {len(pending):,}')
    with ThreadPoolExecutor(max_workers=a.workers) as pool, tqdm(total=len(pending),unit='photo') as bar:
        for start in range(0,len(pending),a.batch//4):
            batch=pending[start:start+a.batch//4]; prepared=list(pool.map(prepare,batch)); valid=[(r,x) for r,(x,e) in zip(batch,prepared) if x is not None]; out=[]
            for r,(x,e) in zip(batch,prepared):
                if e: out.append((r[2],config,r[3],r[4],None,None,None,'error',e))
            if valid:
                x=torch.stack([z for _,xs in valid for z in xs]).to('cuda',dtype=torch.float16)
                with torch.inference_mode():
                    features=torch.nn.functional.normalize(model.encode_image(x).float(),dim=-1); sim=features@t.T; scores=(sim[:,:2].mean(1)-sim[:,2:].mean(1)).reshape(-1,4).cpu().numpy()
                for (r,_),s in zip(valid,scores):
                    order=np.argsort(s); out.append((r[2],config,r[3],r[4],json.dumps(s.tolist()),ANGLES[int(order[-1])],float(s[order[-1]]-s[order[-2]]),'predicted',None))
            with db: db.executemany('INSERT OR REPLACE INTO orientation_predictions VALUES (?,?,?,?,?,?,?,?,?)',out)
            bar.update(len(batch))
    dest=Path(a.output); dest.mkdir(parents=True,exist_ok=True)
    results={r[0]:r[1:] for r in db.execute('SELECT path,rotation,margin,status FROM orientation_predictions WHERE config=?',(config,))}
    for seq in counts:
        group=[r for r in selected if r[0]==seq]; report=[]
        for r in group:
            pred=results.get(r[2]); angle,margin,status=pred if pred and not r[5] else (None,None,'black' if r[5] else 'missing')
            report.append(dict(frame_index=r[1],path=r[2],rotation_clockwise=angle,margin=margin,status=status,review=margin is None or margin<a.margin))
        (dest/f'{seq}.json').write_text(json.dumps(report,indent=2))
        for page in range(0,len(report),24):
            items=report[page:page+24]; sheet=Image.new('RGB',(960,180*((len(items)+3)//4)), '#222222'); draw=ImageDraw.Draw(sheet)
            for i,item in enumerate(items):
                x=i%4*240;y=i//4*180
                try:
                    with Image.open(Path(a.input)/item['path']) as im:
                        im.draft('RGB',(240,180)); im=im.convert('RGB').rotate(-(item['rotation_clockwise'] or 0),expand=True); im.thumbnail((232,144)); sheet.paste(im,(x+(240-im.width)//2,y))
                except Exception: pass
                m=item['margin']; draw.text((x+4,y+145),f"#{item['frame_index']}  rot={item['rotation_clockwise']}  {item['status']}",fill='white'); draw.text((x+4,y+160),f"margin={m:.4f}" if m is not None else 'no prediction',fill='orange' if item['review'] else 'white')
            sheet.save(dest/f'{seq}_{page//24+1:03d}.webp',quality=85)
    print(f'Review sheets and JSON: {dest}')

if __name__=='__main__': main()
