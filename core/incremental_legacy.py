"""Build a checkpoint from a verified prefix of an older Moect export."""
import re
from contextlib import closing

from wx4.game_emojis import from_hash
from .export_options import is_system_message
from .exporting import file_references, message_tree
from .incremental_source import CHANGED, SourceCheck

from .incremental_media import INVALID, gap, read_chunk

UNCONFIRMED = '旧归档中没有足以确认账号归属的消息，请用当前版本重新导出该会话。'
IDENTITY = ('session', 'shard', 'local_id', 'server_id', 'create_time', 'sender_wxid', 'type', 'raw_type', 'kind')


def _saved(path, manifest, cancel):
    """Read one bounded data chunk at a time. Never load the viewer or execute JavaScript."""
    if path.suffix in ('.json', '.jsonl'):
        from collections import Counter
        from .json_records import iter_records
        stats = Counter()
        with closing(iter_records(path, manifest['count'], cancel)) as history:
            for row in history:
                manifest['gaps'] |= gap(row)
                if stamp := row.get('create_time'):
                    manifest['start_time'] = manifest['start_time'] or stamp
                    manifest['end_time'] = stamp
                for item in message_tree(row):
                    stats.update(r['status'] for r in item.get('resources', ()))
                    if item.get('resource_status') in ('missing', 'skipped'):
                        stats[item['resource_status']] += 1
                yield row
        manifest['resource_summary'] = dict(stats)
        return
    total = 0
    for chunk in manifest['chunks']:
        cancel()
        rows = read_chunk(path, chunk)
        total += len(rows)
        yield from rows
    if not total or total != manifest['count']:
        raise ValueError(INVALID)


def _compare(saved, message, include_system):
    # Contact names, avatars and downloaded resources are not stable snapshot identifiers.
    if saved.get('is_sender') is not message['is_sender'] or any(
            key not in saved or saved[key] != message[key] for key in IDENTITY):
        raise ValueError(CHANGED)
    extra, text = message['extra'], message['text']
    if message['kind'] == 'emoji' and not extra.get('game_emoji'):
        # Older dice/hand games can be identified only when enriching the media hints.
        for digest in message['_media']['hashes']:
            if game := from_hash(digest):
                extra = dict(extra, game_emoji=game)
                text = '[' + game['label'] + ']'
                break
    if not include_system and message['kind'] == 'quote' and not saved.get('quote'):
        extra.pop('reply', None)
    if saved.get('text') != text or saved.get('extra') != extra:
        raise ValueError(CHANGED)


def upgrade(path, manifest, archive, cancel, filenames=None):
    """Return the raw-row checkpoint without modifying the archive or consuming new messages."""
    session = manifest['session']
    filters = manifest['filters']
    include_system = manifest['export_options']['include_system_messages']
    private = archive.data.session_category(session) == 'friend'

    def prefix():
        confirmed = False
        source = archive._raw(session, start=filters.get('start'), end=filters.get('end'))
        with closing(source), closing(_saved(path, manifest, cancel)) as saved:
            previous = next(saved, None)
            for key, row, names in source:
                cancel()
                message = archive.data._build_msg(row, names, session, key[1], for_export=True)
                if not include_system and is_system_message(message):
                    yield key, row, names
                    continue
                if previous is None:
                    break
                _compare(previous, message, include_system)
                if filenames is not None and any(item[key] not in filenames for item, key in file_references(previous)):
                    raise ValueError('旧归档的附件不完整，请恢复原始归档后重试。')
                # Group messages may appear in many accounts. An incoming private
                # message with the same server ID also identifies the recipient.
                if message['is_sender'] or (private and message['sender_wxid'] == session
                                            and re.fullmatch(r'[1-9][0-9]{0,19}', message['server_id'])):
                    confirmed = True
                yield key, row, names
                previous = next(saved, None)
                if previous is None and include_system:
                    break
            if previous is not None:
                raise ValueError(CHANGED)
            if not confirmed:
                raise ValueError(UNCONFIRMED)

    check = SourceCheck()
    try:
        for _ in check.pending(prefix(), cancel):
            pass
    except (TypeError, KeyError, AttributeError, RecursionError):
        raise ValueError(INVALID) from None
    return check.checkpoint()
