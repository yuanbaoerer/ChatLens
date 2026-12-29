"""Moect declarative theme v1. Shared by submission checks, publisher and client."""
import json
import re

from .plugin_registry import CATALOG, validate_version

MAX_THEME = 4096
MAX_LICENSE = 65536
RESERVED = {'annual-report', 'violet', 'blue', 'cyan', 'green', 'orange', 'rose', 'red', 'slate'}


def validate_id(key):
    if (not isinstance(key, str) or not re.fullmatch('[a-z][a-z0-9-]{2,39}', key)
            or key in CATALOG or key in RESERVED or re.fullmatch(r'con|prn|aux|nul|(?:com|lpt)[0-9]', key)):
        raise ValueError('插件 ID 应为 3–40 位小写字母、数字或连字符，须以字母开头，并避开保留名称。')


def validate_compatibility(rule):
    """Optional in v1. Limits are inclusive and apply to Moect, not the plugin version."""
    if not isinstance(rule, dict) or rule.keys() - {'api', 'minMoect', 'maxMoect'}:
        raise ValueError('请检查 compatibility 中声明的接口与 Moect 版本范围。')
    api = rule.get('api', 1)
    if type(api) is not int or not 1 <= api <= 65535:
        raise ValueError('插件接口版本必须为正整数。')
    for field in ('minMoect', 'maxMoect'):
        if field in rule:
            validate_version(rule[field])
    if ('minMoect' in rule and 'maxMoect' in rule and
            tuple(map(int, rule['minMoect'].split('.'))) > tuple(map(int, rule['maxMoect'].split('.')))):
        raise ValueError('Moect 最低版本不可高于最高版本。')
    return rule


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('plugin.json 含有重复字段。')
    return result


def _luminance(color):
    def linear(byte):
        v = byte / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
    return sum(w * linear(b) for w, b in zip((.2126, .7152, .0722), bytes.fromhex(color[1:])))


def validate_theme(raw: bytes) -> dict:
    if len(raw) > MAX_THEME:
        raise ValueError('plugin.json 不能超过 4096 字节。')
    try:
        item = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('请检查 plugin.json 的 JSON 语法及 UTF-8 编码。') from None
    fields = {'id', 'name', 'version', 'type', 'description', 'light', 'dark'}
    if not isinstance(item, dict) or item.keys() - {'compatibility'} != fields or item['type'] != 'theme':
        raise ValueError('请按示例填写 plugin.json 的必需字段，type 必须为 theme。')
    if 'compatibility' in item:
        validate_compatibility(item['compatibility'])
    validate_id(item['id'])
    validate_version(item['version'])
    for key, lo, hi in (('name', 2, 24), ('description', 5, 120)):
        text = item[key]
        if (not isinstance(text, str) or not lo <= len(text) <= hi
                or text != text.strip() or not text.isprintable()):
            raise ValueError(f'{key} 需为 {lo}–{hi} 个可见字符，不能含换行或首尾空格。')
    for key, background in (('light', '#FFFFFF'), ('dark', '#202020')):
        color = item[key]
        if not isinstance(color, str) or not re.fullmatch('#[0-9A-Fa-f]{6}', color):
            raise ValueError(f'{key} 请使用 #RRGGBB 格式的颜色。')
        low, high = sorted((_luminance(color), _luminance(background)))
        if (high + .05) / (low + .05) < 4.5:
            raise ValueError(f'{key} 和 {background} 的对比度需达到 4.5∶1。')
    return item


def validate_license(raw: bytes):
    try:
        text = raw.decode('utf-8-sig') if len(raw) <= MAX_LICENSE else ''
    except UnicodeError:
        text = ''
    if not text.strip() or '\x00' in text:
        raise ValueError('LICENSE 须为非空 UTF-8 纯文本，最大 64 KiB。')
