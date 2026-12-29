"""QQ Music QR authorization, following FeelUOwn/FuoEvolve#315."""

import re
import time
from enum import Enum
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import requests

from .excs import QQIOError
from .login import QQ, WECHAT, Session, device_id
from .protocol import djb2, login_request

WX_APP_ID = 'wx48db31d50e334801'
WX_ORIGIN = 'https://open.weixin.qq.com'
QQ_ORIGIN = 'https://ssl.ptlogin2.qq.com'
QQ_HEADERS = {'Referer': 'https://xui.ptlogin2.qq.com/'}
QQ_APP_ID = '716027609'
QQ_CLIENT = '100497308'
QQ_JUMP = 'https://graph.qq.com/oauth2.0/login_jump'
REDIRECT = ('https://y.qq.com/portal/wx_redirect.html?'
            'login_type={}&surl=https://y.qq.com/')


class Status(Enum):
    WAITING = 'waiting'
    SCANNED = 'scanned'
    EXPIRED = 'expired'
    DENIED = 'denied'


def _get(url, **kwargs):
    response = requests.get(url, timeout=10, allow_redirects=False, **kwargs)
    response.raise_for_status()
    return response


class WeChatLogin:
    def create(self):
        page = _get(WX_ORIGIN + '/connect/qrconnect', params={
            'appid': WX_APP_ID, 'redirect_uri': REDIRECT.format(2),
            'response_type': 'code', 'scope': 'snsapi_login', 'state': uuid4().hex,
            'href': 'https://y.qq.com/mediastyle/music_v17/src/css/'
                    'popup_wechat.css#wechat_redirect',
        })
        match = re.search(r'(?:uuid=|/connect/qrcode/)([\w-]+)', page.text)
        if not match:
            raise QQIOError('Missing WeChat QR identifier')
        self.identifier = match[1]
        response = _get(WX_ORIGIN + '/connect/qrcode/' + self.identifier,
                        headers={'Referer': WX_ORIGIN + '/connect/qrconnect'})
        return response.content

    def poll(self):
        try:
            resp = _get('https://lp.open.weixin.qq.com/connect/l/qrconnect',
                        params={'uuid': self.identifier, '_': int(time.time() * 1000)},
                        headers={'Referer': WX_ORIGIN + '/'})
        except requests.ReadTimeout:
            # The endpoint uses long polling while waiting for a scan.
            return Status.WAITING
        match = re.search(r'window\.wx_errcode\s*=\s*(\d+)', resp.text)
        if not match:
            raise QQIOError('Invalid WeChat scan response')
        code = int(match[1])
        states = {408: Status.WAITING, 404: Status.SCANNED, 402: Status.EXPIRED,
                  403: Status.DENIED}
        if code in states:
            return states[code]
        auth = re.search(r"""window\.wx_code\s*=\s*['"]([^'"]+)['"]""", resp.text)
        if code != 405 or not auth:
            raise QQIOError('WeChat authorization failed')
        udid = device_id()
        data = login_request(udid, WECHAT, {'code': auth[1], 'strAppid': WX_APP_ID})
        return Session.from_login(data, WECHAT, udid)


class QQLogin:
    def create(self):
        response = _get(QQ_ORIGIN + '/ptqrshow', headers=QQ_HEADERS, params={
            'appid': QQ_APP_ID, 'e': 2, 'l': 'M', 's': 3, 'd': 72, 'v': 4,
            't': time.time(), 'daid': 383, 'pt_3rd_aid': QQ_CLIENT,
        })
        self.qrsig = response.cookies.get('qrsig')
        if not self.qrsig:
            raise QQIOError('Missing QQ QR identifier')
        return response.content

    def poll(self):
        response = _get(QQ_ORIGIN + '/ptqrlogin', headers=QQ_HEADERS,
                        cookies={'qrsig': self.qrsig}, params={
                            'u1': QQ_JUMP, 'ptqrtoken': djb2(self.qrsig, seed=0),
                            'ptredirect': 0, 'h': 1, 't': 1, 'g': 1, 'from_ui': 1,
                            'ptlang': 2052, 'action': f'0-0-{int(time.time() * 1000)}',
                            'js_ver': '20102616', 'js_type': 1, 'pt_uistyle': 40,
                            'aid': QQ_APP_ID, 'daid': 383, 'pt_3rd_aid': QQ_CLIENT,
                            'has_onekey': 1,
                        })
        fields = re.findall(r"'((?:\\.|[^'])*)'", response.text)
        if not response.text.strip().startswith('ptuiCB(') or len(fields) < 3:
            raise QQIOError('Invalid QQ scan response')
        states = {'66': Status.WAITING, '67': Status.SCANNED, '65': Status.EXPIRED,
                  '68': Status.DENIED}
        if fields[0] in states:
            return states[fields[0]]
        if fields[0] != '0':
            raise QQIOError('QQ authorization failed')
        return self._authorize(fields[2])

    def _authorize(self, redirect):
        # Only send the confirmation to QQ Connect, never an arbitrary callback.
        query = parse_qs(urlsplit(redirect).query)
        if not query.get('uin') or not query.get('ptsigx'):
            raise QQIOError('Missing QQ authorization parameters')
        check = _get('https://ssl.ptlogin2.graph.qq.com/check_sig', headers=QQ_HEADERS,
                     params={
                         'uin': query['uin'][0], 'ptsigx': query['ptsigx'][0],
                         'pttype': 1, 'service': 'ptqrlogin', 'nodirect': 0,
                         's_url': QQ_JUMP, 'ptlang': 2052, 'ptredirect': 100,
                         'aid': QQ_APP_ID, 'daid': 383, 'j_later': 0,
                         'low_login_hour': 0, 'regmaster': 0, 'pt_login_type': 3,
                         'pt_aid': 0, 'pt_aaid': 16, 'pt_light': 0,
                         'pt_3rd_aid': QQ_CLIENT,
                     })
        cookies = check.cookies.get_dict()
        if not cookies.get('p_skey'):
            raise QQIOError('QQ Connect did not confirm the login')
        state = uuid4().hex
        response = requests.post(
            'https://graph.qq.com/oauth2.0/authorize', cookies=cookies, data={
                'response_type': 'code', 'client_id': QQ_CLIENT,
                'redirect_uri': REDIRECT.format(1),
                'scope': 'get_user_info',
                'state': state, 'switch': '', 'from_ptlogin': 1, 'src': 1,
                'update_auth': 1, 'openapi': '1010_1030',
                'g_tk': djb2(cookies['p_skey']),
                'auth_time': int(time.time() * 1000), 'ui': str(uuid4()),
            }, headers={'Referer': 'https://graph.qq.com/'},
            timeout=10, allow_redirects=False,
        )
        response.raise_for_status()
        location = urlsplit(response.headers.get('Location', ''))
        params = parse_qs(location.query)
        if (location.scheme != 'https' or location.hostname != 'y.qq.com'
                or not params.get('code') or params.get('state') != [state]):
            raise QQIOError('Invalid QQ Music authorization response')
        udid = device_id()
        data = login_request(udid, QQ, {'code': params['code'][0]}, qq_connect=True)
        return Session.from_login(data, QQ, udid)
