from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram import Chat, InlineKeyboardMarkup, Message, Update, User
from telegram.ext import ContextTypes

from bot_handlers import (
    build_format_keyboard,
    button_click,
    format_choice_prompt,
    handle_summarize_click,
    help_command,
)
from llm_client import LLMError
from summarizer import (
    BOT_CHECK_MESSAGE,
    NO_TRANSCRIPT_MESSAGE,
    PLAYLIST_MESSAGE,
    summarize_url,
)


@pytest.fixture(autouse=True)
def _dont_write_known_chats(monkeypatch):
    monkeypatch.setattr('bot_handlers.remember_chat', lambda *args, **kwargs: None)


@pytest.fixture
def mock_update():
    update = MagicMock(spec=Update)
    message = MagicMock(spec=Message)
    chat = MagicMock(spec=Chat)
    user = MagicMock(spec=User)
    chat.id = 123456789
    user.id = 987654321
    message.chat = chat
    message.from_user = user
    update.message = message
    update.effective_chat = chat
    update.effective_user = user
    update.message.reply_text = AsyncMock()
    return update


@pytest.fixture
def mock_context():
    context = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    context.user_data = {}
    context.bot_data = {}
    context.bot = MagicMock()
    context.bot.set_my_commands = AsyncMock()
    return context


def test_format_keyboard_hides_summarize_when_disabled():
    with patch('bot_handlers.is_llm_enabled', return_value=False):
        markup = build_format_keyboard()
    labels = [btn.text for row in markup.inline_keyboard for btn in row]
    callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert 'אודיו 🎵' in labels
    assert 'וידאו 🎥' in labels
    assert 'סכם 📝' not in labels
    assert 'summarize' not in callbacks
    assert 'cancel' in callbacks


def test_format_keyboard_shows_summarize_when_enabled():
    with patch('bot_handlers.is_llm_enabled', return_value=True):
        markup = build_format_keyboard()
    assert isinstance(markup, InlineKeyboardMarkup)
    callbacks = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert 'summarize' in callbacks
    assert 'audio' in callbacks
    assert 'video' in callbacks


def test_format_choice_prompt_mentions_summary_only_when_enabled():
    with patch('bot_handlers.is_llm_enabled', return_value=False):
        text = format_choice_prompt(youtube_prefetching=True)
    assert 'מה להוריד לך?' in text
    assert 'סכם' not in text
    with patch('bot_handlers.is_llm_enabled', return_value=True):
        text = format_choice_prompt(youtube_prefetching=True)
    assert 'סכם' in text


@pytest.mark.asyncio
async def test_help_hides_summary_when_disabled(mock_update, mock_context):
    with patch('bot_handlers.is_llm_enabled', return_value=False):
        await help_command(mock_update, mock_context)
    text = mock_update.message.reply_text.call_args[0][0]
    assert 'סכם' not in text


@pytest.mark.asyncio
async def test_help_shows_summary_when_enabled(mock_update, mock_context):
    with patch('bot_handlers.is_llm_enabled', return_value=True):
        await help_command(mock_update, mock_context)
    text = mock_update.message.reply_text.call_args[0][0]
    assert 'סכם' in text


@pytest.mark.asyncio
async def test_button_summarize_starts_job(mock_update, mock_context):
    mock_update.callback_query = AsyncMock()
    mock_update.callback_query.data = 'summarize'
    mock_update.callback_query.message = MagicMock()
    mock_update.callback_query.message.edit_text = AsyncMock()
    mock_context.user_data = {
        'current_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
    }
    with patch('bot_handlers.is_llm_enabled', return_value=True), \
         patch('bot_handlers.is_maintenance_mode', return_value=False), \
         patch('bot_handlers.handle_summarize_click', new=AsyncMock()) as mock_handle:
        await button_click(mock_update, mock_context)
    mock_handle.assert_awaited_once()


