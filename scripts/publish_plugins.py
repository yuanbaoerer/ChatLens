"""Validate release assets locally. Publishing requires an explicit destination."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.plugins import package_parts
from core.plugin_registry import CATALOG, registered, release_path


def checked_packages(directory, plugin=None):
    from core.publisher_official import inspect_runtime
    for key in (CATALOG if plugin is None else (plugin,)):
        spec = registered(key)
        path = directory/spec['filename']
        inspect_runtime(path, spec['version'], key)
        yield path, spec


def distribute(path, spec, upload):
    with tempfile.TemporaryDirectory() as folder, path.open('rb') as src:
        part = Path(folder)/'part.bin'
        checksum = hashlib.sha256()
        for key, size in package_parts(spec):
            block = src.read(size)
            if len(block) != size:
                raise ValueError('插件包在分片时发生变化。')
            checksum.update(block)
            if upload:
                part.write_bytes(block)
                upload(part, key, expected=hashlib.sha256(block).hexdigest())
            print(key, size, flush=True)
        if src.read(1) or checksum.hexdigest() != spec['sha256']:
            raise ValueError('插件包在分片时发生变化。')


def release_package(spec):
    fields = ('version', 'filename', 'size', 'sha256', 'files', 'compatibility')
    return {k: spec[k] for k in fields if k in spec}


def publish_index(client, key, raw):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'v1.json'
        path.write_bytes(raw)
        client.put(path, release_path(key), index=True, expected=hashlib.sha256(raw).hexdigest())
        print(release_path(key), len(raw), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path, help='独立插件 ZIP 所在目录')
    parser.add_argument('--plugin', choices=CATALOG, help='指定插件 ID。默认校验全部，发布时必须指定。')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--publish', action='store_true', help='发布审核通过的插件到 GitHub 及 Cloudflare R2')
    mode.add_argument('--upload-r2', action='store_true', help='核对已发布的 GitHub 附件后，仅上传到 Cloudflare R2')
    args = parser.parse_args()
    if not (args.upload_r2 or args.publish):
        for path, spec in checked_packages(args.directory, args.plugin):
            distribute(path, spec, None)
        return
    if not args.plugin:
        parser.error('上传时请用 --plugin 指定唯一插件 ID。')
    from core.publisher_cloud import CloudflareR2
    from core.publisher_official import change_official, read_official
    from core.publisher_paths import author_root
    from scripts.publish_channel import publish_lock
    cloud = json.loads((author_root()/'cloudflare.json').read_text('utf8'))
    if cloud.get('control_backend') != 'r2':
        raise ValueError('请检查 Moect 发布工具的 R2 配置。')
    public = json.loads((ROOT/'ui/online-config.json').read_text('utf8'))['public_key']
    private = (author_root()/'signing-key.pem').read_text(encoding='utf-8-sig')
    with publish_lock():
        client = CloudflareR2(cloud)
        client.info()
        key = args.plugin
        state = read_official(client, public, key)
        change_official(client, public, private, 'official_publish', state['version'], state['sha256'],
                        args.directory/CATALOG[key]['filename'], print, create_release=args.publish, key=key)


if __name__ == '__main__':
    main()
