import os
import re
import html
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timezone
from urllib.parse import quote

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
SOURCE_CHANNEL = "clashreport"
STATE_FILE = "last_id.txt"

def get_last_processed_id():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                content = f.read().strip()
                if content:
                    return int(content)
        except Exception as e:
            print(f"[DEBUG] Error reading state file: {e}")
    return 0

def save_last_processed_id(last_id):
    try:
        with open(STATE_FILE, "w") as f:
            f.write(str(last_id))
        print(f"[DEBUG] Saved last_id.txt with ID: {last_id}")
    except Exception as e:
        print(f"[DEBUG] Error writing state file: {e}")

def scrape_channel():
    url = f"https://t.me/s/{SOURCE_CHANNEL}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    print(f"[DEBUG] Fetching URL: {url}")
    response = requests.get(url, headers=headers, timeout=20)
    print(f"[DEBUG] HTTP Status Code: {response.status_code}")

    if response.status_code != 200:
        print("[DEBUG] Failed to load the public web preview page.")
        return []

    soup = BeautifulSoup(response.text, "html.parser")
    messages = soup.select(".tgme_widget_message")
    print(f"[DEBUG] Found {len(messages)} elements with class 'tgme_widget_message'")

    parsed_posts = []
    for msg_body in messages:
        data_post = msg_body.get("data-post")
        if not data_post:
            continue

        try:
            post_id = int(data_post.split("/")[-1])
        except ValueError:
            continue

        post_link = f"https://t.me/{data_post}"

        # Date extraction
        time_elem = msg_body.select_one(".tgme_widget_message_date time")
        date_str = time_elem.get("datetime") if time_elem else None

        # Text extraction (Fix line breaks & paragraph formatting)
        text_elem = msg_body.select_one(".tgme_widget_message_text")
        if text_elem:
            for br in text_elem.find_all("br"):
                br.replace_with("\n")
            text = text_elem.get_text()
        else:
            text = ""

        # Video extraction
        video_elem = msg_body.select_one("video.tgme_widget_message_video")
        video_url = video_elem.get("src") if video_elem else None

        # Photo extraction
        photo_elem = msg_body.select_one(".tgme_widget_message_photo_wrap")
        photo_url = None
        if photo_elem:
            style = photo_elem.get("style", "")
            match = re.search(r"background-image:\s*url\(['\"]?([^'\"]+)['\"]?\)", style)
            if match:
                photo_url = match.group(1)

        parsed_posts.append({
            "id": post_id,
            "link": post_link,
            "text": text.strip(),
            "date_str": date_str,
            "video_url": video_url,
            "photo_url": photo_url
        })

    return parsed_posts

def _translate_chunk_mymemory(chunk):
    url = f"https://api.mymemory.translated.net/get?q={quote(chunk)}&langpair=en|fa&de=githubactions@syncbot.org"
    res = requests.get(url, timeout=10)
    if res.status_code == 200:
        data = res.json()
        translated = data.get("responseData", {}).get("translatedText", "")
        if translated and not translated.startswith("MYMEMORY WARNING"):
            return html.unescape(translated)
    return None

def _translate_chunk_lingva(chunk):
    mirrors = [
        "https://lingva.ml/api/v1/en/fa/",
        "https://translate.plausibility.cloud/api/v1/en/fa/",
        "https://lingva.garudalinux.org/api/v1/en/fa/"
    ]
    for mirror in mirrors:
        try:
            url = mirror + quote(chunk)
            res = requests.get(url, timeout=7)
            if res.status_code == 200:
                data = res.json()
                trans = data.get("translation")
                if trans:
                    return trans
        except Exception:
            continue
    return None

def translate_to_persian(text):
    if not text or not text.strip():
        return ""

    paragraphs = text.split("\n")
    translated_paragraphs = []

    for p in paragraphs:
        p_clean = p.strip()
        if not p_clean:
            translated_paragraphs.append("")
            continue

        trans = None
        # Attempt 1: MyMemory API
        try:
            trans = _translate_chunk_mymemory(p_clean)
        except Exception as e:
            print(f"[DEBUG] MyMemory error: {e}")

        # Attempt 2: Lingva API
        if not trans:
            try:
                trans = _translate_chunk_lingva(p_clean)
            except Exception as e:
                print(f"[DEBUG] Lingva error: {e}")

        if trans:
            translated_paragraphs.append(trans)
        else:
            translated_paragraphs.append(p_clean)

    result = "\n".join(translated_paragraphs).strip()
    if result and result != text:
        print("[DEBUG] Successfully translated caption to Persian.")
        return result

    print("[DEBUG] Translation failed across all providers. Using original text.")
    return text

def _parse_post_time(date_str):
    if not date_str:
        return None
    try:
        return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    except Exception as e:
        print(f"[DEBUG] Error parsing date '{date_str}': {e}")
        return None

