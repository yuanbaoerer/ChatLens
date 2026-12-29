"""Resolve message identities, normalize media, then publish portable references.

The resource-index and structured-reply stages follow QCE's export pipeline;
WeChat ChatName2Id/MessageResourceInfo and DAT decryption remain WeChat-specific.
"""
import hashlib
import html
import os
import re
import sqlite3
import ssl
import stat
import tempfile
import threading
import time
import uuid
import urllib.request
import urllib.error
from collections import Counter
from itertools import chain
from contextlib import ExitStack, closing
from functools import cached_property, lru_cache, partial
from pathlib import Path
from urllib.parse import urlparse
from .avatars import AvatarStore,image_type
from wx4.message_schema import message_table, name_map, optional_rows
from .media_codec import ImageKeys,MediaCodec,media_type,encrypted_media_variants,is_flac_message
from wx4.reader import reference_text,_xml,normalize_local_type
from wx4.game_emojis import describe_game,from_hash
from .game_emojis import game_image
from wx4.forward import build_forward
from .export_options import RESOURCE_TYPES,export_preferences,is_system_message
from .streaming import json_line, write_payload

HASH=re.compile(r'(?i)(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])')
# Start once per run of filename characters; long packed fields can contain no extension.
FILE_CHARS = r'[\w\-.\u4e00-\u9fff ()]'
FILENAME = re.compile(rf'(?<!{FILE_CHARS}){FILE_CHARS}+\.(?:mp4|mov|mkv|webm|jpg|jpeg|png|gif|webp|pic|dat|pdf|docx?|xlsx?|pptx?|zip|txt|silk|mp3)', re.I)
FILE_INDEX = """
    CREATE TABLE files (name TEXT,stem TEXT,path TEXT,scoped INTEGER,modified REAL);
    CREATE INDEX by_name ON files(name);
    CREATE INDEX by_stem ON files(stem);
"""
INDEX_EXCLUSIONS = {'.db','.db-wal','.db-shm','.log','.ini'}

def media_url(url):
    try:
        p=urlparse(url);host=(p.hostname or '').lower()
        domains=('qpic.cn','qlogo.cn','weixin.qq.com','wxs.qq.com','wxapp.tc.qq.com','vweixinf.tc.qq.com','vweixin.tc.qq.com')
        return len(url)<=8192 and p.scheme in ('http','https') and not p.username and p.port in (None,80,443) and any(host==d or host.endswith('.'+d) for d in domains)
    except ValueError:return False


