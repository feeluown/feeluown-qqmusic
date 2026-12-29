from unittest.mock import patch

import pytest

from fuo_qqmusic.api import API
from fuo_qqmusic.excs import QQIOError


def test_playlist_detail_unavailable():
    with patch('fuo_qqmusic.api.requests.get') as get:
        get.return_value.json.return_value = {'code': 0, 'cdlist': []}
        with pytest.raises(QQIOError):
            API().playlist_detail(78, limit=1)


@pytest.mark.parametrize(('sort', 'method', 'extra_params'), [
    ('hot', 'GetHotCommentList', {'HotType': 1, 'WithAirborne': 0}),
    ('recommended', 'GetRecCommentList', {
        'Flag': 1, 'CmListUIVer': 1, 'AudioEnable': 0,
    }),
    ('latest', 'GetNewCommentList', {
        'HashTagID': '', 'SelfSeeEnable': 1, 'AudioEnable': 0,
    }),
])
def test_get_comments_requests_selected_order(sort, method, extra_params):
    api = API()
    comments = [{'CmId': 'second'}, {'CmId': 'first'}]
    response = {'req_0': {'code': 0, 'data': {
        'SubCode': 0, 'CommentList': {'Comments': comments},
    }}}

    with patch.object(api, 'rpc', return_value=response) as rpc:
        assert api.get_comments('97773', sort=sort, limit=2) == comments

    rpc.assert_called_once_with({'req_0': {
        'module': 'music.globalComment.CommentRead',
        'method': method,
        'param': {
            'BizType': 1, 'BizId': '97773', 'PageNum': 0, 'PageSize': 2,
            'LastCommentSeqNo': '', 'PicEnable': 1, **extra_params,
        },
    }})


def test_get_comments_limits_extra_pinned_comments():
    api = API()
    comments = [{'CmId': str(i)} for i in range(11)]
    response = {'req_0': {'code': 0, 'data': {
        'SubCode': 0, 'CommentList': {'Comments': comments},
    }}}

    with patch.object(api, 'rpc', return_value=response):
        assert api.get_comments('97773') == comments[:10]


@pytest.mark.parametrize('response', [
    {'req_0': {'code': 10000}},
    {'req_0': {'code': 0, 'data': {'SubCode': 1, 'Msg': 'unavailable'}}},
])
def test_get_comments_surfaces_qq_errors(response):
    api = API()
    with patch.object(api, 'rpc', return_value=response):
        with pytest.raises(QQIOError):
            api.get_comments('97773')


def test_get_comments_empty_result():
    api = API()
    response = {'req_0': {'code': 0, 'data': {
        'SubCode': 0, 'CommentList': {'Comments': []},
    }}}
    with patch.object(api, 'rpc', return_value=response):
        assert api.get_comments('97773') == []


def parse_cookie_to_dict(cookie_str):
    # 初始化结果字典
    result = {}

    # 按分号分割字符串，得到每个键值对
    pairs = cookie_str.split(";")

    for pair in pairs:
        # 去除两端空格
        pair = pair.strip()

        # 按等号分割键和值
        if "=" in pair:
            key, value = pair.split("=", 1)
            key = key.strip()
            value = value.strip()

            # 如果值为空字符串，则设置为 None
            if value == "":
                value = None

            # 存入字典
            result[key] = value

    return result


cookie_str = "Your cookie string here"


@pytest.mark.skip(reason="need valid cookies")
def test_api():
    api = API()
    api.set_cookies(parse_cookie_to_dict(cookie_str))
    # You can also use the following code to load cookies
    # from fuo_qqmusic.provider import provider
    # provider.auto_login()
    # api = provider.api
    items = [
        {
            "ID": "238159921",
            "Name": "无人区-Vacuum Track#ADD8E6- - 米缐p.",
            "IdType": 0,
        }
    ]
    print(api.add_to_dislike_list(items, type_=API.DislikeListType.song))
    print(api.get_dislike_list(type_=API.DislikeListType.song))
    print(api.remove_from_dislike_list(items, type_=API.DislikeListType.song))


if __name__ == "__main__":
    test_api()
