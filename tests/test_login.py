import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests
from feeluown.library import BriefSongModel

from fuo_qqmusic import login
from fuo_qqmusic.api import API, CodeShouldBe0
from fuo_qqmusic.excs import QQIOError
from fuo_qqmusic.login import QQ, WECHAT, Session
from fuo_qqmusic.protocol import djb2
from fuo_qqmusic.provider import QQProvider


USER = SimpleNamespace(identifier='10086', name='Listener')
NOW = 1800000000
PROFILE = {
    'creator': {'nick': USER.name, 'uin': 0, 'headpic': '', 'encrypt_uin': 'test'},
    'mymusic': [{'type': 1, 'id': '78'}],
    'mydiss': {'list': []},
}


@pytest.fixture(autouse=True)
def account_file(tmp_path, monkeypatch):
    path = tmp_path / 'account.json'
    monkeypatch.setattr(login, 'USER_INFO_FILE', str(path))
    monkeypatch.setattr(login.time, 'time', lambda: NOW)
    monkeypatch.setattr(requests, 'get', Mock(side_effect=AssertionError))
    monkeypatch.setattr(requests, 'post', Mock(side_effect=AssertionError))
    return path


def make_session(channel=WECHAT, remaining=3600):
    return Session.from_login({
        'musicid': int(USER.identifier), 'musickey': 'current',
        'refresh_key': 'renew', 'refresh_token': 'token', 'openid': 'openid',
        'access_token': 'access', 'unionid': 'union',
        'musickeyCreateTime': NOW - 259200 + remaining, 'keyExpiresIn': 259200,
    }, channel, 'device')


def reply(body):
    result = Mock()
    result.json.return_value = body
    return result


def renewed():
    return reply({'req': {'code': 0, 'data': {
        'musickey': 'rotated', 'refresh_key': 'next',
    }}})


@pytest.mark.parametrize('channel', [WECHAT, QQ])
def test_restore_renews_and_rotates_credentials_before_profile(channel, account_file):
    make_session(channel).save(USER)
    requests.post.side_effect = [renewed()]
    profile = dict(PROFILE, mymusic=[
        {'type': 5, 'id': '0'}, {'type': 1, 'id': '78'}, {'type': 2, 'id': '0'},
    ])
    requests.get.side_effect = [reply({'code': 0, 'data': profile})]
    provider = QQProvider()
    assert provider.auto_login()
    assert provider.get_current_user().identifier == USER.identifier
    assert provider.current_user_list_playlists()[0].identifier == '78'
    request = json.loads(requests.post.call_args.kwargs['data'])
    assert request['comm']['udid'] == 'device'
    params = request['req']['param']
    assert params['loginMode'] == 2
    assert params['refresh_key'] == 'renew'
    if channel == WECHAT:
        assert params['str_musicid'] == USER.identifier
        assert params['unionid'] == 'union'
    else:
        assert params['musicid'] == int(USER.identifier)
        assert params['access_token'] == 'access'
    cookies = requests.get.call_args.kwargs['cookies']
    assert cookies['qqmusic_key'] == cookies['qm_keyst'] == 'rotated'
    params = requests.get.call_args.kwargs['params']
    assert params['g_tk'] == params['g_tk_new_20200303'] == djb2('rotated')
    assert not {'refresh_key', 'refresh_token', 'access_token'} & cookies.keys()
    saved = Session.load()
    assert saved.credentials['refresh_key'] == 'next'
    assert saved.credentials['refresh_token'] == 'token'
    assert saved.credentials['musickeyCreateTime'] == NOW
    assert saved.cookies == cookies
    assert login.device_id() == 'device'
    if os.name == 'posix':
        assert stat.S_IMODE(account_file.stat().st_mode) == 0o600


def test_plain_cookie_account_survives_upgrade(account_file):
    old = {'identifier': USER.identifier, 'name': USER.name,
           'cookies': {'wxuin': 'o10086', 'qqmusic_key': 'web'}}
    account_file.write_text(json.dumps(old))
    requests.get.side_effect = [reply({'code': 0, 'data': PROFILE})]
    provider = QQProvider()
    assert provider.auto_login()
    assert provider.get_current_user().identifier == '10086'
    assert provider.current_user_list_playlists()[0].identifier == '78'
    assert json.loads(account_file.read_text()) == old
    assert requests.get.call_args.kwargs['cookies'] == old['cookies']
    requests.post.assert_not_called()


