import json
import os
from unittest.mock import patch

import pytest

from feeluown.library import BriefSongModel

from fuo_qqmusic import provider
from fuo_qqmusic.api import API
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
