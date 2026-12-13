import os
import yt_dlp
import telegram
from pathlib import Path
from logger_setup import logger, log_download, format_requester_for_log
from user_settings import remember_chat
from config import (
    DOWNLOADS_DIR,
    MAX_FILE_SIZE,
    FACEBOOK_COOKIES_FILE,
    YOUTUBE_BOT_CHECK_RETRY_ATTEMPTS,
    YOUTUBE_BOT_CHECK_RETRY_DELAYS,
)
from download_cache import get_cached_file, save_cached_file, delete_cached_file
from cache_metadata_backfill import fetch_video_metadata
from utils import (
    send_video_with_long_caption,
    is_ffmpeg_available,
    clean_filename,
    estimate_media_size,
    format_file_size,
)
import asyncio
import re
import uuid
import subprocess
import requests

UPLOAD_TIMEOUT_SECONDS = 600

async def safe_edit_message(message, text):
    """עדכון הודעה עם טיפול בשגיאות.

    הודעה שנמחקה כבר (למשל אחרי אודיו במשלוח אודיו+וידאו) לא מפילה את ההורדה
    ולא שולחת 'משהו השתבש' למשתמש.
    """
    try:
        await message.edit_text(text)
        return True
    except telegram.error.BadRequest as e:
        err = str(e).lower()
        if 'message is not modified' in err:
            return True
        if 'message to edit not found' in err or "message can't be edited" in err:
            logger.warning(f"Could not edit status message: {e}")
            return False
        raise

async def safe_send_message(message, text):
    """שליחת הודעה עם טיפול בשגיאות"""
    try:
        await message.reply_text(text)
    except Exception as e:
        logger.error(f"Error sending message: {str(e)}")

async def safe_delete_message(message):
    """מחיקת הודעה עם טיפול בשגיאות נפוצות"""
    try:
        await message.delete()
    except telegram.error.BadRequest as e:
        if "message to delete not found" in str(e).lower():
            return
        logger.warning(f"Could not delete message: {e}")
    except Exception as e:
        logger.warning(f"Error deleting message: {e}")

async def replace_status_message(status_message, text):
    """שולח הודעה חדשה במקום הודעת סטטוס ואז מוחק את הסטטוס הישן"""
    bot = status_message.get_bot()
    await bot.send_message(chat_id=status_message.chat_id, text=text)
    await safe_delete_message(status_message)

def get_user_identifier(chat):
    """מחזיר מזהה משתמש - שם משתמש, שם מלא או ID"""
    if chat.username:
        return chat.username
    elif chat.first_name:
        identifier = chat.first_name
        if chat.last_name:
            identifier += f" {chat.last_name}"
        return identifier
    return str(chat.id)


def extract_max_height_from_format(format_spec):
    """מחלץ את מגבלת הגובה מ-format selector של yt-dlp."""
    match = re.search(r'height<=(\d+)', format_spec or '')
    return int(match.group(1)) if match else None


async def try_send_cached_media(status_message, context, cached_entry, quality, download_mode,
                                 is_playlist, quiet_complete, delete_status=True):
    """מנסה לשלוח קובץ ישירות לפי file_id שמור, בלי להוריד כלום.

    מחזיר True בהצלחה. False אם ה-file_id כבר לא תקף (למשל טלגרם מחק את
    הקובץ אחרי הרבה זמן) - במקרה כזה הקורא אחראי למחוק את רשומת ה-cache
    ולהמשיך בזרימת ההורדה הרגילה."""
    file_id = cached_entry['file_id']
    title = cached_entry.get('title') or ('Audio' if download_mode == 'audio' else 'Video')

    try:
        if download_mode == 'audio':
            await status_message.get_bot().send_audio(
                chat_id=status_message.chat_id,
                audio=file_id,
                title=title,
            )
        else:
            await send_video_with_long_caption(
                status_message,
                file_id,
                {
                    'title': title,
                    'description': cached_entry.get('description') or '',
                    'uploader': cached_entry.get('uploader') or 'Unknown',
                },
                supports_streaming=True,
            )
    except Exception as e:
        logger.warning(f"Cached file_id could not be sent, will re-download: {e}")
        return False

    if not is_playlist:
        if not quiet_complete:
            quality_msg = f" ({quality['quality_name']})" if quality['quality_name'] != 'איכות רגילה' else ""
            await status_message.get_bot().send_message(
                chat_id=status_message.chat_id,
                text=f'הנה הקובץ שלך! (מהמטמון ⚡){quality_msg} 🎉'
            )
        if delete_status:
            await safe_delete_message(status_message)
        context.user_data.pop('current_quality_index', None)

    logger.info("Sent cached file_id instead of re-downloading")
    return True


def build_quality_cache_token(download_mode, quality):
    """מזהה 'איכות' יציב לצורך cache - מבוסס על מגבלת הגובה שבפועל ב-format
    spec (height<=NNN), ולא על quality['quality_name'] הטקסטואלי.

    יש כיום 3 מקורות שונים ל-quality_name לוידאו יוטיוב, עם תוויות לא
    עקביות בין flows:
    - בחירה ידנית לסרטון בודד: תוויות דינמיות לפי רזולוציות זמינות בפועל
      (utils.build_youtube_quality_option -> f'{height}p', למשל '720p').
    - פלייליסט/מיקס: תוויות קבועות (utils.build_youtube_playlist_download_options
      -> 'איכות גבוהה'/'רגילה'/'נמוכה'), עם format string משלהן.
    - מעקב ערוצים: 'איכות רגילה' מ-config.YOUTUBE_QUALITY_LEVELS
      (channel_watch.FIXED_VIDEO_QUALITY), עם format string שלישי, נפרד.

    שלושתם יכולים לבקש בפועל את אותה מגבלת רזולוציה (height<=720) עם
    quality_name שונה - ובלי הפונקציה הזו ה-cache היה מפספס בין flows (וגם
    מסוכן להתלכד בטעות בין שני 'איכות רגילה' עם format string שונה).
    """
    if download_mode != 'video':
        return 'audio'
    max_height = extract_max_height_from_format((quality or {}).get('format'))
    return f'h{max_height}' if max_height else 'uncapped'