def _escape_with_br(text):
    return html.escape(text).replace("\n", "<br>")

def build_rich_html(post, translated_text, include_media=True):
    """Builds Bot API 10.1–10.5 Rich HTML with Persian on top and collapsible English below."""
    parts = []
    original_text = (post.get("text") or "").strip()
    translated_clean = (translated_text or "").strip()
    has_distinct_translation = bool(translated_clean and translated_clean != original_text)

    # 1. Media block (placed cleanly at the top)
    if include_media:
        if post.get("video_url"):
            safe_video = html.escape(post["video_url"], quote=True)
            parts.append(f'<video src="{safe_video}"></video>')
        elif post.get("photo_url"):
            safe_photo = html.escape(post["photo_url"], quote=True)
            parts.append(f'<img src="{safe_photo}"/>')

    # 2. Persian translation on top (prominent blockquote with citation)
    if has_distinct_translation:
        fa_html = _escape_with_br(translated_clean)
        parts.append(f"<blockquote>{fa_html}<cite>🇮🇷 ترجمه فارسی</cite></blockquote>")

    # 3. Divider + Original English text on the bottom
    if original_text:
        en_html = _escape_with_br(original_text)
        # LRI/PDI Unicode isolates keep English punctuation ordered cleanly in RTL messages
        en_isolated = f"\u2066{en_html}\u2069"

        if has_distinct_translation:
            parts.append("<hr/>")
            parts.append(
                "<details>"
                "<summary><b>🇬🇧 متن اصلی (English Original)</b></summary>"
                f"<p>{en_isolated}</p>"
                "</details>"
            )
        else:
            # Translation failed: show original English directly so it isn't hidden
            parts.append(f"<blockquote>{en_isolated}<cite>🇬🇧 Original English</cite></blockquote>")

    # 4. Styled native Rich Button row (Bot API 10.3+)
    safe_link = html.escape(post["link"], quote=True)
    parts.append(
        '<tg-button-row align="center">'
        f'<tg-button type="url" style="primary" url="{safe_link}">🔗 منبع اصلی (Clash Report)</tg-button>'
        '<tg-button type="url" style="success" url="https://t.me/secretollah">📢 @secretollah</tg-button>'
        "</tg-button-row>"
    )

    # 5. Footer with localized live Telegram timestamp, signature & hashtags
    footer_items = []
    post_time = _parse_post_time(post.get("date_str"))
    if post_time:
        unix_ts = int(post_time.timestamp())
        fallback_dt = post_time.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        footer_items.append(f'<tg-time unix="{unix_ts}" format="dT">{fallback_dt}</tg-time>')
    footer_items.append("🫰@secretollah")
    footer_items.append("#خبر #سیاست")
    parts.append(f'<footer>{" • ".join(footer_items)}</footer>')

    return "\n".join(parts)

def build_classic_caption(post, translated_text, max_len=1024):
    """Fallback classic HTML caption (Persian on top, expandable English on bottom)."""
    original_text = (post.get("text") or "").strip()
    translated_clean = (translated_text or "").strip()
    has_distinct_translation = bool(translated_clean and translated_clean != original_text)

    footer = f'\n\n<a href="{html.escape(post["link"], quote=True)}">Clash Report 🇹🇷</a>\n🫰@secretollah\n#خبر #سیاست'
    footer_visible_len = len("Clash Report 🇹🇷\n🫰@secretollah\n#خبر #سیاست") + 2

    if not original_text:
        return footer.strip()

    budget = max(100, max_len - footer_visible_len - 20)

    if has_distinct_translation:
        # Allocate ~60% to Persian translation, ~40% to English original
        fa_limit = int(budget * 0.6)
        en_limit = budget - fa_limit
        fa_snip = translated_clean if len(translated_clean) <= fa_limit else translated_clean[:fa_limit - 1].rstrip() + "…"
        en_snip = original_text if len(original_text) <= en_limit else original_text[:en_limit - 1].rstrip() + "…"
        return (
            f"<blockquote>🇮🇷 {html.escape(fa_snip)}</blockquote>\n\n"
            f"<blockquote expandable>🇬🇧 \u2066{html.escape(en_snip)}\u2069</blockquote>"
            f"{footer}"
        )

    en_snip = original_text if len(original_text) <= budget else original_text[:budget - 1].rstrip() + "…"
    return f"<blockquote>🇬🇧 \u2066{html.escape(en_snip)}\u2069</blockquote>{footer}"

def send_rich_to_telegram(rich_html, is_rtl=True):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendRichMessage"
    payload = {
        "chat_id": CHANNEL_ID,
        "rich_message": {
            "html": rich_html,
            "is_rtl": is_rtl
        }
    }
    try:
        response = requests.post(url, json=payload, timeout=30)
        return response.json()
    except Exception as e:
        print(f"[DEBUG] Network error calling sendRichMessage: {e}")
        return None

