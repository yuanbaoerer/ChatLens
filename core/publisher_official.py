"""Signed releases of Moect-maintained plugins."""
import hashlib
import json
import zipfile
import shutil
import tempfile
from pathlib import Path

from scripts.publish_plugins import distribute, publish_index, release_package
from .online_protocol import file_hash, sign_feed, signed_payload, version as version_tuple
from .paths import is_link
from .publisher_github import publish_plugin
from .plugins import MAX_RECEIPT, package_files, read_release
from .plugin_registry import package_filename, registered, release_path, scripts_match
from .plugin_spec import _unique, validate_compatibility

STALE = '官方插件的线上状态已变化，请刷新后重新确认。'


def _origin(client, public_key, key):
    raw = client.get(release_path(key), MAX_RECEIPT)
    return None if raw is None else read_release(raw, key, public_key)


def official_summary(current, key):
    base = registered(key)
    remote = current or {}
    withdrawn = remote.get('withdrawn', False)
    return dict(id=key, name=base['name'], version=remote.get('version', ''), size=remote.get('size', 0),
                sha256=remote.get('sha256', ''), filename=base['filename'],
                bundledVersion=base['version'], bundledSize=base['size'], bundledSha256=base['sha256'],
                canPublish=not current or version_tuple(base['version']) > version_tuple(current['version']),
                canWithdraw=bool(current) and not withdrawn, withdrawn=withdrawn)


def read_official(client, public_key, key):
    return official_summary(_origin(client, public_key, key), key)


def inspect_runtime(path, number, key):
    """Hash the reviewed archive without extracting or executing any code."""
    base = registered(key)
    name = package_filename(key, number)
    files = {}
    if not path.is_file() or is_link(path) or path.stat().st_size > 2**31:
        raise ValueError('请选择有效的插件 ZIP。')
    try:
        with package_files(path) as (read, entries):
            if (entries.keys() != base['files'].keys() or entries['plugin.json'].file_size > 4096
                    or sum(f.file_size for f in entries.values()) > 2**31):
                raise ValueError('插件文件结构与已适配清单不一致，需要先适配。')
            with read('plugin.json') as src:
                manifest = json.load(src, object_pairs_hook=_unique)
            if (not isinstance(manifest, dict) or manifest.get('id') != key
                    or manifest.get('version') != number or manifest.keys() - {
                        'id', 'version', 'compatibility', 'name', 'description'}):
                raise ValueError('插件 ID、版本或接口与发布页不符。')
            for field in ('name', 'description'):
                if field in manifest and (not isinstance(manifest[field], str)
                        or not manifest[field].strip() or not manifest[field].isprintable()):
                    raise ValueError('插件名称或说明无效。')
            for filename, item in entries.items():
                if not item.file_size:
                    raise ValueError('插件包含空文件。')
                with read(filename) as src:
                    files[filename] = (item.file_size, hashlib.file_digest(src, 'sha256').hexdigest())
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, RecursionError):
        raise ValueError('无法校验插件压缩包。') from None
    spec = dict(base, id=key, version=number, filename=name, files=files,
                size=path.stat().st_size, sha256=file_hash(path),
                compatibility=validate_compatibility(manifest.get('compatibility', {})))
    if number == base['version'] and not matches_package(base, spec):
        raise ValueError('同版本插件与已审核清单不符。')
    if not scripts_match(key, files):
        raise ValueError('插件界面脚本已变更，需要先在主程序中审核并适配。')
    return spec


def matches_package(left, right):
    return (all(left[k] == right[k] for k in ('filename', 'version', 'files', 'size', 'sha256'))
            and left.get('compatibility', {}) == right.get('compatibility', {}))


def _upload(client, selected, progress, create_release, base, key):
    source = Path(selected)
    if not source.is_file() or is_link(source) or source.stat().st_size != base['size']:
        raise ValueError('请选择与发布中心审核清单一致的 ' + base['filename'])
    if progress:
        progress('正在验证插件包和文件清单')
    sent = 0

    def upload(part, key, expected):
        nonlocal sent
        client.put(part, key, expected=expected)
        sent += part.stat().st_size
        if progress:
            progress('正在上传官方插件', sent, base['size'])

    # Use a private snapshot so replacement of the chosen ZIP cannot alter an upload.
    with tempfile.TemporaryDirectory() as folder:
        snapshot = Path(folder)/base['filename']
        shutil.copyfile(source, snapshot)
        checked = inspect_runtime(snapshot, base['version'], key)
        if not matches_package(base, checked):
            raise ValueError('插件在审核后发生变化。')
        publish_plugin(key, base, snapshot if create_release else None, progress)
        distribute(snapshot, base, upload)


def change_official(client, public_key, private_key, action, version, sha256, path=None, progress=None, *, key, create_release=True, reviewed=None):
    current = _origin(client, public_key, key)
    state = official_summary(current, key)
    if (version, sha256) != (state['version'], state['sha256']):
        raise ValueError(STALE)
    if action == 'official_publish':
        if reviewed is not None and (reviewed.get('id') != key or create_release or not current or current['withdrawn']):
            raise ValueError(STALE)
        candidate = reviewed or registered(key)
        if current and version_tuple(candidate['version']) <= version_tuple(current['version']):
            raise ValueError('官方插件版本必须高于线上版本，禁止覆盖同一版本。')
        if not path:
            raise ValueError('请先选择已通过审核的官方插件 ZIP。')
        package = release_package(candidate)
        payload = dict(schema='moect-plugin-v1', id=key, package=package, withdrawn=False)
    elif action in ('official_withdraw', 'official_restore'):
        withdraw = action == 'official_withdraw'
        if not current or withdraw == state['withdrawn']:
            raise ValueError(STALE)
        if not withdraw and version == state['bundledVersion'] and sha256 != state['bundledSha256']:
            raise ValueError('同版本官方插件摘要与审核清单不一致，无法恢复上架。')
        payload = signed_payload(json.loads(current['receipt']), public_key)
        payload['withdrawn'] = withdraw
    else:
        raise ValueError('不支持的官方插件操作。')

    raw = json.dumps(sign_feed(payload, private_key), separators=(',', ':')).encode()
    verified = read_release(raw, key, public_key)
    if action == 'official_publish':
        _upload(client, path, progress, create_release, candidate, key)
    elif action == 'official_restore':
        publish_plugin(key, verified, progress=progress)
    if progress:
        progress('正在复核并提交官方插件签名清单')
    if _origin(client, public_key, key) != current:
        raise ValueError(STALE)
    publish_index(client, key, raw)
    return official_summary(verified, key)