def build_cancellation_progress_hook(should_cancel):
    """בונה progress_hook ל-yt-dlp שבודק דגל ביטול ומעלה DownloadCancelled.

    yt-dlp קורא ל-progress_hooks הרבה פעמים בשנייה תוך כדי כתיבת קובץ (לא
    רק בסוף) - זו הדרך היחידה לעצור הורדה שכבר באמצע קובץ, כי ydl.download()
    חוסם את ה-event loop וא-syncio.Task.cancel() לא תופס נקודת await שם.
    """
    def hook(progress_status):
        if should_cancel and should_cancel():
            raise yt_dlp.utils.DownloadCancelled('ההורדה בוטלה לבקשת המשתמש')
    return hook


def build_youtube_video_format(format_spec):
    """מחזיר selector ליוטיוב בהתאם לבחירת האיכות ולזמינות FFmpeg."""
    requested_height = extract_max_height_from_format(format_spec)

    if is_ffmpeg_available():
        return format_spec

    if requested_height:
        return f'best[height<={requested_height}][ext=mp4]/best[height<={requested_height}]/best[ext=mp4]/best'

    return 'best[ext=mp4]/best'


def build_youtube_video_fallback_formats(requested_height):
    """Fallback-ים ששומרים ככל האפשר על מגבלת האיכות שביקש המשתמש."""
    fallback_formats = []

    if requested_height:
        if is_ffmpeg_available():
            fallback_formats.extend([
                f'bestvideo[height<={requested_height}][ext=mp4]+bestaudio[ext=m4a]/best[height<={requested_height}][ext=mp4]/best[height<={requested_height}]',
                f'bestvideo[height<={requested_height}]+bestaudio/best[height<={requested_height}]',
            ])

        fallback_formats.extend([
            f'best[height<={requested_height}][ext=mp4]/best[height<={requested_height}]',
            f'best[height<={requested_height}]/best',
        ])

    fallback_formats.extend([
        'best[ext=mp4]/best',
        'best[protocol=https]/best[protocol=http]/best',
    ])

    deduped_formats = []
    for fallback_format in fallback_formats:
        if fallback_format not in deduped_formats:
            deduped_formats.append(fallback_format)

    return deduped_formats


_YOUTUBE_BOT_CHECK_NEEDLE = "sign in to confirm you're not a bot"


def is_youtube_bot_check_error(error):
    """True אם yt-dlp נכשל בגלל בדיקת בוט זמנית של יוטיוב."""
    text = str(error).lower().replace('\u2019', "'").replace('\u2018', "'")
    return _YOUTUBE_BOT_CHECK_NEEDLE in text


async def call_with_youtube_bot_check_retry(operation, *, operation_name='yt-dlp'):
    """מריץ פעולת yt-dlp. רק שגיאת bot-check של יוטיוב מרוטרת; שאר השגיאות נזרקות מיד."""
    attempts = YOUTUBE_BOT_CHECK_RETRY_ATTEMPTS
    delays = YOUTUBE_BOT_CHECK_RETRY_DELAYS or (5,)

    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as error:
            if not is_youtube_bot_check_error(error) or attempt >= attempts:
                raise
            delay = delays[min(attempt - 1, len(delays) - 1)]
            logger.warning(
                "YouTube bot-check on %s (attempt %s/%s); retrying in %ss: %s",
                operation_name,
                attempt,
                attempts,
                delay,
                error,
            )
            await asyncio.sleep(delay)


