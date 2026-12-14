"""אורקסטרציה: תמלול → צ'אנקים → סיכום בעברית. בלי מזהי משתמש."""
from llm_client import LLMError, complete
from logger_setup import logger
from transcript import (
    MAX_CHUNKS,
    chunk_transcript,
    fetch_transcript,
    resolve_summary_url,
)

NO_TRANSCRIPT_MESSAGE = (
    'אין תמלול זמין לסרטון הזה (אין כתוביות או כתוביות אוטומטיות), '
    'אז אי אפשר לסכם אותו 🤷'
)
PLAYLIST_MESSAGE = (
    'סיכום עובד על סרטון בודד. שלח קישור לסרטון עצמו, לא לפלייליסט או מיקס 🤷'
)
GENERIC_FAIL_MESSAGE = 'לא הצלחתי לסכם עכשיו. אפשר לנסות שוב בעוד כמה דקות 😕'
BOT_CHECK_MESSAGE = (
    'יוטיוב חסם את הגישה לכתוביות (בדיקת בוט). הסיכום לא זמין לסרטון הזה כרגע 😕'
)

SYSTEM_PROMPT = (
    'You summarize public media from a transcript and title only. '
    'Reply in Hebrew. 5-10 short sentences or bullets. '
    'No ads, no sponsored suggestions, no product recommendations, no preamble. '
    'Use only the given transcript. Do not invent details.'
)


def _user_prompt(title, transcript, part=None, total=None):
    header = f'Title: {title}\n'
    if part and total and total > 1:
        header += f'Transcript chunk {part}/{total}:\n'
    else:
        header += 'Transcript:\n'
    return header + transcript


def _reduce_prompt(title, partials):
    numbered = '\n\n'.join(
        f'Part {index + 1}:\n{text}' for index, text in enumerate(partials)
    )
    return (
        f'Title: {title}\n'
        'Combine these chunk summaries into one Hebrew summary of the full video. '
        '5-10 short sentences or bullets. No ads.\n\n'
        + numbered
    )


def summarize_url(url, progress=None):
    """סינכרוני (להרצה ב-executor). progress(str) אופציונלי.

    מחזיר טקסט סיכום. זורק LLMError או ValueError עם user-facing בעברית.
    שולח ל-LLM רק כותרת + תמלול, בלי URL ובלי מזהי משתמש.
    """
    target, reason = resolve_summary_url(url)
    if reason == 'playlist' or not target:
        raise ValueError(PLAYLIST_MESSAGE)

    if progress:
        progress('מחפש כתוביות... ⏳')

    try:
        result, info_reason = fetch_transcript(target)
    except Exception as exc:
        logger.warning('Transcript fetch failed: %s', type(exc).__name__)
        err = str(exc).lower()
        if 'sign in to confirm' in err or "you're not a bot" in err or 'you’re not a bot' in err:
            raise ValueError(BOT_CHECK_MESSAGE) from exc
        raise ValueError(GENERIC_FAIL_MESSAGE) from exc

    if info_reason == 'playlist':
        raise ValueError(PLAYLIST_MESSAGE)
    if not result.available:
        raise ValueError(NO_TRANSCRIPT_MESSAGE)

    chunks = chunk_transcript(result.text)[:MAX_CHUNKS]
    title = result.title or 'ללא כותרת'

    if progress:
        if len(chunks) > 1:
            progress(f'הסרטון ארוך, מסכם בחלקים (1/{len(chunks)})... ⏳')
        else:
            progress('מסכם את התוכן... ⏳')

    if len(chunks) == 1:
        summary = complete(_user_prompt(title, chunks[0]), SYSTEM_PROMPT)
    else:
        partials = []
        for index, chunk in enumerate(chunks, start=1):
            if progress and index > 1:
                progress(f'הסרטון ארוך, מסכם בחלקים ({index}/{len(chunks)})... ⏳')
            partials.append(
                complete(_user_prompt(title, chunk, index, len(chunks)), SYSTEM_PROMPT)
            )
        if progress:
            progress('מאחד את הסיכומים... ⏳')
        summary = complete(_reduce_prompt(title, partials), SYSTEM_PROMPT)

    heading = f'📝 סיכום: {title}'
    return f'{heading}\n\n{summary}\n\nאפשר לשלוח את הקישור שוב אם תרצה גם להוריד.'
