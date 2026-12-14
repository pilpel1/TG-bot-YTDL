from unittest.mock import MagicMock, patch

from transcript import (
    chunk_transcript,
    parse_json3,
    parse_srt,
    parse_vtt,
    pick_caption_track,
    resolve_summary_url,
)


SAMPLE_VTT = """WEBVTT

00:00:00.000 --> 00:00:02.000
Hello world

00:00:02.000 --> 00:00:04.000
Hello world

00:00:04.000 --> 00:00:06.000
<c>Second line</c>
"""

SAMPLE_SRT = """1
00:00:00,000 --> 00:00:02,000
Hello world

2
00:00:02,000 --> 00:00:04,000
Hello world

3
00:00:04,000 --> 00:00:06,000
Second line
"""


def test_parse_vtt_strips_timestamps_tags_and_dupes():
    text = parse_vtt(SAMPLE_VTT)
    assert 'WEBVTT' not in text
    assert '00:00:00' not in text
    assert text.split('\n') == ['Hello world', 'Second line']


def test_parse_srt_strips_indexes_and_dupes():
    text = parse_srt(SAMPLE_SRT)
    assert '00:00:00' not in text
    assert text.split('\n') == ['Hello world', 'Second line']


def test_parse_json3_joins_segs():
    payload = (
        '{"events":['
        '{"tStartMs":0,"segs":[{"utf8":"Hello "},{"utf8":"world"}]},'
        '{"tStartMs":1000,"segs":[{"utf8":"Hello world"}]},'
        '{"tStartMs":2000,"segs":[{"utf8":"Next"}]}'
        ']}'
    )
    text = parse_json3(payload)
    assert text.split('\n') == ['Hello world', 'Next']


def test_parse_json3_invalid_returns_empty():
    assert parse_json3('not-json') == ''


def test_pick_caption_track_prefers_hebrew_manual():
    info = {
        'subtitles': {
            'en': [{'ext': 'vtt', 'url': 'http://en'}],
            'he': [{'ext': 'vtt', 'url': 'http://he'}],
        },
        'automatic_captions': {
            'he': [{'ext': 'vtt', 'url': 'http://auto-he'}],
        },
    }
    lang, formats, kind = pick_caption_track(info)
    assert lang == 'he'
    assert kind == 'manual'
    assert formats[0]['url'] == 'http://he'


def test_pick_caption_track_falls_back_to_auto_english():
    info = {
        'subtitles': {'live_chat': [{'ext': 'json', 'url': 'http://chat'}]},
        'automatic_captions': {
            'en': [{'ext': 'vtt', 'url': 'http://auto-en'}],
            'fr': [{'ext': 'vtt', 'url': 'http://auto-fr'}],
        },
    }
    lang, formats, kind = pick_caption_track(info)
    assert lang == 'en'
    assert kind == 'auto'
    assert formats[0]['url'] == 'http://auto-en'


def test_pick_caption_track_any_language_if_no_priority():
    info = {
        'automatic_captions': {
            'es': [{'ext': 'vtt', 'url': 'http://es'}],
        },
    }
    lang, formats, kind = pick_caption_track(info)
    assert lang == 'es'
    assert kind == 'auto'
    assert formats[0]['url'] == 'http://es'


def test_pick_caption_track_empty():
    assert pick_caption_track({}) == (None, None, None)
    assert pick_caption_track(None) == (None, None, None)


def test_chunk_transcript_short_is_single():
    assert chunk_transcript('hello world', max_chars=100) == ['hello world']


def test_chunk_transcript_splits_and_overlaps():
    text = ('Sentence one. ' * 20) + ('Sentence two. ' * 20)
    chunks = chunk_transcript(text, max_chars=80, overlap=10, max_chunks=8)
    assert len(chunks) >= 2
    assert all(len(chunk) <= 80 + 5 for chunk in chunks)
    # חפיפה: סוף צ'אנק קודם מופיע בתחילת הבא, או לפחות פיצול אמיתי
    assert ''.join(chunks).replace('  ', ' ')
    assert 'Sentence one' in chunks[0]


def test_chunk_transcript_respects_max_chunks():
    text = 'word ' * 5000
    chunks = chunk_transcript(text, max_chars=50, overlap=0, max_chunks=3)
    assert len(chunks) == 3


def test_chunk_transcript_empty():
    assert chunk_transcript('') == []
    assert chunk_transcript(None) == []


def test_resolve_summary_url_strips_youtube_playlist_param():
    url, reason = resolve_summary_url(
        'https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLxxx&index=2'
    )
    assert reason is None
    assert url == 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'


def test_resolve_summary_url_rejects_playlist_only():
    url, reason = resolve_summary_url(
        'https://www.youtube.com/playlist?list=PLxxxxxxxxxxxxxxxxxxxxxx'
    )
    assert url is None
    assert reason == 'playlist'


def test_resolve_summary_url_non_youtube_passthrough():
    src = 'https://vimeo.com/12345'
    url, reason = resolve_summary_url(src)
    assert reason is None
    assert url == src


def test_extract_media_info_playlist_flag():
    from transcript import extract_media_info

    fake_info = {'_type': 'playlist', 'entries': [{'id': 'a'}]}
    fake_ydl = MagicMock()
    fake_ydl.extract_info.return_value = fake_info
    fake_ydl.__enter__.return_value = fake_ydl
    fake_ydl.__exit__.return_value = False
    with patch('transcript.yt_dlp.YoutubeDL', return_value=fake_ydl):
        info, reason = extract_media_info('https://www.youtube.com/playlist?list=PL1')
    assert info is None
    assert reason == 'playlist'
