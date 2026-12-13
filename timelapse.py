#!/usr/bin/env python3
"""Configuration-driven dispatcher for the existing timelapse scripts."""
import argparse
from pathlib import Path
import shlex
import subprocess
import sys
import yaml

ROOT = Path(__file__).resolve().parent
STAGES = {
    'scan': 'scan.py', 'group': 'group.py', 'contact-sheets': 'contact_sheets.py',
    'review': 'review.py', 'merge': 'merge.py', 'dates': 'dates.py',
    'analyze': 'analyze.py', 'exposure': 'exposure.py', 'render': 'render.py',
}
ALLOWED = {
    'scan': 'batch', 'group': 'fps manifest',
    'contact-sheets': 'samples columns size quality boundary',
    'review': 'sheets', 'merge': 'fps backup', 'dates': 'max-gap-hours',
    'analyze': 'workers batch width height', 'exposure': 'window strength max-ev',
    'render': 'resolution aspect codec bit-depth cq preset speed fps capture-interval workers prefetch exposure color saturation contrast shadows highlights frame-policy',
}

def mapping(value, name):
    if not isinstance(value, dict):
        raise ValueError(f'{name} must be a mapping')
    return value

def main():
    p = argparse.ArgumentParser(description=__doc__, epilog='Stage options are forwarded to the existing script. Use STAGE --help for its options. Wrapper options precede STAGE.')
    p.add_argument('--config', type=Path, default=ROOT/'config.yaml')
    p.add_argument('--show-command', action='store_true', help='Print command without executing')
    p.add_argument('stage', choices=STAGES)
    p.add_argument('args', nargs=argparse.REMAINDER)
    a = p.parse_args()
    script = ROOT/'scripts'/STAGES[a.stage]
    extra = a.args
    if '--help' in extra or '-h' in extra:
        return subprocess.call([sys.executable, str(script), '--help'])
    try:
        cfg = mapping(yaml.safe_load(a.config.read_text()), 'config')
        paths = mapping(cfg['paths'], 'paths')
        if set(paths) != {'input','db','output','previews'} or any(not isinstance(v,str) or not v for v in paths.values()):
            raise ValueError('paths must contain input, db, output, previews as nonempty strings')
        options = dict(mapping(cfg.get(a.stage, {}), a.stage))
        if a.stage == 'render':
            selector = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
            selector.add_argument('--profile', choices=['preview','final'], default='final')
            profile, extra = selector.parse_known_args(extra)
            options = dict(mapping(options[profile.profile], profile.profile))
        unknown = set(options)-set(ALLOWED[a.stage].split())
        if unknown: raise ValueError(f'Unknown configuration keys: {sorted(unknown)}')
        options['db'] = paths['db']
        if a.stage in {'scan','contact-sheets','analyze','render'}: options['input'] = paths['input']
        if a.stage == 'contact-sheets': options['output'] = str(Path(paths['previews'])/'contact_sheets')
        if a.stage == 'render':
            options['profile'] = profile.profile
            options['output'] = paths['output'] if profile.profile == 'final' else str(Path(paths['previews'])/'videos')
            # Negative flags belong to the wrapper, not the existing renderer.
            for key in ('exposure','color'):
                neg = '--no-'+key
                if neg in extra:
                    if '--'+key in extra: raise ValueError(f'Conflicting flags for {key}')
                    options[key] = False
                    extra = [x for x in extra if x != neg]
        overrides = {x.split('=',1)[0] for x in extra if x.startswith('--')}
        cmd = [sys.executable, str(script)]
        for key, value in options.items():
            flag = '--'+key
            if flag in overrides: continue
            if key in {'exposure','color'}:
                if not isinstance(value,bool): raise ValueError(f'{key} must be boolean')
                if value: cmd.append(flag)
            elif isinstance(value,(str,int,float)) and not isinstance(value,bool):
                cmd.extend([flag,str(value)])
            else: raise ValueError(f'Invalid scalar for {key}')
        cmd.extend(extra)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        p.error(str(exc))
    print(shlex.join(cmd), flush=True)
    if a.show_command: return 0
    return subprocess.call(cmd)

if __name__ == '__main__':
    sys.exit(main())
