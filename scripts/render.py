#!/usr/bin/env python3
"""Render indexed GoPro sequences without modifying source photographs."""
import argparse
import sqlite3
import subprocess
import os
from pathlib import Path
from fractions import Fraction
from PIL import Image, ImageEnhance
import math
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from contextlib import closing


def tone_lut(contrast, shadows, highlights):
    # Fixed, monotonic curve; no frame-dependent contrast pivot.
    result=[]
    for v in range(256):
        x=v/255
        y=x+(contrast-1)*x*(1-x)*(2*x-1)*2
        y+=shadows*y*(1-y)**3
        y-=highlights*y**3*(1-y)
        result.append(round(255*max(0,min(1,y))))
    return result*3


def ordered_prepare(paths, prepare, workers, prefetch):
    if workers == 1:
        yield from map(prepare, paths)
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = deque()
        source = iter(paths)
        try:
            for _ in range(prefetch):
                path = next(source, None)
                if path is None: break
                pending.append(pool.submit(prepare, path))
            while pending:
                data = pending.popleft().result()
                yield data
                del data
                path = next(source, None)
                if path is not None:
                    pending.append(pool.submit(prepare, path))
        finally:
            for future in pending:
                future.cancel()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sequence', action='append')
    p.add_argument('--profile', choices=['preview','final'], default='preview')
    p.add_argument('--db', type=Path, default=Path('/metadata/timelapse.db'))
    p.add_argument('--input', type=Path, default=Path('/input'))
    p.add_argument('--output', type=Path)
    p.add_argument('--speed', type=Fraction)
    p.add_argument('--fps', type=Fraction)
    p.add_argument('--capture-interval', type=Fraction, default=Fraction(1,2))
    p.add_argument('--resolution')
    p.add_argument('--aspect', choices=['original','pad','crop'], default='original')
    p.add_argument('--codec', choices=['hevc_nvenc','h264_nvenc'])
    p.add_argument('--cq', type=int)
    p.add_argument('--preset', choices=['p1','p2','p3','p4','p5','p6','p7'])
    p.add_argument('--bit-depth', type=int, choices=[8,10])
    p.add_argument('--frame-policy', choices=['preserve'], default='preserve')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--limit', type=int, help='Render only the first N photos for testing')
    p.add_argument('--exposure', action='store_true', help='Apply exposure_plan corrections')
    p.add_argument('--color', action='store_true', help='Enable fixed photographic enhancement')
    p.add_argument('--saturation', type=float, default=1.08)
    p.add_argument('--contrast', type=float, default=1.05)
    p.add_argument('--shadows', type=float, default=0.0)
    p.add_argument('--highlights', type=float, default=0.0)
    p.add_argument('--overwrite', action='store_true')
    p.add_argument('--legacy-repeat', action='store_true', help='Repeat raw frames in Python for comparison')
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--prefetch", type=int, help="Maximum outstanding preprocessing tasks; default twice workers")
    a=p.parse_args()
    if a.prefetch is None: a.prefetch=2*a.workers
    if a.workers<1 or a.prefetch<1: p.error("Workers and prefetch must be positive")
    if a.limit is not None and a.limit < 1: p.error('Limit must be positive')
    if not (0<=a.saturation<=2 and .5<=a.contrast<=1.5 and 0<=a.shadows<=1 and 0<=a.highlights<=1):
        p.error('Saturation 0..2, contrast .5..1.5, shadows/highlights 0..1')
    lut=tone_lut(a.contrast,a.shadows,a.highlights)
    final=a.profile=='final'
    fps=a.fps if a.fps is not None else Fraction(30)
    speed=a.speed if a.speed is not None else Fraction(15,4)
    if min(fps,speed,a.capture_interval)<=0: p.error('Rates must be positive')
    if fps*a.capture_interval < speed: p.error('Speed/FPS combination would drop frames')
    ratio=fps*a.capture_interval/speed
    optimized=not a.legacy_repeat and ratio.denominator==1
    input_fps=fps/ratio if optimized else fps
    codec=a.codec or ('hevc_nvenc' if final else 'h264_nvenc')
    depth=a.bit_depth or (10 if codec=='hevc_nvenc' and final else 8)
    if codec=='h264_nvenc' and depth==10: p.error('Use HEVC for 10-bit on RTX 3070')
    cq=a.cq if a.cq is not None else (16 if final else 23)
    if not 1<=cq<=51: p.error('CQ must be 1..51')
    preset=a.preset or ('p7' if final else 'p4')
    resolution=a.resolution or ('original' if final else '1440x1080')
    out=a.output or Path('/output' if final else '/previews/videos')
    if a.output is None:
        if a.exposure and a.color: out=out/'exposure-color'
        elif a.exposure: out=out/'exposure'
        elif a.color: out=out/'color'
    with sqlite3.connect(a.db.resolve().as_uri()+'?mode=ro',uri=True) as db:
        seqs=db.execute('SELECT logical_id,filename FROM logical_sequences ORDER BY logical_id').fetchall()
        if a.sequence:
            missing=set(a.sequence)-{s[0] for s in seqs}
            if missing: p.error(f'Unknown sequences: {sorted(missing)}')
            seqs=[s for s in seqs if s[0] in a.sequence]
        for sid,name in seqs:
            paths=[a.input/r[0] for r in db.execute('SELECT path FROM logical_sequence_frames WHERE logical_id=? ORDER BY frame_index',(sid,))]
            if a.limit is not None: paths=paths[:a.limit]
            corrections={}
            if a.exposure:
                corrections={r[0]:r[1] for r in db.execute('SELECT e.path,e.ev FROM exposure_plan e JOIN photos p ON p.path=e.path JOIN frame_analysis a ON a.path=e.path WHERE e.logical_id=? AND e.size_bytes=p.size_bytes AND e.mtime_ns=p.mtime_ns AND e.analyzed_at=a.analyzed_at',(sid,))}
                if any(str(path.relative_to(a.input)) not in corrections for path in paths): raise RuntimeError(f'{sid}: missing or stale exposure plan; run exposure.py')
            protected={}
            if a.color:
                protected={r[0]:bool(r[1] or r[2] or r[3]) for r in db.execute(
                    "SELECT f.path,a.is_dark,a.is_black,a.is_bright FROM logical_sequence_frames f JOIN photos p ON p.path=f.path JOIN frame_analysis a ON a.path=f.path WHERE f.logical_id=? AND a.size_bytes=p.size_bytes AND a.mtime_ns=p.mtime_ns AND a.error IS NULL AND a.is_dark IS NOT NULL AND a.is_black IS NOT NULL AND a.is_bright IS NOT NULL",(sid,))}
                if any(str(path.relative_to(a.input)) not in protected for path in paths):
                    raise RuntimeError(f'{sid}: missing or stale analysis; run analyze.py')
                print(f'  Color: saturation={a.saturation}, contrast={a.contrast}, shadows={a.shadows}, highlights={a.highlights}; protected={sum(protected[str(path.relative_to(a.input))] for path in paths)}',flush=True)
            if not paths: raise RuntimeError(f'{sid}: no frames')
            with Image.open(paths[0]) as im: sw,sh=im.size
            w,h=(sw,sh) if resolution=='original' else map(int,resolution.lower().split('x'))
            if min(w,h)<=0 or w%2 or h%2: p.error('Resolution must have positive even dimensions')
            if a.aspect=='original' and w*sh!=h*sw: p.error('Aspect mismatch: select pad or crop')
            dest=out/Path(name).name
            if a.limit is not None: dest=dest.with_name(dest.stem+f'.test-{a.limit}.mp4')
            count=(len(paths)*ratio.numerator+ratio.denominator-1)//ratio.denominator
            print(f'{sid}: {len(paths)} photos -> {count} frames, {float(count/fps):.3f}s, {w}x{h}, {fps} fps, {speed}x, {codec}, CQ {cq}, {depth}-bit -> {dest}',flush=True)
            print(f'  Frame repetition: {"FFmpeg" if optimized else "Python"}; input FPS={input_fps}',flush=True)
            if a.dry_run: continue
            if dest.exists() and not a.overwrite: raise FileExistsError(dest)
            out.mkdir(parents=True,exist_ok=True)
            tmp=dest.with_name(dest.stem+'.partial.mp4')
            vf=f'scale={w}:{h}:flags=lanczos:in_range=full:out_range=limited'
            if a.aspect=='pad': vf=f'scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos:in_range=full:out_range=limited,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2'
            if a.aspect=='crop': vf=f'scale={w}:{h}:force_original_aspect_ratio=increase:force_divisible_by=2:flags=lanczos:in_range=full:out_range=limited,crop={w}:{h}'
            vf+=',setsar=1'
            if optimized: vf+=f',fps=fps={fps}:start_time=0:round=near:eof_action=pass'
            cmd=['ffmpeg','-hide_banner','-loglevel','warning','-nostdin','-y','-f','rawvideo','-pixel_format','rgb24','-video_size',f'{sw}x{sh}','-framerate',str(input_fps),'-i','pipe:0','-an','-vf',vf,'-fps_mode','passthrough','-c:v',codec,'-preset',preset,'-rc','vbr','-cq',str(cq),'-b:v','0','-pix_fmt','p010le' if depth==10 else 'yuv420p','-color_range','tv','-movflags','+faststart']
            if codec=='hevc_nvenc': cmd+=['-tag:v','hvc1']
            cmd+=[str(tmp)]
            def prepare(path):
                with Image.open(path) as im:
                    if im.size!=(sw,sh): raise ValueError(f'Mixed source dimensions: {path}')
                    rgb=im.convert('RGB')
                    ev=corrections.get(str(path.relative_to(a.input)),0.)
                    if ev:
                        gain=2**ev
                        def transform(v):
                            x=v/255
                            linear=x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4
                            y=min(1.,linear*gain)
                            return round(255*(12.92*y if y<=.0031308 else 1.055*y**(1/2.4)-.055))
                        rgb=rgb.point([transform(v) for v in range(256)]*3)
                    if a.color and not protected[str(path.relative_to(a.input))]:
                        if a.saturation!=1: rgb=ImageEnhance.Color(rgb).enhance(a.saturation)
                        if a.contrast!=1 or a.shadows or a.highlights: rgb=rgb.point(lut)
                    return rgb.tobytes()
            print(f"  Preprocessing: workers={a.workers}, prefetch={a.prefetch}",flush=True)
            proc=subprocess.Popen(cmd,stdin=subprocess.PIPE)
            try:
                with closing(ordered_prepare(paths, prepare, a.workers, a.prefetch)) as frames:
                    for i,data in enumerate(frames):
                        # Ceil cumulative boundaries: at least one output frame per source.
                        ceil=lambda x:(x.numerator+x.denominator-1)//x.denominator
                        repeats=ceil((i+1)*ratio)-ceil(i*ratio)
                        for _ in range(1 if optimized else repeats): proc.stdin.write(data)
                        if (i+1)%100==0: print(f'  {i+1}/{len(paths)}',flush=True)
                proc.stdin.close()
                if proc.wait()!=0: raise RuntimeError('FFmpeg failed')
                actual=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=nb_frames','-of','default=nw=1:nk=1',str(tmp)],text=True).strip()
                if actual!=str(count): raise RuntimeError(f'Frame count mismatch: {actual} != {count}')
                if dest.exists() and not a.overwrite: raise FileExistsError(dest)
                os.replace(tmp,dest)
                print(f'Completed: {dest}',flush=True)
            except BaseException:
                if proc.poll() is None: proc.kill()
                proc.wait()
                tmp.unlink(missing_ok=True)
                raise

if __name__=='__main__': main()
