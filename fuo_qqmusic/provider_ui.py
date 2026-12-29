import asyncio
import os
import sys
from importlib.util import find_spec

from requests import RequestException

from feeluown.app.gui_app import GuiApp
from feeluown.gui.provider_ui import AbstractProviderUi
from feeluown.gui.widgets.login import CookiesLoginDialog, LoginDialog
from feeluown.utils import aio
from feeluown.utils.dispatch import Signal

from .login import Session
from .provider import provider
from .qr_login import QQLogin, Status, WeChatLogin

# Match the binding already loaded by FeelUOwn's LoginDialog.
if 'PyQt6.QtWidgets' in sys.modules:
    from PyQt6 import QtCore, QtGui, QtWidgets
else:
    from PyQt5 import QtCore, QtGui, QtWidgets

if find_spec('feeluown.i18n') is not None:
    from .i18n import t
else:
    t = None

POLL_INTERVAL = 1.5


def _text(key, fallback):
    return t('login-' + key) if t else fallback


class ProviderUI(AbstractProviderUi):
    def __init__(self, app: GuiApp):
        self._app = app
        self._login_event = Signal()
        self._dialog = None

    @property
    def provider(self):
        return provider

    def get_colorful_svg(self) -> str:
        return os.path.join(os.path.dirname(__file__), 'assets', 'icon.svg')

    def login_or_go_home(self):
        if provider.has_current_user():
            self.login_event.emit(self, 2)
        else:
            self._show_login(restore=True)

    @property
    def login_event(self):
        return self._login_event

    def context_menu_add_items(self, menu):
        action = menu.addAction(_text('again', '重新登录'))
        action.triggered.connect(lambda: self._show_login(restore=False))

    def _show_login(self, *, restore):
        if self._dialog is not None and self._dialog.isVisible():
            self._dialog.raise_()
            self._dialog.activateWindow()
            return
        self._dialog = QRLoginDialog(restore)
        self._dialog.cookies.clicked.connect(self._show_cookies)
        self._dialog.login_succeed.connect(self._on_login_succeed)
        self._dialog.show()

    def _show_cookies(self):
        self._dialog.close()
        url = os.getenv('FUO_QQMUSIC_LOGIN_URL', 'https://y.qq.com')
        keys = os.getenv('FUO_QQMUSIC_LOGIN_COOKIE_KEYS',
                         'qqmusic_key,wxuin,qm_keyst|qqmusic_key,uin,qm_keyst')
        self._dialog = CookieLoginDialog(url, [s.split(',') for s in keys.split('|')])
        self._dialog.login_succeed.connect(self._on_login_succeed)
        self._dialog.show()

    def _on_login_succeed(self):
        self._dialog = None
        self.login_event.emit(self, 1)


class QRLoginDialog(LoginDialog):
    def __init__(self, restore=False):
        super().__init__(None, QtCore.Qt.WindowType.Window)
        self._restore = restore
        self._task = None
        self.setWindowTitle(_text('title', '登录 QQ 音乐'))
        self.channels = QtWidgets.QTabBar()
        self.channels.addTab(_text('wechat', '微信扫码'))
        self.channels.addTab(_text('qq', 'QQ 扫码'))
        self.channels.setDrawBase(False)
        self.image = QtWidgets.QLabel()
        self.image.setFixedSize(208, 208)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.refresh = QtWidgets.QPushButton(_text('refresh', '刷新二维码'))
        self.cookies = QtWidgets.QPushButton(_text('cookies', '其他方式登录'))
        center = QtCore.Qt.AlignmentFlag.AlignCenter
        self.status.setAlignment(center)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(14)
        layout.addWidget(self.channels)
        layout.addWidget(self.image, alignment=center)
        layout.addWidget(self.status)
        actions = QtWidgets.QHBoxLayout()
        actions.addWidget(self.cookies)
        actions.addStretch()
        actions.addWidget(self.refresh)
        layout.addLayout(actions)
        self.setMinimumWidth(320)
        self.channels.currentChanged.connect(self._start)
        self.refresh.clicked.connect(self._start)
        self.login_succeed.connect(self.accept)

    def showEvent(self, event):
        super().showEvent(event)
        self._start()

    def hideEvent(self, event):
        self._cancel()
        super().hideEvent(event)

    def _cancel(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def _finish(self):
        # Accepting the dialog hides it and cancels any outstanding task.
        self._task = None
        self.login_succeed.emit()

    def _start(self):
        self._cancel()
        self.image.clear()
        self.status.setText(_text('loading', '正在获取二维码…'))
        client = WeChatLogin() if self.channels.currentIndex() == 0 else QQLogin()
        self._task = aio.create_task(self._login(client, self._restore))
        self._restore = False

    def _show_image(self, content):
        pixmap = QtGui.QPixmap()
        if not pixmap.loadFromData(content):
            raise ValueError('Invalid QR code image')
        scale = self.devicePixelRatioF()
        pixels = round(self.image.width() * scale)
        pixmap = pixmap.scaledToWidth(
            pixels, QtCore.Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(scale)
        self.image.setPixmap(pixmap)

    async def _login(self, client, restore):
        try:
            if restore and await aio.run_fn(provider.auto_login):
                self._finish()
                return
            self._show_image(await aio.run_fn(client.create))
            waiting = (_text('scan-wechat', '请用微信扫码登录')
                       if isinstance(client, WeChatLogin)
                       else _text('scan-qq', '请用手机 QQ 扫码登录'))
            self.status.setText(waiting)
            while True:
                await asyncio.sleep(POLL_INTERVAL)
                result = await aio.run_fn(client.poll)
                if result == Status.WAITING:
                    continue
                if result == Status.SCANNED:
                    self.status.setText(_text('confirm', '已扫码，请在手机上确认'))
                    continue
                if result == Status.EXPIRED:
                    self.image.clear()
                    self.status.setText(_text('expired', '二维码已过期，请刷新'))
                    return
                if result == Status.DENIED:
                    self.image.clear()
                    self.status.setText(_text('denied', '已取消登录，请刷新二维码重试'))
                    return
                self.image.clear()
                self.status.setText(_text('verifying', '正在验证账号…'))
                user = await aio.run_fn(provider.verify_session, result)
                # Only the still-visible attempt may commit an account change.
                provider.activate_session(user, result)
                self._finish()
                return
        except (RequestException, ValueError):
            self.image.clear()
            self.status.setText(_text('failed', '登录失败，请刷新二维码或尝试其他方式'))
        except OSError:
            self.status.setText(_text('save-error', '无法保存登录信息，请检查文件权限'))


class CookieLoginDialog(CookiesLoginDialog):
    async def login_with_cookies(self, cookies):
        session = Session(cookies)
        try:
            user = await aio.run_fn(provider.verify_session, session)
            if self.isVisible():
                provider.activate_session(user, session)
                self.login_succeed.emit()
        except RequestException:
            self.show_hint(_text('invalid-cookies', '无法登录，请检查网络或 Cookie'))
        except OSError:
            self.show_hint(_text('save-error', '无法保存登录信息，请检查文件权限'))
