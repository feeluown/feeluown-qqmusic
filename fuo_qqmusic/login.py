"""Persist the active account and keep refresh credentials out of API cookies."""

import json
import logging
import os
import tempfile
import threading
import time
from uuid import uuid4

from requests import RequestException

from feeluown.consts import DATA_DIR

from .excs import QQIOError
from .protocol import login_request

logger = logging.getLogger(__name__)
USER_INFO_FILE = os.path.join(DATA_DIR, 'qqmusic_user_info.json')
_STORE_LOCK = threading.Lock()
REFRESH_WINDOW = 6 * 3600
DEFAULT_LIFETIME = 3 * 24 * 3600
WECHAT = 1
QQ = 2


def _read():
    try:
        with open(USER_INFO_FILE, encoding='utf-8') as stream:
            record = json.load(stream)
            return record if isinstance(record, dict) else {}
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        logger.warning('Could not read the saved QQ Music account')
        return {}


def _write(record):
    directory = os.path.dirname(USER_INFO_FILE)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    # Close before replacing on Windows. Preserve the old login on write errors.
    stream = tempfile.NamedTemporaryFile(
        mode='w', encoding='utf-8', dir=directory, delete=False)
    try:
        with stream:
            json.dump(record, stream, ensure_ascii=False)
        os.replace(stream.name, USER_INFO_FILE)
    finally:
        if os.path.exists(stream.name):
            os.unlink(stream.name)


def device_id():
    return _read().get('credentials', {}).get('udid') or uuid4().hex


class Session:
    """One account. Plain web cookies remain usable without a refresh token."""

    def __init__(self, cookies, credentials=None):
        self.cookies = cookies
        self.credentials = credentials
        self._refresh_lock = threading.Lock()
        self._retry_after = 0

    @classmethod
    def load(cls):
        record = _read()
        return cls(record.get('cookies'), record.get('credentials'))

    def save(self, user):
        record = {'identifier': user.identifier, 'name': user.name,
                  'cookies': self.cookies}
        if self.credentials:
            record['credentials'] = self.credentials
        with _STORE_LOCK:
            _write(record)

    @classmethod
    def from_login(cls, data, login_type, udid, previous=None):
        """Only a renewal can inherit missing fields from an earlier response."""
        old = previous or {}
        uid = str(data.get('str_musicid') or data.get('musicid')
                  or old.get('musicid') or '')
        if not uid.isdigit() or int(uid) <= 0 or (
                previous and uid != old['musicid']):
            raise QQIOError('Invalid QQ Music account')
        key = data['musickey']
        created = int(data.get('musickeyCreateTime') or 0)
        lifetime = int(data.get('keyExpiresIn') or 0)
        auth = {
            'udid': udid, 'loginType': login_type, 'musicid': uid, 'musickey': key,
            'musickeyCreateTime': created if created > 0 else int(time.time()),
            'keyExpiresIn': (lifetime if lifetime > 0
                             else old.get('keyExpiresIn', DEFAULT_LIFETIME)),
        }
        for field in ('refresh_key', 'refresh_token', 'access_token',
                      'openid', 'unionid', 'expired_at'):
            auth[field] = data.get(field) or old.get(field) or ''
        cookies = {
            'uin': uid, 'qqmusic_key': key, 'qm_keyst': key,
            'login_type': '2' if login_type == WECHAT else '1',
        }
        if login_type == WECHAT:
            cookies['wxuin'] = uid
        return cls(cookies, auth)

    def _renew(self):
        auth = self.credentials
        params = {
            'loginMode': 2,
            'musickey': auth['musickey'], 'refresh_key': auth['refresh_key'],
            'openid': auth['openid'], 'refresh_token': auth['refresh_token'],
        }
        if auth['loginType'] == WECHAT:
            params.update(str_musicid=auth['musicid'], unionid=auth['unionid'])
        else:
            params.update(musicid=int(auth['musicid']),
                          access_token=auth['access_token'],
                          expired_in=int(auth['expired_at'] or 0))
        data = login_request(auth['udid'], auth['loginType'], params, auth=auth)
        return self.from_login(data, auth['loginType'], auth['udid'], previous=auth)

    def cookies_for_request(self, rejected=None):
        """Refresh on demand. Concurrent failures share one renewal."""
        with self._refresh_lock:
            auth = self.credentials
            if not auth or not auth.get('refresh_key'):
                return self.cookies
            if rejected is not None and rejected is not self.cookies:
                return self.cookies
            now = time.time()
            lifetime = auth['keyExpiresIn']
            expires = auth['musickeyCreateTime'] + lifetime
            # A short-lived key must not trigger a renewal on every request.
            window = min(REFRESH_WINDOW, lifetime // 2)
            if now < self._retry_after or (
                    rejected is None and now < expires - window):
                return self.cookies
            try:
                updated = self._renew()
            except (RequestException, ValueError):
                # The current key can still work during the refresh window.
                self._retry_after = now + 60
                logger.warning('Could not renew QQ Music session')
                return self.cookies
            self.cookies, self.credentials = updated.cookies, updated.credentials
            with _STORE_LOCK:
                record = _read()
                # A delayed response must not replace another account's login.
                if record.get('credentials') == auth:
                    record.update(cookies=self.cookies, credentials=self.credentials)
                    try:
                        _write(record)
                    except OSError:
                        logger.warning('Could not save renewed QQ Music session')
            return self.cookies
