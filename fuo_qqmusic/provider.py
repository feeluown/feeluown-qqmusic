import logging
from importlib.util import find_spec
from threading import Lock
from typing import List, Optional, Protocol

from marshmallow import ValidationError
from requests import RequestException

from feeluown.excs import ModelNotFound, NoUserLoggedIn
from feeluown.library import (
    AbstractProvider,
    BriefSongModel,
    BriefPlaylistModel,
    BriefUserModel,
    PlaylistModel,
    Collection,
    CollectionType,
    CommentModel,
    ProviderV2,
    ProviderFlags as PF,
    SupportsSongGet,
    SupportsSongMultiQuality,
    SupportsSongMV,
    VideoModel,
    LyricModel,
    SupportsCurrentUser,
    SupportsVideoGet,
    SupportsSongLyric,
    SupportsAlbumGet,
    SupportsAlbumSongsReader,
    SupportsArtistGet,
    SupportsPlaylistGet,
    SupportsPlaylistSongsReader,
    SupportsRecACollectionOfSongs,
    SupportsCurrentUserDislikeSongsReader,
    SupportsCurrentUserDislikeAddSong,
    SupportsCurrentUserDislikeRemoveSong,
    SimpleSearchResult,
    SearchType,
    ModelState,
    ModelType,
)
from feeluown.media import Media, Quality
from feeluown.utils.dispatch import Signal
from feeluown.utils.reader import create_reader, SequentialReader
from .api import API
from .login import Session
from .excs import QQIOError


logger = logging.getLogger(__name__)
UNFETCHED_MEDIA = object()
SOURCE = "qqmusic"


class Supports(
    SupportsSongGet,
    SupportsSongMultiQuality,
    SupportsSongMV,
    SupportsCurrentUser,
    SupportsVideoGet,
    SupportsSongLyric,
    SupportsAlbumGet,
    SupportsArtistGet,
    SupportsPlaylistGet,
    SupportsPlaylistSongsReader,
    SupportsRecACollectionOfSongs,
    SupportsAlbumSongsReader,
    SupportsCurrentUserDislikeSongsReader,
    SupportsCurrentUserDislikeAddSong,
    SupportsCurrentUserDislikeRemoveSong,
    Protocol,
):
    pass


