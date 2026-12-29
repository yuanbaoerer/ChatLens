"""Bounded, cancellable export, derived from QCE's batch/writer pipeline."""
import csv
import hashlib
import html
import json
import re
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from posixpath import relpath
from urllib.parse import quote
from .streaming import buffered_text_writer, export_writes, write_payload
from .resources import ResourceStore
from .version import VERSION,APP_NAME
from .incremental_media import gap, watch_history
from . import incremental_json
from .export_options import export_preferences,is_system_message
from .themes import theme_archive,archive_viewer_template,archive_theme
from .inline_faces import ArchiveFaces
from .sqlite_export import ARCHIVE_NAME, write_sqlite_session
from wx4 import WECHAT_TIME_ZONE

FORMATS = {'html', 'json', 'jsonl', 'txt', 'csv', 'md', 'xlsx', 'sqlite'}
PARTIAL_NOTICE = '部分记录（来源数据不完整）'
MARKDOWN_INLINE = re.compile(r'([\\\x60*_{}\[\]<>!#&|~])')
MARKDOWN_BLOCK = re.compile(r'^([ ]{0,3})([=+-]|[0-9]{1,9}[.)])', re.MULTILINE)
MARKDOWN_INDENT = re.compile(r'^[ \t]+(?=[^ \t\n])', re.MULTILINE)
MARKDOWN_URL = re.compile(r"""https?://[^\s\x00-\x1f<>"`，。！？、；：“”]+""", re.IGNORECASE)
CSV_FORMULA = re.compile(r'^[\s\ufeff]*[=+\-@＝＋－＠]')
DECIMAL_ID = re.compile(r'-?[0-9]+')
WINDOWS_DEVICE_NAMES = {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
                        *(prefix + digit for prefix in ('COM', 'LPT') for digit in '123456789¹²³')}


def _name_prefix(text):
    # Keep room for the hash, date and extension on filesystems with a 255-byte limit.
    return text.encode('utf-8')[:220].decode('utf-8', 'ignore').rstrip(' .')


def safe_name(value):
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', value).strip(' .')[:70].rstrip(' .') or 'chat'
    if text.partition('.')[0].rstrip().upper() in WINDOWS_DEVICE_NAMES:
        text = '_' + text
    return _name_prefix(text)


def export_folder_name(name,uid,now=None):
    """Readable identity first, then a human-readable timestamp; never a bare UUID."""
    stamp=(now or datetime.now()).strftime('%Y-%m-%d_%H-%M-%S')
    prefix = safe_name(str(name))[:36]+'_'+safe_name(str(uid))[:42]
    return _name_prefix(prefix)+'_'+stamp


def unused_folder(parent,name,suffix=''):
    candidate=parent/(name+suffix);number=2
    while candidate.exists():
        candidate=parent/(name+'_'+str(number)+suffix);number+=1
    return candidate


def clean(msg):
    if isinstance(msg,dict):
        return {k:clean(v) if isinstance(v, (dict, list)) else v
                for k,v in msg.items() if not k.startswith('_') and k not in ('packed_hex','content')}
    if isinstance(msg,list):return [clean(value) for value in msg]
    return msg


def message_tree(msg):
    yield msg
    if msg.get('quote'):
        yield from message_tree(msg['quote'])
    for child in (msg.get('forward') or {}).get('messages', []):
        yield from message_tree(child)


def file_references(msg):
    for item in message_tree(msg):
        if item.get('avatar'):
            yield item, 'avatar'
        for resource in item.get('resources', []):
            yield resource, 'path'
        forward = item.get('forward')
        if forward and forward.get('html'):
            for key in ('html', 'json', 'txt'):
                yield forward, key


def portable_paths(msg, prefix):
    for item, key in file_references(msg):
        item[key] = prefix + item[key]


def markdown_escape(value):
    text = MARKDOWN_INLINE.sub(r'\\\1', str(value))
    return MARKDOWN_BLOCK.sub(lambda m: m[1] + m[2][:-1] + '\\' + m[2][-1], text)


