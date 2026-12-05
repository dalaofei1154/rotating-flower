"""Build the Apple silicon software-only preview from the pinned public USB installer."""
import argparse
import hashlib
import io
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

BASE_SHA256 = '5b138828a9911371b6e2b3fc0000b155ef141dd29067d231d2a7a6b1cee38456'
INNER = 'RotatingFlower-Mac-USB-20261126'
NAME = 'RotatingFlower-Mac-RGB-Bridge-2'
RES = '安装资源/'
ROOT = Path(__file__).resolve().parent


def build(base, output):
    raw = base.read_bytes()
    if hashlib.sha256(raw).hexdigest() != BASE_SHA256:
        raise ValueError('Base release checksum mismatch')
    with ZipFile(io.BytesIO(raw)) as release:
        inner = release.read(INNER + '.zip')
    entries = {}
    with ZipFile(io.BytesIO(inner)) as installer:
        for info in installer.infolist():
            if info.is_dir():
                continue
            name = info.filename.removeprefix(INNER + '/')
            if name == info.filename or '..' in Path(name).parts:
                raise ValueError('Unexpected base installer layout')
            entries[name] = installer.read(info), info.external_attr >> 16 & 0o777
    edits = (
        'dsh_setup.py', 'dsh/flower-observer.mjs', 'dsh/flower-client.js', 'dsh/package.json',
        'integrated/dsh_adapter.py', 'integrated/attention_state.py', 'integrated/integrated_bridge.py',
        'integrated/workbuddy_adapter.py', 'integrated/workbuddy_interactions.py', 'integrated/workbuddy_health.py',
    )
    for name in edits:
        entries[RES + name] = (ROOT / name).read_bytes(), 0o644
    entries['先看这里.txt'] = (ROOT / '先看这里.txt').read_bytes(), 0o644
    manifest = ''.join(
        f'{hashlib.sha256(data).hexdigest()}  {name[len(RES):]}\n'
        for name, (data, _) in sorted(entries.items()) if name.startswith(RES) and name != RES + 'SHA256SUMS'
    )
    entries[RES + 'SHA256SUMS'] = manifest.encode(), 0o644
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        for name, (data, mode) in sorted(entries.items()):
            info = ZipInfo(f'{NAME}/{name}', (2026, 12, 5, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=6)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.base, args.output)
