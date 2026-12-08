#!/usr/bin/env python3
"""Download published Zed extensions and prepare a bounded scratch build context."""
import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from urllib.parse import urlencode

API = 'https://api.zed.dev/extensions'
INDEX = 'https://raw.githubusercontent.com/zed-industries/extensions/main/extensions.toml'
ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z')


def download(url, path):
    subprocess.run(['curl', '--fail', '--location', '--silent', '--show-error',
                    '--retry', '3', '--retry-delay', '2', '--connect-timeout', '20',
                    '--max-time', '180', '--output', str(path), url], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)


def read_ids(path):
    result = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        item = line.split('#', 1)[0].strip()
        if not item:
            continue
        required = item.startswith('!')
        item = item.removeprefix('!').strip()
        if not ID.fullmatch(item):
            raise ValueError(f'Invalid extension ID: {item!r}')
        result[item] = required or result.get(item, False)
    if not result:
        raise ValueError('Empty extension list')
    return result


def unpack(archive, dest, extension_id):
    with tarfile.open(archive, 'r:gz') as tar:
        # Only regular files/directories: the result must also copy cleanly on Windows.
        for member in tar.getmembers():
            if not (member.isfile() or member.isdir()):
                raise ValueError(f'Unsupported tar member: {member.name}')
        tar.extractall(dest, filter='data')
    manifest_path = dest / 'extension.toml'
    old_manifest = dest / 'extension.json'
    if manifest_path.is_file():
        manifest = tomllib.loads(manifest_path.read_text(encoding='utf-8'))
    elif old_manifest.is_file():
        manifest = json.loads(old_manifest.read_text(encoding='utf-8'))
    else:
        raise ValueError('No extension manifest at archive root')
    if manifest.get('id', extension_id) != extension_id:
        raise ValueError('Manifest ID mismatch')
    version = manifest.get('version')
    if not isinstance(version, str) or not version:
        raise ValueError('Missing manifest version')
    return manifest


def fetch(extension_id, required, installed, query):
    url = f'{API}/{extension_id}/download?{query}'
    try:
        with tempfile.TemporaryDirectory(prefix='zed-', dir=installed.parent) as tmp:
            tmp = Path(tmp)
            archive, dest = tmp / 'extension.tar.gz', tmp / 'unpacked'
            download(url, archive)
            with archive.open('rb') as f:
                digest = hashlib.file_digest(f, 'sha256').hexdigest()
            dest.mkdir()
            manifest = unpack(archive, dest, extension_id)
            # Native servers are not executed or downloaded by this exporter.
            dest.rename(installed / extension_id)
            return {'id': extension_id, 'required': required, 'status': 'ok',
                    'version': manifest['version'], 'sha256_archive': digest,
                    'source': url, 'repository': manifest.get('repository'),
                    'language_servers': sorted(manifest.get('language_servers', {}))}
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, 'stderr', None) or str(exc)
        return {'id': extension_id, 'required': required, 'status': 'error',
                'error': detail.strip()[-1000:]}


def prepare_layers(export, context, limit):
    context.mkdir()
    bins = []
    # Keep every extension intact in a single data layer; no duplicated payload.
    items = []
    for p in (export / 'installed').iterdir():
        size = sum(x.stat().st_size + 4096 for x in p.rglob('*') if x.is_file()) + 4096
        items.append((size, p, Path('installed') / p.name))
    for p in export.iterdir():
        if p.is_file():
            items.append((p.stat().st_size + 4096, p, Path(p.name)))
    for size, src, rel in sorted(items, key=lambda x: (-x[0], str(x[2]))):
        if size > limit:
            raise ValueError(f'{rel} exceeds layer size limit')
        for i, used in enumerate(bins):
            if used + size <= limit:
                bins[i] += size
                break
        else:
            i = len(bins)
            bins.append(size)
        target = context / f'part-{i+1:04d}' / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(src, target)
    lines = ['FROM scratch'] + [f'COPY part-{i+1:04d}/ /export/' for i in range(len(bins))]
    (context / 'Dockerfile').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return len(bins)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--list', type=Path, default=Path('zed-extensions.txt'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--max-wasm-api-version', default='0.7.0')
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--layer-mib', type=int, default=768)
    parser.add_argument('--strict', action='store_true', help='Fail for optional entries too')
    args = parser.parse_args()
    if not re.fullmatch(r'\d+\.\d+\.\d+', args.max_wasm_api_version):
        parser.error('Invalid API version')
    if not (1 <= args.workers <= 16) or args.layer_mib < 1:
        parser.error('Invalid workers or layer size')
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    export = root / 'export'
    installed = export / 'installed'
    installed.mkdir(parents=True)
    index_file = root / 'registry.toml'
    download(INDEX, index_file)
    index = tomllib.loads(index_file.read_text(encoding='utf-8'))
    requested = read_ids(args.list)
    query = urlencode({'min_schema_version': '0', 'max_schema_version': '1',
                       'min_wasm_api_version': '0.0.1',
                       'max_wasm_api_version': args.max_wasm_api_version})
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {}
        for extension_id, required in requested.items():
            if extension_id not in index:
                results.append({'id': extension_id, 'required': required,
                                'status': 'not_in_registry', 'error': 'ID absent from official index'})
                continue
            futures[pool.submit(fetch, extension_id, required, installed, query)] = extension_id
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            print(f"{result['status']}: {result['id']} {result.get('version', result.get('error', ''))}", flush=True)
    results.sort(key=lambda x: x['id'])
    successes = [r for r in results if r['status'] == 'ok']
    failures = [r for r in results if r['status'] != 'ok']
    report = {'compatibility': dict(min_schema_version=0, max_schema_version=1,
                min_wasm_api_version='0.0.1', max_wasm_api_version=args.max_wasm_api_version),
              'requested': len(requested), 'downloaded': len(successes),
              'failed': len(failures), 'extensions': results}
    manifest = root / 'manifest.json'
    manifest.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    for r in failures:
        print(f"NOT EXPORTED: {r['id']} ({r['status']}) {r['error']}", flush=True)
    if not successes or any(r['required'] for r in failures) or (args.strict and failures):
        raise SystemExit('Required extension download failed; see manifest.json')
    shutil.copy2(manifest, export / 'manifest.json')
    layer_count = prepare_layers(export, root / 'context', args.layer_mib * 1024**2)
    print(f'Downloaded {len(successes)}/{len(requested)}, {layer_count} data layers', flush=True)


if __name__ == '__main__':
    main()
