"""Request helpers shared by QQ Music login and the music API."""

import hashlib
import json
import random
import string

import requests

from .excs import QQIOError

MUSIC_URL = 'https://u.y.qq.com/cgi-bin/musicu.fcg'
LOGIN_EXPIRED = (1000, 104400, 104401)


def djb2(string, seed=5381):
    h = seed
    for c in string:
        h = ((h << 5) + h + ord(c)) & 0xffffffff
    return str(2147483647 & h)


# https://blog.csdn.net/zq1391345114/article/details/113815906
def get_sign(data):
    alphabet = string.ascii_lowercase + string.digits
    prefix = ''.join(random.choices(alphabet, k=random.randint(10, 16)))
    digest = hashlib.md5(('CJBPACrRuNy7' + data).encode('utf-8')).hexdigest()
    return 'zza' + prefix + digest


def client_request(udid, login_type, payload, *, auth=None):
    """Send a request with the QQ Music client identity used for QR login."""
    comm = {
        'ct': 11, 'cv': 13020508, 'v': 13020508, 'chid': '10003505',
        'tmeAppID': 'qqmusic', 'tmeLoginType': login_type,
        'udid': udid, 'OpenUDID': udid, 'os_ver': '14',
    }
    if auth:
        comm.update(qq=auth['musicid'], authst=auth['musickey'])
    body = json.dumps({'comm': comm, **payload}, separators=(',', ':'))
    resp = requests.post(
        MUSIC_URL, params={'sign': get_sign(body)}, data=body.encode('utf-8'),
        headers={'Content-Type': 'application/json', 'Referer': 'https://y.qq.com/',
                 'User-Agent': 'okhttp/4.12.0'},
        timeout=10, allow_redirects=False,
    )
    resp.raise_for_status()
    root = resp.json()
    if not isinstance(root, dict):
        raise QQIOError('Invalid QQ Music response')
    return root


def login_request(udid, login_type, params, *, qq_connect=False, auth=None):
    """Exchange a confirmed login code or renew an existing QQ Music session."""
    request = {
        'module': ('QQConnectLogin.LoginServer' if qq_connect
                   else 'music.login.LoginServer'),
        'method': 'QQLogin' if qq_connect else 'Login',
        'param': params,
    }
    root = client_request(udid, login_type, {'req': request}, auth=auth)
    if not isinstance(root.get('req', root), dict):
        raise QQIOError('Invalid QQ Music login response')
    result = root.get('req', root)
    if root.get('code', 0) or result.get('code', 0):
        raise QQIOError('QQ Music login failed (code {})'.format(
            root.get('code') or result.get('code')))
    data = result.get('data')
    if (not isinstance(data, dict) or not isinstance(data.get('musickey'), str)
            or not data['musickey'].strip()):
        raise QQIOError('Missing QQ Music credentials')
    return data
