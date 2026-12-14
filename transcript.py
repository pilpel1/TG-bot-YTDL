"""חילוץ תמלול מכתוביות yt-dlp, פירוק VTT/SRT/json3, וחלוקה לצ'אנקים."""
import html
import json
import re
from urllib.parse import urlparse

import requests
import yt_dlp

from download_cache import YOUTUBE_HOSTS, normalize_media_url
from logger_setup import logger
from utils import is_youtube_playlist_url

# שפה: כל כתובית מתקבלת; עדיפות לעברית ואז אנגלית.
LANG_PRIORITY = ('he', 'iw', 'he-il', 'en-orig', 'en', 'en-us', 'en-gb')
CAPTION_EXT_PRIORITY = ('vtt', 'srt', 'json3')
CHUNK_CHARS = 10000
CHUNK_OVERLAP = 300
MAX_TRANSCRIPT_CHARS = 80000
MAX_CHUNKS = 8
CAPTION_FETCH_TIMEOUT = 30

_VTT_TIME = re.compile(
    r'^\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s+-->\s+\d{1,2}:\d{2}'
)
_SRT_TIME = re.compile(
    r'^\d{2}:\d{2}:\d{2}[,.]\d{3}\s+-->\s+\d{2}:\d{2}:\d{2}'
)
_TAG = re.compile(r'<[^>]+>')
_WEBVTT_HEADER = re.compile(r'^(WEBVTT|NOTE|STYLE|REGION|KIND|Language)\b', re.I)


class TranscriptResult:
    def __init__(self, title='', text='', language=None, source=None):
        self.title = title or ''
        self.text = text or ''
        self.language = language
        self.source = source  # 'manual' / 'auto' / None

    @property
    def available(self):
        return bool(self.text.strip())


def resolve_summary_url(url):
    """מחזיר (url_לסרטון_בודד, סיבת_סירוב או None).

    פלייליסט/מיקס בלי מזהה סרטון → ('playlist'). קישור יוטיוב עם v= מסוכם
    כסרטון בודד גם אם יש list=.
    """
    url = (url or '').strip()
    if not url:
        return None, 'missing'
    key = normalize_media_url(url)
    if key.startswith('youtube:'):
        video_id = key.split(':', 1)[1]
        if video_id:
            return f'https://www.youtube.com/watch?v={video_id}', None
    host = ''
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or '').lower()
        if host.startswith('www.'):
            host = host[4:]
    except Exception:
        host = ''
    if host in YOUTUBE_HOSTS:
        path = (parsed.path or '').lower()
        if 'playlist' in path or (is_youtube_playlist_url(url) and 'v=' not in url):
            return None, 'playlist'
    return url, None


def _usable_tracks(store):
    tracks = {}
    for lang, formats in (store or {}).items():
        if not lang or lang == 'live_chat' or not formats:
            continue
        tracks[lang] = formats
    return tracks


def _lang_key(lang):
    return (lang or '').lower().split('.')[0]


def pick_caption_track(info):
    """בוחר כתובית: ידנית לפני אוטומטית, עברית לפני אנגלית, אחרת הראשונה."""
    manual = _usable_tracks(info.get('subtitles') if info else None)
    auto = _usable_tracks(info.get('automatic_captions') if info else None)

    def match(store, preferred):
        exact = {_lang_key(lang): lang for lang in store}
        if preferred in exact:
            return exact[preferred]
        for lang in store:
            if _lang_key(lang).startswith(preferred):
                return lang
        return None

    for store, kind in ((manual, 'manual'), (auto, 'auto')):
        for preferred in LANG_PRIORITY:
            lang = match(store, preferred)
            if lang:
                return lang, store[lang], kind
        if store:
            lang = next(iter(store))
            return lang, store[lang], 'manual' if store is manual else 'auto'
    return None, None, None


def _best_caption_format(formats):
    by_ext = {}
    for item in formats or []:
        if not isinstance(item, dict):
            continue
        ext = (item.get('ext') or '').lower()
        href = item.get('url')
        if href and ext:
            by_ext[ext] = href
    for ext in CAPTION_EXT_PRIORITY:
        if ext in by_ext:
            return ext, by_ext[ext]
    if by_ext:
        ext = next(iter(by_ext))
        return ext, by_ext[ext]
    return None, None