def send_classic_to_telegram(media_type, media_url, caption):
    if media_type == "video":
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendVideo"
        payload = {
            "chat_id": CHANNEL_ID,
            "video": media_url,
            "caption": caption,
            "parse_mode": "HTML"
        }
    elif media_type == "photo":
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        payload = {
            "chat_id": CHANNEL_ID,
            "photo": media_url,
            "caption": caption,
            "parse_mode": "HTML"
        }
    else:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        payload = {
            "chat_id": CHANNEL_ID,
            "text": caption,
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        }

    try:
        response = requests.post(url, json=payload, timeout=20)
        return response.json()
    except Exception as e:
        print(f"[DEBUG] Network error calling Telegram API: {e}")
        return None

def main():
    last_id = get_last_processed_id()
    print(f"[DEBUG] Current stored last_id: {last_id}")

    posts = scrape_channel()
    if not posts:
        print("[DEBUG] No posts were successfully parsed. Exiting script.")
        return

    posts = sorted(posts, key=lambda x: x["id"])
    print(f"[DEBUG] Scraped post IDs range from {posts[0]['id']} to {posts[-1]['id']}")

    if last_id == 0:
        print("[DEBUG] First run or reset detected. Filtering posts from the last 1 hour...")
        new_posts = []
        now_utc = datetime.now(timezone.utc)

        for post in posts:
            post_time = _parse_post_time(post.get("date_str"))
            if post_time:
                diff_seconds = (now_utc - post_time).total_seconds()
                if 0 <= diff_seconds <= 3600:
                    new_posts.append(post)
                    print(f"[DEBUG] Post {post['id']} was published {int(diff_seconds // 60)} minutes ago. Selected.")

        if not new_posts:
            print("[DEBUG] No posts found in the last 1 hour. Selecting the absolute latest 1 post to test.")
            new_posts = [posts[-1]]
    else:
        new_posts = [p for p in posts if p["id"] > last_id]

    if not new_posts:
        print("[DEBUG] No new posts detected above last_id.")
        return

    print(f"[DEBUG] Found {len(new_posts)} posts to process.")

    for post in new_posts:
        print(f"\n--- Processing Post {post['id']} ---")

        translated_text = translate_to_persian(post["text"])

        if post["video_url"]:
            media_type = "video"
            media_url = post["video_url"]
            print(f"[DEBUG] Detected Video Post. URL: {media_url}")
        elif post["photo_url"]:
            media_type = "photo"
            media_url = post["photo_url"]
            print(f"[DEBUG] Detected Photo Post. URL: {media_url}")
        else:
            media_type = "text"
            media_url = None
            print("[DEBUG] Detected Text-Only Post.")

        # Attempt 1: New Telegram Rich Message (with media, RTL, collapsible English, buttons, live timestamp)
        rich_html = build_rich_html(post, translated_text, include_media=True)
        res = send_rich_to_telegram(rich_html, is_rtl=True)
        print(f"[DEBUG] sendRichMessage Response for {post['id']}: {res}")

        if res and res.get("ok"):
            print(f"[DEBUG] Successfully posted rich message ID {post['id']}.")
        elif media_type != "text":
            # Attempt 2: Keep media using classic sendPhoto/sendVideo with Persian on top + expandable English below
            print(f"[DEBUG] Rich media post failed. Falling back to classic {media_type} for {post['id']}.")
            classic_caption = build_classic_caption(post, translated_text, max_len=1024)
            fallback_res = send_classic_to_telegram(media_type, media_url, classic_caption)
            print(f"[DEBUG] Classic media fallback Response: {fallback_res}")

            if not (fallback_res and fallback_res.get("ok")):
                # Attempt 3: Send Rich Message without media so text still gets posted nicely
                print(f"[DEBUG] Classic media failed. Retrying rich text-only for {post['id']}.")
                text_rich_html = build_rich_html(post, translated_text, include_media=False)
                text_res = send_rich_to_telegram(text_rich_html, is_rtl=True)
                print(f"[DEBUG] Rich text-only fallback Response: {text_res}")
        else:
            # Attempt 2 for text-only: Classic sendMessage fallback
            print(f"[DEBUG] Rich text post failed. Falling back to classic sendMessage for {post['id']}.")
            classic_text = build_classic_caption(post, translated_text, max_len=4096)
            fallback_res = send_classic_to_telegram("text", None, classic_text)
            print(f"[DEBUG] Classic text fallback Response: {fallback_res}")

        last_id = post["id"]
        save_last_processed_id(last_id)

if __name__ == "__main__":
    main()