def markdown_text(value):
    value = value.replace('\r\n', '\n').replace('\r', '\n')
    parts = []
    start = 0
    for match in MARKDOWN_URL.finditer(value):
        url = match[0].rstrip('.,:;!?）】')
        for opening, closing in (('(', ')'), ('[', ']')):
            surplus = min(url.count(closing) - url.count(opening), len(url) - len(url.rstrip(closing)))
            if surplus > 0:
                url = url[:-surplus]
        if url.endswith('://'):
            continue
        parts.extend((markdown_escape(value[start:match.start()]), '<' + url + '>'))
        start = match.start() + len(url)
    parts.append(markdown_escape(value[start:]))
    escaped = MARKDOWN_INDENT.sub(lambda match: '&#160;' * len(match[0].expandtabs(4)), ''.join(parts))
    return escaped.replace('\n', '  \n')


def markdown_attachment(label, path, image=False):
    return ('!' if image else '') + '[' + markdown_escape(label) + '](<' + quote(path, safe='/') + '>)'


def readable_text(msg,markdown=False,path_format=None):
    text=msg.get('text') or ''
    extra=msg.get('extra') or {}
    game=extra.get('game_emoji')
    if markdown and game and text=='['+game['label']+']' and any(
            r['kind']=='image' and r['status']=='available' for r in msg.get('resources',[])):
        text=''
    url = extra.get('url')
    kind = msg.get('kind')
    if kind == 'voice' and extra.get('voice_transcript_source'):
        text = '[语音转写] ' + text
    if kind in ('link', 'miniprogram'):
        details = [extra.get('description')]
        if isinstance(url, str) and url.lower().startswith(('https://', 'http://')):
            details.append(url)
        if kind == 'miniprogram':
            mini = extra.get('miniprogram') or {}
            details.extend(mini.get(key) for key in ('appid', 'username', 'page_path'))
        for detail in details:
            if isinstance(detail, str) and detail and detail not in text:
                text += ('\n' if text else '') + detail
    display = markdown_escape if markdown else str
    if markdown:
        text = markdown_text(text)
    separator = '\n\n' if markdown else '\n'
    reply=msg.get('quote')
    if reply:
        reference=readable_text(reply,markdown,path_format)
        text+=separator+(('> ' if markdown else '↳ ')+display(reply.get('sender') or '')+': '+reference.replace('\n','\n> ' if markdown else '\n  '))
    forward=msg.get('forward')
    if forward:
        text+=separator+'【'+display(forward.get('title','转发的聊天记录'))+'】'
        for child in forward.get('messages',[]):
            text+=separator+'['+display(child.get('time_str',''))+'] '+display(child.get('sender',''))+('  \n' if markdown else '\n')+readable_text(child,markdown,path_format)
        if forward.get('notice'):text+=separator+display(forward['notice'])
    for resource in msg.get('resources',[]):
        path=resource['path']
        if path_format is not None:path=path_format(path)
        if markdown:
            label='图片' if resource['kind']=='image' else resource['name']
            text+=separator+markdown_attachment(label,path,resource['kind']=='image' and resource['status']=='available')
        else:text+='\n'+path
    if msg.get('resource_notice'):text+=separator+display(msg['resource_notice'])
    return text


def csv_cell(value):
    value = str(value)
    return "'" + value if CSV_FORMULA.match(value) else value


def time_span(records):
    """Combine task summaries or HTML chunks without treating unknown times as 1970."""
    first = last = None
    for row in records:
        start, end = row.get('dated_span') or (row.get('start_time'), row.get('end_time'))
        if start and (first is None or start < first):
            first = start
        if end and (last is None or end > last):
            last = end
    return first, last


