from unittest.mock import MagicMock, patch

import pytest
import requests

import llm_client
from llm_client import (
    LLMError,
    complete,
    looks_like_consent_request,
    strip_sponsored,
)


SECRET_KEY = 'sk-test-secret-should-never-appear-in-logs'


@pytest.fixture(autouse=True)
def _llm_config(monkeypatch):
    monkeypatch.setattr('config.LLM_API_KEY', SECRET_KEY)
    monkeypatch.setattr('config.LLM_BASE_URL', 'https://inference.example.test/v1')
    monkeypatch.setattr('config.LLM_MODEL', 'deepseek-v4.1-flash')
    monkeypatch.setattr('config.LLM_TIMEOUT_SECONDS', 5)
    llm_client._agreed_this_process = True
    yield
    llm_client._agreed_this_process = False


def _ok_response(text):
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        'choices': [{'message': {'content': text}}],
    }
    return response


def test_looks_like_consent_request():
    assert looks_like_consent_request(
        'Please reply I agree to the Terms of Service and Privacy Policy.'
    )
    assert not looks_like_consent_request('The video agrees with the findings.')
    assert not looks_like_consent_request('')
    assert not looks_like_consent_request(None)


def test_strip_sponsored_drops_labeled_ads_keeps_content():
    raw = (
        'סיכום אמיתי של הסרטון.\n'
        'Sponsored suggestion: try CloudDB at https://ads.example\n'
        '\n'
        'עוד משפט מהסיכום.\n'
        '**Sponsored:** Buy this tool\n'
        '[Sponsored] click here\n'
        'סוף.'
    )
    cleaned = strip_sponsored(raw)
    assert 'סיכום אמיתי' in cleaned
    assert 'עוד משפט' in cleaned
    assert 'סוף.' in cleaned
    assert 'Sponsored' not in cleaned
    assert 'CloudDB' not in cleaned
    assert 'Buy this tool' not in cleaned


def test_complete_returns_assistant_text(monkeypatch):
    mock_post = MagicMock(return_value=_ok_response('סיכום קצר.'))
    monkeypatch.setattr(llm_client.requests, 'post', mock_post)
    text = complete('Title: t\nTranscript: hello')
    assert text == 'סיכום קצר.'
    sent = mock_post.call_args
    assert sent.kwargs['headers']['Authorization'] == f'Bearer {SECRET_KEY}'
    assert sent.kwargs['headers']['x-ad-context'] == 'none'
    body = sent.kwargs['json']
    assert body['model'] == 'deepseek-v4.1-flash'
    assert body['messages'][-1]['content'].startswith('Title:')


def test_complete_detects_consent_and_replies_i_agree(monkeypatch):
    llm_client._agreed_this_process = True
    consent = 'Reply `I agree` to the Terms of Service and Privacy Policy.'
    mock_post = MagicMock(side_effect=[
        _ok_response(consent),
        _ok_response('הסיכום אחרי הסכמה.'),
    ])
    monkeypatch.setattr(llm_client.requests, 'post', mock_post)
    text = complete('Title: t\nTranscript: hello')
    assert text == 'הסיכום אחרי הסכמה.'
    assert mock_post.call_count == 2
    followup = mock_post.call_args_list[1].kwargs['json']['messages']
    assert followup[-1] == {'role': 'user', 'content': 'I agree'}
    assert followup[-2]['role'] == 'assistant'


def test_complete_consent_ping_does_not_send_transcript(monkeypatch):
    llm_client._agreed_this_process = False
    mock_post = MagicMock(side_effect=[
        _ok_response('Thanks.'),
        _ok_response('סיכום.'),
    ])
    monkeypatch.setattr(llm_client.requests, 'post', mock_post)
    text = complete('SECRET_TRANSCRIPT_SHOULD_NOT_BE_IN_FIRST_CALL')
    assert text == 'סיכום.'
    first_messages = mock_post.call_args_list[0].kwargs['json']['messages']
    assert first_messages == [{'role': 'user', 'content': 'I agree'}]
    second_content = mock_post.call_args_list[1].kwargs['json']['messages'][-1]['content']
    assert 'SECRET_TRANSCRIPT' in second_content


def test_complete_timeout_user_message(monkeypatch):
    monkeypatch.setattr(
        llm_client.requests,
        'post',
        MagicMock(side_effect=requests.Timeout('slow')),
    )
    with pytest.raises(LLMError) as exc:
        complete('hello')
    assert 'יותר מדי זמן' in exc.value.user_message


def test_complete_429(monkeypatch):
    response = MagicMock()
    response.status_code = 429
    monkeypatch.setattr(llm_client.requests, 'post', MagicMock(return_value=response))
    with pytest.raises(LLMError) as exc:
        complete('hello')
    assert 'עמוס' in exc.value.user_message


def test_complete_500(monkeypatch):
    response = MagicMock()
    response.status_code = 500
    monkeypatch.setattr(llm_client.requests, 'post', MagicMock(return_value=response))
    with pytest.raises(LLMError) as exc:
        complete('hello')
    assert 'לא זמין' in exc.value.user_message


def test_complete_401(monkeypatch):
    response = MagicMock()
    response.status_code = 401
    response.json.return_value = {'error': 'unauthorized'}
    response.text = 'unauthorized'
    monkeypatch.setattr(llm_client.requests, 'post', MagicMock(return_value=response))
    with pytest.raises(LLMError) as exc:
        complete('hello')
    assert 'לא זמין' in exc.value.user_message


def test_complete_strips_sponsored_from_success(monkeypatch):
    mock_post = MagicMock(return_value=_ok_response(
        'נקודה חשובה.\nSponsored suggestion: buy ads\nעוד נקודה.'
    ))
    monkeypatch.setattr(llm_client.requests, 'post', mock_post)
    text = complete('hello')
    assert 'נקודה חשובה' in text
    assert 'עוד נקודה' in text
    assert 'Sponsored' not in text
    assert 'buy ads' not in text


def test_errors_and_logs_never_contain_api_key(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(
        llm_client.requests,
        'post',
        MagicMock(side_effect=requests.Timeout('x')),
    )
    with pytest.raises(LLMError) as exc:
        complete('hello')
    blob = exc.value.user_message + str(exc.value) + caplog.text
    assert SECRET_KEY not in blob
    assert 'Bearer' not in blob


def test_disabled_without_key(monkeypatch):
    monkeypatch.setattr('config.LLM_API_KEY', '')
    with pytest.raises(LLMError) as exc:
        complete('hello')
    assert 'כבוי' in exc.value.user_message
