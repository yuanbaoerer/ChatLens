"""Publish a prepared Moect release through the official GitHub REST API.

Uses the configured Git credential helper; credentials stay in process memory.
Run after reviewing/committing/pushing the matching source and local packages.
"""
import argparse
import hashlib
import json
import mimetypes
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.version import PROJECT_URL, VERSION  # noqa: E402
from core.plugin_registry import REPOSITORY as PLUGIN_REPOSITORY  # noqa: E402

UPSTREAM_REPOSITORY = PROJECT_URL.removeprefix('https://github.com/')
APP_REPOSITORY = 'yuanbaoerer/ChatLens'


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('directory',type=Path)
    parser.add_argument('--repository',default='yuanbaoerer/ChatLens')
    parser.add_argument('--checksums',type=Path,help='Optionally publish a checksum file for the two client products.')
    parser.add_argument('--plugins',type=Path,help='另行将已审核的插件 ZIP 上传到插件仓库（分支默认拒绝向上游插件仓库发布）')
    args=parser.parse_args()
    if args.repository.casefold() == UPSTREAM_REPOSITORY.casefold():
        parser.error('拒绝向 Moect 上游仓库发布 ChatLens 分支版本。')
    if args.repository.casefold() == PLUGIN_REPOSITORY.casefold():
        parser.error('插件仓库不能用于发布主程序。')
    if args.plugins and args.repository.casefold() != APP_REPOSITORY.casefold():
        parser.error('只能从主程序仓库同时发布插件。')
    if args.plugins and PLUGIN_REPOSITORY.casefold() == 'mofan6/moect-plugins':
        parser.error('拒绝向 Moect 上游插件仓库发布插件。')
    owner,name=args.repository.split('/')
    paths=[args.directory/f'Moect-ChatLens-{VERSION}-Setup-x64.exe',
        args.directory/f'Moect-ChatLens-{VERSION}-Windows-x64.zip']
    if not all(p.is_file() for p in paths):raise SystemExit('Missing prepared release assets.')
    if args.checksums:
        if args.checksums.name!='SHA256SUMS.txt':raise SystemExit('Checksum asset must be named SHA256SUMS.txt.')
        expected_checksums={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
        supplied={}
        for line in args.checksums.read_text(encoding='utf-8-sig').splitlines():
            checksum_digest,checksum_name=line.split('  ',1);supplied[checksum_name]=checksum_digest
        if supplied!=expected_checksums:raise SystemExit('Public checksums must match exactly the installer and portable ZIP.')
        paths.append(args.checksums)
    from core.publisher_github import _git_token, publish_plugin
    token=_git_token()
    headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json',
        'X-GitHub-Api-Version':'2022-11-28','User-Agent':'Moect-ChatLens-release'}
    def api(method,path,data=None,binary=None,content_type=None):
        url=path if path.startswith('https://uploads.github.com/') else 'https://api.github.com'+path
        body=binary if binary is not None else json.dumps(data).encode() if data is not None else None
        request=Request(url,data=body,method=method,headers={**headers,
            'Content-Type':content_type or 'application/json'})
        with urlopen(request,timeout=180) as response:return json.load(response)
    if api('GET','/user')['login'].casefold()!=owner.casefold():raise SystemExit('Credential owner does not match repository.')
    sha=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    remote=api('GET',f'/repos/{owner}/{name}/git/ref/heads/main')['object']['sha']
    if sha!=remote:raise SystemExit('Push the matching source commit first.')
    if args.plugins:
        from scripts.publish_plugins import checked_packages
        from core.plugins import inspect_package
        for path, spec in checked_packages(args.plugins):
            print(publish_plugin(inspect_package(path), spec, path), flush=True)
    tag='v'+VERSION
    try:
        reference=api('GET',f'/repos/{owner}/{name}/git/ref/tags/{tag}')['object']
    except HTTPError as exc:
        if exc.code!=404:raise
        reference=api('POST',f'/repos/{owner}/{name}/git/refs',{'ref':'refs/tags/'+tag,'sha':sha})['object']
        if reference['sha']!=sha:raise SystemExit('Version tag creation did not match the source commit.')
    else:
        for _ in range(4):
            if reference['type']=='commit':break
            reference=api('GET',f'/repos/{owner}/{name}/git/tags/{reference["sha"]}')['object']
        if reference['type']!='commit' or reference['sha']!=sha:raise SystemExit('Existing tag points to a different source commit.')
    try:release=api('GET',f'/repos/{owner}/{name}/releases/tags/{tag}')
    except HTTPError as exc:
        if exc.code!=404:raise
        release=api('POST',f'/repos/{owner}/{name}/releases',{'tag_name':tag,'target_commitish':sha,
            'name':'Moect ChatLens '+VERSION,'body':(ROOT/f'docs/release-{VERSION}.md').read_text(encoding='utf-8'),
            'draft':True,'prerelease':False})
    if not release['draft']:raise SystemExit('This release is already public; refusing to overwrite it.')
    if release['target_commitish'] not in (sha,'main'):raise SystemExit('Existing draft uses a different source commit.')
    if any(a['name'] not in {p.name for p in paths} for a in release.get('assets',[])):
        raise SystemExit('Draft has unrelated assets; refusing to publish them.')
    api('PATCH',f'/repos/{owner}/{name}/releases/{release["id"]}',{
        'tag_name':tag,'target_commitish':sha,'name':'Moect ChatLens '+VERSION,
        'body':(ROOT/f'docs/release-{VERSION}.md').read_text(encoding='utf-8')})
    print('Draft release ready',flush=True)
    assets={a['name']:a for a in release.get('assets',[])}
    for path in paths:
        with path.open('rb') as stream:digest='sha256:'+hashlib.file_digest(stream,'sha256').hexdigest()
        previous=assets.get(path.name)
        if previous:
            if previous['size']!=path.stat().st_size or previous.get('digest')!=digest:
                raise SystemExit('Existing draft asset differs: '+path.name)
            print('Verified existing asset:',path.name,flush=True);continue
        url=release['upload_url'].split('{',1)[0]+'?name='+quote(path.name)
        asset=api('POST',url,binary=path.read_bytes(),content_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
        if asset['size']!=path.stat().st_size or asset.get('digest')!=digest:
            raise SystemExit('Uploaded asset verification failed: '+path.name)
        print('Uploaded and verified:',path.name,flush=True)
    public=api('PATCH',f'/repos/{owner}/{name}/releases/{release["id"]}',{
        'tag_name':tag,'target_commitish':sha,'draft':False,'make_latest':'true'})
    if public['draft'] or public['tag_name']!=tag:raise SystemExit('Published release version tag does not match.')
    print(json.dumps({'release':public['html_url'],'draft':public['draft'],'assets':len(paths)}),flush=True)


if __name__=='__main__':main()
