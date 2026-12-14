"""לקוח OpenAI-compatible לסיכומים. בלי SDK, בלי מפתח בלוגים."""
import threading

import requests

import config
from logger_setup import logger

CONSENT_REPLY = 'I agree'
_AD_CONTEXT_HEADER = 'none'

_lock = threading.Lock()
_agreed_this_process = False


class LLMError(Exception):
    """שגיאת LLM עם הודעה בעברית למשתמש (בלי גוף בקשה/מפתח)."""

    def __init__(self, user_message, log_message=None):
        self.user_message = user_message
        super().__init__(log_message or user_message)


def looks_like_consent_request(text):
    """True אם זו בקשת הסכמה ל-ToS, לא סיכום אמיתי."""
    if not text:
        return False
    lower = text.lower()
    if 'i agree' not in lower:
        return False
    return any(
        needle in lower
        for needle in ('terms of service', 'privacy policy', 'terms and', 'reply `i agree`',
                       'reply "i agree"', 'reply i agree', 'explicit consent')
    )


def strip_sponsored(text):
    """מסיר בלוקים שמסומנים Sponsored/Advertisement. לא מציגים פרסומות למשתמש."""
    if not text:
        return ''
    kept = []
    skipping = False
    for line in text.splitlines():
        low = line.strip().lower()
        labeled_ad = (
            low.startswith('sponsored')
            or low.startswith('**sponsored')
            or low.startswith('advertisement')
            or low.startswith('**advertisement')
            or '[sponsored]' in low
            or 'sponsored suggestion' in low
        )
        if labeled_ad:
            skipping = True
            continue
        if skipping and not line.strip():
            continue
        skipping = False
        kept.append(line)
    return '\n'.join(kept).strip()


def _message_text(payload):
    try:
        choice = (payload.get('choices') or [None])[0] or {}
        message = choice.get('message') or {}
        content = message.get('content')
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get('type') in (None, 'text'):
                    parts.append(item.get('text') or '')
            return ''.join(parts).strip()
        return (choice.get('text') or '').strip()
    except Exception:
        return ''


def _post_chat(messages):
    if not config.LLM_API_KEY:
        raise LLMError('סיכום כבוי כרגע.')

    url = f'{config.LLM_BASE_URL.rstrip("/")}/chat/completions'
    headers = {
        'Authorization': f'Bearer {config.LLM_API_KEY}',
        'Content-Type': 'application/json',
        'x-ad-context': _AD_CONTEXT_HEADER,
    }
    body = {
        'model': config.LLM_MODEL,
        'messages': messages,
        'temperature': 0.2,
        'max_tokens': 1024,
    }
    try:
        response = requests.post(
            url,
            json=body,
            headers=headers,
            timeout=config.LLM_TIMEOUT_SECONDS,
        )
    except requests.Timeout as exc:
        logger.warning('LLM request timed out')
        raise LLMError('הסיכום לקח יותר מדי זמן, נסה שוב ⏱️') from exc
    except requests.RequestException as exc:
        logger.warning('LLM request failed: %s', type(exc).__name__)
        raise LLMError('לא הצלחתי להתחבר לשירות הסיכום. נסה שוב בעוד כמה דקות 😕') from exc

    if response.status_code in (401, 403):
        # 403 יכול להיות גם בקשת הסכמה בגוף JSON, לא רק מפתח רע.
        text = ''
        try:
            text = _message_text(response.json()) or (response.text or '')
        except ValueError:
            text = response.text or ''
        if looks_like_consent_request(text) or (CONSENT_REPLY.lower() in (text or '').lower()):
            return text.strip()
        logger.warning('LLM auth/forbidden status=%s', response.status_code)
        raise LLMError('סיכום לא זמין כרגע 😕')

    if response.status_code == 429:
        logger.warning('LLM rate limited status=429')
        raise LLMError('שירות הסיכום עמוס כרגע, נסה שוב בעוד כמה דקות 😕')

    if response.status_code >= 500:
        logger.warning('LLM server error status=%s', response.status_code)
        raise LLMError('שירות הסיכום לא זמין כרגע, נסה שוב 😕')

    if response.status_code >= 400:
        logger.warning('LLM client error status=%s', response.status_code)
        raise LLMError('לא הצלחתי לסכם עכשיו. אפשר לנסות שוב 😕')

    try:
        payload = response.json()
    except ValueError as exc:
        logger.warning('LLM returned non-JSON')
        raise LLMError('קיבלתי תשובה לא תקינה משירות הסיכום 😕') from exc

    text = _message_text(payload)
    if not text:
        raise LLMError('קיבלתי תשובה ריקה משירות הסיכום 😕')
    return text


def _send_consent_only():
    """קריאת הסכמה בלי תמלול — לפי התיעוד Reply `I agree`."""
    return _post_chat([{'role': 'user', 'content': CONSENT_REPLY}])


def complete(user_content, system_content=None):
    """קריאת chat completion אחת. מטפל בהסכמת Freepi ובפרסומות."""
    global _agreed_this_process

    messages = []
    if system_content:
        messages.append({'role': 'system', 'content': system_content})
    messages.append({'role': 'user', 'content': user_content})

    with _lock:
        needs_consent_ping = not _agreed_this_process

    if needs_consent_ping:
        try:
            ping = _send_consent_only()
            if not looks_like_consent_request(ping):
                with _lock:
                    _agreed_this_process = True
        except LLMError:
            # אם הפינג נכשל, עדיין מנסים את הבקשה האמיתית + זיהוי הסכמה בתשובה.
            logger.warning('LLM consent ping failed; will detect consent on the real request')

    text = _post_chat(messages)

    if looks_like_consent_request(text):
        followup = list(messages)
        followup.append({'role': 'assistant', 'content': text})
        followup.append({'role': 'user', 'content': CONSENT_REPLY})
        text = _post_chat(followup)
        if looks_like_consent_request(text):
            # סשן לא נדבק בין בקשות: I agree + הפרומפט באותה מערך הודעות.
            combined = []
            if system_content:
                combined.append({'role': 'system', 'content': system_content})
            combined.append({'role': 'user', 'content': CONSENT_REPLY})
            combined.append({'role': 'user', 'content': user_content})
            text = _post_chat(combined)

    if looks_like_consent_request(text):
        logger.warning('LLM still returned a consent prompt after I agree')
        raise LLMError('שירות הסיכום ביקש אישור תנאים ולא החזיר סיכום. נסה שוב 😕')

    with _lock:
        _agreed_this_process = True

    cleaned = strip_sponsored(text)
    if not cleaned:
        raise LLMError('קיבלתי תשובה ריקה משירות הסיכום 😕')
    return cleaned