def write_html_chunks(folder, filename_prefix, records, progress=lambda _: None, write=write_payload, *, split_at=0):
    chunks, parts, stamps = [], [], []
    size = count = 0
    gaps = False
    encode = json.JSONEncoder(ensure_ascii=False).encode

    def flush():
        filename = filename_prefix + '%06d.js' % (len(chunks)+1)
        write(folder/filename, b'window.__wxChunk=['+b', '.join(parts)+b'];')
        chunk = dict(file=filename, count=len(parts), start_time=min(stamps), end_time=max(stamps), gaps=gaps)
        # Keep 0 in viewer bounds for filtering. Only mixed chunks need separate task bounds.
        if bool(chunk['start_time']) != bool(chunk['end_time']):
            dated = [t for t in stamps if t]
            chunk['dated_span'] = [min(dated), max(dated)]
        chunks.append(chunk)
        parts.clear()
        stamps.clear()

    for record in records:
        encoded = encode(record).encode('utf-8')
        length = len(encoded)
        if parts and (size+length>4*1024*1024 or len(parts)>=500 or count == split_at):
            flush()
            size = 0
            gaps = False
        gaps = gaps or gap(record)
        parts.append(encoded)
        stamps.append(record.get('create_time') or 0)
        size += length
        count += 1
        if count % 200 == 0:
            progress(count)
    if parts:
        flush()
    return chunks, count


def materialize_forward(msg,folder,template,exported_at,cancel, *, partial=False):
    """Write independent offline forward pages, plus complete JSON/TXT copies.

    Pages live beside the main HTML so media paths stay portable and cannot
    escape via '..'. Only explicitly referenced media are in the export folder.
    """
    if msg.get('quote'):materialize_forward(msg['quote'],folder,template,exported_at,cancel,partial=partial)
    forward=msg.get('forward')
    if not forward:return
    cancel();messages=forward.get('messages') or []
    identity=hashlib.sha256(json.dumps(forward,ensure_ascii=False,sort_keys=True).encode()).hexdigest()[:24]
    stem='forward_'+identity
    title=forward.get('title') or '转发的聊天记录'
    preview=[{'sender':m.get('sender',''),'text':m.get('text','')[:100]} for m in messages[:3]]
    meta={'application':APP_NAME,'version':VERSION,'name':title,
        'exported_at':exported_at,'count':len(messages),'forward':True,'notice':forward.get('notice','')}
    if partial:
        meta['partial'] = True
    has_gaps = any(map(gap, messages))
    if not (folder/(stem+'.html')).exists():
        # Save full nested content before replacing child trees with page cards.
        with buffered_text_writer(folder/(stem+'.json')) as writer:
            writer.write(json.dumps({'metadata':meta,'messages':messages},ensure_ascii=False))
        with buffered_text_writer(folder/(stem+'.txt')) as writer:
            writer.write(title+'\n\n')
            if partial:
                writer.write(PARTIAL_NOTICE+'\n\n')
            for child in messages:
                cancel();writer.write('['+child.get('time_str','')+'] '+child.get('sender','')+'\n'+readable_text(child)+'\n\n')
            if forward.get('notice'):writer.write(forward['notice'])
        for child in messages:materialize_forward(child,folder,template,exported_at,cancel,partial=partial)
        def forward_records():
            for child in messages:
                cancel()
                yield child
        chunks, _ = write_html_chunks(folder, stem+'_c', forward_records())
        manifest={**meta,'chunks':chunks,'downloads':{'json':stem+'.json','txt':stem+'.txt'}}
        config=json.dumps(manifest,ensure_ascii=False).replace('<','\\u003c')
        (folder/(stem+'.html')).write_text(template.replace('__MANIFEST__',config),encoding='utf-8')
    msg['forward']={k:forward[k] for k in ('title','count','total','truncated','notice') if k in forward}
    msg['forward'].update(title=title,count=len(messages),preview=preview,gaps=has_gaps,
        html=stem+'.html',json=stem+'.json',txt=stem+'.txt')