def stream_media(url, stream, limit, cancel, *, direct=False):
    """Limit streamed bodies and enforce the same URL policy on every redirect."""
    if not media_url(url):
        raise ValueError('Invalid media URL')

    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not media_url(newurl):
                raise ValueError('Invalid media redirect')
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    handlers = [Redirect()]
    if direct:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0','Accept':'*/*'})
    deadline = time.monotonic() + 25
    cancel()
    with opener.open(req, timeout=4) as response:
        length = 0
        while True:
            cancel()
            if time.monotonic() > deadline:
                raise TimeoutError()
            chunk = response.read(65536)
            if not chunk:
                break
            length += len(chunk)
            if length > limit:
                raise ValueError('Media size limit')
            stream.write(chunk)
    if not length:
        raise ValueError('Empty media response')


def quoted_identifier(value):return '"'+value.replace('"','""')+'"'


IMAGE_SUFFIXES = ('', '_h', '.h', '_hd', '.hd', '_c', '_t', '.t', '_thumb', '.thumb')
IMAGE_VARIANT = re.compile(r'(?:[_.](?:h|hd|t|thumb)|_c)$')


def digest_stem(stem):
    base = IMAGE_VARIANT.sub('', stem)
    return base if HASH.fullmatch(base) else ''


def image_area(path):
    """Only break ties between equally ranked files. Read headers, never inflate pixels here."""
    from PIL import Image
    try:
        with path.open('rb') as stream:
            if not image_type(stream.read(16)):
                return 0
            stream.seek(0)
            with Image.open(stream) as image:
                return image.width * image.height
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return 0


def thumbnail_candidate(path,hints,digest=None):
    stem=path.stem.lower()
    if path.suffix.lower()=='.thumb' or stem.endswith(('_t','.t','_thumb','.thumb')):return True
    base=digest or IMAGE_VARIANT.sub('',stem)
    return base in hints.get('thumbnail_hashes',[]) and base not in hints.get('main_hashes',[])


def best_images(paths, is_thumbnail):
    """Prefer full images. Inspect dimensions only to resolve equally ranked copies."""
    def rank(path):
        if is_thumbnail(path):return 4
        if path.suffix.lower()=='.tmp':return 3
        stem = path.stem.lower()
        if stem.endswith(('_h','.h','_hd','.hd')):return 0
        return 2 if stem.endswith('_c') else 1
    ranks = {path:rank(path) for path in paths}
    counts = Counter(ranks.values())
    return sorted(ranks, key=lambda path:(ranks[path], -image_area(path) if counts[ranks[path]]>1 else 0))


class AttachmentWriteError(RuntimeError):
    """An export destination error must never be mistaken for a missing input."""


class CachedAttachmentUnavailable(OSError):
    pass


def read_cached(read, *args):
    try:
        return read(*args)
    except OSError as error:
        raise CachedAttachmentUnavailable('本机附件已清理或暂时无法读取。') from error


def valid_document_size(msg, size):
    """A pending download must remain eligible for incremental repair."""
    declared = str(msg.get('extra', {}).get('filesize') or '').strip()
    expected = int(declared) if re.fullmatch('[0-9]{1,19}', declared) else 0
    return size > 0 and (not expected or size == expected)


def media_index_rows(bases, cancel, *, forward=False):
    seen = set()
    deadline = time.monotonic() + 12
    remaining = 200000
    for base, scoped in bases:
        if not base or not Path(base).is_dir():
            continue
        allowed = Path(base).resolve()
        if allowed in seen:
            continue
        seen.add(allowed)
        pending = [allowed]
        while pending:
            cancel()
            directory = pending.pop()
            children = []
            try:
                # DirEntry reuses the metadata returned by Windows directory enumeration.
                # Never traverse symlinks or junctions into unrelated directories.
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISLNK(info.st_mode):
                            continue
                        reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        if reparse and not Path(entry.path).resolve().is_relative_to(allowed):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if not reparse:
                                children.append(entry.path)
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        if forward:
                            if not remaining or time.monotonic() >= deadline:
                                return
                            remaining -= 1
                        name = entry.name.casefold()
                        stem, suffix = os.path.splitext(name)
                        if suffix in INDEX_EXCLUSIONS:
                            continue
                        # Other chats are only queried by a digest (and its image variants).
                        if forward and not digest_stem(stem):
                            continue
                        yield name, stem, entry.path, scoped, info.st_mtime
            except OSError:
                continue
            pending.extend(reversed(children))


class BatchMediaIndex:
    """Build each account-wide index once, then attach it read-only in each worker."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.locks = {name: threading.Lock() for name in ('common_media', 'forward_media')}
        self.ready = set()

    def attach(self, connection, bases, cancel, *, forward=False):
        name = 'forward_media' if forward else 'common_media'
        path = self.directory/(name+'.db')
        with self.locks[name]:
            cancel()
            if name not in self.ready:
                with closing(sqlite3.connect(path)) as index:
                    index.executescript('DROP TABLE IF EXISTS files;' + FILE_INDEX)
                    index.executemany('INSERT INTO files VALUES (?,?,?,?,?)', media_index_rows(bases, cancel, forward=forward))
                    index.commit()
                self.ready.add(name)
        connection.execute(f'ATTACH DATABASE ? AS {name}', (path.as_uri()+'?mode=ro',))
        return name+'.files'


def voice_transcript_text(node):
    if node is None:
        return ''
    return (node.get('transtext') or node.get('text') or node.findtext('transtext') or node.text or '').strip()


def _voice_transcript(message):
    """Only reuse an explicit transcript belonging to this voice record."""
    raw = message.get('_resource_source') or message.get('content') or ''
    if 'voicetrans' not in raw:
        return ''
    # Packed metadata can mix raw and escaped fragments. Decode only the escaped ones.
    fragments = (r'<voicetrans\b[^<]{0,16384}/>|<voicetrans\b.{0,16384}?</voicetrans>'
                 r'|&lt;voicetrans\b.{0,16384}?(?:/&gt;|&lt;/voicetrans&gt;)')
    for part in re.finditer(fragments, raw, re.S):
        node = _xml(part[0] if part[0].startswith('<') else html.unescape(part[0]))
        if text := voice_transcript_text(node):
            return text
    return ''


class ResourceStore:
    def __init__(self,data,session,destination,cancel=lambda:None,status=None,options=None,preview=False, *, remote_media=True, batch_media=None, report=True, media_folder='resources', write=write_payload, probe=False, transcribe=None):
        self.data=data;self.session=session;self.out=Path(destination);self.cancel=cancel
        self.preview=preview;self.retry=False;self.sticker_decoder=None
        self.preview_flac = False
        self.probe = probe
        self.preferences=export_preferences(options or {})
        self.voice_mode = None if preview else self.preferences.get('voice_transcription')
        self.transcribe=transcribe
        self.remote_media = remote_media
        self.skipped=set(self.preferences['skip_resource_types'])
        self.avatars=AvatarStore.for_archive(data)
        self._avatar = lru_cache(maxsize=2048)(partial(self.avatars.export, folder=self.out, download=remote_media))
        self._media_dirs = set()
        self._saved_images = {}
        self._write = write
        self.batch_media = batch_media
        self.media_folder = media_folder
        self.file_tables = ['main.files']
        self.dat_samples = None
        with ExitStack() as handles:
            self.tmp=tempfile.TemporaryDirectory(prefix='wce-resource-')
            handles.callback(self.tmp.cleanup)
            self.indexed=False;self.refs_indexed=False;self.messages_indexed=False;self.forward_indexed=False;self.forward_remaining=5000
            self.codec=MediaCodec(cancel);self.keys=ImageKeys(data,cancel,self.codec,status)
            if preview:self.keys.scan_remaining=0
            self.stats={'available':0,'missing':0,'encrypted':0,'unsupported':0,'corrupt':0,'skipped':0}
            self.failed_downloads=set()
            self.download_outcomes={};self.prefer_direct=False
            self.report=handles.enter_context(open(self.out/'resource-report.jsonl','w',encoding='utf-8')) if report and not probe else None
            self._handles = handles.pop_all()

    @cached_property
    def index(self):
        connection = sqlite3.connect((Path(self.tmp.name)/'index.db').as_uri(), uri=True)
        try:
            connection.executescript('BEGIN;' + FILE_INDEX + '''
                CREATE TABLE refs (server TEXT,local TEXT,kind INTEGER,ctime INTEGER,source TEXT,thumbs TEXT);
                CREATE INDEX ref_server ON refs(server); CREATE INDEX ref_local ON refs(local,kind,ctime);
                CREATE TABLE messages (server TEXT,shard INTEGER,local_id INTEGER);
                CREATE INDEX message_server ON messages(server);
                COMMIT;
            ''')
        except BaseException:
            connection.close()
            raise
        self._handles.callback(connection.close)
        return connection

    def close(self):
        self._handles.close()

    def _index(self):
        if self.indexed:return
        scoped = [(self.data.attach_dir(self.session), 1)]
        bases = []
        for name in ('video','file','emoji','emotion','emoticon','record','recorditem'):
            if not self.preview or (self.preview_flac and name == 'file') or name in ('emoji','emotion','emoticon'):
                bases.append((str(Path(self.data.msg_dir())/name),0))
        account=Path(self.data.account_dir())
        if not self.preview or self.retry:
            bases.extend((str(account/p),0) for p in ('cache','emotion','business/emoticon','FileStorage/CustomEmotion'))
        if self.batch_media:
            self.file_tables.append(self.batch_media.attach(self.index, bases, self.cancel))
            bases = []
        self.index.executemany('INSERT INTO files VALUES (?,?,?,?,?)', media_index_rows(scoped+bases, self.cancel))
        self.index.commit()
        self.indexed = True

    def local_photo(self, hints, message=None):
        photos = getattr(self.data, 'local_photos', None)
        if not photos:
            return None
        from .local_photos import matching_photo, photo_id
        identity = photo_id(self.data.root, self.session, message) if message and photos.selected else None
        found = matching_photo(photos, hints, identity)
        if found:
            digest, blob, quality = found
            item = self._copy('photo-' + digest, 'image', blob, '.' + image_type(blob)[0])
            item.update(quality=quality, source='local_photo')
            return item
        return None

    def _index_forward_media(self):
        if self.forward_indexed:return
        self._index()
        bases = [(Path(self.data.msg_dir())/'attach', -1)]
        # A forwarded image may retain the original conversation's file hash.
        # Only index names here; copying still requires an explicit item match.
        if self.batch_media:
            self.file_tables.append(self.batch_media.attach(self.index, bases, self.cancel, forward=True))
        else:
            self.index.executemany('INSERT INTO files VALUES (?,?,?,?,?)', media_index_rows(bases, self.cancel, forward=True))
            self.index.commit()
        self.dat_samples = None
        self.forward_indexed = True

    def _files(self):
        return ' UNION ALL '.join(f'SELECT * FROM {table}' for table in self.file_tables)

    def _dat_paths(self):
        if self.dat_samples is None:
            self.dat_samples = [Path(path) for path, in self.index.execute(
                f"SELECT path FROM ({self._files()}) WHERE name LIKE '%.dat' "
                "ORDER BY scoped DESC,modified DESC,name LIMIT 40")]
        yield from self.dat_samples

    def _index_refs(self):
        if self.refs_indexed:return
        self.refs_indexed=True
        self.has_refs=False
        for rel,con in self.data._conns.items():
            if not con or 'resource' not in rel.lower():continue
            tables=self.data.tables_of(con)
            chat_ids={self.session}
            # The resource database has its OWN ChatName2Id map. Message DB
            # Name2Id rowids are not interchangeable with resource chat IDs.
            try:
                mapping = name_map(con, tables, chat=True)
            except sqlite3.Error:
                mapping = None
            if mapping:
                for row in optional_rows(con, f'SELECT id FROM {mapping} WHERE username=?',(self.session,)):
                    chat_ids.update((row[0],str(row[0])))
            for table in tables:
                q=quoted_identifier
                cols={r[1].lower().replace('_',''):r[1] for r in optional_rows(con, 'PRAGMA table_info('+q(table)+')')}
                def column(*names):return next((cols[n] for n in names if n in cols),None)
                server=column('messagesvrid','msgsvrid','svrid','serverid')
                local=column('messagelocalid','msglocalid','localid','messageid','msgid')
                chat=column('chatid','chatnameid','username','session')
                timestamp=column('messagecreatetime','createtime','timestamp')
                kind=column('messagelocaltype','localtype','messagetype','msgtype')
                if not server and not(local and chat):continue
                hashes = {name for key,name in cols.items() if key.endswith(('md5','hash'))}
                sql = 'SELECT * FROM '+q(table)
                params = ()
                if chat:
                    # Bind both types to preserve untyped older shards and allow indexed lookups.
                    params = tuple(chat_ids)
                    sql += ' WHERE '+q(chat)+' IN ('+','.join('?' for _ in params)+')'
                for row in optional_rows(con, sql, params):
                    self.cancel()
                    if chat and str(row[chat]) not in chat_ids:continue
                    try:
                        msg_type = int(row[kind] or 0) & 0xffffffff if kind else 0
                        created = int(row[timestamp] or 0) if timestamp else 0
                    except (ValueError, TypeError, OverflowError):
                        continue
                    if not 0 <= created < 2**63:
                        continue
                    if created >= 10**12:  # millisecond timestamps in some resource tables
                        created //= 1000
                    self.has_refs=True
                    parts, thumbs = [], []
                    for name, value in zip(row.keys(),row):
                        if not isinstance(value,(bytes,str)):continue
                        text = value.hex() if isinstance(value,bytes) and len(value)==16 and name in hashes else reference_text(value)
                        parts.append(text)
                        if 'thumb' in name.lower():
                            thumbs.extend(HASH.findall(text.lower()))
                    self.index.execute('INSERT INTO refs VALUES (?,?,?,?,?,?)',
                        (str(row[server]) if server and row[server] and str(row[server])!='0' else None,
                         str(row[local]) if local and chat and row[local] else None, msg_type, created,
                         '\n'.join(parts), ' '.join(thumbs)))
        self.index.commit()

    def _source(self,msg):
        source=msg.get('_resource_source') or msg.get('content','')
        if msg.get('_forward_item'):return source
        self._index_refs()
        if not self.has_refs:return source
        rows=[]
        server=str(msg.get('server_id') or '')
        kind, stamp = int(msg.get('type') or 0), int(msg.get('create_time') or 0)
        if server and server!='0':
            rows=list(self.index.execute(
                'SELECT source,thumbs FROM refs WHERE server=? AND (ctime IN (?,0) OR ?=0) '
                'AND (kind IN (?,0) OR ?=0) ORDER BY ctime DESC LIMIT 8',(server,stamp,stamp,kind,kind)))
        if not rows and msg.get('local_id'):
            # Never join a reused local ID to another time or another known server ID.
            matches = list(self.index.execute(
                'SELECT ctime,server,source,thumbs FROM refs WHERE local=? AND kind IN (?,0) AND ctime IN (?,0)',
                (str(msg['local_id']),kind,stamp)))
            exact = [r for r in matches if stamp and r[0] == stamp]
            matches = exact or matches
            ids = {r[1] for r in matches if r[1]}
            if len(ids) <= 1 and (not ids or server in ('','0') or server in ids):
                rows = [r[2:] for r in matches if exact or len(matches)==1]
        thumbs = {h for _, hashes in rows for h in hashes.split()}
        if thumbs:
            hints = msg.get('_media') or {}
            thumbs.update(hints.get('thumbnail_hashes', ()))
            msg['_media'] = dict(hints, thumbnail_hashes=sorted(thumbs))
        return source+'\n'+'\n'.join(text for text,_ in rows)

    def _candidates(self,msg):
        record_paths = self._record_candidates(msg)
        kind = msg.get('kind')
        forwarded = msg.get('_forward_item')
        source = '' if forwarded else self._source(msg)
        hints = msg.get('_media') or {}
        filename = msg.get('extra',{}).get('filename') or ''
        values = list(hints.get('hashes') or ()) + HASH.findall(source)
        values.extend(hints.get('paths') or ())
        if filename:values.append(filename)
        values.extend(FILENAME.findall(source))
        # Only structured metadata can identify another chat's copy. Never
        # search a forwarded item's free text or use "0" as a global filename.
        if forwarded:
            keys = []
            for value in values:
                name = Path(str(value).replace(chr(92), '/')).name.casefold()
                digest = digest_stem(os.path.splitext(name)[0])
                if digest:keys.append(digest)
                elif name and not re.fullmatch(r'[0-9_]+', name):
                    # A missing positional file can also use a named copy if verified on read.
                    if not msg.get('_forward_cache') or (kind=='file' and msg.get('_forward_md5') and name==filename.casefold()):
                        keys.append(name)
            values = keys
        if not values:return record_paths
        indexed = self._indexed_candidates(msg, values)
        # Delay the account scan until the exact local copy fails validation.
        if record_paths and kind in ('file','video'):
            return chain(record_paths, indexed)
        found = list(dict.fromkeys(chain(record_paths, indexed)))
        if len(found)>1 and kind in ('image','emoji'):
            return best_images(found, lambda path:thumbnail_candidate(path,hints))
        if not found and kind in ('image','emoji') and any(HASH.search(str(v)) for v in values) and not self.forward_indexed and (not self.preview or self.retry):
            self._index_forward_media()
            return self._candidates(msg)
        return found

    def _indexed_candidates(self, msg, values):
        self._index()
        kind = msg.get('kind')
        hints = msg.get('_media') or {}
        forwarded = msg.get('_forward_item')
        expected = Path(msg.get('extra',{}).get('filename') or '').suffix.lower()
        for value in dict.fromkeys(values):
            name=Path(str(value).replace(chr(92),'/')).name.casefold()
            if kind in ('file','video') and HASH.match(name) and thumbnail_candidate(Path(name), hints):
                continue
            if HASH.fullmatch(name):
                if forwarded:self._index_forward_media()
                suffixes = IMAGE_SUFFIXES if kind in ('image', 'emoji') else ('', '_h')
                # One indexed query per digest, retaining suffix, scope and path priority.
                terms = ','.join(f'({i},?)' for i in range(len(suffixes)))
                lookups = ' UNION ALL '.join(
                    f'SELECT ord,path,scoped FROM terms CROSS JOIN {table} f ON f.name=t OR f.stem=t'
                    for table in self.file_tables)
                matches = self.index.execute(f'WITH terms(ord,t) AS (VALUES {terms}) {lookups} ORDER BY ord,scoped DESC,path',
                                             tuple(name+s for s in suffixes))
            else:
                # Only an explicit digest may search other conversations. A file's
                # complete name must win over a stem such as "report.pdf" in "report.pdf.bak".
                query = f'SELECT 0,path,scoped FROM ({self._files()}) WHERE scoped>=0 AND {{}}=? ORDER BY scoped DESC,path'
                matches = self.index.execute(query.format('name'),(name,)).fetchall()
                if not matches and not Path(name).suffix:
                    matches = self.index.execute(query.format('stem'),(name,)).fetchall()
                if forwarded:
                    # Legacy forwards without a record ID may still use msg/file.
                    # Never take a plain filename from another positional cache.
                    matches = [row for row in matches if not row[2] or 'rec' not in Path(row[1].casefold()).parts]
                # Forwarded documents with a checksum are disambiguated during the copy.
                if len(matches)>1 and not (forwarded and kind=='file' and msg.get('_forward_md5')):
                    scoped = [row for row in matches if row[2]]
                    if len(scoped)!=1:
                        msg['_media_ambiguous']=True
                        continue
                    # Preserve a single account-wide fallback, never choose between duplicates.
                    if len(matches)>2:matches=scoped
            for _,path,scope in matches:
                p=Path(path);ext=p.suffix.lower()
                if kind in ('image','emoji') and ext not in ('','.dat','.pic','.thumb','.jpg','.jpeg','.png','.gif','.webp','.bmp','.wxgf'):continue
                if kind=='video' and ext not in ('.mp4','.mov','.m4v','.avi','.mkv','.webm'):continue
                if kind=='file' and expected and ext!=expected:
                    if forwarded:
                        if p.name.casefold() != msg.get('_forward_md5'):continue
                    elif scope < 0 or ext in ('.jpg','.jpeg','.png','.gif','.webp','.bmp'):continue
                yield p

    def _record_candidates(self, msg):
        """Resolve positional filenames only inside this exact chat and record."""
        cache = msg.get('_forward_cache')
        if not msg.get('_forward_item') or not isinstance(cache, dict):return []
        patterns = {'directory':r'[a-fA-F0-9]{16}', 'month':r'[0-9]{4}-(?:0[1-9]|1[0-2])',
                    'index':r'[0-9]{1,5}(?:_[0-9]{1,5}){0,5}'}
        if any(not isinstance(cache.get(key),str) or not re.fullmatch(pattern,cache[key])
               for key,pattern in patterns.items()):return []
        attach = self.data.attach_dir(self.session)
        if not attach:return []
        try:
            scope = Path(attach).absolute()
            if scope.resolve() != scope or not scope.is_relative_to(Path(self.data.account_dir()).resolve()):return []
        except (OSError, RuntimeError):return []
        record = scope/cache['month']/'Rec'/cache['directory']
        if record.name != record.name.lower() and not record.is_dir():
            record = record.with_name(record.name.lower())
        index = cache['index'];kind = msg.get('kind')
        if kind in ('image','emoji'):
            choices = [record/'Img'/index, record/'Img'/(index+'_t')]
        elif kind == 'video':choices = [record/'V'/(index+ext) for ext in ('.mp4','.mov','.m4v','.avi','.mkv','.webm')]
        elif kind == 'file':
            name = msg.get('extra',{}).get('filename') or ''
            if not name or name in ('.','..') or any(c in name for c in ('/',chr(92),':')):return []
            choices = [record/'F'/index/name]
        else:return []
        result = []
        for path in choices:
            self.cancel()
            try:
                if path.is_file() and path.resolve() == path and path.is_relative_to(scope):result.append(path)
            except (OSError, RuntimeError):continue
        return result

    def _copy(self,source,category,blob=None,extension=None,status='available',role='main',identity_source=None,*,document=None):
        self.cancel()
        identity_source = str(identity_source or source)
        ext=extension or Path(source).suffix
        if not ext and document and Path(source).name.casefold() == document.get('_forward_md5'):
            declared = Path(document.get('extra', {}).get('filename') or '').suffix.lower()
            if declared not in INDEX_EXCLUSIONS and re.fullmatch(r'\.[a-z0-9]{1,10}', declared):ext=declared
        if self.media_folder == 'media':
            media_extension = ext.casefold()
            identity = hashlib.sha256('\0'.join((self.session, category, identity_source, media_extension)).encode()).hexdigest()[:32]
            if media_extension in ('.db', '.db-wal', '.db-shm'):
                media_extension = '.bin'
        else:
            identity = hashlib.sha256(identity_source.encode()).hexdigest()[:24]
            media_extension = ext
        dest=self.out/self.media_folder/category/(identity+media_extension)
        try:
            self._save_attachment(source, dest, blob, document)
        except CachedAttachmentUnavailable:
            raise
        except OSError as error:
            raise AttachmentWriteError('附件写入失败，请检查目标文件夹的剩余空间和写入权限后重试。') from error
        self.stats[status]+=1
        name=Path(source).stem+ext if extension else Path(source).name
        return {'kind':category,'path':dest.relative_to(self.out).as_posix(),'name':name,'status':status,'role':role}

    def preserve_attachment(self, source):
        # A retained file is already counted in the archive's resource summary.
        token = hashlib.sha256(str(source).encode()).hexdigest()[:24]
        relative = 'preserved/' + token + source.suffix
        self._save_attachment(source, self.out/relative, None)
        return relative

    def _stream_attachment(self, source, out, document):
        # Only fullmd5 describes the actual document bytes. Check it in the
        # existing copy pass, or without writing during an incremental preview.
        expected = document and document.get('_forward_md5')
        digest = hashlib.md5(usedforsecurity=False) if expected else None
        size = 0
        with read_cached(open, source, 'rb') as src:
            if out is None and not digest:
                if document and not valid_document_size(document, read_cached(os.fstat, src.fileno()).st_size):
                    raise CachedAttachmentUnavailable()
                if not read_cached(src.read, 1):raise CachedAttachmentUnavailable()
                return
            while True:
                self.cancel()
                chunk = read_cached(src.read, 1024*1024)
                if not chunk:break
                if out is not None:out.write(chunk)
                if digest:digest.update(chunk)
                size += len(chunk)
        if document and (not valid_document_size(document, size) or digest and digest.hexdigest() != expected):
            raise CachedAttachmentUnavailable()

    def _save_attachment(self, source, dest, blob, document=None):
        if self.probe:
            if blob is None:self._stream_attachment(source, None, document)
            return
        if dest.parent not in self._media_dirs:
            dest.parent.mkdir(parents=True,exist_ok=True)
            self._media_dirs.add(dest.parent)
        if blob is not None:
            self._write(dest, blob, media=True)
        elif not dest.exists():
            temporary = dest.with_name(dest.name + '.' + uuid.uuid4().hex + '.part')
            try:
                with temporary.open('wb') as out:
                    self._stream_attachment(source, out, document)
                os.replace(temporary, dest)
            finally:
                temporary.unlink(missing_ok=True)
        elif document:
            self._stream_attachment(dest, None, document)

    def _download(self,url,limit):
        identity=hashlib.sha256(url.encode()).hexdigest()
        if not media_url(url):
            if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'host_not_supported'}
            return None
        if url in self.failed_downloads:return None
        cache=self.keys.path.parent/'downloads';path=cache/(identity+'.media')
        try:
            cache.mkdir(parents=True,exist_ok=True)
            if path.is_file() and 0<path.stat().st_size<=limit:
                if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'cached'}
                return path
        except OSError:
            if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'cache_unavailable'}
            return None
        if self.preview or not self.remote_media:
            self.download_outcomes[identity]={'status':'not_cached'}
            return None
        # A broken inherited proxy blocked both emoji downloads on this machine.
        # Retry the SAME allowlisted resource directly; never alter system proxy
        # settings or disable TLS verification. Remember a working transport.
        transports=(True,False) if self.prefer_direct else (False,True)
        errors=[]
        for direct in transports:
            self.cancel();temp=path.with_name(path.name + '.' + uuid.uuid4().hex + '.part')
            try:
                with open(temp,'wb') as stream:
                    stream_media(url,stream,limit,self.cancel,direct=direct)
                os.replace(temp,path);self.prefer_direct=direct
                if len(self.download_outcomes)<2048:
                    self.download_outcomes[identity]={'status':'downloaded','transport':'direct' if direct else 'configured',
                        'recovered_after_retry':bool(errors)}
                return path
            except (OSError,ValueError,TimeoutError) as exc:
                temp.unlink(missing_ok=True)
                reason=getattr(exc,'reason',exc)
                category=('tls_error' if isinstance(reason,ssl.SSLCertVerificationError) else
                    'http_'+str(exc.code) if isinstance(exc,urllib.error.HTTPError) else
                    'timeout' if isinstance(reason,(TimeoutError,)) else 'connection_error')
                errors.append({'transport':'direct' if direct else 'configured','reason':category})
            finally:
                temp.unlink(missing_ok=True)
        if len(self.failed_downloads)<2048:self.failed_downloads.add(url)
        if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'download_failed','attempts':errors}
        return None

    def _emoticon_hints(self,msg):
        """Read same-account emoticon metadata when message URLs are absent/stale."""
        if msg.get('kind')!='emoji':return
        hints=msg['_media'];hashes=list(dict.fromkeys(hints.get('hashes') or []))[:12]
        if not hashes:return
        for rel,con in self.data._conns.items():
            if not con or not any(s in rel.lower() for s in ('emoticon','emoji')):continue
            for table in self.data.tables_of(con):
                q=quoted_identifier
                cols={r[1].lower().replace('_',''):r[1] for r in con.execute('PRAGMA table_info('+q(table)+')')}
                md5=cols.get('md5')
                if not md5 or not any(k in cols for k in ('cdnurl','encrypturl','externurl')):continue
                for value in hashes:
                    for row in con.execute('SELECT * FROM '+q(table)+' WHERE '+q(md5)+'=? LIMIT 4',(value,)):
                        for name in ('aeskey','encryptkey'):
                            if name in cols and isinstance(row[cols[name]],str) and row[cols[name]]:
                                key=row[cols[name]]
                                if key not in hints['keys']:hints['keys'].append(key)
                        for name in ('externmd5',):
                            digest=row[cols[name]] if name in cols else None
                            if isinstance(digest,str) and HASH.fullmatch(digest) and digest not in hints['hashes']:hints['hashes'].append(digest)
                        for name in ('cdnurl','encrypturl','externurl','thumburl','tpurl'):
                            url=row[cols[name]] if name in cols else None
                            if isinstance(url,str) and url.startswith(('http://','https://')) and not any(h['url']==url for h in hints['urls']):
                                hints['urls'].append({'url':url,'role':'thumbnail' if name=='thumburl' else 'main',
                                    'encrypted':name in ('encrypturl','externurl'),'field':'emoticon_db_'+name})

    def _network(self,msg,resources):
        kind=msg.get('kind');hints=msg.get('_media') or {}
        have_main=any(r['status']=='available' and r.get('role')=='main' for r in resources)
        seen=set();diagnostics=[]
        for hint in hints.get('urls') or []:
            role=hint.get('role','main')
            if role in ('thumbnail','source_icon') and 'image' in self.skipped:
                self._skip(msg,'卡片图片');continue
            identity=(hint['url'],role,bool(hint.get('encrypted')))
            if identity in seen:continue
            seen.add(identity)
            if have_main and (role=='main' or kind in ('image','emoji')):continue
            if kind in ('image','emoji') and (role=='source_icon' or role=='thumbnail' and any(r['kind']=='image' and r['status']=='available' and r.get('role')=='thumbnail' for r in resources)):
                continue
            if kind not in ('image','emoji','video','file','link','miniprogram','appmsg','location') or (kind in ('link','miniprogram','appmsg','location') and role not in ('thumbnail','source_icon')):continue
            if kind=='emoji':self.keys.progress('正在获取表情原文件…')
            source=self._download(hint['url'],128*1024*1024 if kind=='video' and role=='main' else 24*1024*1024)
            result=self.download_outcomes.get(hashlib.sha256(hint['url'].encode()).hexdigest(),{})
            entry={'field':hint.get('field','media'),'host':urlparse(hint['url']).hostname,**result}
            diagnostics.append(entry)
            if not source:continue
            try:raw=source.read_bytes()
            except OSError:
                entry['content']='cache_read_failed';continue
            variants=chain((raw,),encrypted_media_variants(raw,hints.get('keys') or [],self.cancel))
            accepted=False
            for blob in variants:
                if role in ('thumbnail','source_icon') or kind in ('image','emoji'):
                    image=self.codec.image(blob)
                    if image:
                        ext=image_type(image)[0]
                        resources.append(self._copy(source,'image',image,'.'+ext,role=role));accepted=True;break
                elif kind=='video' and media_type(blob) and media_type(blob)[1].startswith('video/'):
                    temp=Path(self.tmp.name)/'cdn-video.mp4';temp.write_bytes(blob)
                    video=self.codec.video(temp,Path(self.tmp.name)/'cdn-playback.mp4')
                    if video:resources.append(self._copy(video,'video',extension='.mp4',identity_source=source));accepted=True;break
                elif kind=='file' and not hint.get('encrypted'):
                    if msg.get('_forward_item'):
                        expected = msg.get('_forward_md5')
                        if not valid_document_size(msg, len(blob)) or (
                                expected and hashlib.md5(blob, usedforsecurity=False).hexdigest() != expected):
                            continue
                    filename=Path(msg.get('extra',{}).get('filename') or 'attachment.bin').name
                    extension=Path(filename).suffix
                    if not re.fullmatch(r'\.[a-zA-Z0-9]{1,10}',extension):extension='.bin'
                    resource=self._copy(source,'file',blob,extension)
                    if extension.lower() == '.flac' and blob.startswith(b'fLaC'):
                        resource['playback'] = 'audio'
                    resource['name']=filename;resource['size']=len(blob);resources.append(resource);accepted=True;break
            entry['content']='accepted' if accepted else 'not_decoded'
            have_main=any(r['status']=='available' and r.get('role')=='main' for r in resources)
        return diagnostics

    def _lookup_reference(self,server):
        if not server or str(server)=='0':return None
        name = self.data.msg_table_for(self.session)
        if not self.messages_indexed:
            self.messages_indexed = True
            for shard, con in enumerate(self.data.msg_dbs):
                table = message_table(self.data.tables_of(con), name)
                if not table:
                    continue
                for local_id, server_id in con.execute(f'SELECT local_id,server_id FROM {self.data.message_rows(con, table)}'):
                    self.cancel()
                    if server_id:
                        self.index.execute('INSERT INTO messages VALUES (?,?,?)', (str(server_id), shard, local_id))
            self.index.commit()
        found = self.index.execute('SELECT shard,local_id FROM messages WHERE server=? LIMIT 1', (str(server),)).fetchone()
        if not found:
            return None
        shard, local_id = found
        con = self.data.msg_dbs[shard]
        table = message_table(self.data.tables_of(con), name)
        row = con.execute(f'SELECT * FROM {self.data.message_rows(con, table)} WHERE local_id=? AND CAST(server_id AS TEXT)=? LIMIT 1',
                          (local_id, str(server))).fetchone()
        return self.data._build_msg(row,self.data._name2id(con),self.session,shard) if row else None

    def _quote(self,msg,depth):
        quote=msg.get('_quote')
        if not quote:return None
        reference=self._lookup_reference(quote.get('server_id'))
        if reference is None:
            try:timestamp=int(quote.get('create_time') or msg['create_time'])
            except (TypeError,ValueError):timestamp=msg['create_time']
            if timestamp<=0 or timestamp>253402300799:timestamp=msg['create_time']
            r={'local_id':0,'server_id':quote.get('server_id') or '','local_type':quote.get('type') or 1,
                'real_sender_id':1,'create_time':timestamp,
                'message_content':quote.get('content') or quote.get('text',''),'compress_content':None,'packed_info_data':None}
            reference=self.data._build_msg(r,{1:quote.get('sender_wxid','')},self.session,0)
            reference['sender']=quote.get('sender') or reference['sender']
        if not self.preferences['include_system_messages'] and is_system_message(reference):return None
        reference=self.enrich(reference,depth=depth+1)
        return {k:reference.get(k) for k in ('server_id','sender','sender_wxid','time_str','text','kind','extra','avatar','resources','resource_status','resource_notice','forward')}

    def forward_record(self, msg):
        # Keep child positions identical for first export and subsequent repairs.
        record = dict(msg.get('forward') or build_forward(self.data, msg))
        if not self.preferences['include_system_messages']:
            record['messages'] = [m for m in record['messages'] if not is_system_message(m)]
        return record

    def _forward_avatar(self,msg):
        url=msg.get('avatar_url') or ''
        if not url:return ''
        source=self._download(url,2*1024*1024)
        if not source:return ''
        try:image=self.codec.image(source.read_bytes())
        except (OSError,ValueError):return ''
        if not image:return ''
        path=self.out/'avatars'/(hashlib.sha256(url.encode()).hexdigest()[:24]+'.'+image_type(image)[0])
        path.parent.mkdir(exist_ok=True)
        if not path.exists():path.write_bytes(image)
        return path.relative_to(self.out).as_posix()

    def _skip(self,msg,label):
        if msg.get('resource_status')!='skipped':self.stats['skipped']+=1
        msg['resource_status']='skipped'
        msg['resource_notice']='已按导出设置跳过'+label+'，保留消息与已有元数据。'

    def transcribe_voice(self, blob, wav):
        if self.transcribe is None:
            raise ValueError('请先安装并启用语音转文字插件。')
        self.keys.progress('正在本地转写语音…')
        text = self.transcribe(blob, wav).strip()
        self.cancel()
        return (text, 'local') if text else ('未识别到清晰语音', 'unrecognized')

    def _voice(self, msg, resources, diagnostics, repair):
        """Return True for a completed text-only record, which needs no attachment."""
        text_only = self.voice_mode == 'text'
        native = _voice_transcript(msg) if self.voice_mode else ''
        if native:
            msg['text'] = native
            msg['extra']['voice_transcript_source'] = 'wechat'
            if text_only:
                return True
        voice_id = msg.get('server_id')
        if not voice_id or voice_id == '0':
            voice_id = f"{msg.get('shard')}_{msg.get('local_id')}"
        identity = 'voice_' + str(voice_id) + '.silk'
        first = None
        for checked, blob in enumerate(self.data.voice_blobs(self.session, msg.get('server_id')), 1):
            self.cancel()
            if checked == 1:
                first = blob
            diagnostics['candidates_checked'] = checked
            wav = self.codec.audio(blob, Path(self.tmp.name)/'playback.wav')
            if not wav:
                continue
            if repair:
                msg['_media_stamp'] = hashlib.sha256(blob).digest()
            if self.voice_mode and not native and not self.probe:
                msg['text'], msg['extra']['voice_transcript_source'] = self.transcribe_voice(blob, wav)
            if not text_only:
                resources.append(self._copy(wav,'audio',extension='.wav',identity_source=identity))
            return text_only
        if first and not repair:
            diagnostics['reason'] = self.codec.audio_reason
            if not text_only:
                resources.append(self._copy(identity,'original',first,'.silk',status='unsupported'))
        return False

    def enrich(self,msg,depth=0,*,repair=False):
        self.cancel()
        if depth==0:self.forward_remaining=5000
        msg=dict(msg);msg['extra']=dict(msg.get('extra') or {})
        msg['avatar']=self._avatar(msg.get('sender_wxid','')) if not repair and self.preferences['include_avatars'] else ''
        if not repair and self.preferences['include_avatars'] and not msg['avatar'] and msg.get('_forward_item'):msg['avatar']=self._forward_avatar(msg)
        kind=msg.get('kind')
        if kind=='text' and not msg.get('_media'):
            msg['resources']=[]
            return msg
        resources=[];fallback=None;image_diagnostics={};fallback_diagnostics={}
        category={'image':'image','emoji':'image','video':'video','voice':'audio','file':'file'}.get(kind)
        skip=category in self.skipped
        skip_all=self.skipped==set(RESOURCE_TYPES)
        if repair and (skip or not category):return None
        if skip:self._skip(msg,{'image':'图片/动画表情','video':'视频','audio':'语音','file':'文件内容'}[category])
        if kind=='emoji' and not repair:
            game=msg['extra'].get('game_emoji') or describe_game(_xml(msg.get('content') or msg.get('_resource_source','')))
            if not game:
                game=next((found for digest in (msg.get('_media') or {}).get('hashes',[]) if (found:=from_hash(digest))),None)
            if game:
                msg['extra']['game_emoji']=game;msg['text']='['+game['label']+']'
                image=game_image(game) if not skip else None
                if image:resources.append(self._copy('wechat-game:'+game['md5'],'image',image,'.png'))
        if kind=='emoji' and not repair and not skip and not resources:
            original=msg.get('_media') or {}
            msg['_media']={name:list(original.get(name) or []) for name in ('keys','hashes','urls','paths','thumbnail_hashes','main_hashes')}
            self._emoticon_hints(msg)
            from .sticker_cache import StickerCache
            if self.sticker_decoder is None:
                self.sticker_decoder=StickerCache(self.data,self.codec,self.cancel,self.keys.progress)
                if self.preview:
                    self.sticker_decoder.scan_timeout=8 if self.retry else 0
            for digest in msg['_media']['hashes'][:12]:
                if not HASH.fullmatch(digest):continue
                member={'md5':digest,'metadata':{'aes_key':next(iter(msg['_media']['keys']),'')}}
                image,quality=self.sticker_decoder.resolve(member,self,download=False)
                if image:
                    resources.append(self._copy('emoticon:'+digest,'image',image,'.'+image_type(image)[0],
                                                role='thumbnail' if quality=='thumbnail' else 'main'))
                    break
        audio_diagnostics={}
        if kind=='voice' and not skip:
            if self._voice(msg, resources, audio_diagnostics, repair):
                msg['resources'] = []
                return msg
        oversized_preview = False
        unavailable = too_large = False
        if kind in ('image','emoji','video','file') and not skip and not any(r['role']=='main' for r in resources):
            candidates=self._candidates(msg)
            for source in candidates:
                self.cancel()
                try:
                    if repair or kind!='video' or msg.get('_forward_item'):
                        info=read_cached(source.stat)
                        if not info.st_size and (repair or msg.get('_forward_item')):continue
                        if repair:
                            msg['_media_stamp']=(info.st_size,info.st_mtime_ns,info.st_ino,info.st_ctime_ns)
                    if kind in ('image','emoji'):
                        if info.st_size>128*1024*1024:
                            too_large = True
                            continue
                        thumb=thumbnail_candidate(source,msg.get('_media') or {})
                        if repair and thumb:continue
                        # Repeated images share an output, but each message needs its own
                        # mutable paths and resource counts. Never cache failures or file bytes.
                        stamp=(source,info.st_size,info.st_mtime_ns,info.st_ino,thumb,repair)
                        saved=self._saved_images.get(stamp)
                        if saved:
                            items,image_diagnostics,digest=saved
                            if repair:msg['_media_stamp']=digest
                            resources.extend(map(dict,items))
                            self.stats['available']+=len(items)
                            break
                        raw=read_cached(source.read_bytes)
                        if repair:
                            # Only already readable, local originals. Never re-run discovery or a remote fetch.
                            if not image_type(raw):continue
                            decoded = None
                            image = self.codec.image(raw)
                            if not image:continue
                        else:
                            decoded=self.keys.decode(raw,source,self._dat_paths(),(msg.get('_media') or {}).get('keys') or [])
                            image=self.keys.rendered or (self.codec.image(decoded) if decoded else None)
                        if image:
                            first=len(resources)
                            resource=self._copy(source,'image',image,'.'+image_type(image)[0],role='thumbnail' if thumb else 'main')
                            resource['quality']='thumbnail' if thumb else 'cached' if source.stem.lower().endswith('_c') else 'original'
                            if self.preview and resource['quality']!='original':self.preview_dir=source.parent
                            if repair:msg['_media_stamp']=hashlib.sha256(image).digest()
                            resources.append(resource)
                            if decoded and decoded.startswith(b'wxgf'):
                                original=self._copy(source,'original',decoded,'.wxgf',role='original')
                                original['name']='已解密的微信原图.wxgf';resources.append(original)
                            image_diagnostics={} if repair else dict(self.keys.diagnostics)
                            if not self.preview:
                                if len(self._saved_images)>=512:self._saved_images.clear()
                                self._saved_images[stamp]=([dict(item) for item in resources[first:]],
                                                           image_diagnostics,msg.get('_media_stamp'))
                            break
                        status='encrypted' if self.keys.reason in ('aes_key_unavailable','xor_unresolved','encrypted_media_unresolved') else 'unsupported' if decoded and decoded.startswith(b'wxgf') else 'corrupt'
                        if fallback is None:
                            fallback=(source,status);fallback_diagnostics={**self.keys.diagnostics,'reason':self.keys.reason}
                            image_diagnostics=fallback_diagnostics
                    elif kind=='video':
                        converted=self.codec.video(source,Path(self.tmp.name)/'playback.mp4')
                        if converted:
                            resources.append(self._copy(converted,'video',extension='.mp4',identity_source=source));break
                        if fallback is None:fallback=(source,'unsupported')
                    else:
                        size = info.st_size
                        document = msg if msg.get('_forward_item') else None
                        if document and not valid_document_size(document, size):continue
                        if self.preview_flac and size > 8 * 1024**2:
                            oversized_preview = True
                            continue
                        flac = False
                        if is_flac_message(msg) or source.suffix.lower() == '.flac':
                            with read_cached(source.open, 'rb') as stream:
                                flac = read_cached(stream.read, 4) == b'fLaC'
                        if self.preview_flac and not flac:
                            continue
                        resource=self._copy(source,'file',extension='.flac' if flac else None, document=document)
                        resource['size']=size
                        resource['name']=msg.get('extra',{}).get('filename') or resource['name']
                        if flac:
                            resource['playback'] = 'audio'
                        resources.append(resource);break
                except CachedAttachmentUnavailable:
                    unavailable = True
                except ValueError:
                    if fallback is None:fallback=(source,'corrupt')
        if not skip and skip_all and any(h.get('role') in ('thumbnail','source_icon') for h in (msg.get('_media') or {}).get('urls',[])):
            self._skip(msg,'卡片图片')
        network_diagnostics=[] if repair or skip or skip_all else self._network(msg,resources)
        main=any(r['status']=='available' and r['role']=='main' for r in resources)
        if kind == 'image' and not main and not skip and not self.preview and getattr(self.data, 'local_photos', None):
            photo = self.local_photo(msg.get('_media') or {}, msg if not depth and not msg.get('_forward_item') else None)
            if photo:
                resources.insert(0, photo)
                main = True
                image_diagnostics = {'source': 'local_photo'}
                msg.pop('_media_stamp',None)
                if photo['quality'] == 'user_selected':
                    msg['resource_notice'] = '此图由用户手动选择。'
        if repair and not main:return None
        if kind in ('image','emoji','video','voice','file') and not main and not skip:
            status='missing'
            if fallback:
                source, fallback_status = fallback
                try:
                    resources.append(self._copy(source,'original',status=fallback_status))
                except CachedAttachmentUnavailable:
                    unavailable = True
                else:
                    status = fallback_status
                    if kind in ('image','emoji'):image_diagnostics=fallback_diagnostics
            elif kind=='voice' and resources:
                status='unsupported'
            if status=='missing':
                self.stats['missing']+=1
                if too_large:msg['_media_failure']='file_too_large'
                elif unavailable:msg['_media_failure']='local_file_unreadable'
                elif msg.get('_media_ambiguous'):msg['_media_failure']='ambiguous_filename'
                else:msg['_media_failure']='local_file_missing'
            notices={'missing':'本机附件或有效 CDN 资源尚不可用，请在微信下载原文件后重新导出。',
                'encrypted':'未取得通过完整校验的图片解密材料，已保留加密原文件。请保持微信登录，在微信打开原图后重新导出。',
                'unsupported':'原文件已保存，但浏览器格式转换未成功。',
                'corrupt':'文件内容未能通过格式校验，已保留原文件。'}
            msg['resource_status']=status;msg['resource_notice']=notices[status]
            if status=='missing' and not self.remote_media:
                msg['resource_notice']='本机未找到可用附件，已保留消息。'
            if unavailable and status=='missing':
                msg['resource_notice']='导出时本机附件已清理或暂时无法读取，已保留消息。'
            if too_large and status=='missing':
                msg['resource_notice']='图片超过 128 MB，已跳过该文件，保留消息。'
            elif msg.get('_media_failure')=='ambiguous_filename':
                msg['resource_notice']='找到多个同名附件，无法确认对应文件，已保留消息。'
            if oversized_preview and status=='missing':
                msg['resource_notice']='这段音频较大，请导出 HTML 后在对话里播放。'
            if kind=='voice' and status=='missing':
                msg['resource_notice']='当前快照没有这条语音的数据。请在电脑微信完整播放语音，再点击预览右下角“刷新”重新连接并整理。'
                if audio_diagnostics.get('reason'):
                    msg['_media_failure']=audio_diagnostics['reason']
                    msg['resource_notice']='语音数据无法解码，未能转写。'
            if kind=='voice' and status=='unsupported':
                reason=audio_diagnostics.get('reason')
                msg['resource_notice']={
                    'invalid_audio_size':'语音数据为空或超过转换大小限制，已保留原始文件。',
                    'invalid_silk_packets':'SILK 语音数据不完整或封装暂不支持，已保留原始文件。请在微信完整播放该条语音，刷新聊天快照后重新导出。',
                    'silk_decoder_unavailable':'SILK 语音解码组件未能加载，已保留原始文件。',
                    'silk_decode_failed':'SILK 语音解码未成功，已保留原始文件。',
                }.get(reason,'语音数据未能转换为可播放格式，已保留原始文件。')
            if status=='encrypted':
                reason=image_diagnostics.get('reason')
                if reason=='aes_key_unavailable':msg['resource_notice']='原图仍加密，已保留原文件。可在任务页匹配另存的本地原图后重新导出。'
                elif reason=='xor_unresolved':msg['resource_notice']='AES 图片头已通过校验，但 XOR 尾段未能恢复为完整图像，已保留加密原文件。请在微信打开原图后重新导出。'
                elif reason=='encrypted_media_unresolved':msg['resource_notice']='表情缓存尚未还原为可用图像，CDN 备用资源也未取得。已保留缓存原文件；下载失败原因见资源明细。'
            if any(r['role']=='thumbnail' for r in resources):
                msg['resource_notice']=('已显示本机缩略图，原图尚未缓存或未能取得。' if status=='missing'
                    else '已提供缩略图；'+msg['resource_notice'])
        msg['resources']=resources
        if kind=='quote':
            if depth<6:msg['quote']=self._quote(msg,depth)
            if not self.preferences['include_system_messages']:
                fallback=msg['extra'].get('reply') or {}
                if (msg.get('_quote') and depth<6 and msg['quote'] is None
                        or is_system_message({'type':normalize_local_type(fallback.get('type'))})):
                    msg['extra'].pop('reply',None)
        if kind=='chatrecord' and depth<6:
            record=self.forward_record(msg)
            children=record['messages']
            available=max(0,self.forward_remaining)
            if len(children)>available:
                children=children[:available];record.update(truncated=True,notice='转发与引用的展开消息数达到处理上限，已保留可读取内容。')
            self.forward_remaining-=len(children)
            record['messages']=[]
            for child in children:
                self.cancel();record['messages'].append(self.enrich(child,depth+1))
            record['count']=len(record['messages'])
            msg['forward']=record
        if self.report is not None and (resources or msg.get('resource_status') or network_diagnostics):
            thumb = not main and any(r.get('role')=='thumbnail' and r['status']=='available' for r in resources)
            self.report.write(json_line({'message_id':str(msg.get('server_id') or ''),'kind':kind,
                'shard':msg.get('shard'),'local_id':msg.get('local_id'),'create_time':msg.get('create_time'),
                'status':msg.get('resource_status','available'),'notice':msg.get('resource_notice',''),
                'reason':msg.get('_media_failure') or image_diagnostics.get('reason') or audio_diagnostics.get('reason',''),
                'thumbnail_only':thumb,'repaired':repair,
                'resources':resources,'image_diagnostics':image_diagnostics,'audio_diagnostics':audio_diagnostics,
                'network_diagnostics':network_diagnostics}))
        return msg