class QQProvider(AbstractProvider, ProviderV2):

    class meta:
        identifier = "qqmusic"
        name = "QQ 音乐"
        flags = {
            ModelType.song: PF.similar,
            ModelType.none: PF.current_user,
        }

    def __init__(self):
        super().__init__()
        self.api = API()
        self._restore_lock = Lock()
        self.current_user_changed = Signal()

    def _(self) -> Supports:
        return self

    @property
    def identifier(self):
        return "qqmusic"

    @property
    def name(self):
        if find_spec('feeluown.i18n') is None:  # FeelUOwn < 5.1
            return self.meta.name

        from .i18n import t
        return t('provider-name')

    def auto_login(self):
        # Startup and the login dialog may both request a restore.
        with self._restore_lock:
            if self.has_current_user():
                return True
            previous_api = self.api
            session = Session.load()
            if not session.cookies:
                return False
            try:
                user = self.verify_session(session)
            except RequestException:
                logger.info('Could not restore the QQ Music session')
                return False
            if self.api is previous_api:
                self.activate_session(user, session, save=False)
            return self.has_current_user()

    def verify_session(self, session):
        # A cancelled scan or a failed login must not change the active account.
        if not isinstance(session.cookies, dict):
            raise QQIOError('Missing QQ Music cookies')
        uid = API.get_uin_from_cookies(session.cookies)
        if not uid:
            raise QQIOError('Missing QQ Music account')
        try:
            return self._load_user(API(session=session, timeout=10), uid)
        except (ValidationError, ValueError, KeyError, IndexError) as exc:
            raise QQIOError('Invalid QQ Music profile') from exc

    def activate_session(self, user, session, *, save=True):
        if save:
            session.save(user)
        self.api = API(session=session)
        self.auth(user)
        self.current_user_changed.emit(user)

    def use_model_v2(self, mtype):
        return mtype in (
            ModelType.song,
            ModelType.album,
            ModelType.artist,
            ModelType.playlist,
        )

    def song_get(self, identifier):
        data = self.api.song_detail(identifier)
        return _deserialize(data, QQSongSchema)

    def song_get_mv(self, song):
        mv_id = self._model_cache_get_or_fetch(song, "mv_id")
        if mv_id == 0:
            return None
        video = self.video_get(mv_id)
        # mv 的名字是空的
        video.title = song.title
        return video

    def song_get_lyric(self, song):
        mid = self._model_cache_get_or_fetch(song, "mid")
        content = self.api.get_lyric_by_songmid(mid)
        return LyricModel(identifier=mid, source=SOURCE, content=content)

    def video_get(self, identifier):
        data = self.api.get_mv(identifier)
        if not data:
            raise ModelNotFound(f"mv:{identifier} not found")
        fhd = hd = sd = ld = None
        for file in data["mp4"]:
            if not file["url"]:
                continue
            file_type = file["filetype"]
            url = file["freeflow_url"][0]
            if file_type == 40:
                fhd = url
            elif file_type == 30:
                hd = url
            elif file_type == 20:
                sd = url
            elif file_type == 10:
                ld = url
            elif file_type == 0:
                pass
            else:
                logger.warning("There exists another quality:%s mv.",
                               str(file_type))
        q_url_mapping = dict(fhd=fhd, hd=hd, sd=sd, ld=ld)
        video = VideoModel(
            identifier=identifier,
            source=SOURCE,
            title="未知名字",
            artists=[],
            duration=1,
            cover="",
        )
        video.cache_set("q_url_mapping", q_url_mapping, ttl=3600)
        return video

    def video_get_media(self, video, quality):
        q_media_mapping = self._model_cache_get_or_fetch(video,
                                                         "q_url_mapping",
                                                         ttl=3600)
        return Media(q_media_mapping[quality.value])

    def video_list_quality(self, video):
        q_media_mapping = self._model_cache_get_or_fetch(video,
                                                         "q_url_mapping",
                                                         ttl=3600)
        return [Quality.Video(k) for k, v in q_media_mapping.items() if v]

    def song_list_quality(self, song) -> List[Quality.Audio]:
        """List all possible qualities

        Please ensure all the qualities are valid. `song_get_media(song, quality)`
        must not return None with a valid quality.
        """
        return list(self._song_get_q_media_mapping(song))

    def song_list_hot_comments(self, song):
        logger.info(
            f'Fetching hot comments for song: {song.title}({song.identifier})')
        data = self.api.get_comment(song.identifier)
        hot_comments_data = data["hot_comment"]["commentlist"]
        hot_comments = []
        for comment_data in hot_comments_data:
            user = BriefUserModel(
                identifier='',
                source=SOURCE,
                name=comment_data['nick'],
                state=ModelState.not_exists,
            )
            comment = CommentModel(identifier=str(comment_data["commentid"]),
                                   source=SOURCE,
                                   user=user,
                                   content=comment_data["rootcommentcontent"],
                                   liked_count=comment_data["praisenum"],
                                   time=comment_data["time"],
                                   parent=None,
                                   root_comment_id=str(
                                       comment_data["rootcommentcontent"]))
            hot_comments.append(comment)
        return hot_comments

    def song_list_comments(self, song, *, sort: str = 'hot', limit=10):
        comments = self.api.get_comments(song.identifier, sort=sort, limit=limit)
        return [CommentModel(
            identifier=comment['CmId'],
            source=SOURCE,
            user=BriefUserModel(
                identifier=comment['EncryptUin'],
                source=SOURCE,
                name=comment['Nick'],
                state=ModelState.not_exists,
            ),
            content=comment['Content'],
            liked_count=comment['PraiseNum'],
            time=comment['PubTime'],
        ) for comment in comments]

    def song_get_media(self, song, quality: Quality.Audio) -> Optional[Media]:
        """Get song's media by a specified quality

        :return: when quality is invalid, return None
        """
        q_media_mapping = self._song_get_q_media_mapping(song)
        quality_suffix = self._model_cache_get_or_fetch(song, "quality_suffix")
        mid = self._model_cache_get_or_fetch(song, "mid")
        media_id = self._model_cache_get_or_fetch(song, "media_id")
        media = q_media_mapping.get(quality)
        if media is UNFETCHED_MEDIA:
            for q, t, b, s in quality_suffix:
                if quality == Quality.Audio(q):
                    url = self.api.get_song_url_v2(mid, media_id, t)
                    if url:
                        media = Media(url, bitrate=b, format=s)
                        q_media_mapping[quality] = media
                    else:
                        media = None
                        q_media_mapping[quality] = None
                    break
            else:
                media = None
        return media

    def _song_get_q_media_mapping(self, song):
        q_media_mapping, exists = song.cache_get("q_media_mapping")
        if exists is True:
            return q_media_mapping
        # FIXME: 三个字段应该合并成一个字段。现在看这三行代码，就很疑惑，
        # 并且容易担心会触发三个请求。而这三个字段其实可以一次性拿到。
        quality_suffix = self._model_cache_get_or_fetch(song, "quality_suffix")
        mid = self._model_cache_get_or_fetch(song, "mid")
        media_id = self._model_cache_get_or_fetch(song, "media_id")
        q_media_mapping = {}
        # 注：self.quality_suffix 这里可能会触发一次网络请求
        for idx, (q, t, b, s) in enumerate(quality_suffix):
            url = self.api.get_song_url_v2(mid, media_id, t)
            if url:
                q_media_mapping[Quality.Audio(q)] = Media(url,
                                                          bitrate=b,
                                                          format=s)
                # 一般来说，高品质有权限 低品质也会有权限，减少网络请求。
                # 这里把值设置为 UNFETCHED_MEDIA，作为一个标记。
                for i in range(idx + 1, len(quality_suffix)):
                    q_media_mapping[Quality.Audio(
                        quality_suffix[i][0])] = UNFETCHED_MEDIA
                break
        # 根据过去经验，url 一段时间之后会过期。
        # 具体多久，不是很清楚。
        song.cache_set("q_media_mapping", q_media_mapping, ttl=3600)
        return q_media_mapping

    def artist_get(self, identifier):
        data_mid = self.api.artist_songs(int(identifier), 1, 0)["singerMid"]
        data_artist = self.api.artist_detail(data_mid)
        artist = _deserialize(data_artist, QQArtistSchema)
        return artist

    def artist_create_songs_rd(self, artist):
        return create_g(self.api.artist_songs, int(artist.identifier),
                        _ArtistSongSchema)

    def artist_create_albums_rd(self, artist):
        return create_g(self.api.artist_albums, int(artist.identifier),
                        _BriefAlbumSchema)

    def album_get(self, identifier):
        data_album = self.api.album_detail(int(identifier))
        if data_album is None:
            raise ModelNotFound
        album = _deserialize(data_album, QQAlbumSchema)
        return album

    def album_create_songs_rd(self, album):
        album = self.album_get(album.identifier)
        return create_reader(album.songs)

    def user_get(self, identifier):
        return self._load_user(self.api, identifier)

    @staticmethod
    def _load_user(api, identifier):
        data = api.user_detail(identifier)
        # 假设使用微信登陆，从网页拿到 cookie，cookie 里面的 uin 是正确的，
        # 而这个接口返回的 uin 则可能是 0，因此手动重置一下。
        data["creator"]["uin"] = identifier
        return _deserialize(data, QQUserSchema)

    def playlist_get(self, identifier):
        data = self.api.playlist_detail(int(identifier), limit=1000)
        return _deserialize(data, QQPlaylistSchema)

    def playlist_add_song(self, playlist, song):
        # FIXME: 目前 playlist 相关接口用的都是 diss 结构体，而这里需要一个 dirid。
        # 平台方也提供了 dir 相关的接口，我大胆猜测，diss 是一套老接口。
        playlist._cache.pop("songs", None)
        dirid = self._get_dirid_by_playlist_id(playlist.identifier)
        return self.api.playlist_add_songs(dirid, [song.identifier])

    def playlist_remove_song(self, playlist, song):
        playlist._cache.pop("songs", None)
        dirid = self._get_dirid_by_playlist_id(playlist.identifier)
        return self.api.playlist_remove_songs(dirid, [song.identifier])

    def _get_dirid_by_playlist_id(self, playlist_id):
        data = self.api.playlist_detail(int(playlist_id), limit=1)
        return data["dirid"]

    def playlist_create_songs_rd(self, playlist):
        songs = self._model_cache_get_or_fetch(playlist, "songs")
        return create_reader(songs)

    def __rec_hot_playlists(self):
        user = self.get_current_user()
        if user is None:
            return []
        # pids = self.api.get_recommend_playlists_ids()
        # rec_playlists = [QQPlaylistModel.get(pid) for pid in pids]
        playlists = self.api.recommend_playlists()
        for pl in playlists:
            pl["dissid"] = pl["content_id"]
            pl["dissname"] = pl["title"]
            pl["logo"] = pl["cover"]
        return [
            _deserialize(playlist, QQPlaylistSchema) for playlist in playlists
        ]

    def rec_list_daily_songs(self):
        # TODO: cache API result
        feed = self.api.get_recommend_feed()
        card = None
        for shelf_ in feed['v_shelf']:
            if 'moduleID' not in shelf_['extra_info']:
                for batch in shelf_['v_niche']:
                    for card in batch['v_card']:
                        if (card['extra_info'].get(
                                'moduleID', '').startswith('recforyou') and
                                card['jumptype'] == 10014):  # 10014 -> playlist
                            card = card
                            break
        if card is None:
            logger.warning("No daily songs found")
            return []
        playlist_id = card['id']
        playlist = self.playlist_get(playlist_id)
        return self.playlist_create_songs_rd(playlist).readall()

    def rec_list_daily_playlists(self):
        # TODO: cache API result
        feed = self.api.get_recommend_feed()
        shelf = None
        for shelf_ in feed['v_shelf']:
            # I guess 10046 means 'song'.
            if shelf_['extra_info'].get('moduleID', '').startswith('playlist'):
                shelf = shelf_
                break
        if shelf is None:
            return []
        playlists = []
        for batch in shelf['v_niche']:
            for card in batch['v_card']:
                if card['jumptype'] == 10014:  # 10014->playlist
                    playlists.append(
                        PlaylistModel(
                            identifier=str(card['id']),
                            source=SOURCE,
                            name=card['title'],
                            cover=card['cover'],
                            description=card['miscellany']['rcmdtemplate'],
                            play_count=card['cnt']))
        return playlists

    def rec_a_collection_of_songs(self):
        # TODO: cache API result
        feed = self.api.get_recommend_feed()
        shelf = None
        for shelf_ in feed['v_shelf']:
            # I guess 10046 means 'song'.
            if int(shelf_['miscellany'].get('jumptype', 0)) == 10046:
                shelf = shelf_
                break
        if shelf is None:
            return Collection(name='',
                              type_=CollectionType.only_songs,
                              models=[],
                              description='')
        title = shelf['title_content'] or shelf['title_template']
        song_ids = []
        for batch in shelf['v_niche']:
            for card in batch['v_card']:
                if card['jumptype'] == 10046:
                    song_id = int(card['id'])
                    if song_id not in song_ids:
                        song_ids.append(song_id)

        tracks = self.api.batch_song_details(song_ids)
        return Collection(
            name=title,
            type_=CollectionType.only_songs,
            models=[_deserialize(track, QQSongSchema) for track in tracks],
            description='')

    def current_user_list_radio_songs(self, count):
        songs_data = self.api.get_radio_music(count)
        return [_deserialize(s, QQSongSchema) for s in songs_data]

    def current_user_list_playlists(self):
        user = self.get_current_user()
        if user is None:
            return []
        playlists = self._model_cache_get_or_fetch(user, "playlists")
        fav_pid, found = user.cache_get("fav_pid")
        if not found:
            return playlists
        my_love = BriefPlaylistModel(source=SOURCE,
                                     identifier=str(fav_pid),
                                     name='我喜欢')
        return [my_love] + playlists

    @staticmethod
    def _favorite_playlist_id(user):
        pid, found = user.cache_get("fav_pid")
        if not found:
            raise QQIOError("Favorites playlist unavailable")
        return int(pid)

    def current_user_fav_create_songs_rd(self):
        user = self.get_current_user()
        if user is None:
            return create_reader([])
        playlist = self.playlist_get(self._favorite_playlist_id(user))
        reader = create_reader(self.playlist_create_songs_rd(playlist))
        return reader.readall()

    def _song_favorite(self, song, *, desired=None):
        if song.source != self.identifier:
            raise ValueError("Expected a QQ Music song")
        user = self.get_current_user()
        if user is None:
            raise NoUserLoggedIn

        # QQ returns the complete comma-separated ID list even when the
        # detailed song list is paginated. Keep both IDs for writes.
        api = self.api
        pid = self._favorite_playlist_id(user)
        info = api.playlist_detail(pid, limit=1)
        if self.get_current_user() is not user or not info.get("owndir"):
            raise NoUserLoggedIn
        songids = info.get("songids")
        ids = songids.strip(",").split(",") if songids else []
        if len(ids) != info.get("total_song_num") or "dirid" not in info:
            raise QQIOError("Incomplete favorite song list")
        liked = song.identifier in ids
        if desired is None:
            return liked
        if liked == desired:
            return True
        write = api.playlist_add_songs if desired else api.playlist_remove_songs
        return write(info["dirid"], [song.identifier], tid=pid)

    def current_user_fav_has_song(self, song):
        return self._song_favorite(song)

    def current_user_fav_add_song(self, song):
        return self._song_favorite(song, desired=True)

    def current_user_fav_remove_song(self, song):
        return self._song_favorite(song, desired=False)

    def current_user_fav_create_albums_rd(self):
        user = self.get_current_user()
        if user is None:
            return create_reader([])
        # TODO: fetch more if total count > 100
        albums = self.api.user_favorite_albums(user.identifier)
        return [_deserialize(album, _UserAlbumSchema) for album in albums]

    def current_user_fav_create_artists_rd(self):
        user = self.get_current_user()
        if user is None:
            return create_reader([])
        # TODO: fetch more if total count > 100
        mid = self._model_cache_get_or_fetch(user, "mid")
        artists = self.api.user_favorite_artists(user.identifier, mid)
        return [_deserialize(artist, _UserArtistSchema) for artist in artists]

    def current_user_fav_create_playlists_rd(self):
        user = self.get_current_user()
        if user is None:
            return create_reader([])
        mid = self._model_cache_get_or_fetch(user, "mid")
        playlists = self.api.user_favorite_playlists(user.identifier, mid)
        # HACK: 给 playlist 加一个 disstid 字段，这样可以兼容 QQPlaylistSchema
        for playlist in playlists:
            playlist["disstid"] = playlist["dissid"]
        return [
            _deserialize(playlist, QQPlaylistSchema) for playlist in playlists
        ]

    def has_current_user(self):
        return self._user is not None

    def get_current_user(self):
        return self._user

    def song_list_similar(self, song):
        data_songs = self.api.song_similar(int(song.identifier))
        return [
            _deserialize(data_song, QQSongSchema) for data_song in data_songs
        ]

    def current_user_dislike_create_songs_rd(self):
        user = self.get_current_user()
        if user is None:
            return create_reader([])
        # FIXME: 如果用户的黑名单歌曲数量较多的话，这样处理则是不够的
        items = self.api.get_dislike_list(1, API.DislikeListType.song, 0)
        songs = []
        for item in items:
            name = item['Name']
            title, artists_name = name.split(' - ')
            song = BriefSongModel(
                source=SOURCE,
                identifier=item['ID'],
                title=title,
                artists_name=artists_name,
            )
            songs.append(song)
        return create_reader(songs)

    def current_user_dislike_add_song(self, song):
        items = [{'ID': song.identifier}]
        js = self.api.add_to_dislike_list(items, API.DislikeListType.song)
        return js.get('Retcode') == 0

    def current_user_dislike_remove_song(self, song):
        items = [{'ID': song.identifier}]
        js = self.api.remove_from_dislike_list(items, API.DislikeListType.song)
        return js.get('Retcode') == 0