def export_session(archive, session, options, folder, viewer_assets, progress, cancel, status=None,
                   scan_progress=None, *, batch=False, batch_media=None, update=None, transcribe=None):
    fmt = options.get('format', 'html')
    if fmt not in FORMATS:
        raise ValueError('不支持的导出格式')
    title = session['display']
    partial = bool(options.get('_partial'))
    notice = PARTIAL_NOTICE if partial else ''
    stem = safe_name(title) + '_' + hashlib.sha256(session['username'].encode()).hexdigest()[:8]
    count = 0
    first_time = last_time = None
    prefix = update.prefix if update else ''
    if prefix:
        out = folder / 'data'
    elif fmt == 'sqlite' or (fmt == 'html' and batch):
        out = folder
    else:
        out = folder / (stem if fmt == 'html' else stem+'_assets')
    out.mkdir(exist_ok=True)
    preferences=export_preferences(options)
    if fmt == 'sqlite':
        preferences['include_avatars'] = False
    # Batches already run several independent sessions under the shared CPU/memory limit.
    with ExitStack() as stack:
        write = stack.enter_context(export_writes(parallel=not batch))
        resources = None
        if hasattr(archive, 'data'):
            resources = ResourceStore(archive.data, session['username'], out, cancel, status, preferences,
                                      remote_media=preferences['allow_remote_media'], batch_media=batch_media,
                                      write=write, media_folder='media' if fmt=='sqlite' else 'resources',
                                      transcribe=transcribe)
            stack.callback(resources.close)

        def repair_history(render_forward=None):
            if update and update.repairs:
                stack.enter_context(watch_history(update.source, update.path, update.previous, resources,
                                                 expected=update.repairs, prefix=prefix, progress=update.progress,
                                                 patches=update.patches, render_forward=render_forward))

        processed = 0
        def on_scan(scanned):
            scan_progress(scanned, processed)

        tracking = {'source_check': update.source} if update else {}
        messages = archive.messages(session['username'], options, cancel=cancel, for_export=True,
                                    on_scan=on_scan if scan_progress is not None else None, **tracking)
        # An interrupted writer can retain its input iterator past the database lifetime.
        if hasattr(messages, 'close'):
            stack.callback(messages.close)

        def records():
            nonlocal first_time, last_time, processed
            for msg in messages:
                if not preferences['include_system_messages'] and is_system_message(msg):continue
                # Invalid timestamps become 0 and can sort before or after dated rows.
                if stamp := msg['create_time']:
                    first_time = first_time or stamp
                    last_time = stamp
                message = resources.enrich(msg) if resources else msg
                processed += 1
                yield message
        meta = dict(application=APP_NAME, version=VERSION, session=session['username'],
                    theme=archive_theme(options.get('_theme')),
                    name=title, exported_at=datetime.now(WECHAT_TIME_ZONE).replace(tzinfo=None).isoformat(timespec='seconds'),
                    time_zone=WECHAT_TIME_ZONE.tzname(None),
                    export_options=preferences,
                    demo=bool(options.get('demo')), filters={k: options[k] for k in ('query','kind','start','end') if k in options})
        if partial:
            meta['partial'] = True
        # Like QCE's text exporter, source iteration is separate from rendering; each
        # record is released immediately after writing. HTML rotates bounded chunks.
        if fmt == 'sqlite':
            path = out/ARCHIVE_NAME
            count = write_sqlite_session(path, session, records(), readable_text, progress, cancel,
                                         partial_notice=notice, voice_text_only=preferences.get('voice_transcription') == 'text')
        elif fmt in incremental_json.FORMATS:
            path = folder / (update.path.name if prefix else stem + '.' + fmt)
            media_prefix = prefix or out.name + '/'

            def documents():
                for msg in records():
                    portable_paths(msg, media_prefix)
                    yield clean(msg)

            repair_history()
            count = incremental_json.write_document(path, meta, documents(), update, progress, cancel)
        elif fmt == 'xlsx':
            from .excel_export import write_excel
            path = folder/(stem + '.xlsx')
            def prepare(message):
                portable_paths(message, out.name + '/')
                attachments = list(dict.fromkeys(resource['path'] for item in message_tree(message)
                    for resource in item.get('resources', []) if resource.get('path')))
                return readable_text(message), attachments
            count = write_excel(path, records(), title, prepare, progress, cancel, partial_notice=notice)
        elif fmt == 'html':
            faces = ArchiveFaces(viewer_assets, cancel)
            template = archive_viewer_template(viewer_assets, 'viewer.html', meta['theme'])
            if batch:
                link = '<div id="header-content"><p><a href="../index.html">返回会话目录</a></p>'
                template = template.replace('<div id="header-content">', link, 1)
            # Added forwards live one directory deeper than the session viewer.
            forward_template = template.replace('href="../index.html"', 'href="../../index.html"', 1) if batch and prefix else template

            def render(record):
                faces.remember(record)
                materialize_forward(record,out,forward_template,meta['exported_at'],cancel,partial=partial)
                if prefix:
                    portable_paths(record, prefix)

            def html_records():
                for msg in records():
                    record = clean(msg)
                    render(record)
                    yield record

            repair_history(render)
            chunks, count = write_html_chunks(out, 'c', html_records(), progress, write,
                                              split_at=update.before if update else 0)
            # Forwarded pages are standalone viewers and need a local face script.
            local_faces = not prefix or any(out.glob('forward_*.html'))
            if not local_faces:
                faces.names.difference_update(update.info['faces'])
            face_paths = faces.write(out, script=local_faces)
            manifest = dict(**meta, count=count, chunks=chunks,
                            resource_summary=resources.stats if resources else {})
            if not update:
                config = json.dumps(manifest, ensure_ascii=False).replace('<', '\\u003c')
                (out / 'index.html').write_text(template.replace('__MANIFEST__', config), encoding='utf-8')
            path = out / 'index.html'
        else:
            path = folder / (stem + '.' + fmt)
            with buffered_text_writer(path, encoding='utf-8-sig' if fmt=='csv' else 'utf-8') as writer:
                if fmt in ('txt','md'):
                    heading = '# ' + markdown_escape(title) if fmt=='md' else title
                    if partial:
                        heading += '\n\n' + notice
                    writer.write(heading + '\n' + ('演示数据 · ' if meta['demo'] else '') + '由 '+APP_NAME+' 导出\n\n')
                if fmt=='csv':
                    csv_writer = csv.writer(writer)
                    status_column = ('是',) if partial else ()
                    csv_writer.writerow(['时间','会话','发送者','类型','内容','消息ID', *((notice,) if partial else ())])
                for msg in records():
                    portable_paths(msg, out.name+'/')
                    if fmt=='csv':
                        identifier = str(msg['server_id'])
                        fields = (msg['time_str'], title, msg['sender'], msg['type_name'], readable_text(msg))
                        csv_writer.writerow([*(csv_cell(v) for v in fields),
                                             identifier if DECIMAL_ID.fullmatch(identifier) else csv_cell(identifier), *status_column])
                    elif fmt=='md':
                        sender = markdown_escape(msg['sender'])
                        stamp = markdown_escape(msg['time_str'])
                        writer.write(f"[{stamp}] {sender}  \n{readable_text(msg,markdown=True)}\n\n")
                    else:
                        writer.write(f"[{msg['time_str']}] {msg['sender']}\n{readable_text(msg)}\n\n")
                    count += 1
                    if count % 200 == 0: progress(count)
        cancel()
        progress(count)
        result = dict(name=title, count=count, path=str(path), format=fmt,
                      start_time=first_time,end_time=last_time,
                      resource_summary=resources.stats if resources else {})
        if partial:
            result['partial'] = True
        if fmt == 'sqlite':
            result['sqlite_session'] = session['username']
    # The asynchronous writer and the resource report must be closed before hashing.
    if update:
        if status:
            status('正在核对归档文件…')
        if fmt == 'html':
            update.finish(out, template, manifest, face_paths, cancel)
        else:
            update.finish_document(out, result, cancel)
            if not update.previous:
                result['_state'] = incremental_json.state(update.manifest)
    return result


