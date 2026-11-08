import pytest


@pytest.fixture(autouse=True)
def _no_real_telegram(monkeypatch):
    import notify

    monkeypatch.setattr(notify, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(notify, "TELEGRAM_CHAT_ID", "")
