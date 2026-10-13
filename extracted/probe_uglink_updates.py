"""受限 UGLink 外网更新只读探针；不登录、不上传、不修改更新服务。

官网节点接口是网页内部接口，尚无长期开放 API 契约保证。
仅允许指定设备别名和端口，不跟登录或外部重定向，不携带NAS/发布凭据。
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
import updater

ALIAS = 'kfnas-8800p'
PORT = 8788
LOOKUP = 'https://api.ugnas.com/api/p2p/v2/ta/nodeInfo/byAlias'
LIMIT = 64 * 1024


class ProbeError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_json(data):
    if len(data) > LIMIT:
        raise ProbeError('公开响应超过允许大小')
    try:
        return updater._decode_json(data)
    except ValueError as exc:
        raise ProbeError('响应不是有效JSON') from exc


def resolve_data(value):
    if not isinstance(value, dict) or value.get('code') != 200:
        raise ProbeError('节点查询未成功')
    data = value.get('data')
    if not isinstance(data, dict) or data.get('alias') != ALIAS:
        raise ProbeError('设备别名不匹配')
    domain = data.get('relayDomain')
    if not isinstance(domain, str) or not re.fullmatch(r'cn[1-9][0-9]{0,5}\.ug\.link', domain):
        raise ProbeError('拒绝未知节点或域名')
    node = domain.split('.')[0]
    return {'alias': ALIAS, 'node': node,
            'base_url': f'https://app-{PORT}-{ALIAS}.{node}.ugdocker.link/ssh-client/'}


def login_required(location, node):
    try:
        url = urllib.parse.urlsplit(location)
    except ValueError:
        return False
    return (url.scheme in ('http', 'https') and url.netloc == f'{ALIAS}.{node}.ug.link'
            and url.path == '/desktop/' and url.fragment.startswith('/login/'))


def request(opener, url, *, method='GET', data=None):
    headers = {'User-Agent': 'UGREEN-SSH-Update-Probe/1', 'Accept-Encoding': 'identity'}
    if data is not None:
        headers.update({'Content-Type': 'application/json', 'lang': 'zh-CN',
                        'Origin': 'https://www.ug.link', 'Referer': 'https://www.ug.link/'})
    req = urllib.request.Request(url, headers=headers, data=data, method=method)
    try:
        response = opener.open(req, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        body = response.read(LIMIT + 1) if method != 'HEAD' else b''
        return {'status': response.code, 'location': response.headers.get('Location'),
                'content_type': response.headers.get('Content-Type', ''), 'body': body}


def run_probe(opener=None):
    opener = opener or urllib.request.build_opener(NoRedirect())
    # 查询型POST按官网实际公开参数调用，不写入发布目录。
    lookup = request(opener, LOOKUP, method='POST', data=json.dumps({'alias': ALIAS}).encode())
    if lookup['status'] != 200:
        raise ProbeError('节点查询HTTP异常：' + str(lookup['status']))
    target = resolve_data(read_json(lookup['body']))
    result = {'mode': 'read_only', **target, 'credentials_used': False, 'upload_attempted': False,
              'production_modified': False, 'checks': [], 'status': 'not_ready'}
    manifest_response = request(opener, target['base_url'] + 'latest.json')
    check = {k: manifest_response[k] for k in ('status', 'location', 'content_type')}
    check['resource'] = 'latest.json'
    result['checks'].append(check)
    if 300 <= manifest_response['status'] < 400:
        expected = login_required(manifest_response['location'] or '', target['node'])
        result.update(status='authentication_required' if expected else 'untrusted_redirect',
                      anonymous_updates_available=False,
                      reason='UGLink外层要求NAS登录，未访问跳转目标' if expected else '拒绝未知重定向')
        return result
    if manifest_response['status'] != 200:
        result.update(status='http_error', anonymous_updates_available=False)
        return result
    # 登录页即使返回200也不可被当作有效更新服务。
    manifest = updater.verify_manifest(read_json(manifest_response['body']))
    package = request(opener, target['base_url'] + manifest['package'], method='HEAD')
    result['checks'].append({'resource': manifest['package'], **{k: package[k] for k in ('status', 'location', 'content_type')}})
    result.update(status='manifest_verified' if package['status'] == 200 else 'package_not_available',
                  version=manifest['version'], manifest_signature_verified=True,
                  anonymous_updates_available=package['status'] == 200,
                  full_package_download_verified=False)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='只读UGLink动态节点及外网更新访问验证，不登录或上传')
    parser.add_argument('--output', help='已有父目录下的JSON结果路径')
    args = parser.parse_args(argv)
    try:
        value = run_probe()
    except Exception as exc:
        value = {'status': 'probe_failed', 'mode': 'read_only', 'error_type': type(exc).__name__,
                 'message': str(exc), 'production_modified': False, 'upload_attempted': False}
    text = json.dumps(value, ensure_ascii=False, indent=2)
    print(text)
    if args.output:
        path = Path(args.output)
        if not path.parent.is_dir():
            parser.error('结果父目录不存在')
        path.write_text(text, encoding='utf-8')
    return 0 if value['status'] in ('manifest_verified', 'authentication_required') else 1


if __name__ == '__main__':
    raise SystemExit(main())