async def download_playlist(context, status_message, url, download_mode, quality, playlist_info=None,
                             playlist_limit=None, should_cancel=None):
    """הורדת פלייליסט"""
    try:
        format_spec = quality['format']
        if download_mode == 'audio':
            format_spec = 'bestaudio[ext=m4a]/bestaudio[ext=aac]/bestaudio[ext=mp3]'
        
        logger.info(f"Starting playlist download for URL: {url}")
        await safe_edit_message(status_message, 'מתחיל להוריד את הפלייליסט... ⏳')
        
        # הגדרת post-processors לפלייליסט
        playlist_postprocessors = []
        if download_mode == 'video':
            if is_ffmpeg_available():
                playlist_postprocessors.append({
                    'key': 'FFmpegThumbnailsConvertor',
                    'format': 'jpg',
                })
        elif download_mode == 'audio':
            if is_ffmpeg_available():
                playlist_postprocessors.append({
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'm4a',
                    'preferredquality': '192',
                })
            else:
                logger.warning("FFmpeg not available - downloading audio-only stream without conversion")

        # אופציות בסיסיות להורדה
        ydl_opts = {
            'format': format_spec,
            'outtmpl': str(DOWNLOADS_DIR / '%(title)s.%(ext)s'),
            'writethumbnail': True if download_mode == 'video' else False,
            'postprocessors': playlist_postprocessors,
            'extract_flat': True,  # רק מידע בסיסי בהתחלה
            'quiet': True,
            'no_warnings': True,
            'ignoreerrors': True,
            'socket_timeout': 30,
            'outtmpl_na_placeholder': 'unknown_title',  # שם ברירת מחדל אם אין כותרת
        }

        # אם עדיין צריך לחלץ (אין playlist_info מ-cache) ויש הגבלת כמות -
        # אומרים ל-yt-dlp להפסיק לחלץ אחרי N פריטים במקום "לטייל" על כל המיקס/פלייליסט.
        # חוסך המתנה ארוכה במיקסים גדולים (מאות פריטים) כשנבחרו רק 5/10/15.
        if playlist_info is None and playlist_limit:
            ydl_opts['playlistend'] = playlist_limit

        # קבלת מידע על הפלייליסט
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            logger.info("Extracting playlist info...")
            result = playlist_info or ydl.extract_info(url, download=False)

            # קישור מהצורה watch?v=X&list=PLxxx לא מחזיר entries עם extract_flat -
            # yt-dlp מחזיר רק "stub" הפניה (_type='url') לכתובת הפלייליסט הקנונית.
            # עוקבים אחריה פעם אחת כדי לקבל את ה-entries האמיתיים.
            if (
                result
                and 'entries' not in result
                and result.get('_type') in ('url', 'url_transparent')
                and result.get('url')
                and result['url'] != url
            ):
                result = ydl.extract_info(result['url'], download=False)

            if not result:
                raise Exception("Could not extract playlist info")
            
            entries = result.get('entries', [])
            entries = [e for e in entries if e is not None]
            
            if not entries:
                logger.error("No valid entries found in playlist")
                await safe_edit_message(status_message, 'לא מצאתי סרטונים תקינים בפלייליסט 😕')
                return

            total_available = len(entries)
            if playlist_limit and playlist_limit < total_available:
                entries = entries[:playlist_limit]
                logger.info(
                    f"Limiting playlist download to first {playlist_limit} of {total_available} videos"
                )

            total_videos = len(entries)
            logger.info(f"Found {total_videos} valid videos in playlist")
            progress_intro = (
                f'מתחיל להוריד את {total_videos} הסרטונים הראשונים מהמיקס (מתוך {total_available}) ⏳'
                if playlist_limit and total_available > total_videos
                else f'מצאתי {total_videos} סרטונים בפלייליסט. מתחיל להוריד... ⏳'
            )
            progress_message = await status_message.reply_text(
                progress_intro,
                disable_notification=True,
            )
            
            successful_downloads = 0
            error_videos = 0
            
            # הורדת כל סרטון
            for index, entry in enumerate(entries, 1):
                if should_cancel and should_cancel():
                    logger.info("Playlist download cancelled by user between videos")
                    break

                current_file = None
                try:
                    video_id = entry.get('id') or entry.get('url')
                    if not video_id:
                        logger.warning(f"No video ID for entry {index}")
                        error_videos += 1
                        continue
                    
                    # עדכון הודעת התקדמות
                    try:
                        await progress_message.delete()
                    except Exception:
                        pass
                        
                    current_title = entry.get('title', f'סרטון #{index}')
                    progress_message = await status_message.reply_text(
                        f'הורדתי {successful_downloads}/{total_videos} סרטונים מהפלייליסט\n'
                        f'עכשיו מוריד: {current_title} ⏳',
                        disable_notification=True,
                    )
                    
                    video_url = f"https://www.youtube.com/watch?v={video_id}"
                    logger.info(f"Processing video {index}/{total_videos}: {video_url}")
                    
                    # הורדת הסרטון
                    download_result = await download_with_quality(
                        context,
                        status_message,
                        video_url,
                        download_mode,
                        quality,
                        None,
                        is_playlist=True,
                        should_cancel=should_cancel
                    )
                    
                    if download_result is False:
                        logger.info(f"Skipped video {index} due to size or send constraints")
                        error_videos += 1
                        continue

                    successful_downloads += 1
                    logger.info(f"Successfully processed video {index}")
                
                except Exception as video_error:
                    logger.error(f"Error processing video {index}: {str(video_error)}")
                    error_videos += 1
            
            # סיכום
            try:
                await progress_message.delete()
            except Exception:
                pass
                
            if should_cancel and should_cancel():
                summary = f'ההורדה בוטלה 🛑 הספקתי להוריד {successful_downloads} מתוך {total_videos} סרטונים'
            else:
                summary = f'סיימתי! הורדתי {successful_downloads} מתוך {total_videos} סרטונים מהפלייליסט 🎉'
            if error_videos > 0:
                summary += f' ({error_videos} לא זמינים)'
            logger.info(f"Playlist download completed. Success: {successful_downloads}, Errors: {error_videos}")
            await status_message.reply_text(summary)
            
    except Exception as e:
        error_msg = str(e)
        logger.error(f"Critical error during playlist download: {error_msg}")
        await safe_edit_message(status_message, 'משהו השתבש בהורדת הפלייליסט 😕')

