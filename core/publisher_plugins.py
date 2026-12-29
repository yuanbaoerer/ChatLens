"""Author-only plugin review. GitHub hosts the approved ZIP, R2 controls distribution."""
import copy
import json
import tempfile
import zipfile

from scripts import publish_channel as channel, publish_community as community
from . import publisher_candidates as candidates, publisher_upstream as upstream
from .plugin_submissions import get_submission, list_submissions
from .publisher_cloud import CloudflareR2
from .publisher_official import change_official, official_summary, read_official
from .plugin_registry import CATALOG, release_url
from .paths import atomic_write_bytes


READ_ONLY = ('plugins_refresh', 'plugin_updates', 'plugin_lookup', 'plugin_review')
OFFICIAL = ('official_publish', 'official_withdraw', 'official_restore')
ACTIONS = (*READ_ONLY, *OFFICIAL, 'plugin_decide', 'plugin_publish', 'plugin_withdraw', 'plugin_restore')
STALE = '投稿或版本信息已变化，请刷新并重新审核。'


class PluginDesk:
    def __init__(self, service):
        self.host = service
        self.lock = service.lock
        self.events = service._read('plugin-history.json', [])
        self.events = [row for row in self.events if isinstance(row, dict)] if isinstance(self.events, list) else []
        self.issues = []
        cached = service._read('plugin-updates.json', {})
        self.updates = cached if isinstance(cached, dict) else {}
        self.runtime = None
        self.state = dict(loaded=False, revision=0, reviews=[], entries=[], checked=None,
                          updateCheckedAt='', updateError='',
                          reviewError='', catalogError='', officials=[])

    def clear_preview(self):
        self.state['checked'] = None
        if self.runtime:
            self.runtime[0].cleanup()
            self.runtime = None

    def snapshot(self):
        return dict(copy.deepcopy(self.state), history=copy.deepcopy(self.events[-200:][::-1]))

    @property
    def public_key(self):
        if not self.host.trust:
            raise ValueError('缺少可信发布配置。')
        return self.host.trust['public_key']

    def client(self):
        cloud = self.host._read('cloudflare.json', {})
        if cloud.get('control_backend') != 'r2':
            raise ValueError('本机尚未配置 R2 发布通道。')
        return CloudflareR2(cloud)

    def _review_status(self, row):
        for entry in self.state['entries']:
            if all(entry[k] == row[k] for k in ('id', 'repo', 'commit', 'version')):
                return 'published'
        return next((e['decision'] for e in reversed(self.events)
                     if e.get('id') == row['id'] and e.get('token') == row['token'] and e.get('decision')), 'pending')

    def _reviews(self):
        rows = candidates.merge_reviews(self.state, self.issues, self.updates)
        for row in rows:
            row['status'] = self._review_status(row)
        self.state['reviews'] = rows

    def _catalog(self, data):
        if not data:
            raise ValueError('未找到已签名的插件目录，请检查 R2 配置。')
        entries = [dict(entry['theme'], **{field: entry[field] for field in
                   ('repo', 'commit', 'withdrawn', 'sha256', 'size')}) for entry in data['plugins'].values()]
        with self.lock:
            if data['revision'] < self.state['revision']:
                raise ValueError('目录版本已过期，请重新同步。')
            self.state.update(revision=data['revision'], entries=entries, catalogError='')
            self._reviews()

    def _official(self, key):
        return next((item for item in self.state['officials'] if item['id'] == key), None)

    def _store_official(self, result):
        with self.lock:
            self.state['officials'] = [result if item['id'] == result['id'] else item
                                       for item in self.state['officials']]
            self._reviews()

    def _read_directory(self, target=None):
        self.host._progress('正在核对插件目录和版本签名')
        if target not in CATALOG:
            try:
                self._catalog(community.fetch_catalog(self.client(), self.public_key))
            except (ValueError, OSError, RecursionError) as exc:
                with self.lock:
                    self.state['catalogError'] = str(exc)[:240]
        if target is None or target in CATALOG:
            items = {item['id']:item for item in self.state['officials']}
            for key in (CATALOG if target is None else (target,)):
                try:
                    items[key] = read_official(self.client(), self.public_key, key)
                except (ValueError, OSError, RecursionError) as exc:
                    # Preserve the last trusted snapshot without authorizing a stale write.
                    previous = items.get(key) or official_summary(None, key)
                    items[key] = dict(previous, canPublish=False, canWithdraw=False,
                                      error=str(exc)[:240] or '暂时无法读取插件版本。')
            with self.lock:
                self.state['officials'] = [items[k] for k in CATALOG if k in items]
                self._reviews()

    def _refresh(self):
        with self.lock:
            self.clear_preview()
        self.host._progress('正在读取 GitHub 插件投稿')
        try:
            rows = list_submissions()
            with self.lock:
                self.issues = rows
                self.state['reviewError'] = ''
        except (ValueError, OSError) as exc:
            with self.lock:
                self.state['reviewError'] = str(exc)[:240]
        self._read_directory()
        with self.lock:
            self.state['loaded'] = True
            failed = (self.state['catalogError'] or self.state['reviewError'] or
                      any(item.get('error') for item in self.state['officials']))
        return {'message': '部分数据无法刷新，请查看插件管理。' if failed else '插件目录和投稿已刷新'}

    def _updates(self, payload):
        key = payload.get('id')
        if key is not None and (not isinstance(key, str) or not key):
            raise ValueError('缺少插件编号。')
        with self.lock:
            if payload.get('auto') and self.state['updateCheckedAt']:
                return {'message':'已检查插件更新'}
            self.clear_preview()
        self._read_directory(key)
        active = candidates.sources(self.state)
        failed_ids = {item['id'] for item in self.state['officials'] if item.get('error')}

        def readable(ident):
            return ident not in failed_ids if ident in CATALOG else not self.state['catalogError']

        # An unreadable or unrelated channel cannot invalidate a cached candidate.
        updates = {k:v for k,v in self.updates.items()
                   if key not in (None,k) or k in active or not readable(k)}
        targets = [e for k,e in active.items() if key in (None,k) and readable(k)]
        if key is not None and not targets:
            raise ValueError('该插件尚未上架、已下架或无法核实上架状态。')
        self.host._progress('正在检查已上架插件的 GitHub 发布页')
        errors = candidates.scan(targets, updates)
        if updates != self.updates:
            try:
                atomic_write_bytes(self.host.root/'plugin-updates.json', json.dumps(updates, ensure_ascii=False).encode())
            except OSError:
                errors.append('本机未能保存待审版本，请在下次启动时重新检查。')
        with self.lock:
            self.updates = updates
            self._reviews()
            self.state.update(updateCheckedAt=channel.utc(), updateError='；'.join(errors[:4]))
            ids = {e['id'] for e in targets}
            count = sum(r['status']=='pending' and r['id'] in ids
                        and bool(r.get('releaseUrl')) for r in self.state['reviews'])
        if errors or (key is None and (failed_ids or self.state['catalogError'])):
            return {'message':'部分插件检查未完成，详情见插件管理。'}
        return {'message':f'已检查 {len(targets)} 个插件，{count} 个更新待审核'}

    def _submission(self, payload):
        number = payload.get('number')
        if type(number) is int:
            fresh = get_submission(number)
            with self.lock:
                self.issues = [fresh] + [r for r in self.issues if r['number'] != number]
                self._reviews()
        row = next((r for r in self.state['reviews'] if r['number'] == number), None)
        if type(number) not in (int,str) or not row or (payload['kind'] != 'plugin_lookup' and row['token'] != payload.get('token')):
            self.clear_preview()
            raise ValueError(STALE)
        return row

    def _review_source(self, payload):
        self.host._progress('正在核对投稿和指定的源码提交')
        row = self._submission(payload)
        if row['status'] != 'pending' or row['error']:
            raise ValueError(row['error'] or STALE)
        if not row.get('releaseUrl'):
            if row['type'] != 'theme':
                raise ValueError('此类插件需要先适配接口。')
            return row, None, None
        key = row['id']
        entry = candidates.sources(self.state).get(key)
        runtime = key in CATALOG
        if not entry or runtime != (row['type'] == 'runtime') or (
                entry.get('error') if runtime else self.state['catalogError']):
            raise ValueError('无法核实上架状态，请先重新同步目录。')
        current = upstream.discover(entry)
        if (not current or current['token'] != self.updates[row['id']]['token']
                or any(current[k] != row[k] for k in ('tag','version','commit'))):
            self.clear_preview()
            raise ValueError('发布页、标签或附件已变化，请重新检查更新并审核。')
        return row, entry, current

    def _record(self, action, entry, row=None, decision=None, revision=None):
        event = dict(at=channel.utc(), action=action, revision=revision,
                     **{k:entry.get(k,'') for k in ('id','name','version','commit','sha256')})
        if entry.get('id') in CATALOG and not row:
            event['releaseUrl'] = release_url(entry['id'], entry['version'])
        if row:
            event.update(number=row['number'], token=row['token'], decision=decision)
            event['name'] = event['name'] or row['title']
            if row.get('releaseUrl'):
                event['releaseUrl'] = row['releaseUrl']
        with self.lock:
            events = (self.events + [event])[-2000:]
            try:
                atomic_write_bytes(self.host.root/'plugin-history.json',
                                   json.dumps(events, ensure_ascii=False).encode('utf-8'))
            except OSError:
                if decision in ('rejected', 'pending'):
                    raise ValueError('未能保存本机审核记录，请检查作者目录。') from None
                return {'message': '云端已更新，本机记录保存失败，请刷新核对。'}
            self.events = events
            if row:
                row['status'] = decision
            self.clear_preview()
        return {'message': action + ' · ' + event['name']}

    def _decide(self, payload):
        number, decision = payload.get('number'), payload.get('decision')
        if type(number) not in (int,str) or decision not in ('rejected', 'pending'):
            raise ValueError('审核操作无效。')
        row = next((r for r in self.state['reviews'] if r['number']==number), None)
        if not row or row['token'] != payload.get('token') or row['status'] == 'published':
            raise ValueError(STALE)
        return self._record('已在本机驳回' if decision == 'rejected' else '已重新送审', row, row, decision)

    def _theme(self, row, source, release, folder):
        path, entry = community.build_package(row['repo'], row['commit'], row['id'], row['version'], folder)
        if release:
            self.host._progress('正在校验发布页 ZIP 与审核提交')
            candidates.verify_theme_download(source, release, entry, folder)
        return path, entry

    def _preview(self, payload):
        self.clear_preview()
        row, source, release = self._review_source(payload)
        if row['type'] == 'runtime':
            key = row['id']
            self.host._progress('正在下载并检查插件包，不执行插件代码')
            stage = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
            try:
                path, spec = candidates.prepare_runtime(source, release, stage.name)
                changed = [k for k,v in spec['files'].items() if v != CATALOG[key]['files'][k]]
                preview = dict(id=key, type='runtime', name=source['name'], version=spec['version'],
                               sha256=spec['sha256'], size=spec['size'],
                               description='与发布中心内置清单相比，变化的文件有 '+ '、'.join(changed),
                               licenseText='请在发布页核对代码、依赖和许可证，再决定是否上架。')
                self.runtime = stage, path, spec
            except Exception:
                stage.cleanup()
                raise
        else:
            with tempfile.TemporaryDirectory() as folder:
                path, entry = self._theme(row, source, release, folder)
                data = community.fetch_catalog(self.client(), self.public_key)
                self._catalog(data)
                if release and candidates.sources(self.state).get(row['id']) != source:
                    raise ValueError(STALE)
                community.check_version(data['plugins'], entry['theme'], entry['repo'])
                with zipfile.ZipFile(path) as archive:
                    license_text = archive.read('LICENSE').decode('utf-8-sig')
                preview = dict(entry['theme'], size=entry['size'], sha256=entry['sha256'], licenseText=license_text)
        with self.lock:
            self.state['checked'] = dict(preview, number=row['number'], token=row['token'],
                                         commit=row['commit'], revision=self.state['revision'])
        return {'message':'检查通过，请核对源码、权限和许可后再上架。'}

    def _publish(self, payload, client, secret):
        checked = self.state['checked']
        if not checked or not all(checked[k] == payload.get(k) for k in ('number','token','revision','sha256')):
            raise ValueError(STALE)
        row, source, release = self._review_source(payload)
        if row['type'] == 'runtime':
            if not self.runtime or row['id'] != checked['id']:
                raise ValueError(STALE)
            _, path, spec = self.runtime
            if spec['sha256'] != checked['sha256']:
                raise ValueError(STALE)
            result = change_official(client, self.public_key, secret, 'official_publish',
                                     source['version'], source['sha256'], path, self.host._progress,
                                     create_release=False, reviewed=spec, key=row['id'])
            self._store_official(result)
            revision = None
        else:
            with tempfile.TemporaryDirectory() as folder:
                path, entry = self._theme(row, source, release, folder)
                if entry['sha256'] != checked['sha256']:
                    self.clear_preview()
                    raise ValueError('本次构建与审核时的插件包不同，已停止发布。')
                data = community.publish(client, self.public_key, secret, package=(path, entry),
                                         expected_revision=checked['revision'], progress=self.host._progress,
                                         release_tag=row.get('tag'))
            self._catalog(data)
            revision = data['revision']
        return self._record('审核通过并上架', checked, row, 'published', revision)

    def _toggle(self, payload, client, secret):
        key = payload.get('id')
        if not isinstance(key, str) or key in CATALOG:
            raise ValueError(STALE)
        withdrawing = payload['kind'] == 'plugin_withdraw'
        entry = next((x for x in self.state['entries'] if x['id'] == key), None)
        if not entry or entry['version'] != payload.get('version') or entry['withdrawn'] == withdrawing:
            raise ValueError(STALE)
        self.host._progress('正在核对原版插件和线上目录')
        data = community.publish(client, self.public_key, secret, expected_revision=payload['revision'], progress=self.host._progress,
                                 **{'withdraw' if withdrawing else 'restore':key})
        self._catalog(data)
        return self._record('已下架' if withdrawing else '已重新上架', entry, revision=data['revision'])

    def run(self, payload):
        kind = payload['kind']
        if kind == 'plugin_updates':
            return self._updates(payload)
        if kind == 'plugins_refresh':
            return self._refresh()
        if kind == 'plugin_lookup':
            self._submission(payload)
            return {'message': '已读取指定投稿'}
        if kind == 'plugin_decide':
            return self._decide(payload)
        if kind == 'plugin_review':
            return self._preview(payload)
        if kind not in ACTIONS:
            raise ValueError('插件操作无效。')
        runtime = kind == 'plugin_publish' and (self.state['checked'] or {}).get('type') == 'runtime'
        if kind not in OFFICIAL and not runtime and (type(payload.get('revision')) is not int or
                payload['revision'] != self.state['revision'] or self.state['catalogError']):
            raise ValueError(STALE)
        self.host._validate_signer()
        secret = (self.host.root/'signing-key.pem').read_text(encoding='utf-8-sig')
        with channel.publish_lock():
            client = self.client()
            if kind in OFFICIAL:
                key = payload.get('id')
                current = self._official(key) if isinstance(key, str) and key in CATALOG else None
                if not current or current.get('error') or any(payload.get(k) != current[k] for k in ('version','sha256')):
                    raise ValueError(STALE)
                result = change_official(client, self.public_key, secret, kind, payload['version'],
                                         payload['sha256'], payload.get('path'), self.host._progress, key=key)
                self._store_official(result)
                action = {'official_publish':'官方插件已上架','official_withdraw':'官方插件已下架',
                          'official_restore':'官方插件已重新上架'}[kind]
                return self._record(action, result)
            if kind == 'plugin_publish':
                return self._publish(payload, client, secret)
            return self._toggle(payload, client, secret)
