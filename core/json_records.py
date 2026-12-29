"""Read Moect JSON messages one at a time, preserving exact byte ranges for copies."""
import codecs
import json
from contextlib import ExitStack, contextmanager
from pathlib import Path


_DAMAGED = '归档文件已改动或不完整，请选择原始归档，或另行完整导出。'
_HEADER = 4 * 1024**2
_LIMIT = 64 * 1024**2
_BLOCK = 128 * 1024


def _invalid(_):
    raise ValueError(_DAMAGED)


def _object(raw):
    try:
        value = json.loads(raw.decode('utf-8'), parse_constant=_invalid)
    except (ValueError, RecursionError):
        raise ValueError(_DAMAGED) from None
    if not isinstance(value, dict):
        raise ValueError(_DAMAGED)
    return value


def _layout(stream, suffix, count):
    if type(count) is not int or count < 0:
        raise ValueError(_DAMAGED)
    size = stream.seek(0, 2)
    if suffix == '.jsonl':
        stream.seek(-1, 2)
        if stream.read(1) != b'\n':
            raise ValueError(_DAMAGED)
        stream.seek(0)
        line = stream.readline(_HEADER + 1)
        if len(line) > _HEADER or not line.endswith(b'\n'):
            raise ValueError(_DAMAGED)
        header = _object(line)
        if header.keys() != {'metadata'} or not isinstance(header['metadata'], dict):
            raise ValueError(_DAMAGED)
        meta, offset = header['metadata'], len(line)
    elif suffix == '.json':
        prefix, marker = b'{"metadata":', b',"messages":['
        trailer = b'],"count":' + str(count).encode() + b'}'
        size -= len(trailer)
        stream.seek(size)
        if stream.read(len(trailer)) != trailer:
            raise ValueError(_DAMAGED)
        stream.seek(0)
        header = bytearray()
        while len(header) < min(size, _HEADER):
            start = max(0, len(header) - len(marker) + 1)
            part = stream.read(min(8192, size - len(header)))
            if not part:
                raise ValueError(_DAMAGED)
            header.extend(part)
            end = header.find(marker, start)
            if end >= 0 and header.startswith(prefix):
                meta = _object(header[len(prefix):end])
                offset = end + len(marker)
                break
        else:
            raise ValueError(_DAMAGED)
    else:
        raise ValueError(_DAMAGED)
    length = size - offset
    if (length == 0) != (count == 0) or length < 0:
        raise ValueError(_DAMAGED)
    stream.seek(offset)
    return meta, offset, length


@contextmanager
def _document(path, count):
    path = Path(path)
    with ExitStack() as stack:
        try:
            stream = stack.enter_context(path.open('rb'))
            suffix = path.suffix.lower()
            info = _layout(stream, suffix, count)
        except (OSError, ValueError):
            raise ValueError(_DAMAGED) from None
        yield stream, suffix, info


def layout(path, count):
    with _document(path, count) as (_, _, info):
        return info


def _array(stream, remaining, count, cancel):
    utf8 = codecs.getincrementaldecoder('utf-8')()
    decoder = json.JSONDecoder(parse_constant=_invalid)
    text, pos = '', 0
    for i in range(count):
        # Keep a cursor into each block. Grow an incomplete record geometrically,
        # so long strings never cause quadratic rescanning or per-row buffer copies.
        while True:
            start = pos + (1 if i else 0)
            if len(text) > start:
                if (i and text[pos] != ',') or text[start] != '{':
                    raise ValueError(_DAMAGED)
                try:
                    item, end = decoder.raw_decode(text, start)
                except json.JSONDecodeError:
                    pass
                except (ValueError, RecursionError):
                    raise ValueError(_DAMAGED) from None
                else:
                    pos = end
                    yield item
                    break
            if not remaining:
                raise ValueError(_DAMAGED)
            cancel()
            text, pos = text[pos:], 0
            used = len(text.encode()) + len(utf8.getstate()[0])
            amount = min(remaining, max(_BLOCK, used), _LIMIT + (1 if i else 0) - used)
            if amount <= 0:
                raise ValueError(_DAMAGED)
            try:
                raw = stream.read(amount)
                if len(raw) != amount:
                    raise ValueError(_DAMAGED)
                remaining -= amount
                text += utf8.decode(raw, final=not remaining)
            except (UnicodeError, OSError):
                raise ValueError(_DAMAGED) from None
    if remaining or pos != len(text):
        raise ValueError(_DAMAGED)


def iter_records(path, count, cancel):
    with _document(path, count) as (stream, suffix, info):
        length = info[2]
        if suffix == '.json':
            yield from _array(stream, length, count, cancel)
        else:
            for i in range(count):
                if i % 128 == 0:
                    cancel()
                try:
                    raw = stream.readline(_LIMIT + 2)
                except OSError:
                    raise ValueError(_DAMAGED) from None
                if len(raw) > _LIMIT + 1 or not raw.endswith(b'\n'):
                    raise ValueError(_DAMAGED)
                length -= len(raw)
                yield _object(raw)
            if length:
                raise ValueError(_DAMAGED)