async def download_with_quality(context, status_message, url, download_mode, quality, quality_levels,
                                 is_playlist=False, playlist_limit=None, should_cancel=None,
                                 quiet_complete=False, delete_status=True):
    """הורדת קובץ באיכות ספציפית.

    quiet_complete: בלי הודעת "הנה הקובץ שלך" (מעקב ערוצים כבר שלח כותרת).
    delete_status: מוחק את הודעת הסטטוס אחרי שליחה. False כשיש עוד מוד אחרי
    (אודיו ואז וידאו) — אחרת המוד הבא נופל על Message to edit not found.
    """
    current_file = None
    thumbnail_file = None
    requester = format_requester_for_log(
        getattr(status_message, 'chat', None),
        getattr(status_message, 'chat_id', None),
    )
    logger.info(
        f"Download requested by {requester} mode={download_mode} url={url}"
    )

    if should_cancel and should_cancel():
        logger.info(f"Download skipped (already cancelled) for {requester}")
        return False

    try:
        # המרת קישורי X לטוויטר בתחילת התהליך
        if 'x.com' in url:
            url = url.replace('x.com', 'twitter.com')
            logger.info(f"Converting X URL to Twitter URL: {url}")

        # נשמר *לפני* כל נירמול פלטפורמה-ספציפי שקורה בהמשך (tiktok/facebook
        # משנים את url בהמשך הפונקציה) - כדי שמפתח ה-cache יהיה זהה בין
        # קריאה שרק בודקת cache (עכשיו) לקריאה שתשמור אליו בסוף ההורדה,
        # גם אם url עצמו ישתנה באמצע. אותו קישור גולמי -> אותו מפתח, תמיד.
        cache_url_key = url
        quality_cache_token = build_quality_cache_token(download_mode, quality)
        cached_entry = get_cached_file(cache_url_key, download_mode, quality_cache_token)
        if cached_entry:
            logger.info(f"Cache hit for {cache_url_key} ({download_mode}/{quality_cache_token})")

            # רשת ביטחון לרשומות ישנות שמיגרציית cache_metadata_backfill עוד
            # לא הספיקה להשלים (או שנכשלה עליהן) - משלימים כאן פעם אחת,
            # בלי להוריד מחדש את קובץ הווידאו.
            if download_mode == 'video' and cached_entry.get('description') is None:
                try:
                    cached_metadata = fetch_video_metadata(url)
                    cached_entry['title'] = cached_metadata['title'] or cached_entry.get('title')
                    cached_entry['description'] = cached_metadata['description']
                    cached_entry['uploader'] = cached_metadata['uploader']
                    save_cached_file(
                        cache_url_key,
                        download_mode,
                        quality_cache_token,
                        cached_entry['file_id'],
                        title=cached_entry['title'],
                        description=cached_entry['description'],
                        uploader=cached_entry['uploader'],
                    )
                except Exception as metadata_error:
                    logger.warning(
                        f"Could not refresh metadata for legacy cache entry: {metadata_error}"
                    )

            if await try_send_cached_media(
                status_message, context, cached_entry, quality, download_mode,
                is_playlist, quiet_complete, delete_status=delete_status
            ):
                log_download(
                    username=get_user_identifier(status_message.chat),
                    url=url,
                    download_type=download_mode,
                    filename=f"[cache] {cached_entry.get('title') or ''}"
                )
                remember_chat(status_message.chat_id, chat=status_message.chat)
                return
            delete_cached_file(cache_url_key, download_mode, quality_cache_token)

        # בדיקה אם זה פלייליסט
        if not is_playlist:
            try:

                pre_check_opts = {'quiet': True, 'extract_flat': True}
                if is_facebook_url(url):
                    has_cookies, cookies_path = get_facebook_cookies_status()
                    if has_cookies:
                        pre_check_opts['cookiefile'] = str(cookies_path)
                with yt_dlp.YoutubeDL(pre_check_opts) as ydl:
                    info = ydl.extract_info(url, download=False)

                    # קישור מהצורה watch?v=X&list=PLxxx לא מחזיר entries עם
                    # extract_flat - רק "stub" הפניה (_type='url') לכתובת
                    # הפלייליסט הקנונית. עוקבים אחריה כדי לא לפספס שזה פלייליסט.
                    if (
                        info
                        and 'entries' not in info
                        and info.get('_type') in ('url', 'url_transparent')
                        and info.get('url')
                        and info['url'] != url
                    ):
                        info = ydl.extract_info(info['url'], download=False)

                    # בדיקת תוכן מוגבל
                    if info.get('age_limit', 0) > 0 or info.get('content_warning'):
                        raise Exception("Sign in to confirm your age")
                    # בדיקת פלייליסט
                    if 'entries' in info:
                        await download_playlist(
                            context, status_message, url, download_mode, quality,
                            playlist_info=info, playlist_limit=playlist_limit,
                            should_cancel=should_cancel
                        )
                        return
            except Exception as e:
                if "Sign in to confirm your age" in str(e):
                    await safe_edit_message(status_message, 'הסרטון מוגבל לצפייה, לא ניתן להוריד ⛔')
                    raise
                logger.error(f"Error in pre-check: {str(e)}")

        # הגדרות בסיסיות עבור yt-dlp
        format_spec = quality['format']
        if download_mode == 'audio':
            format_spec = 'bestaudio[ext=m4a]/bestaudio[ext=aac]/bestaudio[ext=mp3]/bestaudio'
        requested_height = extract_max_height_from_format(format_spec)
            
        # פונקציה שמנקה את שם הקובץ לפני היצירה
        def custom_filename(info_dict, *, prefix=''):
            try:
                video_title = info_dict.get('title', 'video')
                clean_title = clean_filename(video_title)
                filename = clean_title
                
                if len(filename.strip()) < 3:
                    video_id = info_dict.get('id', str(uuid.uuid4()))
                    filename = f"{video_id}"
                
                if prefix:
                    filename = f"{prefix}_{filename}"
                    
                ext = info_dict.get('ext', 'mp4')
                full_path = str(DOWNLOADS_DIR / f"{filename}.{ext}")
                
                try:
                    Path(full_path).touch()
                    Path(full_path).unlink()
                    return full_path
                except OSError:
                    video_id = info_dict.get('id', str(uuid.uuid4()))
                    filename = f"{video_id}"
                    if prefix:
                        filename = f"{prefix}_{filename}"
                    return str(DOWNLOADS_DIR / f"{filename}.{ext}")
                    
            except Exception as e:
                logger.error(f"Error in custom_filename: {e}")
                video_id = info_dict.get('id', str(uuid.uuid4()))
                filename = f"{video_id}"
                if prefix:
                    filename = f"{prefix}_{filename}"
                ext = info_dict.get('ext', 'mp4')
                return str(DOWNLOADS_DIR / f"{filename}.{ext}")

        # הגדרת post-processors
        postprocessors = []
        if download_mode == 'video':
            if is_ffmpeg_available():
                postprocessors.append({
                    'key': 'FFmpegThumbnailsConvertor',
                    'format': 'jpg',
                })
        elif download_mode == 'audio':
            if is_ffmpeg_available():
                postprocessors.append({
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'm4a',
                    'preferredquality': '192',
                })
            else:
                logger.warning("FFmpeg not available - downloading audio-only stream without conversion")

        ydl_opts = {
            'format': format_spec,
            'writethumbnail': True if download_mode == 'video' else False,
            'postprocessors': postprocessors,
            'noplaylist': True,
            'socket_timeout': 120,
            'outtmpl': '%(id)s.%(ext)s',
            'outtmpl_na_placeholder': 'unknown_title',
            # מוסיפים כאן (ולא אחרי copy()) כדי שכל ה-ydl_opts הנגזרים
            # (preflight, fallback retries) יחזיקו את אותו list ע"י reference
            # ויקבלו את בדיקת הביטול גם הם.
            'progress_hooks': [build_cancellation_progress_hook(should_cancel)],
            'outtmpl_func': custom_filename,
            'paths': {'home': str(DOWNLOADS_DIR)},
            'writesubtitles': False,
            'writethumbnail': True if download_mode == 'video' else False,
            'outtmpl_thumbnail': '%(id)s.%(ext)s',
            'extractor_retries': 10,
            'retries': 10,
            'fragment_retries': 10,
            'skip_download': False,
            'quiet': True,
            'no_warnings': True,
            'extract_flat': False,
            'http_headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': 'gzip, deflate, br',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
                'Sec-Fetch-Dest': 'document',
                'Sec-Fetch-Mode': 'navigate',
                'Sec-Fetch-Site': 'none',
                'Sec-Fetch-User': '?1'
            }
        }
        
        # הגדרות ספציפיות לפלטפורמות
        if 'youtube.com' in url or 'youtu.be' in url:
            if download_mode == 'video':
                ydl_opts['format'] = build_youtube_video_format(format_spec)
                logger.info(
                    "YouTube quality requested: %s (max_height=%s, ffmpeg=%s, format=%s)",
                    quality['quality_name'],
                    requested_height,
                    is_ffmpeg_available(),
                    ydl_opts['format']
                )
        elif 'vimeo.com' in url:
            ydl_opts.pop('http_headers', None)
            ydl_opts.update({
                'format': 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
            })
        elif 'tiktok.com' in url:
            # המרת קישור מקוצר לקישור מלא
            if 'vt.tiktok.com' in url:
                logger.info("Converting shortened TikTok URL...")
                url = resolve_tiktok_url(url)
                logger.info(f"Resolved URL: {url}")
            
            ydl_opts.update({
                'format': 'best[ext=mp4]/best',
                'extractor_args': {
                    'tiktok': {
                        'embed_url': ['0'],
                        'api_hostname': ['api22-normal-c-useast2a.tiktokv.com'],
                        'app_version': ['2.3.0'],
                        'manifest_app_version': ['2.3.0'],
                        'use_api': ['1']
                    }
                },
                'http_headers': {
                    **ydl_opts['http_headers'],
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                    'Referer': 'https://www.tiktok.com/',
                    'Origin': 'https://www.tiktok.com',
                    'sec-ch-ua': '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
                    'sec-ch-ua-mobile': '?0',
                    'sec-ch-ua-platform': '"Windows"',
                    'sec-fetch-dest': 'empty',
                    'sec-fetch-mode': 'cors',
                    'sec-fetch-site': 'same-site'
                }
            })
        elif 'twitter.com' in url:
            ydl_opts.update({
                'format': 'best[ext=mp4]/best',
                'http_headers': {
                    **ydl_opts['http_headers'],
                    'Authorization': 'Bearer AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs=1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA',
                    'Referer': 'https://twitter.com/',
                    'Origin': 'https://twitter.com',
                    'x-twitter-active-user': 'yes',
                    'x-twitter-auth-type': 'OAuth2Session',
                    'x-twitter-client-language': 'en',
                    'Accept': 'application/json, text/javascript, */*; q=0.01',
                    'Accept-Language': 'en-US,en;q=0.5',
                    'X-Requested-With': 'XMLHttpRequest'
                },
                'extractor_args': {
                    'twitter': {
                        'api': ['syndication'],
                    }
                }
            })
        elif 'instagram.com' in url:
            ydl_opts.update({
                'format': 'best[ext=mp4]/best',
                'http_headers': {
                    **ydl_opts['http_headers'],
                    'User-Agent': 'Instagram 219.0.0.12.117 Android',
                    'Accept': '*/*',
                    'Accept-Language': 'en-US',
                    'Accept-Encoding': 'gzip, deflate',
                    'X-IG-Capabilities': '3brTvw==',
                    'X-IG-Connection-Type': 'WIFI',
                    'X-IG-App-ID': '567067343352427',
                    'X-FB-HTTP-Engine': 'Liger',
                    'Connection': 'keep-alive',
                    'Pragma': 'no-cache',
                    'Authorization': 'Bearer IGT:2:eyJkc191c2VyX2lkIjoiNTY3MDY3MzQzMzUyNDI3IiwiaWciOiIyMTkuMC4wLjEyLjExNyJ9'
                },
                'extractor_args': {
                    'instagram': {
                        'api_key': ['567067343352427'],
                        'app_version': ['219.0.0.12.117'],
                        'android_release': ['13'],
                        'android_version': ['33'],
                        'phone_manufacturer': ['samsung'],
                        'phone_model': ['SM-G973F'],
                        'phone_device': ['beyond1'],
                        'locale': ['en_US']
                    }
                },
                'outtmpl': str(DOWNLOADS_DIR / '%(uploader)s_%(title)s_%(id)s.%(ext)s'),
                'add_metadata': True,
                'no_check_certificate': True,
                'ignore_no_formats_error': True
            })
        elif is_facebook_url(url):
            url, fb_url_type = normalize_facebook_url(url)
            logger.info(f"Facebook URL type: {fb_url_type}, URL: {url}")

            has_cookies, cookies_path = get_facebook_cookies_status()

            fb_opts = {
                'format': 'best[ext=mp4]/best',
                'extract_flat': False,
                'ignore_no_formats_error': True,
                'no_check_formats': True,
                'http_headers': {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
                    'Accept-Language': 'en-US,en;q=0.9',
                    'Accept-Encoding': 'gzip, deflate, br',
                    'Origin': 'https://www.facebook.com',
                    'Referer': 'https://www.facebook.com/',
                    'DNT': '1',
                    'Connection': 'keep-alive',
                    'Upgrade-Insecure-Requests': '1',
                    'Sec-Fetch-Dest': 'document',
                    'Sec-Fetch-Mode': 'navigate',
                    'Sec-Fetch-Site': 'none',
                    'Sec-Fetch-User': '?1',
                    'sec-ch-ua': '"Chromium";v="131", "Google Chrome";v="131"',
                    'sec-ch-ua-mobile': '?0',
                    'sec-ch-ua-platform': '"Windows"',
                }
            }

            if has_cookies:
                fb_opts['cookiefile'] = str(cookies_path)
                logger.info("Using Facebook cookies for authenticated download")
            else:
                logger.warning("No Facebook cookies file found - download may fail for private/restricted content")

            ydl_opts.update(fb_opts)

        if not is_playlist:
            await safe_edit_message(
                status_message,
                f'מוריד את הקובץ ב{quality["quality_name"]}... ⏳'
            )

        preflight_opts = ydl_opts.copy()
        preflight_opts['skip_download'] = True

        preflight_info = None
        try:
            def _extract_preflight_info():
                with yt_dlp.YoutubeDL(preflight_opts) as ydl_preflight:
                    return ydl_preflight.extract_info(url, download=False)

            preflight_info = await call_with_youtube_bot_check_retry(
                _extract_preflight_info,
                operation_name='size/info lookup',
            )
        except Exception as preflight_error:
            logger.warning(f"Could not estimate media size before download: {preflight_error}")

        if preflight_info:
            estimated_size_bytes, is_approximate_size = estimate_media_size(preflight_info)
            if estimated_size_bytes is not None:
                logger.info(
                    "Estimated media size before download: %s%s",
                    "~" if is_approximate_size else "",
                    format_file_size(estimated_size_bytes)
                )

                # Intentionally using the exact bot limit with no safety margin.
                # If near-limit merges start failing often, revisit and add one.
                if estimated_size_bytes > MAX_FILE_SIZE:
                    max_size_display = format_file_size(MAX_FILE_SIZE)
                    estimated_size_display = format_file_size(estimated_size_bytes)
                    approx_prefix = "כ-" if is_approximate_size else ""

                    if not is_playlist:
                        await replace_status_message(
                            status_message,
                            f'הקובץ צפוי להיות גדול מדי ({approx_prefix}{estimated_size_display}). '
                            f'המגבלה המקסימלית היא {max_size_display}. נסה איכות נמוכה יותר.'
                        )
                    return False

        # לא למחזר את info מבדיקת הפלייליסט למעלה — אם ההורדה נכשלת
        # נשאר מטא-דאטה ישן והלוג נראה כאילו הקובץ ירד.
        info = None
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            try:
                # ניסיון ראשון - הורדה ישירה
                info = await call_with_youtube_bot_check_retry(
                    lambda: ydl.extract_info(url, download=True),
                    operation_name='download',
                )
            except yt_dlp.utils.DownloadError as e:
                error_str = str(e)
                if any(keyword in error_str for keyword in [
                    "Failed to parse XML", 
                    "Requested format is not available",
                    "nsig extraction failed",
                    "Some formats may be missing",
                    "Only images are available",
                    "Cannot parse data",
                    "No video formats found",
                ]):
                    logger.info("Retrying with different format selection...")
                    
                    # מנסה עם פורמטים פשוטים יותר - ללא מרוכבים
                    if download_mode == 'audio':
                        fallback_formats = [
                            'bestaudio/best',
                            'worst[acodec!=none]/worst',
                            'best[acodec!=none]/best'
                        ]
                    else:
                        fallback_formats = build_youtube_video_fallback_formats(requested_height)
                    
                    for fallback_format in fallback_formats:
                        try:
                            logger.info(f"Trying format: {fallback_format}")
                            ydl_opts_retry = ydl_opts.copy()
                            ydl_opts_retry.update({
                                'format': fallback_format,
                                'prefer_free_formats': True,
                                'no_check_formats': True,
                                'ignore_no_formats_error': True,
                                'extract_flat': False
                            })
                            # וודא שה-post-processor לאודיו נשמר גם ב-fallback
                            if download_mode == 'audio':
                                ydl_opts_retry['postprocessors'] = postprocessors
                            
                            with yt_dlp.YoutubeDL(ydl_opts_retry) as ydl_retry:
                                info = ydl_retry.extract_info(url, download=True)
                                if info:
                                    logger.info(f"Success with format: {fallback_format}")
                                    break

                        except yt_dlp.utils.DownloadCancelled:
                            # לא "הפורמט הזה נכשל, ננסה הבא" - זה ביטול אמיתי,
                            # צריך להתפשט החוצה ולא להמשיך לנסות עוד פורמטים.
                            raise
                        except Exception as retry_error:
                            logger.warning(f"Format {fallback_format} failed: {str(retry_error)}")
                            continue
                    
                    if not info:
                        logger.error(f"All fallback formats failed for: {url}")
                        raise Exception("All download formats failed")
                else:
                    raise

            if not info:
                raise Exception("Could not download video")
            
            if download_mode == 'video':
                logger.info(
                    "Downloaded YouTube format: format_id=%s, resolution=%s, ext=%s",
                    info.get('format_id'),
                    info.get('resolution') or f"{info.get('width', '?')}x{info.get('height', '?')}",
                    info.get('ext')
                )

            current_file = Path(ydl.prepare_filename(info))
            
            # אם זה אודיו עם post-processor, הקובץ הסופי יהיה עם סיומת m4a
            if download_mode == 'audio' and is_ffmpeg_available():
                # מחפש את הקובץ עם הסיומת הנכונה אחרי ה-post-processing
                base_path = str(current_file).rsplit('.', 1)[0]
                possible_audio_files = [
                    Path(f"{base_path}.m4a"),
                    Path(f"{base_path}.aac"), 
                    Path(f"{base_path}.mp3"),
                    current_file  # הקובץ המקורי אם לא היה post-processing
                ]
                
                for audio_file in possible_audio_files:
                    if audio_file.exists():
                        current_file = audio_file
                        logger.info(f"Audio extracted: {audio_file.name} ({audio_file.stat().st_size / (1024*1024):.2f}MB)")
                        break
            
            # שיקוש התמונה המקדימה בכל הפורמטים האפשריים
            if download_mode == 'video':
                base_path = str(current_file).rsplit('.', 1)[0]
                video_id = info.get('id', '')
                for ext in ['.jpg', '.webp', '.png']:
                    candidates = [base_path + ext]
                    if video_id:
                        candidates.append(str(DOWNLOADS_DIR / f"{video_id}{ext}"))
                    for thumb_path in candidates:
                        if os.path.exists(thumb_path):
                            thumbnail_file = Path(thumb_path)
                            break
                    if thumbnail_file:
                        break

                # fallback: אם אין תמונה או שהיא קטנה מדי (placeholder) - חילוץ מהוידאו
                MIN_THUMBNAIL_SIZE = 20000  # פחות מ-20KB = כנראה placeholder
                thumb_size = thumbnail_file.stat().st_size if (thumbnail_file and thumbnail_file.exists()) else 0
                if is_ffmpeg_available() and current_file.exists() and thumb_size < MIN_THUMBNAIL_SIZE:
                    original_thumbnail_file = thumbnail_file
                    extracted_thumb = DOWNLOADS_DIR / f"{video_id or 'thumb'}_extracted.jpg"
                    try:
                        result = subprocess.run([
                            'ffmpeg', '-y', '-ss', '00:00:03',
                            '-i', str(current_file),
                            '-vframes', '1', '-q:v', '2',
                            '-vf', 'scale=320:-1',
                            str(extracted_thumb)
                        ], capture_output=True, timeout=30)
                        if result.returncode == 0 and extracted_thumb.exists() and extracted_thumb.stat().st_size > 0:
                            if thumbnail_file and thumbnail_file.exists():
                                thumbnail_file.unlink()
                            thumbnail_file = extracted_thumb
                            logger.info(f"Extracted thumbnail from video ({extracted_thumb.stat().st_size} bytes)")
                        else:
                            thumbnail_file = original_thumbnail_file
                    except Exception as e:
                        thumbnail_file = original_thumbnail_file
                        logger.warning(f"Failed to extract thumbnail from video: {e}")
            
            if not current_file.exists():
                raise Exception("File not downloaded")
                
            size_mb = os.path.getsize(current_file) / (1024 * 1024)
            logger.info(f"File size: {size_mb}MB")
            
            if size_mb <= MAX_FILE_SIZE / (1024 * 1024):
                try:
                    sent_message = None
                    with open(current_file, 'rb') as f:
                        if download_mode == 'audio':
                            sent_message = await status_message.get_bot().send_audio(
                                chat_id=status_message.chat_id,
                                audio=f,
                                title=info.get('title', 'Audio'),
                                performer=info.get('uploader', 'Unknown'),
                                duration=info.get('duration'),
                                read_timeout=UPLOAD_TIMEOUT_SECONDS,
                                write_timeout=UPLOAD_TIMEOUT_SECONDS,
                                connect_timeout=UPLOAD_TIMEOUT_SECONDS,
                                pool_timeout=UPLOAD_TIMEOUT_SECONDS
                            )
                        else:
                            thumbnail_input = None
                            if thumbnail_file and thumbnail_file.exists():
                                if thumbnail_file.stat().st_size > 0:
                                    thumbnail_input = thumbnail_file
                                
                            sent_message = await send_video_with_long_caption(
                                status_message,
                                f,
                                info,
                                duration=info.get('duration'),
                                width=info.get('width', 0),
                                height=info.get('height', 0),
                                thumbnail=thumbnail_input,
                                supports_streaming=True,
                                read_timeout=UPLOAD_TIMEOUT_SECONDS,
                                write_timeout=UPLOAD_TIMEOUT_SECONDS,
                                connect_timeout=UPLOAD_TIMEOUT_SECONDS,
                                pool_timeout=UPLOAD_TIMEOUT_SECONDS
                            )

                    # שמירת file_id ל-cache - כך שהורדה הבאה של אותו
                    # סרטון/מצב/איכות תישלח מיד בלי להוריד שוב מיוטיוב.
                    try:
                        cached_file_id = None
                        if sent_message:
                            if download_mode == 'audio' and sent_message.audio:
                                cached_file_id = sent_message.audio.file_id
                            elif download_mode == 'video' and sent_message.video:
                                cached_file_id = sent_message.video.file_id
                        if cached_file_id:
                            save_cached_file(
                                cache_url_key,
                                download_mode,
                                quality_cache_token,
                                cached_file_id,
                                title=info.get('title'),
                                description=info.get('description') or '',
                                uploader=info.get('uploader') or '',
                            )
                    except Exception as cache_error:
                        logger.warning(f"Could not save download cache entry: {cache_error}")

                    # רישום ההורדה
                    log_download(
                        username=get_user_identifier(status_message.chat),
                        url=url,
                        download_type=download_mode,
                        filename=current_file.name
                    )
                    remember_chat(status_message.chat_id, chat=status_message.chat)
                    
                    if not is_playlist:
                        if not quiet_complete:
                            quality_msg = f" ({quality['quality_name']})" if quality['quality_name'] != 'איכות רגילה' else ""
                            await status_message.get_bot().send_message(
                                chat_id=status_message.chat_id,
                                text=f'הנה הקובץ שלך!{quality_msg} 🎉'
                            )
                        if delete_status:
                            await safe_delete_message(status_message)
                        context.user_data.pop('current_quality_index', None)
                    
                    logger.info("File sent successfully")
                
                except telegram.error.TimedOut as e:
                    logger.error(f"Timeout during file send for {requester}: {str(e)}")
                    if not is_playlist:
                        await replace_status_message(
                            status_message,
                            'שליחת הקובץ נכשלה עקב זמן ממושך מדי. נסה שוב או בחר באיכות נמוכה יותר.'
                        )
                    raise
                
                except Exception as e:
                    logger.error(f"Error sending file for {requester}: {str(e)}")
                    raise
            
            else:
                if not is_playlist:
                    max_size_mb = MAX_FILE_SIZE / (1024 * 1024)
                    max_size_display = f"{max_size_mb:.0f}MB" if max_size_mb < 1024 else f"{max_size_mb/1024:.0f}GB"
                    await replace_status_message(
                        status_message,
                        f'הקובץ גדול מדי ({size_mb:.1f}MB). מגבלה מקסימלית: {max_size_display}. נסה באיכות נמוכה יותר.'
                    )
                return False

    except yt_dlp.utils.DownloadCancelled:
        logger.info(f"Download cancelled by {requester}: {url}")
        if not is_playlist:
            await replace_status_message(status_message, 'ההורדה בוטלה 🛑')
        return False

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Error during download for {requester}: {error_msg}")
        
        if not is_playlist:
            if "Sign in to confirm your age" in error_msg:
                await replace_status_message(status_message, 'הסרטון מוגבל לצפייה, לא ניתן להוריד ⛔')
                raise
            elif "Video unavailable" in error_msg:
                await replace_status_message(status_message, 'הסרטון לא זמין 😕')
            elif is_facebook_url(url):
                fb_has_cookies, _ = get_facebook_cookies_status()
                if not fb_has_cookies:
                    await replace_status_message(
                        status_message,
                        'ההורדה מפייסבוק נכשלה 😕\n\n'
                        'ההורדה לא זמינה כרגע.'
                    )
                elif 'login' in error_msg.lower() or 'log in' in error_msg.lower() or 'must log in' in error_msg.lower():
                    await replace_status_message(
                        status_message,
                        'הסרטון דורש התחברות לפייסבוק 🔒\n'
                        'ההורדה לא זמינה כרגע.'
                    )
                elif 'Cannot parse data' in error_msg:
                    await replace_status_message(
                        status_message,
                        'פייסבוק שינה את המבנה של הדף 😕\n'
                        'נסה לעדכן yt-dlp: pip install --upgrade yt-dlp'
                    )
                else:
                    await replace_status_message(
                        status_message,
                        'ההורדה מפייסבוק נכשלה 😕\n'
                        'נסה לשלוח קישור ישיר לסרטון (לא לפוסט).'
                    )
            else:
                await replace_status_message(status_message, 'משהו השתבש בהורדה 😕')
        raise
    
    finally:
        # ניקוי הקבצים הנוכחיים
        if current_file and current_file.exists():
            try:
                current_file.unlink()
            except Exception as e:
                logger.error(f"Error deleting file {current_file}: {e}")
        
        if thumbnail_file and thumbnail_file.exists():
            try:
                thumbnail_file.unlink()
            except Exception as e:
                logger.error(f"Error deleting thumbnail {thumbnail_file}: {e}")

