#!/usr/bin/env python
# encoding: UTF-8

import base64
import logging
import json
import random
import time
from enum import Enum

import requests
from .excs import QQIOError
from .login import Session
from .protocol import LOGIN_EXPIRED, MUSIC_URL, client_request, djb2, get_sign

logger = logging.getLogger(__name__)

api_base_url = 'https://c.y.qq.com'


class CodeShouldBe200(QQIOError):
    def __init__(self, data):
        self._code = data['code']
        self._data = data

    def __str__(self):
        return f'json code field should be 200, got {self._code}. data: {self._data}'


class CodeShouldBe0(QQIOError):
    def __init__(self, data):
        self._code = data['code']

    def __str__(self):
        return f'json code field should be 0, got {self._code}'

    @classmethod
    def check(cls, data):
        if data['code'] != 0:
            raise cls(data)


class API(object):
    """qq music api

    Please http capture request from (mobile) qqmusic mobile web page
    """

    def __init__(self, timeout=2, session=None):
        # TODO: 暂时无脑统一一个 timeout
        # 正确的应该是允许不同接口有不同的超时时间
        self._timeout = timeout
        self._headers = {
            'Accept': '*/*',
            'Accept-Encoding': 'gzip,deflate,sdch',
            'Accept-Language': 'zh-CN,zh;q=0.8,gl;q=0.6,zh-TW;q=0.4',
            'Referer': 'https://y.qq.com/',
            'User-Agent': 'Mozilla/5.0 (Linux; Android 6.0;'
                          ' Nexus 5 Build/MRA58N)'
                          'AppleWebKit/537.36 (KHTML, like Gecko) '
                          'Chrome/66.0.3359.181 Mobile Safari/537.36',
        }
        self.set_session(session or Session(None))

    def set_session(self, session):
        self.session = session
        cookies = session.cookies or {}
        self._uin = self.get_uin_from_cookies(cookies) or '0'
        self._guid = cookies.get('guid') or str(random.randrange(1000000000))

    def set_cookies(self, cookies):
        self.set_session(Session(cookies))

    @staticmethod
    def get_uin_from_cookies(cookies):
        uid = cookies.get('wxuin') or cookies.get('uin')
        return str(uid).lstrip('o') if uid else None

    def _get_json(self, url, params, *, subrequests=(), timeout=None):
        """Refresh before use, then retry an explicit login rejection at most once."""
        session = self.session

        def send(cookies):
            query = params(cookies) if callable(params) else params
            response = requests.get(url, params=query, headers=self._headers,
                                    cookies=cookies, timeout=timeout or self._timeout,
                                    allow_redirects=False)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise QQIOError('Invalid QQ Music response')
            return result

        cookies = session.cookies_for_request()
        result = send(cookies)
        # Musicu reports errors either at the root or in a named subrequest.
        if result.get('code') in LOGIN_EXPIRED or any(
                isinstance(result.get(name), dict)
                and result[name].get('code') in LOGIN_EXPIRED
                for name in subrequests):
            fresh = session.cookies_for_request(rejected=cookies)
            if fresh is not cookies:
                result = send(fresh)
        return result

    def get_token_from_cookies(self, cookies=None):
        if cookies is None:
            cookies = self.session.cookies
        if not cookies:
            return 5381  # 不知道这个数字有木有特殊含义

        # 不同客户端cookies返回的字段类型各有不同, 这里做一个折衷
        string = cookies.get('qqmusic_key') or cookies.get('p_skey') or \
            cookies.get('skey') or cookies.get('p_lskey') or \
            cookies.get('lskey') or ''
        return djb2(string)

    def get_cover(self, mid, type_):
        """获取专辑、歌手封面

        :param type_: 专辑： 2，歌手：1
        """
        return 'http://y.gtimg.cn/music/photo_new/T00{}R800x800M000{}.jpg' \
            .format(type_, mid)

    def search(self, keyword, type_=0, limit=20, page=1):
        # Other supported types: songlist, user, mv, qc, gedantip, zhida.
        if type_ == 0:
            key_ = 'song'
        elif type_ == 1:
            key_ = 'singer'
        elif type_ == 2:
            key_ = 'album'
        elif type_ == 3:
            key_ = 'songlist'  # playlist
        elif type_ == 4:
            key_ = 'mv'  # video
        else:
            raise QQIOError('invalid search type_:%d', type_)
        payload = {
            "search": {
                "method": "DoSearchForQQMusicDesktop",
                "module": "music.search.SearchCgiService",
                "param": {
                    # People said that the max num_per_page is 30.
                    "num_per_page": max(limit, 30),
                    "page_num": page,
                    "search_type": type_,
                    "query": keyword,
                }
            }
        }
        js = self.rpc(payload)
        result = js['search']['data']['body'][key_]['list']
        return result

    def search_playlists(self, query, limit=20, page=1):
        raise QQIOError('search api is not available')

    def song_detail(self, song_id):
        uin = self._uin
        song_id = int(song_id)
        # 往 payload 添加字段，有可能还可以获取相似歌曲、歌单等
        payload = {
            'comm': {
                'g_tk': 5381,
                'uin': uin,
                'format': 'json',
                'inCharset': 'utf-8',
                'outCharset': 'utf-8',
                'notice': 0,
                'platform': 'h5',
                'needNewCode': 1
            },
            'detail': {
                'module': 'music.pf_song_detail_svr',
                'method': 'get_song_detail',
                'param': {'song_id': song_id}
            }
        }
        js = self.rpc(payload)
        data_song = js['detail']['data']['track_info']
        if data_song['id'] <= 0:
            return None
        return data_song

    def batch_song_details(self, song_ids):
        """
        song_ids should be a list of int
        """
        payload = {
            'comm': self.get_wkv17_common_params(),
            'req_0': {
                'module': 'music.trackInfo.UniformRuleCtrl',
                'method': 'CgiGetTrackInfo',
                'param': {
                    'ids': song_ids,
                    'types': [200]*len(song_ids),
                    'source': 'AiNoFree',
                }
            }
        }
        js = self.rpc(payload)
        return js['req_0']['data']['tracks']

    def song_similar(self, song_id):
        payload = {
            "simsongs": {
                "module": "rcmusic.similarSongRadioServer",
                "method": "get_simsongs",
                "param": {
                    "songid": song_id,
                }
            }
        }
        js = self.rpc(payload)
        data_songs = js['simsongs']['data']['songInfoList']
        return data_songs

    def artist_detail(self, artist_mid):
        payload = {
            'req_0': {
                'module': 'music.musichallSinger.SingerInfoInter',
                'method': 'GetSingerDetail',
                'param': {
                    'singer_mids': [artist_mid],
                    'pic': 1,
                    'group_singer': 1,
                    'wiki_singer': 1,
                    'ex_singer': 1
                }},
            'comm': {'uin': self._uin, 'format': 'json'}
        }
        js = self.rpc(payload)
        data = js['req_0']['data']['singer_list'][0]
        data = {
            'singer_id': data['basic_info']['singer_id'],
            'singer_mid': data['basic_info']['singer_mid'],
            'singer_name': data['basic_info']['name'],
            'SingerDesc': data['ex_info']['desc'],
        }
        return data

    def artist_songs(self, artist_id, page=1, page_size=50):
        payload = {
            'req_0': {
                'module': 'music.musichallSong.SongListInter',
                'method': 'GetSingerSongList',
                'param': {
                    'singerid': artist_id,
                    'begin': (page - 1) * page_size,
                    'num': page_size,
                    'order': 1,  # 热门/新，不带这个字段就是按歌曲新旧排序
                    # 有 newsong 字段时，服务端会返回含有 file 字段的字典
                    'newsong': 1
                }},
            'comm': {'uin': self._uin, 'format': 'json'}
        }
        js = self.rpc(payload)
        return js['req_0']['data']

    def artist_albums(self, artist_id, page=1, page_size=20):
        url = api_base_url + '/v8/fcg-bin/fcg_v8_singer_album.fcg'
        params = {
            'singerid': artist_id,
            'order': 'time',
            'begin': (page - 1) * page_size,  # TODO: 这里应该代表偏移量
            'num': page_size
        }
        response = requests.get(url, params=params)
        js = response.json()
        return js['data']

    def album_detail(self, album_id):
        url = api_base_url + '/v8/fcg-bin/fcg_v8_album_detail_cp.fcg'
        params = {
            'albumid': album_id,
            'format': 'json',
            'newsong': 1
        }
        resp = requests.get(url, params=params)
        return resp.json()['data']

    def playlist_remove_songs(self, playlist_id, song_id_list, *, tid=None):
        return self._change_songs('DelSonglist', playlist_id, song_id_list, tid)

    def playlist_add_songs(self, playlist_id, song_id_list, *, tid=None):
        return self._change_songs('AddSonglist', playlist_id, song_id_list, tid)

    def _change_songs(self, method, dirid, song_ids, tid):
        params = {
            'dirId': int(dirid),
            'v_songInfo': [{'songId': int(s), 'songType': 0} for s in song_ids],
        }
        payload = {'req_0': {
            'module': 'music.musicasset.PlaylistDetailWrite',
            'method': method,
            'param': params,
        }}
        if tid is None:
            return self.rpc(payload)['req_0']['code'] == 0

        params.update(tid=tid, bFmtUtf8=True)
        # QR sessions can read a playlist via the web API but writes to My Likes
        # may be rejected with 80105. Use the original authenticated session.
        if self.session.credentials:
            self.session.cookies_for_request()
            auth = self.session.credentials
            result = client_request(auth['udid'], auth['loginType'], payload, auth=auth)
        else:
            result = self.rpc(payload)
        if result.get('code') != 0:
            raise QQIOError('QQ Music playlist update failed')
        block = result.get('req_0') or {}
        code = block.get('code')
        retcode = (block.get('data') or {}).get('retCode')
        if code != 0 or retcode != 0:
            logger.warning('QQ Music %s failed (code=%s, retCode=%s)',
                           method, code, retcode)
            return False
        return True

    def playlist_detail(self, pid, offset=0, limit=50):
        url = api_base_url + '/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg'
        params = {
            'type': '1',
            'utf8': '1',
            'disstid': pid,
            'format': 'json',
            'new_format': '1',  # 需要这个字段来获取file等信息
            'song_begin': offset,
            'song_num': limit,
        }
        js = self._get_json(url, params, timeout=10)
        if js['code'] != 0:
            raise CodeShouldBe0(js)
        if not js.get('cdlist'):
            raise QQIOError('Playlist details unavailable')
        return js['cdlist'][0]

    def user_detail(self, uid):
        """
        this API can be called only when user has logged in
        """
        path = '/rsc/fcgi-bin/fcg_get_profile_homepage.fcg'
        base = {'cid': 205360838, 'reqfrom': 1, 'userid': uid}

        def profile_params(cookies):
            token = self.get_token_from_cookies(cookies)
            return dict(base, cv=4747474, ct=24, format='json', inCharset='utf-8',
                        outCharset='utf-8', notice=0, platform='yqq.json',
                        needNewCode=0, uin=self._uin, loginUin=self._uin, reqtype=0,
                        g_tk=token, g_tk_new_20200303=token)

        if self.session.credentials:
            js = self._get_json('https://c6.y.qq.com' + path, profile_params)
        else:
            js = self._get_json(api_base_url + path, base)
        CodeShouldBe0.check(js)
        if not isinstance(js.get('data'), dict):
            raise QQIOError('Missing QQ Music profile')
        return js['data']

    def user_favorite_artists(self, uid, mid, page=1, page_size=30):
        # FIXME: page/page_size is just a guess
        payload = {
            'req_0': {
                'module': 'music.concern.RelationList',
                'method': 'GetFollowSingerList',
                'param': {
                    'From': page - 1,
                    'Size': page_size,
                    'HostUin': mid
                }},
            'comm': {
                "cv": 4747474,
                "ct": 24,
                'g_tk_new_20200303': None,
                'uin': uid,
                'format': 'json',
                'notice': 0,
                'platform': 'yqq.json',
                'needNewCode': 1,
            }
        }
        js = self.rpc(payload)
        return js['req_1']['data']['List']

    def user_favorite_albums(self, uid, start=0, end=100):
        url = api_base_url + '/fav/fcgi-bin/fcg_get_profile_order_asset.fcg'
        params = {
            'ct': 20,  # 不知道此字段什么含义
            'reqtype': 2,
            'sin': start,  # 每一页的开始
            'ein': end,  # 每一页的结尾，目前假设最多收藏 30 个专辑
            'cid': 205360956,
            'reqfrom': 1,
            'userid': uid
        }
        js = self._get_json(url, params)
        if js['code'] != 0:
            raise CodeShouldBe0(js)
        return js['data']['albumlist']

    def user_favorite_playlists(self, uid, mid, start=0, end=100):
        url = api_base_url + '/fav/fcgi-bin/fcg_get_profile_order_asset.fcg'

        params = {
            'loginUin': uid,
            'userid': mid,
            'cid': 205360956,
            'sin': start,
            'ein': end,
            'reqtype': 3,
            'ct': 20,  # 没有该字段 返回中文字符是乱码
        }

        js = self._get_json(url, params)
        if js['code'] != 0:
            raise CodeShouldBe0(js)
        return js['data']['cdlist']

    def recommend_playlists(self):
        data = {
            'recomPlaylist': {
                'module': "playlist.HotRecommendServer",
                'method': "get_hot_recommend",
                'param': {
                    'cmd': 2,
                    'async': 1
                }
            },
        }
        js = self.rpc(data)
        playlist = js['recomPlaylist']
        return playlist['data']['v_hot']

    def get_recommend_feed(self, page=1):
        # APIs are found in https://y.qq.com/wk_v17/#/recommend
        data = {
            'req_0': {
                'module': 'recommend.RecommendFeedServer',
                'method': 'get_recommend_feed',
                'param': {
                    'direction': 0,
                    'page': page,
                    'v_cache': [],
                    'v_uniq': [],
                    's_num': 0
                }
            },
            'comm': self.get_wkv17_common_params(),
        }
        js = self.rpc(data)
        return js['req_0']['data']

    def get_comment(self, comment_id):
        url = (api_base_url + '/base/fcgi-bin/fcg_global_comment_h5.fcg'
               f'?biztype=1&cmd=8&topid={comment_id}&pagenum=0&pagesize=25')
        res_data = requests.get(url, headers=self._headers)
        if res_data.status_code == 200:
            return res_data.json()
        raise CodeShouldBe200(res_data)

    def get_comments(self, song_id, *, sort='hot', limit=10):
        """Get the first comments in QQ Music's selected server-side order."""
        # AudioEnable=0 includes voice transcriptions in the comment text.
        method, extra_params = {
            'hot': ('GetHotCommentList', {'HotType': 1, 'WithAirborne': 0}),
            'recommended': ('GetRecCommentList', {
                'Flag': 1, 'CmListUIVer': 1, 'AudioEnable': 0,
            }),
            'latest': ('GetNewCommentList', {
                'HashTagID': '', 'SelfSeeEnable': 1, 'AudioEnable': 0,
            }),
        }[sort]
        params = {
            'BizType': 1,
            'BizId': str(song_id),
            'PageNum': 0,
            'PageSize': limit,
            'LastCommentSeqNo': '',
            'PicEnable': 1,
            **extra_params,
        }
        response = self.rpc({'req_0': {
            'module': 'music.globalComment.CommentRead',
            'method': method,
            'param': params,
        }})['req_0']
        CodeShouldBe0.check(response)
        data = response['data']
        if data['SubCode'] != 0:
            raise QQIOError(f"Failed to fetch comments: {data['Msg']} "
                            f"(code {data['SubCode']})")
        # QQ may insert pinned comments in addition to the requested page size.
        return data['CommentList']['Comments'][:limit]

    def get_lyric_by_songmid(self, songmid):
        url = api_base_url + '/lyric/fcgi-bin/fcg_query_lyric_new.fcg'
        params = {
            'songmid': songmid,
            'pcachetime': int(round(time.time() * 1000)),
            'format': 'json',
        }
        response = requests.get(url, params=params, headers=self._headers,
                                timeout=self._timeout)
        js = response.json()
        CodeShouldBe0.check(js)
        lyric = js['lyric'] or ''
        return base64.b64decode(lyric).decode()

    def rpc(self, payload):
        def params(cookies):
            # Rebuild the token and the signature if the key has rotated.
            comm = dict(payload.get('comm') or self.get_common_params(cookies))
            if 'g_tk' not in comm:
                comm['g_tk'] = self.get_token_from_cookies(cookies)
            if 'g_tk_new_20200303' in comm:
                comm['g_tk'] = comm['g_tk_new_20200303'] = int(comm['g_tk'])
            data = json.dumps(dict(payload, comm=comm), ensure_ascii=False)
            return {'_': int(time.time() * 1000), 'sign': get_sign(data),
                    'data': data}

        js = self._get_json(MUSIC_URL, params, subrequests=payload)
        CodeShouldBe0.check(js)
        return js

    def get_wkv17_common_params(self):
        return {
            # ct field is important, without this field,
            # the req_0 result is completely different.
            "ct": 20,
            "cv": 1770,
            'g_tk': 5381,
            'uin': self._uin,
            'format': 'json',
            'inCharset': 'utf-8',
            'outCharset': 'utf-8',
            'platform': 'wk_v17',
            'uid': '',
            'guid': '',
        }

    def get_common_params(self, cookies=None):
        return {
            'loginUin': self._uin,
            'hostUin': 0,
            'g_tk': self.get_token_from_cookies(cookies),
            'inCharset': 'utf8',
            'outCharset': 'utf-8',
            'notice': 0,
            'platform': 'yqq',
            'needNewCode': 0,
        }

    def get_mv(self, vid):
        payload = {
            'getMvUrl': {
                'module': "gosrf.Stream.MvUrlProxy",
                'method': "GetMvUrls",
                'param': {
                    "vids": [vid],
                    'request_typet': 10001
                }
            }
        }
        js = self.rpc(payload)
        return js['getMvUrl']['data'][vid]

    def get_radio_music(self, num=10):
        payload = {
            'songlist': {
                'module': "mb_track_radio_svr",
                'method': "get_radio_track",
                'param': {
                    'id': 99,  # radio id，对应“猜你喜欢”这个电台
                    'firstplay': 0,
                    'num': num  # 单次获取的歌曲数量
                },
            },
        }
        js = self.rpc(payload)
        return js['songlist']['data']['tracks']

    def get_diss_info(self, dissid, offset=0, limit=50):
        """获取歌单的详情

        这是一种特殊的歌单，它的内容是动态的，由官方生成。比如“百万收藏”。

        :param dissid: int, 举个例子 211111 是百万收藏。
        :return: 参考 fixtures/get_diss_info.json
        """
        payload = {
            'req': {
                "module": "music.srfDissInfo.aiDissInfo",
                "method": "uniform_get_Dissinfo",
                "param": {
                    "disstid": dissid,
                    "userinfo": 1,  # 不懂啥意思
                    "tag": 1,  # 不懂啥意思
                    "orderlist": 1,
                    "song_begin": offset,
                    "song_num": limit,
                    "onlysonglist": 0,
                    "enc_host_uin": ""  # 注：即使登录了，这个也是空
                }
            }
        }
        js = self.rpc(payload)
        return js['req']['data']

    def get_song_url(self, song_mid):
        uin = self._uin
        songvkey = str(random.random()).replace("0.", "")
        guid = self._guid
        # filename = f'C400{song_mid}.m4a'
        data = {
            "req": {
                "module": "CDN.SrfCdnDispatchServer",
                "method": "GetCdnDispatch",
                "param": {
                    "guid": guid,
                    "calltype": 0,
                    "userip": ""
                }
            },
            "req_0": {
                "module": "vkey.GetVkeyServer",
                "method": "CgiGetVkey",
                "param": {
                    "cid": 205361747,
                    "guid": guid,
                    "songmid": [song_mid],
                    # "filename": [filename],
                    "songtype": [1],
                    "uin": str(uin),  # NOTE: must be a string
                    # "loginflag": 1,
                    # "platform": "20"
                }
            },
            "comm": {
                "uin": uin,
                "format": "json",
                "ct": 24,
                "cv": 0
            }
        }
        data_str = json.dumps(data, ensure_ascii=False)
        params = {
            '-': 'getplaysongvkey' + str(songvkey),
            'g_tk': 5381,
            'loginUin': uin,
            'hostUin': 0,
            'format': 'json',
            'inCharset': 'utf8',
            'outCharset': 'utf8',
            'notice': 0,
            'platform': 'yqq.json',
            'needNewCode': 0,
        }
        # 这里没有把 data=data_str 放在 params 中，因为 QQ 服务端不识别这种写法
        # 另外测试发现：python(flask) 是可以识别这两种写法的
        url = MUSIC_URL + '?data=' + data_str
        # 如果是绿钻会员，这里带上 cookies，就能请求到收费歌曲的 url
        js = self._get_json(url, params, subrequests=('req_0',))
        midurlinfo = js['req_0'].get('data', {}).get('midurlinfo')
        if midurlinfo:
            purl = midurlinfo[0]['purl']
            prefix = 'http://dl.stream.qqmusic.qq.com/'
            prefix = 'http://mobileoc.music.tc.qq.com/'

            # 经过个人(cosven)测试，无论是普通还是绿钻用户，下面几个都会失败
            quality_suffix = [
                # ('sq', 'M500', 'mp3'),
                # ('shq', 'F000', 'flac'),
                # ('hq', 'M800', 'mp3'),
                # ('shq', 'A000', 'ape'),
            ]
            C400_filename = midurlinfo[0]['filename']
            pure_filename = C400_filename[4:-3]

            req_data = js['req']['data']
            testfilewifi = req_data.get('testfilewifi', '')
            vkey = req_data['vkey']

            # 抓客户端的包，发现 guid/uin/vkey 三个参数配上对非常重要。
            # 尝试了客户端的 cookie 拷贝过来，还是请求不到无损音乐。
            if testfilewifi:
                params_str = testfilewifi.split('?')[1]
            else:
                params_str = f'vkey={vkey}&guid=MS&uin=0&fromtag=8'

            # 如果前两个音质都不行，我们认为后面的音乐也都不可以，
            # 目前通过这样简单的策略来节省请求次数
            max_try_count = 2
            failed_try_count = 0
            valid_urls = {}
            for quality, q, s in quality_suffix:
                if quality in valid_urls:
                    continue
                q_filename = q + pure_filename + s
                # 通过抓客户端接口可以发现，这个 uin 和用户 uin 不是一个东西
                # 这个 uin 似乎只有三位数
                url = f'{prefix}{q_filename}?{params_str}'
                _resp = requests.head(url, headers=self._headers, timeout=self._timeout)
                if _resp.status_code == 200:
                    valid_urls[quality] = url
                    logger.info(f'song:{song_mid} quality:{q} url is valid')
                    continue
                logger.info(f'song:{song_mid} quality:{q} url is invalid')
                failed_try_count += 1
                if failed_try_count >= max_try_count:
                    break
            # 尝试拿到网页版接口的 url
            if not valid_urls and purl:
                song_path = purl
                url = prefix + song_path
                valid_urls['lq'] = url
                logger.info(f'song:{song_mid} quality:web url is valid')
            return valid_urls
        return {}

    def get_song_url_v2(self, song_mid, media_id, quality):
        switcher = {
            'F000': 'flac',
            'A000': 'ape',
            'M800': 'mp3',
            'C600': 'm4a',
            'M500': 'mp3'
        }

        uin = self._uin
        guid = self._guid
        filename = '{}{}.{}'.format(quality, media_id, switcher.get(quality))
        data = {
            "req_0": {
                "module": "vkey.GetVkeyServer",
                "method": "CgiGetVkey",
                "param": {
                    "filename": [filename],
                    "guid": guid,
                    "songmid": [song_mid],
                    "songtype": [0],
                    "uin": str(uin),  # NOTE: must be a string
                    "loginflag": 1,
                    "platform": "20"
                }
            },
            "comm": {
                "uin": str(uin),
                "format": "json",
                "ct": 19,
                "cv": 0
            }
        }
        data_str = json.dumps(data, ensure_ascii=False)

        sign = get_sign(data_str)
        params = {
            'sign': sign,
            'g_tk': 5381,
            'loginUin': '',
            'hostUin': 0,
            'format': 'json',
            'inCharset': 'utf8',
            'outCharset': 'utf-8¬ice=0',
            'platform': 'yqq.json',
            'needNewCode': 0,
            'data': data_str
        }
        js = self._get_json(MUSIC_URL, params, subrequests=('req_0',))
        midurlinfo = js['req_0'].get('data', {}).get('midurlinfo')
        if midurlinfo and midurlinfo[0]['purl']:
            return 'http://isure.stream.qqmusic.qq.com/{}'.format(midurlinfo[0]['purl'])
        return ''

    class DislikeListType(Enum):
        singer = 2
        song = 3
        _style_unsupported = 4  # TODO: 这是什么？似乎是不喜欢的风格列表，不确定，暂时不支持

    def get_dislike_list(self, page=1, type_=DislikeListType.song, last_id=0):
        payload = {
            "req_0": {
                "module": "music.feedback.FeedbackBlack",
                "method": "GetDislikeList",
                "param": {
                    "Cmd": type_.value,
                    "Page": page,
                    "SongLastid": last_id if type_ == API.DislikeListType.song else 0,
                    "SingersLastid": (
                        last_id if type_ == API.DislikeListType.singer else 0
                    ),
                },
            },
        }
        js = self.rpc(payload)
        if type_ == API.DislikeListType.song:
            return js["req_0"]["data"]["Songs"]
        elif type_ == API.DislikeListType.singer:
            return js["req_0"]["data"]["Singers"]
        else:
            raise QQIOError(f"Unknown dislike list type: {type_}")

    def add_to_dislike_list(self, items, type_=DislikeListType.song):
        req_param = {
            "Singers": [],
            "Songs": [],
            "Styles": [],
            "OnlyAdd": 1,
        }
        if type_ == API.DislikeListType.song:
            req_param["Songs"] = items
        elif type_ == API.DislikeListType.singer:
            req_param["Singers"] = items
        else:
            raise QQIOError(f"Unknown dislike list type: {type_}")

        payload = {
             "req_0": {
                 "module": "music.feedback.FeedbackBlack",
                 "method": "AddDislike",
                 "param": req_param,
             },
        }
        js = self.rpc(payload)
        # Response example, {'code': 0, 'data': {'Retcode': 0, 'Msg': '', 'Token': ''}}
        CodeShouldBe0.check(js['req_0'])
        return js['req_0']['data']

    def remove_from_dislike_list(self, items, type_=DislikeListType.song):
        req_param = {
            "Singers": [],
            "Songs": [],
            "Styles": [],
            "OnlyAdd": 0,
        }
        if type_ == API.DislikeListType.song:
            req_param["Songs"] = items
        elif type_ == API.DislikeListType.singer:
            req_param["Singers"] = items
        else:
            raise QQIOError(f"Unknown dislike list type: {type_}")

        payload = {
            "req_0": {
                "module": "music.feedback.FeedbackBlack",
                "method": "CancelDislike",
                "param": req_param,
            },
        }
        js = self.rpc(payload)
        CodeShouldBe0.check(js)
        CodeShouldBe0.check(js['req_0'])
        return js['req_0']['data']


api = API()
