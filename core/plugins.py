"""Official plugin manager. Only the host's catalog grants permission to load code."""
import hashlib
import json
import os
import platform
import shutil
import stat
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from contextlib import contextmanager, nullcontext
from http.client import IncompleteRead
from pathlib import Path
from urllib.parse import urljoin

from .online_protocol import digest, file_hash, signed_payload, version, web_url
from .paths import atomic_write_bytes, is_link
from .plugin_catalog import CATALOG_PATH, MAX_CATALOG, MAX_ZIP, parse_catalog, read_theme_receipt, release_urls, theme_spec
from .plugin_spec import MAX_LICENSE, MAX_THEME, validate_compatibility, validate_id, validate_theme, validate_license
from .plugin_manifest import OFFLINE_PACKAGES
from .plugin_registry import CATALOG, package_filename, registered, release_path, release_url, scripts_match
from .storage import file_entries
from .version import VERSION

INVALID = '插件文件不完整、版本不匹配或校验失败，请重新下载官方插件包。'
NO_SPACE = '插件安装空间不足，请清理磁盘后重试。'
BUSY = '插件正在安装或有任务正在使用它，请稍后再试。'
FOREIGN = '插件目录中有其他文件，请先将它们移出，再重试。'
NETWORK = '下载失败或网络超时，请重试，或从 GitHub 下载插件压缩包后导入。'
WITHDRAWN = '此插件已下架。'
CHANGED = '可用版本已变化，请重新检查插件更新。'
CHECK_FAILED = '暂时无法确认插件的上架状态，请联网后重试。'
INCOMPATIBLE = '该插件与当前 Moect 版本不兼容，插件的下个版本可能会兼容。'
ARCHITECTURE = '该插件暂不支持当前系统架构。'
PLUGIN_API = 1
BLOCK = 1024 * 1024
PART_SIZE = 20 * BLOCK


# A channel only serves packages for the same host interface and file layout.
RECEIPT = '.moect-release.json'
MAX_RECEIPT = 128 * 1024
LOCAL = 'local.'  # A dot is not permitted in a catalog ID.


def read_release(raw, key, public_key):
    if len(raw) > MAX_RECEIPT:
        raise ValueError(INVALID)
    data = signed_payload(json.loads(raw), public_key)
    if not isinstance(data, dict) or data.get('schema') != 'moect-plugin-v1' or data.get('id') != key:
        raise ValueError(INVALID)
    withdrawn = data.get('withdrawn', False)
    if type(withdrawn) is not bool:
        raise ValueError(INVALID)
    base = registered(key)
    package = data.get('package')
    if not isinstance(package, dict):
        raise ValueError(INVALID)
    number, size, files = (package.get(k) for k in ('version', 'size', 'files'))
    filename = package_filename(key, number)
    if (package.get('filename') != filename or type(size) is not int
            or not 0 < size <= 2**31 or not isinstance(files, dict) or files.keys() != base['files'].keys()):
        raise ValueError(INVALID)
    checked = {}
    for name, entry in files.items():
        if (not isinstance(entry, list) or len(entry) != 2 or type(entry[0]) is not int
                or not 0 <= entry[0] <= 2**31):
            raise ValueError(INVALID)
        checked[name] = (entry[0], digest(entry[1]))
    if number == base['version'] and (
            package.get('sha256') != base['sha256'] or checked != base['files'] or size != base['size']):
        raise ValueError(INVALID)
    return dict(base, id=key, version=number, filename=filename, size=size, sha256=digest(package.get('sha256')),
                compatibility=validate_compatibility(package.get('compatibility', {})),
                files=checked, receipt=raw, withdrawn=withdrawn)


def incompatibility(spec):
    # Existing v1 packages predate the optional bounds. Never compare the plugin's
    # own version to Moect's version or infer a conflict from an app upgrade.
    if spec.get('id') in CATALOG and not scripts_match(spec['id'], spec['files']):
        return INCOMPATIBLE
    rule = spec.get('compatibility', {})
    if (rule.get('api', 1) != PLUGIN_API
            or ('minMoect' in rule and version(VERSION) < version(rule['minMoect']))
            or ('maxMoect' in rule and version(VERSION) > version(rule['maxMoect']))):
        return INCOMPATIBLE
    return ''