def test_favorite_lookup_uses_the_profile_entry_type():
    profile = dict(PROFILE, mymusic=[
        {'type': 5, 'id': '93'}, {'type': 1, 'id': '78'}, {'type': 2, 'id': '0'},
    ])
    requests.get.side_effect = [
        reply({'code': 0, 'data': profile}),
        reply({'code': 0, 'cdlist': [{
            'dirid': 201, 'owndir': 1, 'songids': '123,', 'total_song_num': 1,
        }]}),
    ]
    make_session(remaining=259200).save(USER)
    provider = QQProvider()
    assert provider.auto_login()
    song = BriefSongModel(source='qqmusic', identifier='123')
    assert provider.current_user_fav_has_song(song)
    assert requests.get.call_args.kwargs['params']['disstid'] == 78


@pytest.mark.parametrize('entries', [
    [], [{'type': 5, 'id': '93'}], [{'type': 1, 'id': '0'}],
])
def test_missing_favorites_does_not_break_login_or_target_another_list(entries):
    profile = dict(PROFILE, mymusic=entries, mydiss={
        'list': [{'dissid': 93, 'title': 'Another playlist'}],
    })
    requests.get.side_effect = [reply({'code': 0, 'data': profile})]
    make_session(remaining=259200).save(USER)
    provider = QQProvider()
    assert provider.auto_login()
    assert [p.identifier for p in provider.current_user_list_playlists()] == ['93']
    song = BriefSongModel(source='qqmusic', identifier='123')
    with pytest.raises(QQIOError):
        provider.current_user_fav_add_song(song)
    requests.get.assert_called_once()
    requests.post.assert_not_called()


@pytest.mark.parametrize('channel', [QQ, WECHAT])
@pytest.mark.parametrize('add', [True, False])
def test_favorites_use_the_renewed_session_and_both_ids(channel, add):
    api = API(session=make_session(channel))
    requests.post.side_effect = [
        renewed(),
        reply({'code': 0, 'req_0': {'code': 0, 'data': {'retCode': 0}}}),
    ]
    change = api.playlist_add_songs if add else api.playlist_remove_songs
    assert change(201, ['45'], tid=78)
    kwargs = requests.post.call_args.kwargs
    payload = json.loads(kwargs['data'])
    assert payload['comm']['tmeLoginType'] == channel
    assert payload['comm']['qq'] == USER.identifier
    assert payload['comm']['authst'] == 'rotated'
    assert payload['comm']['udid'] == 'device'
    assert payload['req_0'] == {
        'module': 'music.musicasset.PlaylistDetailWrite',
        'method': 'AddSonglist' if add else 'DelSonglist',
        'param': {'dirId': 201, 'tid': 78, 'bFmtUtf8': True,
                  'v_songInfo': [{'songId': 45, 'songType': 0}]},
    }
    assert not kwargs['allow_redirects']
    assert set(kwargs['params']) == {'sign'}
    assert b'refresh' not in kwargs['data']
    requests.get.assert_not_called()


@pytest.mark.parametrize('block', [
    {'code': 80105, 'data': {'retCode': 0}},
    {'code': 0, 'data': {'retCode': 1}},
    {'code': 0, 'data': {}},
])
def test_failed_favorite_write_is_not_repeated_or_reported_as_success(block):
    api = API(session=make_session(remaining=259200))
    requests.post.side_effect = [reply({'code': 0, 'req_0': block})]
    assert not api.playlist_add_songs(201, ['45'], tid=78)
    requests.post.assert_called_once()
    requests.get.assert_not_called()


def test_cookie_login_and_regular_playlists_keep_the_web_api():
    api = API(session=Session({'uin': '123', 'qqmusic_key': 'web'}))
    response = reply({'code': 0, 'req_0': {'code': 0, 'data': {'retCode': 0}}})
    requests.get.side_effect = [response, response]
    assert api.playlist_add_songs(201, ['45'], tid=78)
    api = API(session=make_session(remaining=259200))
    assert api.playlist_remove_songs(401, ['45'])
    params = json.loads(requests.get.call_args.kwargs['params']['data'])
    assert 'tid' not in params['req_0']['param']
    requests.post.assert_not_called()


def test_renewal_survives_multiple_restarts(monkeypatch):
    session = make_session(remaining=259200)
    session.save(USER)
    previous = 'renew'
    for index in range(1, 4):
        now = NOW + index * 259200
        monkeypatch.setattr(login.time, 'time', lambda: now)
        token = f'next-{index}'
        requests.post.side_effect = [reply({'req': {'code': 0, 'data': {
            'musickey': f'key-{index}', 'refresh_key': token,
        }}})]
        restored = Session.load()
        assert restored.cookies_for_request()['qqmusic_key'] == f'key-{index}'
        request = json.loads(requests.post.call_args.kwargs['data'])
        assert request['req']['param']['refresh_key'] == previous
        assert request['comm']['udid'] == 'device'
        previous = token
    assert requests.post.call_count == 3


