"""Voluntary, in-memory index of ordinary photos saved by the user."""
import hashlib
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .avatars import image_type
from .media_codec import valid_image

LIMIT = 32 * 1024 * 1024


@dataclass(frozen=True)
class LocalPhotos:
    root: str
    originals: dict = field(default_factory=dict)
    selected: dict = field(default_factory=dict)


def message_key(root, session, message):
    return [str(root), session, message['shard'], message['local_id'], str(message['server_id'])]


def photo_id(root, session, message):
    return hashlib.sha256(json.dumps(message_key(root, session, message)).encode()).hexdigest()


def regular_photo(path):
    info = path.stat(follow_symlinks=False)
    return (stat.S_ISREG(info.st_mode) and 0 < info.st_size <= LIMIT
            and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def photo_index(folder, check):
    # Only direct children of the selected directory. No recursive discovery.
    root = Path(folder).resolve(strict=True)
    photos = {}
    with os.scandir(root) as files:
        for entry in files:
            check()
            path = Path(entry.path)
            if path.suffix.lower() not in ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'):
                continue
            try:
                if not regular_photo(path):
                    continue
                with path.open('rb') as stream:
                    header = stream.read(16)
                    if not image_type(header):
                        continue
                    size = len(header)
                    digest = hashlib.md5(header, usedforsecurity=False)
                    while chunk := stream.read(1024 * 1024):
                        check()
                        size += len(chunk)
                        if size > LIMIT:
                            break
                        digest.update(chunk)
                    if size <= LIMIT:
                        photos.setdefault(digest.hexdigest(), []).append(path)
            except OSError:
                continue
    return photos


def read_photo(path):
    try:
        if not regular_photo(path) or path.resolve(strict=True) != path:
            return None
        with path.open('rb') as stream:
            blob = stream.read(LIMIT + 1)
        if len(blob) <= LIMIT and image_type(blob) and valid_image(blob):
            return blob
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def selected_file(filename):
    path = Path(filename)
    blob = read_photo(path)
    if not blob:
        raise ValueError('请选择可正常打开的普通图片，每张不超过 32 MB。')
    return path, hashlib.sha256(blob).hexdigest()


def matching_photo(photos, hints, identity=None):
    # The message's original-file checksum is essential. Neither file names,
    # timestamps nor thumbnail references identify the corresponding original.
    for digest in hints.get('main_hashes') or ():
        for path in photos.originals.get(digest, ()):
            blob = read_photo(path)
            if blob and hashlib.md5(blob, usedforsecurity=False).hexdigest() == digest:
                return digest, blob, 'original'
    if identity in photos.selected:
        path, stamp = photos.selected[identity]
        blob = read_photo(path)
        if blob and hashlib.sha256(blob).hexdigest() == stamp:
            return stamp, blob, 'user_selected'
    return None