def details(spec):
    fields = ('version', 'size', 'name', 'description', 'type', 'author', 'source', 'light', 'dark', 'local')
    reason = incompatibility(spec)
    try:
        selected = platform_files(spec)
    except ValueError:
        selected = {}
        reason = ARCHITECTURE
    return dict(installedSize=sum(x[0] for x in selected.values()), supported=not reason, incompatibility=reason,
                **{field: spec[field] for field in fields if field in spec})


def package_parts(spec):
    """Shared with the standalone R2 publishing script. Each key is immutable."""
    for index, offset in enumerate(range(0, spec['size'], PART_SIZE)):
        yield (f"plugins/{spec['sha256']}/{spec['filename']}.part{index:03}",
               min(PART_SIZE, spec['size'] - offset))


def _part_blocks(opener, request, size, deadline):
    with opener.open(request, timeout=12) as response:
        if response.status != 200 or response.headers.get('Content-Length', str(size)) != str(size):
            raise ValueError(NETWORK)
        while size:
            block = response.read1(min(256 * 1024, size))
            if time.monotonic() > deadline:
                raise ValueError(NETWORK)
            if not block:
                raise ConnectionError()
            size -= len(block)
            yield block
        if response.read(1):
            raise ValueError(INVALID)


def runtime_tag():
    if sys.maxsize <= 2**32 or sys.byteorder != 'little':
        return None
    if sys.platform == 'win32':
        # An x64 process on Windows ARM needs x64 DLLs, even on an ARM64 host.
        from sysconfig import get_platform
        return 'win-x64' if get_platform() == 'win-amd64' else None
    arch = {'amd64': 'x64', 'x86_64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(platform.machine().lower())
    if not arch:
        return None
    if sys.platform == 'darwin':
        return 'mac-universal'
    if sys.platform == 'linux':
        return 'linux-'+arch


def platform_files(spec):
    """Pure data packages need no native runtime. Native ones must match this process."""
    files = spec['files']
    native = {k for k in files if k.startswith('runtime/')}
    if not native:
        return files
    wanted = {k for k in native if k.startswith(f'runtime/{runtime_tag()}/')}
    if not wanted:
        raise ValueError(ARCHITECTURE)
    return {k: v for k, v in files.items() if k not in native or k in wanted}


def _inventory(root, spec):
    """Use the same link-safe walk as storage. Never remove files we do not own."""
    result = {}
    for path, info in file_entries(root, lambda: None):
        if path.name in ('.DS_Store', 'Thumbs.db', 'desktop.ini'):
            continue
        name = path.relative_to(root).as_posix()
        if name == RECEIPT and not spec.get('local'):
            continue
        if name not in spec['files']:
            raise ValueError(FOREIGN)
        result[name] = info.st_size
    return result


def _check_installed(root, spec, files):
    if _inventory(root, spec) != {name: size for name, (size, _) in files.items()}:
        raise ValueError(INVALID)


def _pinned(key, number):
    base = CATALOG[key]
    if number == base['version']:
        return dict(base, id=key)
    previous = OFFLINE_PACKAGES.get(key, {}).get(number)
    if previous:
        return dict(previous, id=key, name=base['name'], description=base['description'])


def _installed_official(root, key, spec):
    found, number = _identity(root)
    if found != key:
        raise ValueError(INVALID)
    if 'receipt' not in spec:
        spec = _pinned(key, number) or spec
    actual = _inventory(root, spec)
    info = details(spec)
    # An older manually imported package might not carry a signed receipt.
    # Never execute its code against the hashes of a different pinned version.
    if 'receipt' not in spec and version(number) < version(spec['version']):
        return spec, dict(info, version=number, installedSize=sum(actual.values()),
                          supported=False, incompatibility=INCOMPATIBLE)
    if number != spec['version']:
        raise ValueError(INVALID)
    if (info['incompatibility'] == ARCHITECTURE or
            any(n.startswith('runtime/') and not n.startswith(f'runtime/{runtime_tag()}/') for n in actual)):
        return spec, dict(info, installedSize=sum(actual.values()), supported=False, incompatibility=ARCHITECTURE)
    if actual != {name: entry[0] for name, entry in platform_files(spec).items()}:
        raise ValueError(INVALID)
    # Verify small packages in full. Large models are verified by the worker
    # before use, so startup only reads the manifest and executable scripts.
    for name in actual:
        if info['installedSize'] > BLOCK and name != 'plugin.json' and not name.endswith(('.py', '.js')):
            continue
        if file_hash(_regular(root, name)) != spec['files'][name][1]:
            raise ValueError(INVALID)
    return spec, info


def _regular(root, name):
    path = root / name
    if not path.is_file() or path.resolve() != path or is_link(path):
        raise ValueError(INVALID)
    return path


def _folder(path):
    if not (path/'plugin.json').is_file():
        # A ZIP extracted by the OS can introduce one extra enclosing folder.
        candidates = [p for p in path.iterdir() if p.is_dir() and not is_link(p) and (p/'plugin.json').is_file()]
        if len(candidates) != 1:
            raise ValueError('请选择包含 plugin.json 的插件文件夹。')
        path = candidates[0]
    return path


def _zip_index(package):
    entries = {}
    for item in package.infolist():
        parts = item.filename.rstrip('/').split('/')
        if (len(parts) > 10 or any(p in ('', '.', '..') or ':' in p or '\\' in p for p in parts)
                or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1):
            raise ValueError(INVALID)
        if item.is_dir() or parts[0] == '__MACOSX' or parts[-1] == '.DS_Store':
            continue
        if item.filename in entries:
            raise ValueError(INVALID)
        entries[item.filename] = item
    manifests = [n for n in entries if n.split('/')[-1] == 'plugin.json']
    if len(manifests) != 1:
        raise ValueError('此压缩包中没有可识别的 Moect 插件。')
    prefix = manifests[0][:-len('plugin.json')]
    if prefix.count('/') > 1 or any(not n.startswith(prefix) for n in entries):
        raise ValueError(INVALID)
    return {n[len(prefix):]: v for n, v in entries.items()}


@contextmanager
def package_files(source, limit=2**31):
    if source.is_dir():
        root = _folder(source)
        yield lambda name: _regular(root, name).open('rb'), None
    else:
        if not source.is_file() or source.stat().st_size > limit:
            raise ValueError(INVALID)
        with zipfile.ZipFile(source) as package:
            entries = _zip_index(package)
            yield lambda name: package.open(entries[name]), entries


def _local_theme(source):
    """User-selected colors only. Never load a runtime or trust a URL from a local file."""
    limits = {'plugin.json': MAX_THEME, 'LICENSE': MAX_LICENSE}
    with package_files(source, MAX_ZIP) as (read, entries):
        names = entries if entries is not None else _inventory(_folder(source), {'files': limits, 'local': True})
        if names.keys() != limits.keys():
            raise ValueError('本地配色主题只接受 plugin.json 和 LICENSE。')
        data = {}
        for name, limit in limits.items():
            with read(name) as f:
                data[name] = f.read(limit+1)
    theme = validate_theme(data['plugin.json'])
    validate_license(data['LICENSE'])
    files = {name: (len(raw), hashlib.sha256(raw).hexdigest()) for name, raw in data.items()}
    size = source.stat().st_size if entries is not None else sum(map(len, data.values()))
    return dict(theme, local=True, size=size, files=files)


def _identity(source):
    try:
        with package_files(source) as (read, _), read('plugin.json') as f:
            manifest = json.loads(f.read(4097))
        key = manifest.get('id') if isinstance(manifest, dict) else None
        if isinstance(key, str):
            if key not in CATALOG:
                validate_id(key)
            version(manifest.get('version'))
            return key, manifest['version']
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        pass
    raise ValueError('未识别到兼容的官方插件，请检查插件包和版本。')


def inspect_package(source, specs=None):
    key, number = _identity(source)
    if (specs or CATALOG).get(key, {}).get('version') != number:
        raise ValueError(INVALID)
    return key


def verify_files(source, spec, *, target=None, progress=lambda n: None, all_platforms=False):
    """Never extract an archive path or accept hashes supplied by a package."""
    files = spec['files'] if all_platforms else platform_files(spec)
    if target is None:
        _check_installed(source, spec, files)
    elif any(name.endswith('.js') for name in files):
        if source.is_dir():
            _check_installed(_folder(source), spec, files)
        elif source.stat().st_size != spec['size'] or file_hash(source) != spec['sha256']:
            raise ValueError(INVALID)
    total = 0
    # GitHub source archives may add a long enclosing folder to small themes.
    limit = MAX_ZIP if spec.get('type') == 'theme' else spec['size'] * 2
    with package_files(source, limit) as (read, entries):
        if entries is not None and set(entries) != set(spec['files']):
            raise ValueError(INVALID)
        for name, (size, digest) in files.items():
            if entries is not None and entries[name].file_size != size:
                raise ValueError(INVALID)
            checksum = hashlib.sha256()
            remaining = size
            with read(name) as src:
                if target:
                    path = target/name
                    path.parent.mkdir(exist_ok=True, parents=True)
                with path.open('xb') if target else nullcontext() as out:
                    while remaining:
                        block = src.read(min(BLOCK, remaining))
                        if not block:
                            raise ValueError(INVALID)
                        checksum.update(block)
                        if out:
                            out.write(block)
                        remaining -= len(block)
                        total += len(block)
                        progress(total)
                    if src.read(1) or checksum.hexdigest() != digest:
                        raise ValueError(INVALID)


class Plugins:
    def __init__(self, service):
        self.service = service
        self.root = service.root.resolve()/'plugins'
        self.lock = service.lock
        self.operation = None
        self.started = False
        self.active = {}
        self.official = {key: dict(spec, id=key) for key, spec in CATALOG.items()}
        self.offers = {}
        self.states = {}
        self.catalog = {}
        self.release_urls = {}
        self.revision = 0
        self.pending = {}
        self.cache = service.root/'online'/'plugin-catalog.json'
        for key, base in self.official.items():
            self._restore(key, base)
        self._restore_themes()

    def _restore(self, key, base):
        root = self.root/key
        installed = False
        error = ''
        spec = base
        info = details(base)
        if os.path.lexists(root):
            try:
                if key in CATALOG and (root/RECEIPT).exists():
                    with _regular(root, RECEIPT).open('rb') as stream:
                        spec = read_release(stream.read(MAX_RECEIPT+1), key, self.public_key)
                if key in CATALOG:
                    spec, info = _installed_official(root, key, spec)
                else:
                    if not spec.get('local') and inspect_package(root, {key: spec}) != key:
                        raise ValueError(INVALID)
                    verify_files(root, spec)
                installed = True
            except (OSError, ValueError, RecursionError) as exc:
                spec = base
                error = FOREIGN if str(exc) == FOREIGN else '插件文件缺失或版本不兼容，请重新安装。'
        self.active[key] = spec
        self.states[key] = dict(id=key, installed=installed,
            enabled=installed and info['supported'] and not self._disabled(key).exists(),
            phase='error' if error else 'idle', progress=0, error=error,
            checking=False, checkError='', checkedAt=0, updateVersion='',
            **info)

    @property
    def public_key(self):
        return self.service.online.config.get('public_key')

    def _restore_themes(self):
        # Restore independent receipts even when offline or the catalog has changed.
        try:
            paths = list(self.root.iterdir()) if self.root.is_dir() and not is_link(self.root) else ()
        except OSError:
            paths = ()
        for path in paths:
            try:
                if path.name.startswith(LOCAL) and path.is_dir() and not is_link(path):
                    local = _local_theme(path)
                    if path.name == LOCAL + local['id']:
                        self._restore(path.name, local)
                    continue
                validate_id(path.name)
                with _regular(path, RECEIPT).open('rb') as stream:
                    spec = read_theme_receipt(stream.read(16385), path.name, self.public_key)
                self._restore(path.name, spec)
            except (OSError, ValueError, RecursionError):
                continue
        try:
            with self.cache.open('rb') as stream:
                self._apply_catalog(parse_catalog(stream.read(MAX_CATALOG+1), self.public_key))
        except (OSError, ValueError, RecursionError):
            pass

    def _apply_catalog(self, data):
        if data['revision'] < self.revision:
            raise ValueError('插件目录版本过旧。')
        self.revision = data['revision']
        self.release_urls = release_urls(data)
        self.catalog = {key: theme_spec(key, entry) for key, entry in data['plugins'].items()
                        if not entry['withdrawn']}
        for key, spec in self.catalog.items():
            if key not in self.states:
                self._restore(key, spec)
        for key in list(self.states):
            if key not in self.official and not (self.operation and self.operation[0] == key):
                self._reconcile_theme(key)

    def _reconcile_theme(self, key):
        item = self.states[key]
        if item.get('local') and item['installed']:
            return
        spec = self.catalog.get(key)
        self.offers.pop(key, None)
        item.update(unlisted=not spec, updateVersion='')
        if not item['installed']:
            if not spec:
                self.states.pop(key)
                self.active.pop(key)
            else:
                self.active[key] = spec
                item.update(**details(spec))
        elif spec and version(spec['version']) > version(item['version']) and not incompatibility(spec):
            self.offers[key] = spec
            item['updateVersion'] = spec['version']
        item['releaseUrl'] = self.release_urls.get(key, '') if not item['installed'] or item['updateVersion'] else ''

    def start(self):
        """Once per desktop session, even if the WebView reloads."""
        with self.lock:
            if not self.started and not self.service._closed and self.service.online.configured:
                self.started = True
                for channel in (None, *CATALOG):
                    self._queue_check(channel)

    def _queue_check(self, channel):
        # All themes share one catalog. Keep the in-flight entry until the response arrives.
        idle = not self.pending
        listeners = self.pending.setdefault(channel, set())
        if idle:
            self.service.online.pool.submit(self._run_checks)
        return listeners

    def check(self, key):
        with self.lock:
            if self.service._closed or not self.service.online.configured:
                return {'ok': True}
            item = self.states.get(key)
            if item and (item.get('local') or (self.operation and self.operation[0] == key)):
                return {'ok': True}
            # Manual checks join a pending request. Only their buttons show feedback.
            listeners = self._queue_check(key if key in CATALOG else None)
            if item:
                item.update(checking=True, checkError='')
                listeners.add(key)
        return {'ok': True}

    def _run_checks(self):
        while True:
            with self.lock:
                if self.service._closed or not self.pending:
                    return
                key = next(iter(self.pending))
                installed = self.active.get(key)
                busy = self.operation and self.operation[0] == key
            ok = False
            try:
                if not busy:
                    if key is None:
                        ok = self._refresh_catalog()
                    else:
                        spec = self._latest(key)
                        with self.lock:
                            if (spec and not self.service._closed and self.active[key] is installed
                                    and not (self.operation and self.operation[0] == key)):
                                self._apply_release(key, installed, spec)
                                ok = True
            except Exception:
                # Network failures, malformed replies and timeouts are silent.
                # Never clear a known update or interrupt an installed plugin.
                pass
            with self.lock:
                for ident in self.pending.pop(key, ()):
                    item = self.states.get(ident)
                    if item and item['checking']:
                        item.update(checking=False, checkedAt=time.time(),
                                    checkError='' if ok else '检查失败，请稍后重试')
                if not self.pending:
                    return

    def _refresh_catalog(self):
        online = self.service.online
        try:
            url = urljoin(online.config['endpoint'], '/' + CATALOG_PATH)
            raw = online._bytes(url, MAX_CATALOG)
            data = parse_catalog(raw, self.public_key)
            with self.lock:
                if self.service._closed:
                    return False
                if data['revision'] != self.revision:
                    self._apply_catalog(data)
                    self.cache.parent.mkdir(exist_ok=True)
                    atomic_write_bytes(self.cache, raw)
            return True
        except (OSError, ValueError, RuntimeError, KeyError, IncompleteRead):
            return False  # Offline browsing keeps the last trusted catalog.

    def accents(self):
        with self.lock:
            return tuple(('plugin:'+key, spec['name'], spec['light'], spec['dark'])
                         for key, spec in self.active.items()
                         if spec.get('type') == 'theme' and self.states[key]['enabled'])

    def _reset_accent(self, key):
        if self.service.config.get('accent') == 'plugin:'+key:
            self.service.config['accent'] = 'violet'

    def _latest(self, key):
        online = self.service.online
        try:
            url = urljoin(online.config['endpoint'], '/' + release_path(key))
            return read_release(online._bytes(url, MAX_RECEIPT), key, self.public_key)
        except Exception:
            return None

    def _apply_release(self, key, installed, spec):
        item = self.states[key]
        item['unlisted'] = spec['withdrawn']
        self.offers.pop(key, None)
        if not spec['withdrawn']:
            info = details(spec)
            self.official[key] = spec
            if not item['installed']:
                self.active[key] = spec
                item.update(info)
            elif info['supported'] and version(spec['version']) > version(item['version']):
                self.offers[key] = spec
        item['updateVersion'] = self.offers.get(key, {}).get('version', '')

    def _disabled(self, key):
        return self.root/(key+'.disabled')

    def snapshot(self):
        with self.lock:
            rows = [item.copy() for item in self.states.values()]
            for item in rows:
                if not (item.get('local') or item.get('unlisted')) and (not item['installed'] or item['updateVersion']):
                    item['manualUrl'] = item.get('releaseUrl') or release_url(item['id'], item['updateVersion'] or item['version'])
            return rows

    def close(self):
        with self.lock:
            self.pending.clear()
            if self.operation:
                self.operation[1].set()

    def require_voice(self):
        # Called under the service lock, before the job enters the shared queue.
        return self._require('sensevoice')

    def _require(self, key):
        if self.operation and self.operation[0] == key:
            raise ValueError(BUSY)
        if key not in self.states:
            raise ValueError('当前版本不支持此插件。')
        if not self.states[key]['supported']:
            raise ValueError(self.states[key]['incompatibility'])
        if not self.states[key]['enabled']:
            raise ValueError(f"请先在「插件」中安装并启用{self.states[key]['name']}。")
        return key

    def transcription(self, job, check):
        if not job.get('plugin'):
            return nullcontext()
        from .transcription import Transcriber
        with self.lock:
            key = self.require_voice()
            if job['plugin'] != key:
                raise ValueError(INVALID)
            return Transcriber(self.root/key, self.service.storage_root, job['session_scope'], check, self.active[key])

    def import_path(self, selected):
        source = Path(selected).resolve()
        key, number = _identity(source)
        with self.lock:
            if key in self.official:
                item = self.states[key]
                if item['installed'] and version(number) < version(item['version']):
                    raise ValueError(INVALID)
                # Manual downloads may be either the signed online version or the
                # original pinned ZIP. Never trust a checksum from the chosen ZIP.
                for spec in (self.official[key], self.active[key], _pinned(key, number)):
                    if spec and number == spec['version']:
                        return self.perform('plugin_install', {'id': key}, source, spec)
                raise ValueError(INVALID)
            if key in self.active and LOCAL + key not in self.active:
                action = 'plugin_install' if number == self.active[key]['version'] else 'plugin_update'
                return self.perform(action, {'id': key, 'version': number}, source)
        local = _local_theme(source)
        if (local['id'], local['version']) != (key, number):
            raise ValueError(INVALID)
        key = LOCAL + key
        with self.lock:
            if self.operation:
                raise ValueError(BUSY)
            if key not in self.active:
                self._restore(key, local)
            try:
                return self.perform('plugin_install', {'id': key}, source, local)
            except Exception:
                self._reconcile_theme(key)
                raise

    def perform(self, action, payload, source=None, local=None):
        key = payload.get('id')
        with self.lock:
            if not isinstance(key, str) or key not in self.states:
                raise ValueError('未知插件。')
            if action == 'plugin_check':
                return self.check(key)
            if action == 'plugin_cancel':
                if (self.operation and self.operation[0] == key
                        and self.states[key]['phase'] in ('downloading', 'verifying', 'installing')):
                    self.states[key]['phase'] = 'cancelling'
                    self.operation[1].set()
                return {'ok': True}
            if getattr(self.service, '_updating', False):
                raise ValueError('正在准备软件更新，请稍候。')
            if (self.service._closed or self.operation
                    or any(job.get('plugin') == key and job['status'] in ('queued', 'running')
                           for job in self.service.config['tasks'])):
                raise ValueError(BUSY)
            item = self.states[key]
            if item.get('local') and action not in ('plugin_toggle', 'plugin_uninstall') and not local:
                raise ValueError('本地主题请通过本地导入更新。')
            if item.get('unlisted') and action in ('plugin_install', 'plugin_update') and source is None:
                raise ValueError(WITHDRAWN)
            self.root.mkdir(exist_ok=True)
            if is_link(self.root) or self.root.resolve() != self.root:
                raise ValueError('插件目录不可用。')
            if action == 'plugin_toggle':
                enabled = payload.get('enabled')
                if not item['installed'] or not isinstance(enabled, bool):
                    raise ValueError('请先安装插件。')
                if enabled and not item['supported']:
                    raise ValueError(item['incompatibility'])
                marker = self._disabled(key)
                if enabled:
                    marker.unlink(missing_ok=True)
                elif not marker.exists():
                    marker.touch(exist_ok=False)
                if not enabled:
                    self._reset_accent(key)
                item.update(enabled=enabled, phase='idle', error='')
            elif action in ('plugin_install', 'plugin_update', 'plugin_uninstall'):
                removing = action == 'plugin_uninstall'
                spec = local or self.active[key]
                if action == 'plugin_update':
                    spec = self.offers.get(key)
                    if not spec or item['checking'] or not item['installed'] or payload.get('version') != spec['version']:
                        raise ValueError(CHANGED)
                if not removing:
                    reason = details(spec)['incompatibility']
                    if reason:
                        raise ValueError(reason)
                cancel = threading.Event()
                self.operation = (key, cancel)
                phase = 'removing' if removing else ('verifying' if source else 'downloading')
                item.update(phase=phase, error='', progress=0)
                try:
                    threading.Thread(target=self._run, args=(key, cancel, source, removing, spec),
                                     name='moect-plugin-installer', daemon=False).start()
                except RuntimeError:
                    self.operation = None
                    item['phase'] = 'idle'
                    raise
            else:
                raise ValueError('不支持的插件操作。')
            return {'ok': True}

    def _online_package(self, key, item, spec):
        # The page can stay open indefinitely. Its cached listing cannot authorize a download.
        if key not in CATALOG:
            if not self._refresh_catalog():
                raise ValueError(CHECK_FAILED)
            with self.lock:
                current = self.catalog.get(key)
            if current != spec:
                raise ValueError(CHANGED if current else WITHDRAWN)
            return spec
        latest = self._latest(key)
        if not latest:
            raise ValueError(CHECK_FAILED)
        with self.lock:
            self._apply_release(key, self.active[key], latest)
        if latest['withdrawn']:
            raise ValueError(WITHDRAWN)
        if latest['sha256'] != spec['sha256'] and (item['installed'] or version(latest['version']) <= version(spec['version'])):
            raise ValueError(CHANGED)
        return latest

    def _download(self, spec, dest, step):
        online = self.service.online
        opener = online._opener()
        checksum = hashlib.sha256()
        deadline = time.monotonic() + 1800
        with dest.open('xb') as out:
            for key, size in package_parts(spec):
                url = urljoin(online.config.get('endpoint', ''), '/'+key)
                req = urllib.request.Request(web_url(url, online.hosts),
                        headers={'User-Agent': 'Moect/'+VERSION, 'Accept-Encoding': 'identity'})
                start = out.tell()
                # Retry only the interrupted part, including its digest, without buffering it in RAM.
                for attempt in range(2):
                    step('downloading', 80 * start // spec['size'])
                    digest = checksum.copy()
                    try:
                        for block in _part_blocks(opener, req, size, deadline):
                            digest.update(block)
                            out.write(block)
                            step('downloading', 80 * out.tell() // spec['size'])
                        checksum = digest
                        break
                    except (ConnectionError, TimeoutError, IncompleteRead):
                        if attempt:
                            raise
                        out.seek(start)
        if checksum.hexdigest() != spec['sha256']:
            raise ValueError(INVALID)

    def _run(self, key, cancel, source, removing, spec):
        item = self.states[key]
        online = source is None and not removing
        error = ''
        def step(phase, number):
            with self.lock:
                if cancel.is_set():
                    raise InterruptedError()
                item.update(phase=phase, progress=number)

        try:
            with tempfile.TemporaryDirectory(dir=self.root, prefix='.install-', ignore_cleanup_errors=True) as folder:
                stage = Path(folder)
                ready = stage/'ready'
                if not removing:
                    if source is None:
                        spec = self._online_package(key, item, spec)
                    info = details(spec)
                    if not info['supported']:
                        raise ValueError(info['incompatibility'])
                    installed_size = info['installedSize']
                    needed = installed_size + (spec['size'] if source is None else 0)
                    if shutil.disk_usage(stage).free < needed + 8*BLOCK:
                        raise ValueError(NO_SPACE)
                    start = 0
                    if source is None:
                        source = stage/'download.zip'
                        self._download(spec, source, step)
                        start = 80
                    ready.mkdir()
                    step('verifying', start)
                    verify_files(source, spec, target=ready,
                        progress=lambda n: step('verifying', start+(98-start)*n//installed_size))
                    if not spec.get('local') and inspect_package(ready, {key: spec}) != key:
                        raise ValueError(INVALID)
                    if key not in self.official and not spec.get('local'):
                        signed = read_theme_receipt(spec['receipt'], key, self.public_key)
                        theme = validate_theme((ready/'plugin.json').read_bytes())
                        validate_license((ready/'LICENSE').read_bytes())
                        if any(signed[k] != v for k, v in theme.items()):
                            raise ValueError(INVALID)
                    if 'receipt' in spec:
                        (ready/RECEIPT).write_bytes(spec['receipt'])
                    step('installing', 99)
                with self.lock:
                    if cancel.is_set():
                        return
                    if online and key not in self.official and self.catalog.get(key) != spec:
                        raise ValueError(CHANGED if key in self.catalog else WITHDRAWN)
                    enable = not removing and (not item['installed'] or not self._disabled(key).exists())
                    dest = self.root/key
                    old = stage/'previous'
                    if os.path.lexists(dest):
                        _inventory(dest, self.active[key])
                        dest.rename(old)
                    try:
                        if not removing:
                            ready.rename(dest)
                        if removing or enable:
                            self._disabled(key).unlink(missing_ok=True)
                    except OSError:
                        if not removing and dest.exists():
                            dest.rename(ready)
                        if old.exists():
                            old.rename(dest)
                        raise
                    if removing:
                        self._reset_accent(key)
                    self.active[key] = self.official.get(key, spec) if removing else spec
                    self.offers.pop(key, None)
                    item.update(installed=not removing, enabled=enable, checking=False, checkedAt=0,
                                updateVersion='', checkError='', **details(self.active[key]))
        except InterruptedError:
            if not cancel.is_set():
                error = NETWORK
        except ValueError as exc:
            error = str(exc) if str(exc) in (INVALID, NETWORK, NO_SPACE, FOREIGN, WITHDRAWN, CHANGED, CHECK_FAILED,
                                             INCOMPATIBLE, ARCHITECTURE) else INVALID
        except Exception:
            error = NETWORK if item['phase'] == 'downloading' else '插件操作失败，请检查压缩包、磁盘空间及目录权限。'
        finally:
            with self.lock:
                if cancel.is_set():
                    error = ''
                if error == NETWORK and key not in self.official:
                    error = '下载失败或网络超时，请检查网络后重试。'
                item.update(phase='error' if error else 'idle', error=error, progress=0)
                self.operation = None
                if key not in self.official:
                    self._reconcile_theme(key)