def test_short_lifetime_does_not_refresh_on_every_request():
    session = Session.from_login({
        'musicid': USER.identifier, 'musickey': 'short', 'refresh_key': 'renew',
        'keyExpiresIn': 3600, 'musickeyCreateTime': '0',
    }, QQ, 'device')
    assert session.cookies_for_request()['qqmusic_key'] == 'short'
    requests.post.assert_not_called()


@pytest.mark.parametrize('payload', [
    {'req': None},
    {'req': {'code': 104401}},
    {'req': {'code': 0, 'data': {'musickey': 'wrong', 'musicid': 123}}},
])
def test_invalid_renewal_keeps_saved_account(payload):
    session = make_session()
    session.save(USER)
    requests.post.side_effect = [reply(payload)]
    assert session.cookies_for_request()['qqmusic_key'] == 'current'
    assert Session.load().credentials['refresh_key'] == 'renew'


def test_failed_account_verification_leaves_active_account_untouched(account_file):
    provider = QQProvider()
    previous = make_session()
    provider.activate_session(USER, previous)
    requests.get.side_effect = [reply({'code': 1000})]
    with pytest.raises(QQIOError):
        provider.verify_session(Session({'uin': '222', 'qqmusic_key': 'invalid'}))
    assert provider.api.session is previous
    assert provider.get_current_user() is USER
    assert Session.load().cookies == previous.cookies


def test_concurrent_requests_share_one_renewal():
    session = make_session(remaining=6 * 3600)
    rejected = session.cookies
    requests.post.side_effect = [renewed()]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(session.cookies_for_request, [None, rejected] * 6))
    assert all(c['qqmusic_key'] == 'rotated' for c in results)
    requests.post.assert_called_once()


def test_temporary_refresh_failure_keeps_the_token_and_backs_off(account_file):
    session = make_session()
    session.save(USER)
    requests.post.side_effect = requests.ConnectionError()
    assert session.cookies_for_request()['qqmusic_key'] == 'current'
    assert session.cookies_for_request()['qqmusic_key'] == 'current'
    assert Session.load().credentials == session.credentials
    requests.post.assert_called_once()


def test_old_session_cannot_overwrite_new_account():
    old = make_session()
    old.save(USER)
    replacement = Session({'uin': '222', 'qqmusic_key': 'other'})
    replacement.save(SimpleNamespace(identifier='222', name='other'))
    requests.post.side_effect = [renewed()]
    old.cookies_for_request()
    assert Session.load().cookies == replacement.cookies
    assert Session.load().credentials is None


@pytest.mark.parametrize('code', [1000, 104400, 104401])
def test_expiry_forces_one_refresh_and_rebuilds_the_request(code):
    api = API(session=make_session(remaining=7 * 3600))
    requests.get.side_effect = [
        reply({'code': 0, 'req_0': {'code': code}}),
        reply({'code': 0, 'req_0': {'code': 0}}),
    ]
    requests.post.side_effect = [renewed()]
    assert api.rpc({'req_0': {}})['req_0']['code'] == 0
    assert requests.get.call_count == 2
    requests.post.assert_called_once()
    for call, key in zip(requests.get.call_args_list, ['current', 'rotated']):
        assert call.kwargs['cookies']['qqmusic_key'] == key
        payload = json.loads(call.kwargs['params']['data'])
        assert int(payload['comm']['g_tk']) == int(djb2(key))


def test_second_expiry_is_not_retried():
    api = API(session=make_session(remaining=7 * 3600))
    requests.get.side_effect = [reply({'code': 1000}), reply({'code': 1000})]
    requests.post.side_effect = [renewed()]
    with pytest.raises(CodeShouldBe0):
        api.user_detail(USER.identifier)
    assert requests.get.call_count == 2
    requests.post.assert_called_once()


def test_non_auth_error_is_not_retried():
    api = API(session=make_session(remaining=7 * 3600))
    requests.get.side_effect = [reply({'code': 4000})]
    with pytest.raises(CodeShouldBe0):
        api.user_detail(USER.identifier)
    requests.get.assert_called_once()
    requests.post.assert_not_called()


def test_business_payload_code_is_not_a_login_rejection():
    api = API(session=make_session(remaining=7 * 3600))
    requests.get.side_effect = [reply({'code': 0, 'data': {'code': 1000}})]
    assert api.user_detail(USER.identifier) == {'code': 1000}
    requests.get.assert_called_once()
    requests.post.assert_not_called()


def test_save_error_keeps_previous_file(account_file):
    make_session().save(USER)
    previous = account_file.read_bytes()
    with patch('os.replace', side_effect=OSError), pytest.raises(OSError):
        Session({'uin': 'other'}).save(USER)
    assert account_file.read_bytes() == previous
    assert list(account_file.parent.iterdir()) == [account_file]
