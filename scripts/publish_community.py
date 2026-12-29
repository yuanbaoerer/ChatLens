"""Package only the two reviewed theme files. No checkout or contributor code execution."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.online_protocol import sign_feed, version
from core.paths import is_link
from core.plugin_catalog import CATALOG_PATH, MAX_CATALOG, parse_catalog, receipt_data, release_reference, validate_repo, read_theme_receipt, theme_spec
from core.plugin_spec import MAX_LICENSE, MAX_THEME, validate_license, validate_theme
from core.publisher_cloud import CloudflareR2, NoRedirect
from core.publisher_github import publish_plugin
from core.publisher_paths import author_root
from scripts.publish_plugins import distribute
from core.plugins import package_parts


def build_package(repo, commit, key, number, output):
    validate_repo(repo, commit)
    opener = urllib.request.build_opener(NoRedirect())
    files = {}
    for name, limit in (('plugin.json', MAX_THEME), ('LICENSE', MAX_LICENSE)):
        url = f'https://raw.githubusercontent.com/{repo}/{commit}/{name}'
        with opener.open(url, timeout=15) as response:
            if response.status != 200:
                raise ValueError(f'未能读取完整的 {name}。')
            files[name] = response.read(limit + 1)
    theme = validate_theme(files['plugin.json'])
    validate_license(files['LICENSE'])
    if (theme['id'], theme['version']) != (key, number):
        raise ValueError('提交中的插件 ID 或版本与审核记录不一致。')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name)  # Fixed timestamp, permissions and ZIP_STORED.
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    package = buffer.getvalue()
    path = Path(output) / f'Moect-{key}-{number}.zip'
    path.parent.mkdir(exist_ok=True, parents=True)
    try:
        with path.open('xb') as stream:
            stream.write(package)
    except FileExistsError:
        if is_link(path) or not path.is_file() or path.stat().st_size != len(package) or path.read_bytes() != package:
            raise ValueError('本地已存在同名但内容不同的文件，请检查版本和输出目录。') from None
    return path, dict(theme=theme, repo=repo, commit=commit, withdrawn=False,
                      size=len(package), sha256=hashlib.sha256(package).hexdigest(),
                      files={k: [len(v), hashlib.sha256(v).hexdigest()] for k, v in files.items()})


def fetch_catalog(client, public_key):
    raw = client.get(CATALOG_PATH, MAX_CATALOG)
    return None if raw is None else parse_catalog(raw, public_key)


def check_version(entries, theme, repo):
    old = entries.get(theme['id'])
    if not old and any(record['repo'].lower() == repo.lower() for record in entries.values()):
        raise ValueError('此仓库已关联其他插件 ID。升级请沿用首次上架时的 ID。')
    if old:
        if old['repo'].lower() != repo.lower():
            raise ValueError('插件 ID 已被其他仓库占用。')
        if version(theme['version']) <= version(old['theme']['version']):
            raise ValueError('版本号必须高于已发布版本。')


def publish(client, public_key, private_key, *, init=False, withdraw=None, restore=None, package=None,
            expected_revision=None, progress=None, release_tag=None):
    if sum((init, withdraw is not None, restore is not None, package is not None)) != 1:
        raise ValueError('请选择一项操作。')
    if release_tag is not None and package is None:
        raise ValueError('发布标签只能绑定到本次审核的插件包。')
    previous = fetch_catalog(client, public_key)
    if init != (previous is None):
        raise ValueError('仅首次创建空目录时使用 --init。')
    if expected_revision is not None and previous['revision'] != expected_revision:
        raise ValueError('线上目录已变更，请刷新后重新确认。')
    entries = previous['plugins'].copy() if previous else {}
    releases = (previous or {}).get('releases', {})
    if not isinstance(releases, dict):
        raise ValueError('插件发布记录格式无效。')
    releases = releases.copy()
    if withdraw is not None or restore is not None:
        key = withdraw if withdraw is not None else restore
        if key not in entries or entries[key]['withdrawn'] == (withdraw is not None):
            raise ValueError('插件状态已变化，请刷新后重新确认。')
        if restore is not None:
            spec = theme_spec(key, entries[key])
            read_theme_receipt(spec['receipt'], key, public_key)
            name, size = next(package_parts(spec))
            blob = client.get(name, size)
            if not blob or len(blob) != size or hashlib.sha256(blob).hexdigest() != spec['sha256']:
                raise ValueError('原版本文件缺失或校验失败，不能重新上架。')
        entries[key] = dict(entries[key], withdrawn=withdraw is not None)
    if package:
        path, entry = package
        theme = entry['theme']
        key = theme['id']
        check_version(entries, theme, entry['repo'])
        signature = sign_feed(receipt_data(entry), private_key)['signature']
        entries[key] = dict(entry, signature=signature)
        if release_tag is None:
            releases.pop(key, None)
        else:
            releases[key] = release_reference(entry, release_tag)
    revision = previous['revision'] + 1 if previous else 1
    payload = dict(schema='moect-catalog-v1', revision=revision, plugins=entries)
    if releases:
        payload['releases'] = releases
    raw = json.dumps(sign_feed(payload, private_key), separators=(',', ':')).encode()
    parse_catalog(raw, public_key)
    if package or restore is not None:
        publish_plugin(key, theme_spec(key, entries[key]), path if package else None, progress)
    if progress:
        progress('正在上传插件并更新 Cloudflare 签名目录')
    if package:
        # A bounded theme fits in one part. Recheck the actual bytes before publishing it.
        def upload(part, name, expected):
            if expected != entry['sha256']:
                raise ValueError('插件包在审核后被修改，请重新构建。')
            client.put(part, name, expected=expected)
        distribute(path, dict(entry, filename=path.name), upload)
    # Re-read the origin after uploading so a changed catalog is never replaced knowingly.
    if fetch_catalog(client, public_key) != previous:
        raise ValueError('发布期间线上目录已变化，请重新核对后再发布。')
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/'catalog-v1.json'
        path.write_bytes(raw)
        client.put(path, CATALOG_PATH, index=True, expected=hashlib.sha256(raw).hexdigest())
    return payload


def main():
    parser = argparse.ArgumentParser(description='打包审核通过的配色插件。默认仅在本地构建。')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--repo', metavar='OWNER/REPO')
    mode.add_argument('--withdraw', metavar='ID', help='下架插件并保留其 ID 和版本记录')
    mode.add_argument('--init', action='store_true', help='首次创建签名空目录')
    parser.add_argument('--commit', help='审核过的完整 Git 提交 SHA')
    parser.add_argument('--id')
    parser.add_argument('--version')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--publish', action='store_true', help='完成审核后发布到 GitHub，并更新 Cloudflare R2 签名目录')
    args = parser.parse_args()
    fields = (args.commit, args.id, args.version, args.output)
    package = None
    if args.repo:
        if not all(fields):
            parser.error('--repo 必须配合 --commit、--id、--version 和 --output 使用')
        package = build_package(args.repo, *fields)
        print(package[0], package[1]['sha256'])
        if not args.publish:
            return
    elif not args.publish or any(fields):
        parser.error('--init 或 --withdraw 只可配合 --publish 使用')
    root = author_root()
    cloud = json.loads((root/'cloudflare.json').read_text('utf8'))
    if cloud.get('control_backend') != 'r2':
        raise ValueError('请检查 Moect 发布工具的 R2 配置。')
    client = CloudflareR2(cloud)
    client.info()
    public_key = json.loads((ROOT/'ui/online-config.json').read_text('utf8'))['public_key']
    from scripts.publish_channel import publish_lock
    with publish_lock():
        data = publish(client, public_key, (root/'signing-key.pem').read_bytes(),
                       init=args.init, withdraw=args.withdraw, package=package)
    print(CATALOG_PATH, '修订号', data['revision'])


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from None
