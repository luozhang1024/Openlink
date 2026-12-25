"""Apply a guarded EDS frontend override to the existing Openlink installation.

No database or image rebuild. Only public JS is fetched; credentials are never read.
Usage: python manager/scripts/openlink-eds-import.py --host user@board [--update|--rollback]
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess


def patch_asset(source: str) -> str:
    if 'function buildEdsImport(' in source:
        raise ValueError('EDS override already present; refusing duplicate patch')
    pattern = r'function Lo\(x\)\{.*?(?=const Oo=)'
    matches = list(re.finditer(pattern, source, re.S))
    if len(matches) != 1 or 'ccswitch://v1/import?' not in matches[0].group():
        raise ValueError('Frontend version changed; inspect source before adapting patch')
    builder = Path(__file__).with_name('openlink-eds-link.js').read_text(encoding='utf-8')
    replacement = builder + '\nfunction Lo(x){const t=Po(x.platform,x.clientType,x.baseUrl);return buildEdsImport({...t,name:x.providerName,apiKey:x.apiKey,transport:x.clientType==="codex-websocket"?"websocket":"http"})}'
    result = source[:matches[0].start()] + replacement + source[matches[0].end():]
    changes = {
        'l(t)("keys.importToCcSwitch")': '"导入到 EDS"',
        't("keys.ccSwitchNotInstalled")': '"请先安装并运行支持网页导入的 EDS，再允许浏览器打开 EDS。"',
        'l(t)(Ee.value?"keys.ccsClientSelect.transportTitle":"keys.ccsClientSelect.title")': '(Ee.value?"导入 EDS：选择 Codex 连接方式":"导入 EDS：选择工具")',
        'l(t)("keys.ccsClientSelect.description")': '(Ee.value?"选择 Codex HTTP 或 WebSocket 传输方式。":"选择要在 EDS 中配置的工具，导入后确认工作环境再保存。")',
    }
    for old, new in changes.items():
        if old not in result:
            raise ValueError('Expected UI anchor missing; no files changed')
        result = result.replace(old, new)
    # Browser focus is not a reliable way to detect protocol registration.
    old = 'window.open(xe,"_self"),setTimeout(()=>{document.hasFocus()&&M.showError("请先安装并运行支持网页导入的 EDS，再允许浏览器打开 EDS。")},100)'
    if old not in result:
        raise ValueError('Expected launch handler missing; no files changed')
    result = result.replace(old, 'window.open(xe,"_self")', 1)
    selector = 'if(a==="antigravity"||a==="openai"){qe.value=s;return}Pt(s,a==="gemini"?"gemini":"claude")'
    if selector not in result:
        raise ValueError('Expected tool selector missing; no files changed')
    return result


def remote(host, code, payload=None, sudo=False):
    argv = ['sudo', '-n', 'python3', '-c', code] if sudo else ['python3', '-c', code]
    proc = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host,
                           shlex.join(argv)], input=payload, capture_output=True, timeout=90)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode('utf-8', 'replace')[:1000])
    return proc.stdout


DISCOVER = r'''
import urllib.request,re,json
base='http://127.0.0.1:8081'
html=urllib.request.urlopen(base+'/').read().decode()
index=re.search(r'src="(/assets/index-[^\"]+\.js)"',html).group(1)
js=urllib.request.urlopen(base+index).read().decode()
names=set(re.findall(r'KeysView-[\w-]+\.js',js))
if len(names)!=1: raise SystemExit('Expected exactly one KeysView asset')
asset='/assets/'+names.pop()
print(json.dumps({'asset':asset,'source':urllib.request.urlopen(base+asset).read().decode()}))
'''

UPDATE_DISCOVER = r'''
import pathlib,json,hashlib,urllib.request
backup=pathlib.Path('/home/luozhang/.local/share/relaykit-migrations/openlink-eds-override')
saved=json.loads((backup/'manifest.json').read_text())
name=saved['asset'].removeprefix('/assets/')
source=(backup/name).read_bytes()
dest=pathlib.Path('/home/luozhang/Openlink/data/public/assets')/name
current=dest.read_bytes()
if hashlib.sha256(current).hexdigest()!=saved['sha256']: raise SystemExit('Active override changed; refusing update')
print(json.dumps({'asset':saved['asset'],'source':source.decode()}))
'''

INSTALL = r'''
import pathlib,sys,json,hashlib,os,urllib.request,time
request=json.load(sys.stdin)
root=pathlib.Path('/home/luozhang/Openlink/data/public')
name=request['asset'].removeprefix('/assets/')
if '/' in name or not name.startswith('KeysView-') or not name.endswith('.js'): raise SystemExit('Invalid asset path')
dest=root/'assets'/name
backup=pathlib.Path('/home/luozhang/.local/share/relaykit-migrations/openlink-eds-override')
backup.mkdir(parents=True,exist_ok=True,mode=0o700)
manifest=backup/'manifest.json'
if request.get('rollback'):
 if not manifest.exists(): raise SystemExit('No recorded override to roll back')
 saved=json.loads(manifest.read_text())
 if saved['asset']!=request['asset']: raise SystemExit('Asset changed; inspect rollback manually')
 if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest()!=saved['sha256']: raise SystemExit('Override modified by someone else; refusing removal')
 if dest.exists(): dest.unlink()
 manifest.rename(backup/('manifest.rollback-'+str(time.time_ns())+'.json'))
 print('EDS override removed; embedded frontend restored.')
elif request.get('update'):
 if not dest.exists() or not manifest.exists(): raise SystemExit('No active override to update')
 saved=json.loads(manifest.read_text())
 if saved['asset']!=request['asset'] or hashlib.sha256(dest.read_bytes()).hexdigest()!=saved['sha256']: raise SystemExit('Active override changed; refusing update')
 previous=dest.read_bytes()
 data=request['patched'].encode()
 if hashlib.sha256(data).hexdigest()!=request['sha256']: raise SystemExit('Transfer checksum mismatch')
 temp=dest.with_suffix(dest.suffix+'.eds-update')
 try:
  temp.write_bytes(data); temp.chmod(0o644); os.replace(temp,dest)
  actual=urllib.request.urlopen('http://127.0.0.1:8081'+request['asset']+'?eds-check='+request['sha256'][:12],timeout=10).read()
  if hashlib.sha256(actual).hexdigest()!=request['sha256']: raise RuntimeError('Server did not serve updated override')
  manifest.write_text(json.dumps({'asset':request['asset'],'sha256':request['sha256']}))
  manifest.chmod(0o600)
 except BaseException:
  temp.unlink(missing_ok=True); dest.write_bytes(previous); dest.chmod(0o644)
  raise
 print('EDS frontend override updated and verified.')
else:
 if dest.exists() or manifest.exists(): raise SystemExit('Existing override or manifest found; refusing overwrite')
 data=request['patched'].encode()
 if hashlib.sha256(data).hexdigest()!=request['sha256']: raise SystemExit('Transfer checksum mismatch')
 dest.parent.mkdir(parents=True,exist_ok=True)
 original=request['source'].encode()
 (backup/name).write_bytes(original)
 (backup/name).chmod(0o600)
 try:
  with dest.open('xb') as f: f.write(data)
  dest.chmod(0o644)
  actual=urllib.request.urlopen('http://127.0.0.1:8081'+request['asset']+'?eds-check=1',timeout=10).read()
  if hashlib.sha256(actual).hexdigest()!=request['sha256']: raise RuntimeError('Server did not serve override')
  manifest.write_text(json.dumps({'asset':request['asset'],'sha256':request['sha256']}))
  manifest.chmod(0o600)
 except BaseException:
  dest.unlink(missing_ok=True)
  raise
 print('EDS frontend override installed and served with matching SHA256.')
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='luozhang@192.168.0.170')
    parser.add_argument('--rollback', action='store_true')
    parser.add_argument('--update', action='store_true')
    args = parser.parse_args()
    if args.rollback and args.update:
        parser.error('--rollback and --update cannot be used together')
    request = json.loads(
        remote(args.host, UPDATE_DISCOVER if args.update else DISCOVER, sudo=args.update)
    )
    request['rollback'] = args.rollback
    request['update'] = args.update
    if not args.rollback:
        request['patched'] = patch_asset(request['source'])
        request['sha256'] = hashlib.sha256(request['patched'].encode()).hexdigest()
    print(remote(args.host, INSTALL, json.dumps(request).encode(), sudo=True).decode().strip())


if __name__ == '__main__':
    main()