def _dedupe_lines(lines):
    out = []
    prev = None
    for line in lines:
        cleaned = ' '.join(line.split())
        if not cleaned or cleaned == prev:
            continue
        out.append(cleaned)
        prev = cleaned
    return out


def parse_vtt(text):
    lines = []
    for raw in (text or '').replace('\r\n', '\n').split('\n'):
        line = raw.strip()
        if not line or _WEBVTT_HEADER.match(line) or _VTT_TIME.match(line):
            continue
        if line.isdigit() or line.startswith('X-TIMESTAMP'):
            continue
        line = html.unescape(_TAG.sub('', line))
        if line:
            lines.append(line)
    return '\n'.join(_dedupe_lines(lines))


def parse_srt(text):
    lines = []
    for raw in (text or '').replace('\r\n', '\n').split('\n'):
        line = raw.strip()
        if not line or line.isdigit() or _SRT_TIME.match(line):
            continue
        line = html.unescape(_TAG.sub('', line))
        if line:
            lines.append(line)
    return '\n'.join(_dedupe_lines(lines))


def parse_json3(text):
    try:
        data = json.loads(text)
    except ValueError:
        return ''
    lines = []
    for event in data.get('events') or []:
        if not isinstance(event, dict):
            continue
        piece = ''.join(
            (seg.get('utf8') or '') for seg in (event.get('segs') or [])
            if isinstance(seg, dict)
        )
        piece = piece.replace('\n', ' ').strip()
        if piece:
            lines.append(piece)
    return '\n'.join(_dedupe_lines(lines))


def parse_caption_payload(text, ext):
    ext = (ext or '').lower()
    if ext == 'json3':
        return parse_json3(text)
    if ext == 'srt':
        return parse_srt(text)
    return parse_vtt(text)


def chunk_transcript(text, max_chars=CHUNK_CHARS, overlap=CHUNK_OVERLAP, max_chunks=MAX_CHUNKS):
    """מפצל תמלול ארוך לצ'אנקים עם חפיפה קטנה, עד max_chunks."""
    text = ' '.join((text or '').split())
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    chunks = []
    start = 0
    length = len(text)
    while start < length and len(chunks) < max_chunks:
        end = min(length, start + max_chars)
        if end < length:
            window = text[start:end]
            cut = max(window.rfind('. '), window.rfind('? '), window.rfind('! '))
            if cut >= max_chars // 2:
                end = start + cut + 1
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= length:
            break
        start = max(end - overlap, start + 1)
    return chunks


def _ydl_info_opts():
    return {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'noplaylist': True,
        'socket_timeout': 30,
        'writesubtitles': False,
        'writeautomaticsub': False,
    }


def extract_media_info(url):
    with yt_dlp.YoutubeDL(_ydl_info_opts()) as ydl:
        info = ydl.extract_info(url, download=False) or {}
    if info.get('_type') == 'playlist' or info.get('entries'):
        return None, 'playlist'
    return info, None


def _download_caption_body(ext, href):
    response = requests.get(
        href,
        timeout=CAPTION_FETCH_TIMEOUT,
        headers={
            'User-Agent': (
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/121.0.0.0 Safari/537.36'
            ),
            'Accept-Language': 'he,en;q=0.8',
        },
    )
    response.raise_for_status()
    response.encoding = response.encoding or 'utf-8'
    return parse_caption_payload(response.text, ext)


def fetch_transcript(url):
    """מוריד כתוביות (ידניות או אוטומטיות) בלי את קובץ המדיה.

    מחזיר TranscriptResult. כשאין כתוביות — text ריק, לא זורק.
    זורק yt-dlp/requests רק על כשל רשת אמיתי.
    """
    info, reason = extract_media_info(url)
    if reason == 'playlist' or info is None:
        return TranscriptResult(), 'playlist'

    title = info.get('title') or ''
    lang, formats, kind = pick_caption_track(info)
    if not lang:
        return TranscriptResult(title=title), None

    ext, href = _best_caption_format(formats)
    if not href:
        return TranscriptResult(title=title), None

    try:
        text = _download_caption_body(ext, href)
    except Exception as exc:
        logger.warning('Caption download failed for lang=%s ext=%s: %s', lang, ext, type(exc).__name__)
        return TranscriptResult(title=title), None

    if len(text) > MAX_TRANSCRIPT_CHARS:
        text = text[:MAX_TRANSCRIPT_CHARS]
    return TranscriptResult(title=title, text=text, language=lang, source=kind), None
