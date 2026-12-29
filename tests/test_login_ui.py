"""Exercise login task cancellation with a real, offscreen Qt dialog."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
pytest.importorskip('PyQt6.QtWidgets')

from fuo_qqmusic import login, provider_ui as ui  # noqa: E402
from fuo_qqmusic.login import Session  # noqa: E402
from fuo_qqmusic.provider import QQProvider  # noqa: E402


@pytest.fixture(scope='module')
def application():
    return ui.QtWidgets.QApplication.instance() or ui.QtWidgets.QApplication([])


@pytest.fixture
def dialog(application, monkeypatch):
    instance = ui.QRLoginDialog()
    monkeypatch.setattr(ui, 'provider', QQProvider())
    monkeypatch.setattr(instance, '_show_image', Mock())
    monkeypatch.setattr(ui, 'POLL_INTERVAL', 0)
    yield instance
    instance.close()


def test_only_current_channel_can_finish_login(dialog, monkeypatch):
    account = Session({'uin': '10086'})
    user = object()
    commit = Mock()
    monkeypatch.setattr(ui.provider, 'activate_session', commit)

    async def scenario():
        pending = asyncio.Event()

        async def run_fn(fn, *args):
            if fn == ui.provider.verify_session:
                assert args == (account,)
                return user
            if isinstance(fn.__self__, ui.WeChatLogin):
                pending.set()
                await asyncio.Future()
            assert isinstance(fn.__self__, ui.QQLogin)
            return b'image' if fn.__name__ == 'create' else account

        monkeypatch.setattr(ui.aio, 'run_fn', run_fn)
        dialog.show()
        await asyncio.wait_for(pending.wait(), timeout=1)
        old = dialog._task
        dialog.channels.setCurrentIndex(1)
        await asyncio.wait_for(dialog._task, timeout=1)
        assert old.cancelled()
        assert not dialog.isVisible()
        commit.assert_called_once_with(user, account)

    asyncio.run(scenario())


def test_hiding_cancels_pending_verification(dialog, monkeypatch):
    commit = Mock()
    monkeypatch.setattr(ui.provider, 'activate_session', commit)

    async def scenario():
        verifying = asyncio.Event()

        async def run_fn(fn, *args):
            if fn == ui.provider.verify_session:
                verifying.set()
                await asyncio.Future()
            return b'image' if fn.__name__ == 'create' else Session({'uin': '123'})

        monkeypatch.setattr(ui.aio, 'run_fn', run_fn)
        dialog.show()
        await asyncio.wait_for(verifying.wait(), timeout=1)
        task = dialog._task
        dialog.close()
        await asyncio.sleep(0)
        assert task.cancelled()
        commit.assert_not_called()

    asyncio.run(scenario())


def test_cookie_fallback_cancels_polling(application, monkeypatch):
    async def scenario():
        monkeypatch.setattr(ui, 'provider', QQProvider())
        monkeypatch.setattr(ui.aio, 'run_fn', lambda *args: asyncio.Future())
        provider_ui = ui.ProviderUI(None)
        provider_ui.login_or_go_home()
        qr = provider_ui._dialog
        await asyncio.sleep(0)
        task = qr._task
        qr.cookies.click()
        await asyncio.sleep(0)
        assert task.cancelled()
        assert not qr.isVisible()
        assert isinstance(provider_ui._dialog, ui.CookieLoginDialog)
        assert provider_ui._dialog.isVisible()
        provider_ui._dialog.close()

    asyncio.run(scenario())


def test_pasted_cookies_are_verified(application, monkeypatch, tmp_path):
    monkeypatch.setattr(login, 'USER_INFO_FILE', str(tmp_path / 'account.json'))
    monkeypatch.setattr(ui, 'provider', QQProvider())
    user = SimpleNamespace(identifier='123', name='Listener')
    dialog = ui.CookieLoginDialog('https://y.qq.com')

    async def scenario():
        dialog.show()
        try:
            await dialog.login_with_cookies({})
            assert dialog.isVisible()
            assert not os.path.exists(login.USER_INFO_FILE)
            assert not ui.provider.has_current_user()
            verify = Mock(return_value=user)
            monkeypatch.setattr(ui.provider, 'verify_session', verify)
            dialog.cookies_text_edit.setPlainText('uin=123; qqmusic_key=test')
            await dialog.login()
            assert not dialog.isVisible()
            assert ui.provider.get_current_user() is user
            assert verify.call_args.args[0].cookies == Session.load().cookies == {
                'uin': '123', 'qqmusic_key': 'test',
            }
            assert Session.load().credentials is None
        finally:
            dialog.close()

    asyncio.run(scenario())
