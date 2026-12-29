"""Resolve one verified message's local media, with bounded browser responses."""
import base64
import hashlib
import io
import json
import os
import time
from pathlib import Path
from PIL import Image, ImageOps

from wx4.message_schema import message_table
from .resources import ResourceStore
from .paths import atomic_write_bytes
from .local_photos import matching_photo, message_key, photo_id
from .avatars import image_type
from .media_codec import is_flac_message, raster_payload, valid_image


def cached_media_file(folder, name):
    """Only follow relative manifest paths that resolve inside this cache."""
    if not isinstance(name, str) or not name:
        return None
    try:
        relative = Path(name)
        if relative.anchor or '..' in relative.parts:
            return None
        path = (folder / relative).resolve()
        if path.is_relative_to(folder.resolve()) and path.is_file():
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _cached(cache):
    try:
        result = json.loads(cache.read_text(encoding='utf-8'))
        if not isinstance(result, dict) or result.get('kind') not in ('image','audio'):
            return None
        path = cached_media_file(cache.parent, result.get('path'))
        if path:
            info = path.stat()
            if info.st_size and result.get('stamp') == [info.st_size, info.st_mtime_ns]:
                return result
            # Older entries have no file stamp. Preserve a usable copy even when
            # the client has already evicted its source.
            if info.st_size and 'stamp' not in result:
                if result['kind']=='image':
                    if info.st_size <= 32 * 1024**2 and valid_image(path.read_bytes()):
                        return result
                else:
                    with path.open('rb') as stream:
                        if stream.read(4) in (b'RIFF',b'fLaC'):
                            return result
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _quality(item):
    if item.get('role') != 'main':
        return 0
    return 1 if item.get('quality') == 'cached' else 2


def _unchanged_preview(result, data, session):
    # Directory changes catch a newly downloaded sibling without rebuilding a file
    # index on every click. Periodically recheck other locations as well.
    try:
        relative, stamp, checked = result['watch']
        attach = Path(data.attach_dir(session)).resolve()
        directory = (attach/relative).resolve()
        return (0 <= time.time()-checked < 60 and directory.is_relative_to(attach)
                and directory.stat().st_mtime_ns == stamp)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError):
        return False


def _write_preview(path, data, *, media=False):
    atomic_write_bytes(path, data)


_IMAGE_ERRORS = (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError)
_PREVIEW_LIMIT = 8 * 1024 * 1024


def _thumbnail(image, side, quality, *, keep_alpha=False):
    # Convert palette / colour-key transparency before resampling its edges.
    if image.has_transparency_data and image.mode != 'RGBA':
        image = image.convert('RGBA')
    image.thumbnail((side, side))
    ImageOps.exif_transpose(image, in_place=True)
    output = io.BytesIO()
    if keep_alpha:
        image.save(output, 'PNG')
        if output.tell() > _PREVIEW_LIMIT:
            # One smaller preview keeps transparency even for noisy RGBA photos.
            image.thumbnail((1200, 1200))
            output = io.BytesIO()
            image.save(output, 'PNG')
    else:
        if image.mode == 'RGBA':
            background = Image.new('RGB', image.size, 'white')
            background.paste(image, mask=image.getchannel('A'))
            image = background
        elif image.mode != 'RGB':
            image = image.convert('RGB')
        image.save(output, 'JPEG', quality=quality)
    return output.getvalue()


def jpeg_thumbnail(folder, name, side, quality):
    path = cached_media_file(folder, name)
    if not path:
        return None
    try:
        with Image.open(path) as image:
            return _thumbnail(image, side, quality)
    except _IMAGE_ERRORS:
        return None


def cached_thumbnail(path, side):
    try:
        with path.open('rb') as stream:
            blob = stream.read(128 * 1024 + 1)
        if len(blob) > 128 * 1024 or not blob.endswith(b'\xff\xd9'):
            return None
        with Image.open(io.BytesIO(blob), formats=('JPEG',)) as image:
            if max(image.size) > side:
                return None
            image.load()
        return blob
    except _IMAGE_ERRORS:
        return None


def image_response(blob, max_dimension=1200):
    kind = image_type(blob)
    invalid = {'notice': '该图片暂时无法预览。'}
    if not kind:
        return invalid
    if kind[0] in ('jpg', 'png'):
        blob = raster_payload(blob)
        if not blob:
            return invalid
    mime, notice = kind[1], ''
    try:
        if kind[0] == 'png':
            # load() alone can accept damaged PNG chunks.
            with Image.open(io.BytesIO(blob)) as png:
                png.verify()
        with Image.open(io.BytesIO(blob)) as image:
            animated = getattr(image, 'is_animated', False)
            if (not animated and max(image.size) > max_dimension) or len(blob) > _PREVIEW_LIMIT:
                alpha = kind[0] == 'png' and image.has_transparency_data
                blob = _thumbnail(image, max_dimension, 85, keep_alpha=alpha)
                mime = 'image/png' if alpha else 'image/jpeg'
                if animated:
                    notice = '动画较大，预览显示首帧。'
            elif kind[0] in ('jpg', 'png'):
                image.load()
    except _IMAGE_ERRORS:
        return invalid
    if len(blob) > _PREVIEW_LIMIT:
        return {'notice': '该资源较大，请导出后查看。'}
    return {'url': 'data:' + mime + ';base64,' + base64.b64encode(blob).decode('ascii'),
            'kind': 'image', 'notice': notice}


