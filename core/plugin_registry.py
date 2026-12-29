"""One trusted registration per executable plugin, shared by desktop and publisher."""
import re

from .plugin_manifest import SENSEVOICE


# Only host-reviewed manifests belong here. Installing a ZIP never adds a runtime.
CATALOG = {
    'sensevoice': dict(SENSEVOICE, name='语音转文字',
                       description='离线识别会话和收藏中的语音，可同时保留原语音或仅导出文字。'),
}
REPOSITORY = 'mofan6/Moect-Plugins'


def validate_version(number):
    part = r'(?:0|[1-9][0-9]{0,4})'
    if not isinstance(number, str) or not re.fullmatch(rf'{part}\.{part}\.{part}', number):
        raise ValueError('版本号应为三段数字，如 1.0.0，每段最多 5 位且不带前导零。')


def registered(key):
    if not isinstance(key, str) or key not in CATALOG:
        raise ValueError('未登记的功能插件。')
    return CATALOG[key]


def package_filename(key, number):
    spec = registered(key)
    validate_version(number)
    if number == spec['version']:
        return spec['filename']
    suffix = '-' + spec['version'] + '.zip'
    if not spec['filename'].endswith(suffix):
        raise ValueError('请使用带版本号的插件文件名。')
    return spec['filename'][:-len(suffix)] + '-' + number + '.zip'


def release_path(key):
    registered(key)
    return f'plugins/{key}/v1.json'


def release_tag(key, number):
    validate_version(number)
    return f'plugin-{key}-v{number}'


def parse_release_tag(tag):
    """Only registered feature packages can become update candidates."""
    if not isinstance(tag, str) or not tag.startswith('plugin-'):
        return None
    key, _, number = tag[7:].rpartition('-v')
    if key in CATALOG:
        try:
            if tag == release_tag(key, number):
                return key, number
        except ValueError:
            pass
    return None


def release_url(key, number):
    return f'https://github.com/{REPOSITORY}/releases/tag/{release_tag(key, number)}'


def scripts_match(key, files):
    # JavaScript is also pinned by each desktop's Content Security Policy.
    trusted = registered(key)['files']
    return all(trusted.get(name) == item for name, item in files.items() if name.endswith('.js'))