def resolve_tiktok_url(url):
    """מקבל קישור מקוצר של טיקטוק ומחזיר את הקישור המלא"""
    try:
        response = requests.head(url, allow_redirects=True)
        return response.url
    except Exception as e:
        logger.error(f"Error resolving TikTok URL: {e}")
        return url


def is_facebook_url(url):
    """בודק אם ה-URL הוא של פייסבוק"""
    fb_patterns = [
        'facebook.com', 'fb.watch', 'fb.com',
        'www.facebook.com', 'm.facebook.com',
        'web.facebook.com', 'l.facebook.com',
    ]
    return any(p in url.lower() for p in fb_patterns)


def normalize_facebook_url(url):
    """
    ממיר כל סוגי URL של פייסבוק לפורמט שyt-dlp מכיר.
    מחזיר (normalized_url, url_type) - url_type לצורכי logging.
    """
    original_url = url

    # fb.watch/XXXXX -> resolve the redirect to get the real URL
    if 'fb.watch' in url:
        try:
            response = requests.head(url, allow_redirects=True, timeout=10)
            url = response.url
            logger.info(f"Resolved fb.watch -> {url}")
        except Exception as e:
            logger.warning(f"Failed to resolve fb.watch URL: {e}")
            return url, 'fb.watch'

    # share/v/XXXXX links (mobile share)
    if '/share/v/' in url or '/share/r/' in url:
        try:
            response = requests.head(url, allow_redirects=True, timeout=10)
            url = response.url
            logger.info(f"Resolved share link -> {url}")
        except Exception:
            pass

    # /reel/ID -> yt-dlp has a dedicated FacebookReelIE
    if '/reel/' in url:
        reel_match = re.search(r'/reel/(\d+)', url)
        if reel_match:
            url = f'https://www.facebook.com/reel/{reel_match.group(1)}'
            logger.info(f"Facebook Reel URL: {url}")
            return url, 'reel'

    # m.facebook.com -> www.facebook.com (yt-dlp does this internally too)
    url = re.sub(r'https?://m\.facebook\.com', 'https://www.facebook.com', url)
    url = re.sub(r'https?://web\.facebook\.com', 'https://www.facebook.com', url)

    # /watch/?v=ID
    watch_match = re.search(r'[?&]v=(\d+)', url)
    if watch_match and '/watch' in url:
        return url, 'watch'

    # /videos/ID/
    if '/videos/' in url:
        return url, 'video'

    # story.php?story_fbid=X
    if 'story.php' in url or 'story_fbid' in url:
        return url, 'story'

    # /posts/ links (may contain embedded video)
    if '/posts/' in url:
        return url, 'post'

    # groups/X/permalink/
    if '/groups/' in url and ('/permalink/' in url or '/posts/' in url):
        return url, 'group_post'

    if url != original_url:
        logger.info(f"Normalized Facebook URL: {original_url} -> {url}")

    return url, 'generic'


def get_facebook_cookies_status():
    """בודק אם קובץ cookies קיים ותקין"""
    cookies_path = FACEBOOK_COOKIES_FILE
    if not cookies_path.exists():
        return False, None
    
    try:
        size = cookies_path.stat().st_size
        if size < 100:
            logger.warning("Facebook cookies file exists but seems too small")
            return False, cookies_path
        
        with open(cookies_path, 'r', encoding='utf-8', errors='ignore') as f:
            first_lines = f.read(500)
            if 'facebook.com' not in first_lines.lower() and '.facebook.com' not in first_lines.lower():
                logger.warning("Facebook cookies file doesn't seem to contain Facebook cookies")
                return False, cookies_path
        
        logger.info(f"Facebook cookies file found: {cookies_path} ({size} bytes)")
        return True, cookies_path
    except Exception as e:
        logger.error(f"Error reading Facebook cookies file: {e}")
        return False, cookies_path
