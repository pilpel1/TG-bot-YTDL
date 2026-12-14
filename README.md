# 🎥 בוט טלגרם להורדת סרטונים מיוטיוב

בוט טלגרם שמאפשר להוריד סרטונים מיוטיוב בקלות, עם אפשרות לבחור בין וידאו ואודיו.

## ✨ יכולות

- 📥 הורדת סרטונים מיוטיוב
- 🎵 חילוץ אודיו מסרטונים (M4A/AAC/MP3) - **דורש FFmpeg**
- 🎬 הורדת וידאו באיכות הגבוהה ביותר
- 🚀 **תמיכה בקבצים גדולים עד 2GB** (דרך Local Bot API Server)
- 📝 שמירת היסטוריית הורדות
- 🔄 ניסיונות חוזרים במקרה של כשלון
- 💬 ממשק משתמש בעברית
- 📝 **סיכום תוכן (אופציונלי)** — כפתור "סכם" ליד אודיו/וידאו, מתוך כתוביות
- ⚡ זיהוי אוטומטי של FFmpeg והתאמת התנהגות

## 🚀 התקנה

### דרישות מקדימות

**בסיסי (חובה):**
- Python 3.8 ומעלה
- FFmpeg (מומלץ מאוד - ללא זה חלק מההורדות עלולות להיכשל)

**מומלץ בשרת Linux (אופציונלי):**
- Deno — yt-dlp משתמש בו לפיענוח יוטיוב. הבוט **רץ בלי זה**. בלי Deno חלק מהורדות היוטיוב (בעיקר וידאו) עלולות להיכשל, ותופיע אזהרה בלוג.

**למצב מתקדם (אופציונלי - רק לקבצים מעל 50MB):**
- WSL2 (ל-Windows)
- Docker (לשרת Local Bot API)
- חשבון טלגרם לקבלת API credentials

### שרת Linux חדש

מתוך הריפו, **כיוזר שיריץ את הבוט** (לא root):

```bash
bash scripts/linux/setup_server.sh
```