def _deserialize(data, schema_cls):
    schema = schema_cls()
    obj = schema.load(data)
    return obj


def create_g(func, identifier, schema):
    data = func(identifier, page=1)
    total = int(data["totalNum"] if schema == _ArtistSongSchema else data["total"])

    def g():
        nonlocal data
        if data is None:
            yield from ()
        else:
            page = 1
            while data["songList"] if schema == _ArtistSongSchema else data["list"]:
                obj_data_list = (
                    data["songList"] if schema == _ArtistSongSchema else data["list"]
                )
                for obj_data in obj_data_list:
                    obj = _deserialize(obj_data, schema)
                    yield obj
                page += 1
                data = func(identifier, page)

    return SequentialReader(g(), total)


def search(keyword, **kwargs):
    type_ = SearchType.parse(kwargs["type_"])
    type_type_map = {
        SearchType.so: 0,
        SearchType.ar: 1,
        SearchType.al: 2,
        SearchType.pl: 3,
        SearchType.vi: 4,
    }
    data = provider.api.search(keyword, type_=type_type_map[type_])
    if type_ == SearchType.so:
        songs = [_deserialize(song, QQSongSchema) for song in data]
        return SimpleSearchResult(q=keyword, songs=songs)
    if type_ == SearchType.ar:
        artists = [_deserialize(artist, SearchArtistSchema) for artist in data]
        return SimpleSearchResult(q=keyword, artists=artists)
    elif type_ == SearchType.al:
        albums = [_deserialize(album, SearchAlbumSchema) for album in data]
        return SimpleSearchResult(q=keyword, albums=albums)
    elif type_ == SearchType.pl:
        playlists = [_deserialize(playlist, SearchPlaylistSchema) for playlist in data]
        return SimpleSearchResult(q=keyword, playlists=playlists)
    elif type_ == SearchType.vi:
        models = [_deserialize(model, SearchMVSchema) for model in data]
        return SimpleSearchResult(q=keyword, videos=models)


provider = QQProvider()
provider.search = search


from .schemas import (  # noqa
    QQSongSchema,
    QQArtistSchema,
    _ArtistSongSchema,
    _BriefAlbumSchema,
    _UserArtistSchema,
    _BriefArtistSchema,
    QQAlbumSchema,
    QQPlaylistSchema,
    QQUserSchema,
    _UserAlbumSchema,
    SearchAlbumSchema,
    SearchArtistSchema,
    SearchPlaylistSchema,
    SearchMVSchema,
)  # noqa
