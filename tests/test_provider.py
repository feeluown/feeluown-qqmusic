import json
import os
from unittest.mock import Mock, patch

import pytest

from feeluown.library import BriefSongModel, NoUserLoggedIn, UserModel

from fuo_qqmusic import provider
from fuo_qqmusic.api import API
from fuo_qqmusic.excs import QQIOError
from fuo_qqmusic.provider import QQProvider


def _read_json_fixture(path):
    path = os.path.join('data/fixtures', path)
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return data


@pytest.fixture
def album_3913679():
    return _read_json_fixture('album_3913679.json')


@pytest.mark.parametrize(('locale', 'name'), [
    ('zh-CN', 'QQ音乐'),
    ('en_US', 'QQ Music'),
    ('ja_JP', 'QQ音楽'),
])
def test_provider_name(locale, name, monkeypatch):
    pytest.importorskip('feeluown.i18n')
    from fuo_qqmusic import i18n

    monkeypatch.setattr(i18n, '_DEFAULT_LOCALE', locale)
    monkeypatch.setattr(i18n, '_l10n', None)
    assert provider.name == name


def test_provider_name_without_i18n():
    with patch('fuo_qqmusic.provider.find_spec', return_value=None):
        assert provider.name == 'QQ 音乐'


def test_provider_album_get(album_3913679):
    patch.object(API, 'album_detail', return_value=album_3913679)
    album = provider.album_get('3913679')
    assert album.identifier == '3913679'


@pytest.mark.parametrize('sort', ['hot', 'recommended', 'latest'])
def test_provider_song_list_comments(sort):
    provider = QQProvider()
    song = BriefSongModel(identifier='97773', source='qqmusic')
    comment_data = {
        'CmId': 'comment-1', 'EncryptUin': 'user-1', 'Nick': 'Listener',
        'Content': 'A great song', 'PraiseNum': 42, 'PubTime': 1730000000,
    }
    with patch.object(provider.api, 'get_comments', return_value=[comment_data]) as api:
        comments = provider.song_list_comments(song, sort=sort, limit=3)

    api.assert_called_once_with('97773', sort=sort, limit=3)
    comment, = comments
    assert comment.identifier == 'comment-1'
    assert comment.source == 'qqmusic'
    assert comment.user.identifier == 'user-1'
    assert comment.user.name == 'Listener'
    assert comment.content == 'A great song'
    assert comment.liked_count == 42
    assert comment.time == 1730000000
    assert comment.parent is None


def test_provider_song_list_comments_empty():
    provider = QQProvider()
    song = BriefSongModel(identifier='97773', source='qqmusic')
    with patch.object(provider.api, 'get_comments', return_value=[]):
        assert provider.song_list_comments(song) == []


@pytest.fixture
def favorites():
    qq = QQProvider()
    qq.api = Mock(spec=API)
    user = UserModel(source='qqmusic', identifier='17', name='Listener')
    user.cache_set('fav_pid', '78')
    qq.auth(user)
    qq.api.playlist_detail.return_value = {
        'dirid': 201, 'owndir': 1, 'songids': '123,456,', 'total_song_num': 2,
        'songlist': [{'id': 123}],
    }
    return qq


def test_favorite_song_by_exact_id(favorites):
    song = BriefSongModel(source='qqmusic', identifier='456')
    assert favorites.current_user_fav_has_song(song)
    favorites.api.playlist_detail.assert_called_once_with(78, limit=1)
    assert not favorites.current_user_fav_has_song(
        BriefSongModel(source='qqmusic', identifier='45')
    )


def test_favorite_song_changes(favorites):
    old = BriefSongModel(source='qqmusic', identifier='456')
    new = BriefSongModel(source='qqmusic', identifier='45')
    assert favorites.current_user_fav_add_song(old)
    assert favorites.current_user_fav_remove_song(new)
    favorites.api.playlist_add_songs.assert_not_called()
    favorites.api.playlist_remove_songs.assert_not_called()

    favorites.api.playlist_add_songs.return_value = True
    favorites.api.playlist_remove_songs.return_value = False
    assert favorites.current_user_fav_add_song(new)
    assert not favorites.current_user_fav_remove_song(old)
    favorites.api.playlist_add_songs.assert_called_once_with(201, ['45'], tid=78)
    favorites.api.playlist_remove_songs.assert_called_once_with(201, ['456'], tid=78)


def test_favorite_song_empty_or_incomplete(favorites):
    song = BriefSongModel(source='qqmusic', identifier='1')
    info = favorites.api.playlist_detail.return_value
    info.update(songids='', total_song_num=0)
    assert not favorites.current_user_fav_has_song(song)
    info['total_song_num'] = 1
    with pytest.raises(QQIOError):
        favorites.current_user_fav_has_song(song)
    del info['songids']
    with pytest.raises(QQIOError):
        favorites.current_user_fav_add_song(song)
    favorites.api.playlist_add_songs.assert_not_called()


def test_favorite_song_requires_an_owned_playlist(favorites):
    favorites.api.playlist_detail.return_value['owndir'] = 0
    with pytest.raises(NoUserLoggedIn):
        favorites.current_user_fav_remove_song(
            BriefSongModel(source='qqmusic', identifier='123')
        )
    favorites.api.playlist_remove_songs.assert_not_called()


def test_favorite_song_rejects_wrong_provider_and_logged_out(favorites):
    with pytest.raises(ValueError):
        favorites.current_user_fav_add_song(
            BriefSongModel(source='other', identifier='123')
        )
    favorites.auth(None)
    with pytest.raises(NoUserLoggedIn):
        favorites.current_user_fav_remove_song(
            BriefSongModel(source='qqmusic', identifier='123')
        )
    favorites.api.playlist_detail.assert_not_called()
