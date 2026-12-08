#!/usr/bin/env python3
"""Fetch native release assets for Windows/Linux amd64 and build scratch context."""
import argparse
import concurrent.futures
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from urllib.parse import quote

PLATFORMS = ('windows-amd64', 'linux-amd64')


def curl(url, dest, api=False):
    cmd = ['curl', '-fsSL', '--retry', '3', '--retry-delay', '2', '--connect-timeout', '20', '--max-time', '600', '-o', str(dest)]
    if api and os.environ.get('GH_TOKEN'):
        cmd += ['-H', 'Authorization: Bearer ' + os.environ['GH_TOKEN'], '-H', 'Accept: application/vnd.github+json']
    subprocess.run(cmd + [url], check=True, capture_output=True, text=True)


def api_json(url, tmp):
    file = tmp / 'api.json'
    curl(url, file, api=url.startswith('https://api.github.com/'))
    return json.loads(file.read_text())


def resolve(tool, tmp):
    """Use one release for both platforms. No arbitrary first matching asset."""
    if tool.get('hashicorp'):
        name = tool['id']
        data = api_json(f'https://checkpoint-api.hashicorp.com/v1/check/{name}', tmp)
        version = data['current_version'].removeprefix('v')
        base = f'https://releases.hashicorp.com/{name}/{version}'
        sums = tmp / 'SHA256SUMS'
        curl(f'{base}/{name}_{version}_SHA256SUMS', sums)
        digests = {line.split()[1].lstrip('*'): line.split()[0] for line in sums.read_text().splitlines() if len(line.split()) >= 2}
        assets = {}
        for p in PLATFORMS:
            file = f'{name}_{version}_{p.split("-")[0]}_amd64.zip'
            assets[p] = {'name': file, 'browser_download_url': f'{base}/{file}', 'digest': 'sha256:' + digests[file]}
        return version, assets
    base = f'https://api.github.com/repos/{tool["repo"]}/releases'
    if tool.get('tag'):
        releases = [api_json(f'{base}/tags/{quote(tool["tag"], safe="")}', tmp)]
    else:
        releases = api_json(f'{base}?per_page=20', tmp)
    for r in releases:
        if r.get('draft') or r.get('prerelease'):
            continue
        matches = {p: [a for a in r.get('assets', []) if re.fullmatch(tool['assets'][p], a['name'], re.I)] for p in PLATFORMS}
        if all(len(matches[p]) == 1 for p in PLATFORMS):
            return r['tag_name'], {p: matches[p][0] for p in PLATFORMS}
    raise ValueError('No matching stable release with exactly one asset for each platform')


def unpack(file, out, exe):
    out.mkdir()
    name = file.name.lower()
    if name.endswith(('.zip', '.vsix')):
        with zipfile.ZipFile(file) as z:
            for i in z.infolist():
                path = PurePosixPath(i.filename)
                if path.is_absolute() or '..' in path.parts or '\\' in i.filename or ':' in i.filename or stat.S_ISLNK(i.external_attr >> 16):
                    raise ValueError(f'Unsafe zip entry: {i.filename}')
                z.extract(i, out)
                mode = (i.external_attr >> 16) & 0o777
                if mode and not i.is_dir():
                    (out / i.filename).chmod(mode)
    elif name.endswith(('.tar.gz', '.tar.xz', '.tgz', '.tar.bz2')):
        with tarfile.open(file) as t:
            t.extractall(out, filter='data')
    elif name.endswith('.gz'):
        with gzip.open(file, 'rb') as src, (out / exe).open('wb') as dst:
            shutil.copyfileobj(src, dst)
    else:
        shutil.copy2(file, out / exe)
    candidates = [p for p in out.rglob('*') if p.is_file() and not p.is_symlink() and p.name.lower() == exe.lower()]
    if not candidates and not name.endswith(('.zip', '.vsix', '.tar.gz', '.tar.xz', '.tgz', '.tar.bz2')):
        candidates = [out / exe]
    if len(candidates) != 1:
        raise ValueError(f'Expected exactly one {exe}; found {len(candidates)}')
    return candidates[0]


def check_arch(file, platform):
    with file.open('rb') as f:
        header = f.read(64)
        if platform.startswith('linux'):
            if header[:6] != b'\x7fELF\x02\x01' or int.from_bytes(header[18:20], 'little') != 62:
                raise ValueError(f'{file.name}: not Linux ELF amd64')
        else:
            if header[:2] != b'MZ' or len(header) < 64:
                raise ValueError(f'{file.name}: not Windows PE')
            f.seek(int.from_bytes(header[60:64], 'little'))
            if f.read(6) != b'PE\x00\x00\x64\x86':
                raise ValueError(f'{file.name}: not Windows PE amd64')
    file.chmod(0o755)