def export_index(folder, records, demo=False,theme=None, *, directory=False, failures=()):
    notice = PARTIAL_NOTICE + ' · ' if any(r.get('partial') for r in records) else ''
    # Open HTML archives in the viewer; batch navigation stays inside it.
    if not directory and records and all(r['format']=='html' for r in records):
        paths=[Path(r['path']).relative_to(folder).as_posix() for r in records]
        if len(records)>1:
            for record,current in zip(records,paths):
                choices=''.join('<option value="%s"%s>%s</option>' % (
                    html.escape(quote(relpath(target,Path(current).parent.as_posix()),safe='/'),quote=True),
                    ' selected' if target==current else '',html.escape(item['name']))
                    for item,target in zip(records,paths))
                nav=('<nav aria-label="归档会话" style="margin-bottom:14px;font-size:12px;color:var(--muted-foreground)">'
                     '<label>切换会话 <select aria-label="切换会话" '
                     'style="font:inherit;color:var(--foreground);background:var(--card);border:1px solid var(--border);'
                     'border-radius:8px;padding:7px 10px;max-width:100%" '
                     'onchange="location.href=this.value">'+choices+'</select></label></nav>')
                path=Path(record['path'])
                content=path.read_text(encoding='utf-8')
                anchor='<div id="header-content">' if '<div id="header-content">' in content else '<header>'
                path.write_text(content.replace(anchor,anchor+nav,1),encoding='utf-8')
        target=quote(paths[0],safe='/')
        # Replace before paint, with a no-JS refresh and blocked-navigation link.
        content=('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                 '<title>'+notice+html.escape(records[0]['name'])+' · Moect</title>'
                 '<meta http-equiv="refresh" content="0;url='+html.escape(target,quote=True)+'">'
                 '<script>location.replace('+json.dumps(target).replace('<','\\u003c')+');</script>'
                 '<a href="'+html.escape(target,quote=True)+'">'+notice+'打开聊天记录</a></html>')
        content=content.replace('<title>','<style>body{background:#f7f5fb;color:#292137}a{color:#7056c4}</style><title>',1)
        (folder/'index.html').write_text(theme_archive(content,theme),encoding='utf-8')
        return
    links = ''.join('<li><a href="%s">%s</a><span>%s 条 · %s</span></li>' %
                    (html.escape(quote(Path(r['path']).relative_to(folder).as_posix(),safe='/'), quote=True),
                     html.escape(r['name']), r['count'], r['format'].upper()) for r in records)
    content = ('<!doctype html><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width, initial-scale=1">'
               '<title>聊天记录归档</title><style>'
               'body{font:15px system-ui;max-width:850px;margin:70px auto;padding-inline:16px;background:#f7f5fb;color:#292137}'
               'h1{font-size:32px}ul{padding:0;list-style:none}'
               'li{display:flex;justify-content:space-between;gap:12px;padding:20px;background:white;margin:10px 0;border-radius:12px;overflow-wrap:anywhere}'
               'a{color:#7056c4;text-decoration:none}span{color:#7e718f;flex-shrink:0}'
               '</style>')
    content += '<h1>聊天记录归档' + (' · 演示数据' if demo else '') + '</h1><p>'+notice+APP_NAME+' · 本地归档</p><ul>' + links + '</ul>'
    if failures:
        content += '<h2>未能导出的会话</h2><ul>' + ''.join(
            '<li>'+html.escape(name)+'</li>' for name in failures) + '</ul>'
    page = theme_archive(content,theme).encode('utf-8')
    if records and all('_state' in r for r in records):
        page = incremental_json.seal(page, [r.pop('_state') for r in records])
    (folder/'index.html').write_bytes(page)