שואל בהתחלה רק את מה שחייב: טוקן, האם מצב 2GB (ואז `api_id` ו-`api_hash` מ-[my.telegram.org](https://my.telegram.org)), ואם להדליק את systemd. לפני ההתקנה בודק RAM ודיסק פנוי (ראה טבלה). אחר כך מתקין לבד FFmpeg, venv, Deno, ובמצב 2GB גם Docker. `--yes` עונה כן על שאלות כן/לא, כולל "להמשיך מתחת למומלץ", אבל לא מדלג על מינימום ההתקנה. טוקן עדיין חובה (קובץ `.env` קיים, או `SETUP_BOT_TOKEN`).

מתחת למינימום ההתקנה הסקריפט **עוצר**. apt, ה-venv, Deno, ובמצב 2GB גם Docker, לא ייכנסו או ייפלו מחוסר RAM. המומלץ **לא חובה**: אפשר להתקין גם מתחתיו, והבוט יעלה. הוא שם כדי שהורדה אחת גדולה תצליח. בזמן הורדה יושבים על הדיסק גם המקור וגם הקובץ הסופי, בערך פי 2 מהקובץ שנשלח. אודיו של 1.5 GiB צריך בערך 3 GiB פנויים באותו רגע, גם אם טלגרם מוכן לשלוח 1.5 GiB.

| מצב | דיסק להתקנה (עוצר) | RAM להתקנה (עוצר) | דיסק מומלץ | RAM מומלץ |
|---|---|---|---|---|
| 50MB | 1 GiB | 256 MiB | 2 GiB | 1 GiB |
| 2GB | 2 GiB | 512 MiB | 6 GiB | 2 GiB |

מקרה קצה, לא חלק מהסף: אם אין זרם אודיו ישיר, פולבק יכול להוריד את הווידאו המלא ולחלץ ממנו אודיו. על דיסק מתחת למומלץ זה יכול להיכשל. הסקריפט מזכיר את זה באזהרה ולא עוצר בגללו.

השלבים למטה נשארים ל-Windows ולמי שמתקין בלי הסקריפט.

### שלבי ההתקנה

1. שכפל את המאגר:
```bash
git clone https://github.com/pilpel1/TG-bot-YTDL.git
cd TG-bot-YTDL
```

2. צור סביבה וירטואלית והפעל אותה:
```bash
# ליצירת סביבה רגילה (Windows/Linux/Mac)
python -m venv venv

# בWindows:
.\venv\Scripts\activate

# בLinux/Mac:
source venv/bin/activate
```

3. התקן את החבילות הנדרשות:
```bash
pip install -r requirements.txt
```

4. **התקן FFmpeg (חובה להורדת אודיו!):**

⚠️ **חשוב:** FFmpeg נדרש כדי לחלץ אודיו מסרטונים. בלעדיו, הורדות אודיו עלולות להיכשל או להוריד קבצי וידאו מלאים.

```bash
# Windows - הורד והתקן מ:
# https://ffmpeg.org/download.html
# או השתמש ב-winget:
winget install ffmpeg

# Linux/WSL2 (Ubuntu/Debian)
sudo apt update
sudo apt install ffmpeg

# macOS (עם Homebrew)
brew install ffmpeg
```

**בדיקה שהתקנה הצליחה:**
```bash
ffmpeg -version
```

5. **Deno (אופציונלי, מומלץ לפרודקשן יוטיוב):**

הבוט רץ בלי Deno. בהפעלה הוא כן בודק אם `deno` ב-PATH: חסר → אזהרה `Deno not found - yt-dlp will fall back to its built-in JS interpreter`, ו-`/status` מציג `Deno: לא מותקן`. אם מותקן — yt-dlp מוצא אותו לבד (הבוט לא מעביר נתיב). בלי זה yt-dlp נופל למפרש ה-JS הפנימי שלו, שאיטי יותר ונשבר מוקדם יותר באתגרי יוטיוב.

אם מתקינים — **כאותו יוזר שמריץ את הבוט** (לא root):

```bash
# מי מריץ את הסרוויס:
systemctl show -p User --value tg-bot-ytdl

# -y מדלג על "Edit shell configs to add deno to the PATH?" ועונה כן
curl -fsSL https://deno.land/install.sh | sh -s -- -y
source ~/.bashrc
deno --version
```

אם `deno: command not found` אחרי ההתקנה — רק ה-PATH של החלון הנוכחי לא עודכן. הקובץ כן שם:

```bash
"$HOME/.deno/bin/deno" --version
```

systemd **לא** קורא `.bashrc`. `scripts/linux/run_bot_service.sh` מוסיף את `~/.deno/bin` ל-PATH **רק אם התיקייה קיימת**. אחרי התקנה חדשה: ריסטארט לבוט.

Deno ו-`yt-dlp-ejs` מפענחים את יוטיוב. הם לא פותרים `Sign in to confirm you're not a bot`.

### יוטיוב: בדיקת בוט (אופציונלי)

ההמלצה היא [bgutil-ytdlp-pot-provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider). הוא מייצר PO token חדש לכל סרטון, בלי חשבון יוטיוב ובלי דפדפן. זה לא מבטיח שהבדיקה תיעלם, במיוחד מכתובת של שרת. אם היא נשארת אחרי שנוצר טוקן, עדיין צריך קוקיז.

שני חלקים, על אותו שרת של הבוט:

1. תוסף פייתון ב-venv: `bgutil-ytdlp-pot-provider` (כבר ב-`requirements.txt`). yt-dlp מוצא אותו לבד. אין שינוי בקוד הבוט, ואין בדיקה בעלייה.
2. מייצר הטוקנים. אחת מהשתיים, לא שתיהן:
   - שרת על `127.0.0.1:4416` כסרוויס נפרד. הוא נשאר בזיכרון. לא לפרסם את הפורט החוצה.
   - סקריפט ב-`~/bgutil-ytdlp-pot-provider`. Deno רץ רק בזמן הורדה, ובלי הורדה אין תהליך ברקע.

6. צור קובץ `.env`:
   - העתק את הקובץ `.env.example` ל-`.env`
   - הכנס את הטוקן של הבוט שלך (ראה הוראות בהמשך)
   - אם תרצה מצב מתקדם (2GB) — הוסף גם API credentials

### 🤖 יצירת בוט טלגרם

1. פתח צ'אט עם [@BotFather](https://t.me/BotFather)
2. שלח את הפקודה `/newbot`
3. בחר שם לבוט
4. בחר שם משתמש לבוט (חייב להסתיים ב-bot)
5. העתק את הטוקן שקיבלת לקובץ `.env`

## ⚡ הגדרה מתקדמת (אופציונלי) - תמיכה בקבצים עד 2GB

רק אם אתה רוצה לשלוח קבצים גדולים מ-50MB:

### 🔑 קבלת API credentials

1. כנס ל-[my.telegram.org](https://my.telegram.org)
2. התחבר עם מספר הטלפון שלך
3. לחץ על "API development tools"
4. צור אפליקציה חדשה (תן שם כלשהו)
5. העתק את `api_id` ו-`api_hash` לקובץ `.env`

### 🐳 התקנת WSL2 ו-Docker (Windows בלבד)

התקנת הכלים הנדרשים:

```bash
# התקנת WSL2 (ב-PowerShell כמנהל)
wsl --install

# התקנת Docker ב-WSL2
sudo apt update
sudo apt install docker.io
sudo systemctl start docker
sudo usermod -aG docker $USER

# התקנת ffmpeg (מומלץ)
sudo apt install ffmpeg
```

## 🎯 שימוש

### 🤖 זיהוי אוטומטי חכם

**החל מגרסה 0.5.1**, הבוט מזהה אוטומטית איזה מצב להשתמש:
- 🔍 **זיהוי אוטומטי**: הבוט בודק אם Local API Server זמין
- 🚀 **מצב 2GB**: אם השרת זמין - מגבלה של 2GB
- 📱 **מצב 50MB**: אם השרת לא זמין - מגבלה רגילה של 50MB

**אין צורך לשנות קוד ידנית!** הבוט יבחר את המצב המתאים אוטומטית.

### 🔸 הפעלה פשוטה (מגבלה 50MB)

להפעלה מהירה עם Telegram Bot API הרגיל:

```bash
# בWindows
.\venv\Scripts\activate
python bot.py

# בLinux/Mac  
source venv/bin/activate
python bot.py
```

הבוט יזהה שאין Local API Server ויעבוד במצב 50MB אוטומטית.

### 🚀 הפעלה מתקדמת (מגבלה 2GB)

לשליחת קבצים גדולים דרך Local Bot API Server:

**דרישות:** API credentials מ-my.telegram.org, WSL2, Docker

1. **הכן את הסביבה ב-WSL2**:
```bash
# הפעל ב-WSL2
wsl
cd /mnt/c/path/to/your/project

# צור סביבה וירטואלית (אם עדיין לא קיימת)
python3 -m venv venv
```

2. **הפעל את מסלול ה-2GB מתוך WSL**:
```bash
# מסלול מומלץ - מרים את Local API, ממתין לשרת, ואז מפעיל את הבוט
scripts/linux/run_bot_advanced_2GB.sh
```

3. **או מ-Windows, דרך wrapper שפותח WSL**:
```bash
scripts\windows\run_bot_advanced_2GB.bat
```

4. **אם תרצה להרים את השרת ידנית בלבד**:
```bash
# מתוך WSL
scripts/linux/start_local_api.sh
```

5. **לעצירה**:
```bash
scripts\windows\stop_local_api.bat
```

## 🔧 עדכונים ותחזוקה

### עדכון הבוט מ-Git:
```bash
# Windows (עם גיבוי אוטומטי של .env ולוגים)
scripts\windows\update_bot.bat

# Linux (עם גיבוי אוטומטי של .env ולוגים)
scripts/linux/update_bot.sh
```

### עדכון yt-dlp:
```bash
# Windows (מעדכן גם Windows וגם WSL)
scripts\windows\update_ytdlp.bat

# Linux (ידני; בפרודקשן זה קורה אוטומטית בלילה)
scripts/linux/update_ytdlp.sh
```

## 🐧 הרצה כשירות בשרת Linux (פרודקשן)

בפרודקשן הבוט אמור לרוץ בלי חלון טרמינל, עם Local API תמיד-חי (מצב 2GB) ועדכון `yt-dlp` אוטומטי בלילה.

1. שכפל את הריפו לכל נתיב (עם `venv` ו-`.env`). הסקריפט מזהה את המיקום לבד.
2. ודא ששעון השרת נכון, או הגדר ב-`.env` (אופציונלי):
   ```
   YTDLP_UPDATE_HOUR=1
   YTDLP_UPDATE_MAX_WAIT_HOURS=4
   YTDLP_UPDATE_TIMEZONE=Asia/Jerusalem
   ```
3. התקן יחידות systemd. (אופציונלי, מומלץ: Deno כיוזר של הסרוויס — ראה שלב 5 למעלה.)
   התבניות בגיט הן ב-`deploy/systemd/`. הסקריפט מעתיק אותן ל-`/etc` עם הנתיב והיוזר של המכונה הזו — אל תעתיק ידנית ואל תשבור נתיב אישי בגיט.

```bash
# מתוך תיקיית הפרויקט — בלי להדליק עדיין, אם הבוט הישן עדיין רץ
sudo bash scripts/linux/install_systemd.sh

# אחרי שעוצרים את התהליך הישן:
sudo systemctl enable --now telegram-bot-api.service
sudo systemctl enable --now tg-bot-ytdl.service
```

**אחרי `git pull` שנוגע ב-`deploy/systemd/`:** ריסטארט לבד לא מספיק. `/etc/systemd/system/` הוא עותק, לא הקובץ בגיט. חייבים להעתיק מחדש:

```bash
cd ~/TG-bot-YTDL
bash scripts/linux/update_bot.sh
sudo bash scripts/linux/install_systemd.sh
sudo systemctl restart tg-bot-ytdl
```

את `telegram-bot-api` בדרך כלל **לא** מרסטארטים כשמעדכנים רק את הבוט.

פקודות שימושיות:

```bash
sudo systemctl status tg-bot-ytdl
sudo journalctl -u tg-bot-ytdl -f
sudo systemctl stop tg-bot-ytdl          # עצירה יזומה, לא עולה לבד
tail -f logs/bot.log logs/ytdlp_update.log
```

בדיקת גרסה ב-01:00 **לא** מכבה את הבוט אם אין עדכון. אם יש — מצב תחזוקה, ריקון תור, `pip` ב-wrapper, עלייה מחדש.

### סיכום תוכן (אופציונלי, LLM)

אם מוגדר `LLM_API_KEY` ב-`.env`, אחרי שליחת קישור מופיע כפתור **סכם 📝** ליד אודיו/וידאו. לוחצים עליו במקום להוריד: הבוט שולף כתוביות (או כתוביות אוטומטיות) עם yt-dlp, שולח ל-LLM רק כותרת + תמלול (בלי מזהי משתמש), ומחזיר סיכום קצר בעברית. בלי מפתח — הכפתור לא מופיע והבוט מתנהג כמו קודם.

ברירת מחדל: [Freepi](https://freepi.ai/docs/api) (`https://inference.freepi.ai/v1`, מודל `deepseek-v4.1-flash`). מפתח מ-[freepi.ai/dashboard/api](https://freepi.ai/dashboard/api). Freepi עלול לשמור ולמכור פרומפטים — לכן נשלחים רק תמלול וכותרת של מדיה ציבורית.

אין תמלול אודיו מקומי בגרסה הזו. אם אין כתוביות, המשתמש מקבל «אין תמלול זמין».

```
LLM_BASE_URL=https://inference.freepi.ai/v1
LLM_API_KEY=your_key_here
LLM_MODEL=deepseek-v4.1-flash
```

### שימוש בבוט

1. פתח צ'אט עם הבוט בטלגרם
2. שלח את הפקודה `/start`
3. שלח קישור ליוטיוב
4. בחר אם ברצונך להוריד אודיו או וידאו (או סכם, אם הפיצ'ר דלוק)

### 🎵 הורדת אודיו - איך זה עובד?

הבוט משתמש ב-FFmpeg כדי לחלץ אודיו מסרטונים:

**עם FFmpeg מותקן:**
- ✅ הבוט מוריד את הסרטון
- ✅ FFmpeg חותך רק את האודיו (חוסך נפח!)
- ✅ שולח קובץ M4A/AAC/MP3 נקי

**בלי FFmpeg:**
- ⚠️ הבוט מנסה להוריד אודיו ישירות
- ⚠️ אם לא זמין - מוריד וידאו מלא
- ⚠️ הקובץ יהיה גדול יותר

**המלצה:** התקן FFmpeg לחוויה מיטבית!

## 📁 מבנה הפרויקט

```
TG-bot-YTDL/
├── bot.py                 # קוד הבוט הראשי
├── bot_handlers.py        # מטפלי הודעות
├── download_manager.py    # ניהול הורדות
├── transcript.py          # כתוביות + חלוקה לצ'אנקים (סיכום)
├── llm_client.py          # לקוח OpenAI-compatible (Freepi)
├── summarizer.py          # סיכום תמלול בעברית
├── config.py             # הגדרות ומשתנים
├── utils.py              # פונקציות עזר
├── requirements.txt      # חבילות נדרשות
├── .env                  # הגדרות (לא לשיתוף!)
├── .env.example          # דוגמה להגדרות
├── ytdlp_updater.py       # בדיקת גרסה + מצב תחזוקה
├── deploy/systemd/        # unit files לדוגמה (Linux)
├── downloads/            # תיקיית הורדות זמנית
├── logs/                 # קבצי לוג
├── venv/                 # סביבה וירטואלית
├── scripts/              # סקריפטי הפעלה וניהול
│   ├── windows/          # סקריפטים עבור Windows (.bat)
│   ├── linux/            # סקריפטים עבור Linux (.sh)
│   └── README.md         # תיעוד הסקריפטים
└── README.md             # התיעוד הזה
```

## 🔒 אבטחה

- אל תשתף את קובץ `.env` שלך (מכיל BOT_TOKEN, API credentials, ו-`LLM_API_KEY`)
- הקובץ נמצא ב-`.gitignore` כדי למנוע העלאה בטעות
- כל הקבצים המורדים נמחקים אוטומטית אחרי השליחה
- ה-API credentials משמשים רק לחיבור לשרת המקומי
- מפתח ה-LLM לא נכתב לקוד ולא ללוגים. ל-Freepi נשלחים רק כותרת + תמלול של מדיה ציבורית, בלי מזהי טלגרם

## 🤝 תרומה

מוזמנים לפתוח issues או להציע שינויים דרך pull requests!

## 📝 רישיון

MIT License - ראה קובץ `LICENSE` לפרטים נוספים. 