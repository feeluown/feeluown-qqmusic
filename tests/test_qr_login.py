import json
from unittest.mock import Mock

import pytest
import requests

from fuo_qqmusic import login
from fuo_qqmusic.excs import QQIOError
from fuo_qqmusic.login import QQ, WECHAT, Session
from fuo_qqmusic.protocol import MUSIC_URL, djb2
from fuo_qqmusic.qr_login import QQLogin, Status, WeChatLogin


def response(text='', *, cookies=None, location=None, data=None):
    resp = requests.Response()
    resp.status_code = 302 if location else 200
    if location:
        resp.headers['Location'] = location
    resp.cookies.update(cookies or {})
    resp._content = (json.dumps(data) if data is not None else text).encode()
    return resp


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(login, 'USER_INFO_FILE', str(tmp_path / 'account.json'))
    monkeypatch.setattr(requests, 'get', Mock(side_effect=AssertionError))
    monkeypatch.setattr(requests, 'post', Mock(side_effect=AssertionError))


def login_response(uid):
    return response(data={'req': {'code': 0, 'data': {
        'musicid': uid, 'str_musicid': str(uid), 'musickey': 'music-key',
        'refresh_key': 'refresh-key', 'refresh_token': 'refresh-token',
    }}})


def test_wechat_qr_login(tmp_path):
    uid = 1152921504931223608
    requests.get.side_effect = [
        response('<img src="/connect/qrcode/wx-test-1">'),
        response('qr-image'),
        requests.ReadTimeout(),
        response("window.wx_errcode=408;window.wx_code='';"),
        response("window.wx_errcode=404;window.wx_code='';"),
        response("window.wx_errcode=405;window.wx_code='confirmed';"),
    ]
    requests.post.side_effect = [login_response(uid)]
    flow = WeChatLogin()
    assert flow.create() == b'qr-image'
    assert flow.poll() == Status.WAITING
    assert flow.poll() == Status.WAITING
    assert flow.poll() == Status.SCANNED
    session = flow.poll()
    assert isinstance(session, Session)
    assert session.cookies['wxuin'] == str(uid)
    assert session.cookies['login_type'] == '2'
    assert session.credentials['loginType'] == WECHAT
    assert session.credentials['refresh_key'] == 'refresh-key'
    assert requests.post.call_args.args == (MUSIC_URL,)
    assert json.loads(requests.post.call_args.kwargs['data'])['req']['param'][
        'code'] == 'confirmed'
    assert not (tmp_path / 'account.json').exists()


def test_qq_qr_login():
    requests.get.side_effect = [
        response('qr-image', cookies={'qrsig': 'test-sig'}),
        response("ptuiCB('66','0','','0','waiting','')"),
        response("ptuiCB('67','0','','0','scanned','')"),
        response("ptuiCB('0','0','https://ssl.ptlogin2.graph.qq.com/check_sig"
                 "?uin=10086&service=ptqrlogin&ptsigx=confirmed','0','ok','')"),
        response(cookies={'p_skey': 'connect-key'}),
    ]

    def post(url, *, data, allow_redirects, **kwargs):
        assert not allow_redirects
        if url == 'https://graph.qq.com/oauth2.0/authorize':
            assert data['scope'] == 'get_user_info'
            assert kwargs['cookies'] == {'p_skey': 'connect-key'}
            return response(location='https://y.qq.com/portal/wx_redirect.html'
                            '?code=confirmed&state=' + data['state'])
        assert url == MUSIC_URL
        assert 'cookies' not in kwargs
        assert json.loads(data)['req'] == {
            'module': 'QQConnectLogin.LoginServer', 'method': 'QQLogin',
            'param': {'code': 'confirmed'},
        }
        return login_response(10086)

    requests.post.side_effect = post
    flow = QQLogin()
    assert flow.create() == b'qr-image'
    assert flow.poll() == Status.WAITING
    assert requests.get.call_args.kwargs['params']['ptqrtoken'] == djb2('test-sig', 0)
    assert flow.poll() == Status.SCANNED
    session = flow.poll()
    assert session.cookies['uin'] == '10086'
    assert 'wxuin' not in session.cookies
    assert session.cookies['login_type'] == '1'
    assert session.credentials['loginType'] == QQ


@pytest.mark.parametrize('status, wx, qq', [
    (Status.EXPIRED, 402, 65),
    (Status.DENIED, 403, 68),
])
def test_expired_and_declined_codes_are_not_exchanged(status, wx, qq):
    requests.get.side_effect = [
        response(f"window.wx_errcode={wx};window.wx_code='';"),
        response(f"ptuiCB('{qq}','0','','0','','')"),
    ]
    wechat = WeChatLogin()
    wechat.identifier = 'test'
    qq_login = QQLogin()
    qq_login.qrsig = 'test'
    assert wechat.poll() == status
    assert qq_login.poll() == status
    requests.post.assert_not_called()


@pytest.mark.parametrize('location', [
    'https://y.qq.com/portal/wx_redirect.html?code=wrong&state=other',
    'https://invalid.example/?code=wrong',
])
def test_qq_rejects_unexpected_authorization_response(location):
    requests.get.side_effect = [response(cookies={'p_skey': 'test'})]
    requests.post.side_effect = [response(location=location)]
    with pytest.raises(QQIOError):
        QQLogin()._authorize('https://ssl.ptlogin2.graph.qq.com/check_sig'
                             '?uin=10086&ptsigx=confirmed')
    assert requests.post.call_count == 1