@pytest.mark.asyncio
async def test_button_summarize_disabled_no_job(mock_update, mock_context):
    mock_update.callback_query = AsyncMock()
    mock_update.callback_query.data = 'summarize'
    mock_update.callback_query.message = MagicMock()
    mock_update.callback_query.message.edit_text = AsyncMock()
    mock_context.user_data = {
        'current_url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
    }
    with patch('bot_handlers.is_llm_enabled', return_value=False), \
         patch('bot_handlers.is_maintenance_mode', return_value=False), \
         patch('bot_handlers.run_summary_job', new=AsyncMock()) as mock_job:
        await button_click(mock_update, mock_context)
    mock_job.assert_not_called()
    text = mock_update.callback_query.message.edit_text.call_args[0][0]
    assert 'כבוי' in text


@pytest.mark.asyncio
async def test_handle_summarize_missing_url(mock_context):
    query = AsyncMock()
    query.message = MagicMock()
    query.message.edit_text = AsyncMock()
    mock_context.user_data = {}
    with patch('bot_handlers.is_llm_enabled', return_value=True):
        await handle_summarize_click(query, mock_context)
    query.message.edit_text.assert_awaited()
    assert 'שלח את הקישור שוב' in query.message.edit_text.call_args[0][0]


def test_summarize_url_playlist_raises():
    with pytest.raises(ValueError) as exc:
        summarize_url('https://www.youtube.com/playlist?list=PLxxxxxxxxxxxxxxxxxxxxxx')
    assert str(exc.value) == PLAYLIST_MESSAGE


def test_summarize_url_youtube_bot_check_is_clear(monkeypatch):
    monkeypatch.setattr(
        'summarizer.fetch_transcript',
        MagicMock(side_effect=Exception(
            "ERROR: [youtube] abc: Sign in to confirm you're not a bot"
        )),
    )
    with pytest.raises(ValueError) as exc:
        summarize_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
    assert str(exc.value) == BOT_CHECK_MESSAGE


def test_summarize_url_no_transcript(monkeypatch):
    from transcript import TranscriptResult

    monkeypatch.setattr(
        'summarizer.fetch_transcript',
        lambda url: (TranscriptResult(title='Some title', text=''), None),
    )
    with pytest.raises(ValueError) as exc:
        summarize_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
    assert str(exc.value) == NO_TRANSCRIPT_MESSAGE


def test_summarize_url_single_chunk_sends_title_not_user_ids(monkeypatch):
    from transcript import TranscriptResult

    monkeypatch.setattr(
        'summarizer.fetch_transcript',
        lambda url: (TranscriptResult(title='Public Title', text='hello there people'), None),
    )
    captured = {}

    def fake_complete(user_content, system_content=None):
        captured['user'] = user_content
        captured['system'] = system_content
        return 'סיכום סופי'

    monkeypatch.setattr('summarizer.complete', fake_complete)
    text = summarize_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
    assert 'סיכום סופי' in text
    assert 'Public Title' in captured['user']
    assert 'hello there people' in captured['user']
    assert 'chat_id' not in captured['user']
    assert 'user_id' not in captured['user']
    assert 'dQw4w9WgXcQ' not in captured['user']


def test_summarize_url_map_reduce_long_transcript(monkeypatch):
    from transcript import TranscriptResult

    long_text = ('This is a sentence. ' * 800)
    monkeypatch.setattr(
        'summarizer.fetch_transcript',
        lambda url: (TranscriptResult(title='Long', text=long_text), None),
    )
    calls = []

    def fake_complete(user_content, system_content=None):
        calls.append(user_content)
        if 'Combine these chunk summaries' in user_content:
            return 'סיכום מאוחד'
        return f'partial-{len(calls)}'

    monkeypatch.setattr('summarizer.complete', fake_complete)
    text = summarize_url('https://www.youtube.com/watch?v=aaaaaaaaaaa')
    assert 'סיכום מאוחד' in text
    assert len(calls) >= 3
    assert any('Combine these chunk summaries' in item for item in calls)


def test_summarize_url_llm_error_propagates(monkeypatch):
    from transcript import TranscriptResult

    monkeypatch.setattr(
        'summarizer.fetch_transcript',
        lambda url: (TranscriptResult(title='T', text='hello transcript'), None),
    )
    monkeypatch.setattr(
        'summarizer.complete',
        MagicMock(side_effect=LLMError('הסיכום לקח יותר מדי זמן, נסה שוב ⏱️')),
    )
    with pytest.raises(LLMError) as exc:
        summarize_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
    assert 'יותר מדי זמן' in exc.value.user_message