def message_at(archive, payload):
    session = payload.get('session')
    if not archive.has_session(session):
        raise ValueError('会话不存在。')
    shard, local_id = payload.get('shard'), payload.get('local_id')
    if not isinstance(shard, int) or not 0 <= shard < len(archive.data.msg_dbs) or not isinstance(local_id, int):
        raise ValueError('消息定位信息无效。')
    connection = archive.data.msg_dbs[shard]
    table = message_table(archive.data.tables_of(connection), archive.data.msg_table_for(session))
    if not table:
        raise ValueError('消息不存在。')
    row = connection.execute(f'SELECT * FROM {archive.data.message_rows(connection, table)} WHERE local_id=? LIMIT 1', (local_id,)).fetchone()
    if row is None or str(row['server_id'] or '') != str(payload.get('server_id') or ''):
        raise ValueError('消息已变化，请刷新预览。')
    return archive.data._build_msg(row, archive.data._name2id(connection), session, shard)


def photo_fallback(data, session, message):
    # Supplementary photos are read on demand. Never put them in the persistent preview cache.
    identity = photo_id(data.root, session, message)
    photos = getattr(data, 'local_photos', None)
    linked = bool(photos and identity in photos.selected)
    result = {'photo_id': identity, 'linked': linked}
    found = photos and matching_photo(photos, message.get('_media') or {}, identity)
    if found:
        _, blob, quality = found
        preview = image_response(blob)
        if 'url' not in preview:
            return {**result, **preview}
        if quality == 'original':
            return {**preview, 'notice': '已匹配另存的本地原图。'}
        result.update(preview, notice='手动选择的图片，仅本次连接有效。')
    elif linked:
        result['notice'] = '手动选择的图片已移动或更改，请重新选择。'
    return result


def preview(archive, library, payload, destination, cancel):
    session = payload.get('session')
    message = message_at(archive, payload)
    flac = is_flac_message(message)
    if message['kind'] not in ('image', 'emoji', 'voice') and not flac:
        raise ValueError('此类消息没有可预览媒体。')
    cache_key = message_key(library['root'], session, message)
    if message['kind'] == 'image' and library.get('media_revision'):
        cache_key.append(library['media_revision'])
    game=message.get('extra',{}).get('game_emoji')
    if game:cache_key.extend(('game-result-v1',game['type'],game['value']))
    identity = hashlib.sha256(json.dumps(cache_key).encode()).hexdigest()
    folder = Path(destination)/identity
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder/'preview.json'
    retry = payload.get('retry') is True
    cached = _cached(cache)
    result = None if retry else cached
    if result and _quality(result) < 2 and not _unchanged_preview(result, archive.data, session):
        result = None
    if not result:
        store = ResourceStore(archive.data, session, folder, cancel, options={'includeAvatars': False},
                              preview=True, report=False, write=_write_preview)
        try:
            store.preview_flac = flac
            if retry and message['kind'] in ('image', 'emoji'):
                store.retry = True
                store.keys.scan_remaining = 8
            enriched = store.enrich(message)
        finally:
            store.close()
        candidates = []
        for item in enriched.get('resources', []):
            if item['status'] != 'available':
                continue
            if item['kind'] in ('image', 'audio'):
                candidates.append(item)
            elif flac and item.get('playback') == 'audio':
                candidates.append({**item, 'kind': 'audio', 'mime': 'audio/flac'})
        if cached:
            candidates.append(cached)
        result = max(candidates, key=_quality, default=None)
        if not result:
            notice = enriched.get('resource_notice') or '本机尚无可预览资源，请在微信打开后刷新，或导出查看。'
            if enriched.get('resource_status') == 'encrypted' and message['kind'] == 'image':
                notice = '图片已缓存，暂时无法读取。可为这条消息选择本地图片。'
            if message['kind'] == 'image':
                return {'notice': notice, **photo_fallback(archive.data, session, message)}
            return {'notice': notice}
        if result is not cached:
            try:
                info = (folder/result['path']).stat()
            except OSError:
                return {'notice': '预览缓存不可用，请重试。'}
            result['stamp'] = [info.st_size, info.st_mtime_ns]
            if hasattr(store, 'preview_dir'):
                try:
                    attach = Path(archive.data.attach_dir(session)).resolve()
                    directory = store.preview_dir.resolve()
                    result['watch'] = [str(directory.relative_to(attach)), directory.stat().st_mtime_ns, time.time()]
                except (OSError, ValueError, TypeError):
                    pass
            try:
                atomic_write_bytes(cache, json.dumps(result).encode())
            except OSError:
                pass  # The image can still be shown without a reusable cache entry.
    cancel()
    path = cached_media_file(folder, result['path'])
    if not path:
        return {'notice': '预览缓存不可用，请重试。'}
    limit = _PREVIEW_LIMIT if result['kind'] == 'audio' else 32 * 1024**2
    try:
        with path.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > limit:
                return {'notice': '该资源较大，请导出后查看。'}
            blob = stream.read(size + 1)
    except OSError:
        return {'notice': '预览缓存不可用，请重试。'}
    if not blob or len(blob) != size:
        return {'notice': '预览缓存已变化，请重试。'}
    if result['kind'] == 'image':
        if message['kind'] == 'image' and result.get('role') == 'thumbnail':
            extra = photo_fallback(archive.data, session, message)
            if 'url' in extra:
                return extra
            response = image_response(blob)
            if 'url' in response and not response['notice']:
                response['notice'] = '当前仅显示缩略图。'
            return {**response, **extra}
        return image_response(blob)
    mime = 'audio/flac' if result.get('mime') == 'audio/flac' else 'audio/wav'
    return {'url': 'data:' + mime + ';base64,' + base64.b64encode(blob).decode('ascii'),
            'kind': result['kind'], 'notice': ''}