def fetch(tool, root, export):
    report = {'id': tool['id'], 'repository': tool['repo'], 'required': tool['required'], 'status': 'error', 'platforms': {}}
    try:
        with tempfile.TemporaryDirectory(dir=root, prefix='native-') as td:
            tmp = Path(td)
            version, assets = resolve(tool, tmp)
            report['version'] = version
            staging = tmp / 'staging'
            for platform, asset in assets.items():
                d = tmp / platform
                d.mkdir()
                name = asset['name']
                if name != Path(name).name or '\\' in name:
                    raise ValueError('Unsafe asset name')
                archive = d / name
                curl(asset['browser_download_url'], archive)
                with archive.open('rb') as f:
                    digest = hashlib.file_digest(f, 'sha256').hexdigest()
                expected = asset.get('digest')
                if expected and expected != 'sha256:' + digest:
                    raise ValueError(f'SHA256 mismatch: {name}')
                exe = tool['executable'][platform]
                unpacked = d / 'unpacked'
                binary = unpack(archive, unpacked, exe)
                check_arch(binary, platform)
                prefix = staging / platform
                # Preserve full layout for multi-file tools; retain other release files.
                target = prefix / 'tools' / tool['id']
                target.parent.mkdir(parents=True, exist_ok=True)
                relative = binary.relative_to(unpacked)
                shutil.move(unpacked, target)
                binary = target / relative
                if tool.get('shim'):
                    rel = Path('debug_adapters') / tool['id'] / (tool['id'] + '_' + version) / exe
                    dest = prefix / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(binary, dest)
                elif not tool['tree']:
                    rel = Path('bin') / exe
                    dest = prefix / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(binary, dest)
                else:
                    rel = binary.relative_to(prefix)
                report['platforms'][platform] = {'asset': name, 'url': asset['browser_download_url'], 'sha256_archive': digest, 'verified_upstream_digest': bool(expected), 'executable': rel.as_posix()}
            # Commit both platforms only when both succeeded.
            for p in PLATFORMS:
                for category in (staging / p).iterdir():
                    for src in category.iterdir():
                        dest = export / p / category.name / src.name
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(src, dest)
            report['status'] = 'ok'
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, tarfile.TarError, zipfile.BadZipFile) as e:
        report['error'] = (getattr(e, 'stderr', None) or str(e))[-1200:]
        report['platforms'] = {}
    return report


def layers(export, context, limit):
    context.mkdir()
    items = []
    for platform in PLATFORMS:
        for category in (export / platform).iterdir():
            if category.is_dir():
                for child in category.iterdir():
                    items.append(child)
            else:
                items.append(category)
    items += [p for p in export.iterdir() if p.is_file()]
    def size(p):
        return sum(x.lstat().st_size + 4096 for x in p.rglob('*')) + 4096 if p.is_dir() else p.lstat().st_size + 4096
    bins = []
    for amount, src in sorted(((size(p), p) for p in items), key=lambda x: (-x[0], str(x[1]))):
        if amount > limit:
            raise ValueError(f'{src.name} exceeds layer limit; increase layer_mib')
        i = next((i for i, used in enumerate(bins) if used + amount <= limit), len(bins))
        if i == len(bins): bins.append(0)
        bins[i] += amount
        dest = context / f'part-{i+1:04d}' / src.relative_to(export)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, dest)
    (context / 'Dockerfile').write_text('FROM scratch\n' + ''.join(f'COPY part-{i+1:04d}/ /export/\n' for i in range(len(bins))))


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--catalog', type=Path, default=Path('native-tools.json'))
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--workers', type=int, default=6)
    p.add_argument('--layer-mib', type=int, default=768)
    p.add_argument('--strict', action='store_true')
    p.add_argument('--only', default='', help='Comma-separated IDs; empty = all')
    a = p.parse_args()
    if not 1 <= a.workers <= 16 or a.layer_mib < 1:
        p.error('Invalid workers or layer size')
    tools = json.loads(a.catalog.read_text())
    if a.only:
        ids = set(a.only.split(','))
        if ids - {t['id'] for t in tools}: p.error('Unknown tool ID')
        tools = [t for t in tools if t['id'] in ids]
    root = a.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    export = root / 'export'
    for platform in PLATFORMS: (export / platform).mkdir(parents=True)
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as pool:
        for f in concurrent.futures.as_completed([pool.submit(fetch, t, root, export) for t in tools]):
            r = f.result()
            results.append(r)
            print(f"{r['status']}: {r['id']} {r.get('version', '')} {r.get('error', '')}", flush=True)
    results.sort(key=lambda t: t['id'])
    failed = [r for r in results if r['status'] != 'ok']
    report = {'requested': len(results), 'downloaded': len(results)-len(failed), 'failed': len(failed), 'tools': results}
    manifest = root / 'manifest.json'
    manifest.write_text(json.dumps(report, indent=2)+'\n')
    if len(failed) == len(results) or any(t['required'] for t in failed) or (a.strict and failed):
        raise SystemExit('Native export failed; see manifest.json')
    shutil.copy2(manifest, export / 'manifest.json')
    for platform in PLATFORMS:
        paths = {r['id']: r['platforms'][platform]['executable'] for r in results if r['status'] == 'ok'}
        (export / platform / 'paths.json').write_text(json.dumps(paths, indent=2)+'\n')
    layers(export, root / 'context', a.layer_mib * 1024**2)


if __name__ == '__main__':
    main()
