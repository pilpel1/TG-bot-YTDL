import logging

import pytest

from download_manager import (
    call_with_youtube_bot_check_retry,
    is_youtube_bot_check_error,
)


BOT_CHECK_ERROR = "ERROR: [youtube] abc123: Sign in to confirm you're not a bot."
BOT_CHECK_ERROR_UNICODE = (
    "ERROR: [youtube] abc123: Sign in to confirm you\u2019re not a bot."
)


class FakeDownloadError(Exception):
    pass


@pytest.fixture
def retry_settings(monkeypatch):
    monkeypatch.setattr('download_manager.YOUTUBE_BOT_CHECK_RETRY_ATTEMPTS', 3)
    monkeypatch.setattr('download_manager.YOUTUBE_BOT_CHECK_RETRY_DELAYS', [5, 10])


@pytest.fixture
def recorded_sleeps(monkeypatch):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr('download_manager.asyncio.sleep', fake_sleep)
    return slept


def test_is_youtube_bot_check_error_matches_case_and_apostrophe():
    assert is_youtube_bot_check_error(FakeDownloadError(BOT_CHECK_ERROR))
    assert is_youtube_bot_check_error(FakeDownloadError(BOT_CHECK_ERROR.upper()))
    assert is_youtube_bot_check_error(FakeDownloadError(BOT_CHECK_ERROR_UNICODE))
    assert not is_youtube_bot_check_error(FakeDownloadError("Sign in to confirm your age"))
    assert not is_youtube_bot_check_error(FakeDownloadError("Requested format is not available"))


@pytest.mark.asyncio
async def test_retries_bot_check_error_then_succeeds(retry_settings, recorded_sleeps, caplog):
    calls = {'n': 0}

    def operation():
        calls['n'] += 1
        if calls['n'] < 3:
            raise FakeDownloadError(BOT_CHECK_ERROR_UNICODE)
        return {'id': 'abc123'}

    caplog.set_level(logging.WARNING)
    result = await call_with_youtube_bot_check_retry(
        operation,
        operation_name='download',
    )

    assert result == {'id': 'abc123'}
    assert calls['n'] == 3
    assert recorded_sleeps == [5, 10]
    retry_logs = [record for record in caplog.records if 'bot-check' in record.getMessage()]
    assert len(retry_logs) == 2
    assert 'attempt 1/3' in retry_logs[0].getMessage()
    assert 'retrying in 5s' in retry_logs[0].getMessage()
    assert 'attempt 2/3' in retry_logs[1].getMessage()
    assert 'retrying in 10s' in retry_logs[1].getMessage()


@pytest.mark.asyncio
async def test_gives_up_after_max_attempts_with_original_error(
    retry_settings, recorded_sleeps, caplog
):
    original = FakeDownloadError(BOT_CHECK_ERROR)
    calls = {'n': 0}

    def operation():
        calls['n'] += 1
        raise original

    caplog.set_level(logging.WARNING)
    with pytest.raises(FakeDownloadError) as excinfo:
        await call_with_youtube_bot_check_retry(
            operation,
            operation_name='size/info lookup',
        )

    assert excinfo.value is original
    assert calls['n'] == 3
    assert recorded_sleeps == [5, 10]
    retry_logs = [record for record in caplog.records if 'bot-check' in record.getMessage()]
    assert len(retry_logs) == 2
    assert 'size/info lookup' in retry_logs[0].getMessage()


@pytest.mark.asyncio
async def test_does_not_retry_other_errors(retry_settings, recorded_sleeps, caplog):
    original = FakeDownloadError("ERROR: [youtube] abc123: Requested format is not available")
    calls = {'n': 0}

    def operation():
        calls['n'] += 1
        raise original

    caplog.set_level(logging.WARNING)
    with pytest.raises(FakeDownloadError) as excinfo:
        await call_with_youtube_bot_check_retry(
            operation,
            operation_name='download',
        )

    assert excinfo.value is original
    assert calls['n'] == 1
    assert recorded_sleeps == []
    assert not any('bot-check' in record.getMessage() for record in caplog.records)
