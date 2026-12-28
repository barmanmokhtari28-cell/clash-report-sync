import os
import re
import html
import json
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timezone
from urllib.parse import quote, urljoin

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
SOURCE_CHANNEL = "clashreport"
STATE_FILE = "last_id.txt"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://t.me/",
}

MAX_PHOTO_BYTES = 10 * 1024 * 1024   # 10 MB Bot API upload limit
MAX_VIDEO_BYTES = 50 * 1024 * 1024   # 50 MB Bot API upload limit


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


def _normalize_url(raw_url):
    if not raw_url:
        return None
    raw_url = html.unescape(raw_url.strip())
    if raw_url.startswith("//"):
        return "https:" + raw_url
    if raw_url.startswith("/"):
        return urljoin("https://t.me/", raw_url)
    return raw_url


def _extract_bg_image_url(elem):
    if not elem:
        return None
    style = elem.get("style", "")
    match = re.search(r"background-image:\s*url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", style)
    if match:
        return _normalize_url(match.group(1))
    return None


def _is_nested_ignored(elem):
    """Ignore media belonging to replied-to previews or link previews."""
    return bool(
        elem.find_parent(class_="tgme_widget_message_reply")
        or elem.find_parent(class_="tgme_widget_message_link_preview")
    )


def _extract_video_src(video_elem):
    if not video_elem:
        return None
    src = video_elem.get("src") or video_elem.get("data-src")
    if not src:
        source_elem = video_elem.select_one("source[src]")
        if source_elem:
            src = source_elem.get("src")
    return _normalize_url(src)


def _extract_media_from_container(msg_body):
    """Extracts videos and photos in DOM order, plus video thumbnail fallbacks."""
    media_entries = []
    seen_urls = set()
    has_video_player = False
    video_thumb_url = None

    for thumb in msg_body.select(".tgme_widget_message_video_thumb"):
        if not _is_nested_ignored(thumb):
            video_thumb_url = _extract_bg_image_url(thumb)
            if video_thumb_url:
                break

    nodes = msg_body.select(
        ".tgme_widget_message_video_player, "
        ".tgme_widget_message_video_wrap, "
        "video, "
        ".tgme_widget_message_photo_wrap"
    )

    for node in nodes:
        if _is_nested_ignored(node):
            continue

        classes = set(node.get("class") or [])

        if (
            node.name == "video"
            or "tgme_widget_message_video_player" in classes
            or "tgme_widget_message_video_wrap" in classes
        ):
            has_video_player = True
            video_elem = node if node.name == "video" else node.select_one("video")
            src = _extract_video_src(video_elem)
            local_thumb = video_thumb_url
            if node.name != "video":
                thumb_el = node.select_one(".tgme_widget_message_video_thumb")
                if thumb_el:
                    local_thumb = _extract_bg_image_url(thumb_el) or video_thumb_url
            if src and src not in seen_urls:
                seen_urls.add(src)
                media_entries.append({
                    "type": "video",
                    "url": src,
                    "thumb_url": local_thumb,
                })

        elif "tgme_widget_message_photo_wrap" in classes:
            if node.find_parent(class_="tgme_widget_message_video_player"):
                continue
            photo_url = _extract_bg_image_url(node)
            if photo_url and photo_url not in seen_urls:
                seen_urls.add(photo_url)
                media_entries.append({
                    "type": "photo",
                    "url": photo_url,
                    "thumb_url": None,
                })

    return media_entries, has_video_player, video_thumb_url


def _fetch_embed_media(data_post):
    """Fetches single-post embed page to retrieve signed video/photo URLs missing in /s/ feed."""
    embed_url = f"https://t.me/{data_post}?embed=1&mode=tme"
    print(f"[DEBUG] Checking embed page for missing media: {embed_url}")
    try:
        res = requests.get(embed_url, headers=HEADERS, timeout=20)
        if res.status_code != 200:
            print(f"[WARN] Embed page returned HTTP {res.status_code}")
            return [], None
        soup = BeautifulSoup(res.text, "html.parser")
        msg_body = soup.select_one(".tgme_widget_message") or soup
        media_entries, _, video_thumb_url = _extract_media_from_container(msg_body)
        return media_entries, video_thumb_url
    except Exception as e:
        print(f"[WARN] Failed to fetch embed page for {data_post}: {e}")
        return [], None


def scrape_channel():
    url = f"https://t.me/s/{SOURCE_CHANNEL}"
    print(f"[DEBUG] Fetching URL: {url}")
    response = requests.get(url, headers=HEADERS, timeout=20)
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

        # Text extraction
        text_elem = msg_body.select_one(".tgme_widget_message_text")
        if text_elem:
            for br in text_elem.find_all("br"):
                br.replace_with("\n")
            text = text_elem.get_text()
        else:
            text = ""

        # Media extraction (photos, videos, albums)
        media_entries, has_video_player, video_thumb_url = _extract_media_from_container(msg_body)

        # If a video player exists in /s/ without a direct <video src>, pull from ?embed=1
        has_video_url = any(m["type"] == "video" for m in media_entries)
        if has_video_player and not has_video_url:
            embed_media, embed_thumb = _fetch_embed_media(data_post)
            if embed_media:
                existing_urls = {m["url"] for m in media_entries}
                for item in embed_media:
                    if item["url"] not in existing_urls:
                        media_entries.append(item)
                        existing_urls.add(item["url"])
            if not video_thumb_url and embed_thumb:
                video_thumb_url = embed_thumb

        parsed_posts.append({
            "id": post_id,
            "data_post": data_post,
            "link": post_link,
            "text": text.strip(),
            "date_str": date_str,
            "media": media_entries,
            "video_thumb_url": video_thumb_url,
        })

    return parsed_posts


def _guess_extension_and_mime(media_type, content_type_header, url):
    ct = (content_type_header or "").split(";")[0].strip().lower()
    if media_type == "video":
        if "webm" in ct or ".webm" in url.lower():
            return "video.webm", "video/webm"
        return "video.mp4", "video/mp4"
    if "png" in ct or ".png" in url.lower():
        return "photo.png", "image/png"
    if "webp" in ct or ".webp" in url.lower():
        return "photo.webp", "image/webp"
    return "photo.jpg", "image/jpeg"


def _download_single_media(media_type, url, media_id):
    max_bytes = MAX_VIDEO_BYTES if media_type == "video" else MAX_PHOTO_BYTES
    print(f"[DEBUG] Downloading {media_type} ({media_id}): {url[:100]}...")
    try:
        with requests.get(url, headers=HEADERS, stream=True, timeout=30) as res:
            if res.status_code != 200:
                print(f"[WARN] Media download returned HTTP {res.status_code} for {url[:80]}")
                return None

            raw_ct = (res.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if raw_ct.startswith("text/html"):
                print(f"[WARN] Skipping {media_type} ({media_id}): server returned text/html instead of media.")
                return None

            content_length = res.headers.get("Content-Length")
            if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                print(
                    f"[WARN] Skipping {media_type} ({int(content_length) // (1024 * 1024)} MB): "
                    f"exceeds Bot API {max_bytes // (1024 * 1024)} MB upload limit."
                )
                return None

            chunks = []
            total = 0
            for chunk in res.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    print(
                        f"[WARN] Aborting {media_type} download: exceeded "
                        f"{max_bytes // (1024 * 1024)} MB upload limit."
                    )
                    return None
                chunks.append(chunk)

            data = b"".join(chunks)
            if not data:
                print(f"[WARN] Downloaded empty response for {media_type}.")
                return None

            filename, mime_type = _guess_extension_and_mime(media_type, raw_ct, url)
            print(f"[DEBUG] Downloaded {media_id} ({media_type}, {total / 1024:.1f} KB, {mime_type}).")
            return {
                "id": media_id,
                "type": media_type,
                "bytes": data,
                "filename": f"{media_id}_{filename}",
                "content_type": mime_type,
            }
    except Exception as e:
        print(f"[WARN] Error downloading {media_type}: {e}")
        return None


def download_post_media(post):
    """Downloads up to 10 media items from a post so we can upload them directly via attach://."""
    downloaded = []
    entries = post.get("media") or []

    for idx, entry in enumerate(entries[:10]):
        media_id = f"media_{idx}"
        item = _download_single_media(entry["type"], entry["url"], media_id)
        if item:
            downloaded.append(item)
        elif entry["type"] == "video" and entry.get("thumb_url"):
            print(f"[DEBUG] Video unavailable/too large; trying video thumbnail fallback for {media_id}.")
            thumb_item = _download_single_media("photo", entry["thumb_url"], media_id)
            if thumb_item:
                downloaded.append(thumb_item)

    if not downloaded and post.get("video_thumb_url"):
        print("[DEBUG] No media entries downloaded; trying post video_thumb_url fallback.")
        thumb_item = _download_single_media("photo", post["video_thumb_url"], "media_0")
        if thumb_item:
            downloaded.append(thumb_item)

    return downloaded


def _translate_chunk_google(chunk):
    url = "https://translate.googleapis.com/translate_a/single"
    params = {
        "client": "gtx",
        "sl": "en",
        "tl": "fa",
        "dt": "t",
        "q": chunk,
    }
    res = requests.get(url, params=params, headers={"User-Agent": HEADERS["User-Agent"]}, timeout=10)
    if res.status_code == 200:
        data = res.json()
        if isinstance(data, list) and data and isinstance(data[0], list):
            translated = "".join(part[0] for part in data[0] if part and part[0])
            if translated.strip():
                return translated.strip()
    else:
        print(f"[WARN] Google Translate returned HTTP {res.status_code}")
    return None


def _translate_chunk_mymemory(chunk):
    if len(chunk.encode("utf-8")) > 480:
        return None
    url = f"https://api.mymemory.translated.net/get?q={quote(chunk)}&langpair=en|fa&de=githubactions@syncbot.org"
    res = requests.get(url, timeout=10)
    if res.status_code == 200:
        data = res.json()
        translated = data.get("responseData", {}).get("translatedText", "")
        if translated and not translated.startswith("MYMEMORY WARNING"):
            return html.unescape(translated)
    else:
        print(f"[WARN] MyMemory returned HTTP {res.status_code}")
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
        # Attempt 1: Google Translate (most reliable for GitHub Actions)
        try:
            trans = _translate_chunk_google(p_clean)
        except Exception as e:
            print(f"[WARN] Google Translate error: {e}")

        # Attempt 2: MyMemory API
        if not trans:
            try:
                trans = _translate_chunk_mymemory(p_clean)
            except Exception as e:
                print(f"[WARN] MyMemory error: {e}")

        # Attempt 3: Lingva API
        if not trans:
            try:
                trans = _translate_chunk_lingva(p_clean)
            except Exception as e:
                print(f"[WARN] Lingva error: {e}")

        translated_paragraphs.append(trans if trans else p_clean)

    result = "\n".join(translated_paragraphs).strip()
    if result and result != text.strip():
        print("[DEBUG] Successfully translated caption to Persian.")
        return result

    print("[ERROR] Translation failed across all providers. Persian box cannot be generated for this post.")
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


def _media_tag_for_item(item):
    media_id = item["id"]
    if item["type"] == "video":
        return f'<video src="tg://video?id={media_id}"></video>'
    return f'<img src="tg://photo?id={media_id}"/>'


def build_rich_html(post, translated_text, media_items=None):
    """Builds Bot API 10.2+ Rich HTML with media, Persian blockquote (no flag label), and collapsible English."""
    parts = []
    original_text = (post.get("text") or "").strip()
    translated_clean = (translated_text or "").strip()
    has_distinct_translation = bool(translated_clean and translated_clean != original_text)

    # 1. Media block(s) at the top
    if media_items:
        if len(media_items) == 1:
            parts.append(_media_tag_for_item(media_items[0]))
        else:
            inner = "\n".join(_media_tag_for_item(item) for item in media_items)
            parts.append(f"<tg-collage>\n{inner}\n</tg-collage>")

    # 2. Persian translation box on top (kept intact, only the Iran flag label removed)
    if has_distinct_translation:
        fa_html = _escape_with_br(translated_clean)
        parts.append(f"<blockquote><p>{fa_html}</p></blockquote>")

    # 3. Divider + Original English text on the bottom (US flag)
    if original_text:
        en_html = _escape_with_br(original_text)
        en_isolated = f"\u2066{en_html}\u2069"

        if has_distinct_translation:
            parts.append("<hr/>")
            parts.append(
                "<details>"
                "<summary><b>🇺🇸 متن اصلی (English Original)</b></summary>"
                f"<p>{en_isolated}</p>"
                "</details>"
            )
        else:
            parts.append(f"<blockquote><p>{en_isolated}</p><cite>🇺🇸 Original English</cite></blockquote>")

    # 4. Channel hyperlink button (visual label: عمو سکرت‌الله ©️)
    parts.append(
        '<tg-button-row align="center">'
        '<tg-button type="url" style="success" url="https://t.me/secretollah">عمو سکرت‌الله ©️</tg-button>'
        "</tg-button-row>"
    )

    # 5. Compact footer
    safe_link = html.escape(post["link"], quote=True)
    footer_items = []
    post_time = _parse_post_time(post.get("date_str"))
    if post_time:
        unix_ts = int(post_time.timestamp())
        fallback_dt = post_time.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        footer_items.append(f'<tg-time unix="{unix_ts}" format="dT">{fallback_dt}</tg-time>')
    footer_items.append(f'<a href="{safe_link}">Clash Report 🇹🇷</a>')
    footer_items.append("#خبر #سیاست")
    parts.append(f'<footer>{" • ".join(footer_items)}</footer>')

    return "\n".join(parts)


def build_classic_caption(post, translated_text, max_len=1024):
    """Fallback classic HTML caption (Persian on top, expandable English with US flag on bottom)."""
    original_text = (post.get("text") or "").strip()
    translated_clean = (translated_text or "").strip()
    has_distinct_translation = bool(translated_clean and translated_clean != original_text)

    footer = (
        f'\n\n<a href="{html.escape(post["link"], quote=True)}">Clash Report 🇹🇷</a>\n'
        '<a href="https://t.me/secretollah">عمو سکرت‌الله ©️</a>\n'
        "#خبر #سیاست"
    )
    footer_visible_len = len("Clash Report 🇹🇷\nعمو سکرت‌الله ©️\n#خبر #سیاست") + 2

    if not original_text:
        return footer.strip()

    budget = max(100, max_len - footer_visible_len - 20)

    if has_distinct_translation:
        fa_limit = int(budget * 0.6)
        en_limit = budget - fa_limit
        fa_snip = translated_clean if len(translated_clean) <= fa_limit else translated_clean[:fa_limit - 1].rstrip() + "…"
        en_snip = original_text if len(original_text) <= en_limit else original_text[:en_limit - 1].rstrip() + "…"
        return (
            f"<blockquote>{html.escape(fa_snip)}</blockquote>\n\n"
            f"<blockquote expandable>🇺🇸 \u2066{html.escape(en_snip)}\u2069</blockquote>"
            f"{footer}"
        )

    en_snip = original_text if len(original_text) <= budget else original_text[:budget - 1].rstrip() + "…"
    return f"<blockquote>🇺🇸 \u2066{html.escape(en_snip)}\u2069</blockquote>{footer}"


def send_rich_to_telegram(rich_html, media_items=None, is_rtl=True):
    """Sends Rich Message via JSON (text-only) or multipart/form-data (with uploaded media)."""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendRichMessage"
    rich_message = {
        "html": rich_html,
        "is_rtl": is_rtl,
    }

    if not media_items:
        payload = {
            "chat_id": CHANNEL_ID,
            "rich_message": rich_message,
        }
        try:
            response = requests.post(url, json=payload, timeout=30)
            return response.json()
        except Exception as e:
            print(f"[DEBUG] Network error calling sendRichMessage (JSON): {e}")
            return None

    bindings = []
    files = {}
    for item in media_items:
        media_id = item["id"]
        if item["type"] == "video":
            bindings.append({
                "id": media_id,
                "media": {
                    "type": "video",
                    "media": f"attach://{media_id}",
                    "supports_streaming": True,
                },
            })
        else:
            bindings.append({
                "id": media_id,
                "media": {
                    "type": "photo",
                    "media": f"attach://{media_id}",
                },
            })
        files[media_id] = (item["filename"], item["bytes"], item["content_type"])

    rich_message["media"] = bindings
    data = {
        "chat_id": str(CHANNEL_ID),
        "rich_message": json.dumps(rich_message, ensure_ascii=False),
    }

    try:
        response = requests.post(url, data=data, files=files, timeout=90)
        return response.json()
    except Exception as e:
        print(f"[DEBUG] Network error calling sendRichMessage (multipart): {e}")
        return None


def send_classic_with_bytes(media_items, caption):
    """Fallback using classic sendPhoto/sendVideo/sendMediaGroup/sendMessage with uploaded bytes."""
    if not media_items:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        payload = {
            "chat_id": CHANNEL_ID,
            "text": caption,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        try:
            return requests.post(url, json=payload, timeout=30).json()
        except Exception as e:
            print(f"[DEBUG] Network error calling sendMessage: {e}")
            return None

    if len(media_items) == 1:
        item = media_items[0]
        if item["type"] == "video":
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendVideo"
            field = "video"
            data = {
                "chat_id": str(CHANNEL_ID),
                "caption": caption,
                "parse_mode": "HTML",
                "supports_streaming": "true",
            }
        else:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
            field = "photo"
            data = {
                "chat_id": str(CHANNEL_ID),
                "caption": caption,
                "parse_mode": "HTML",
            }
        files = {field: (item["filename"], item["bytes"], item["content_type"])}
        try:
            return requests.post(url, data=data, files=files, timeout=90).json()
        except Exception as e:
            print(f"[DEBUG] Network error calling classic {field}: {e}")
            return None

    # Album (2–10 items)
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMediaGroup"
    group = []
    files = {}
    for idx, item in enumerate(media_items[:10]):
        media_id = item["id"]
        entry = {
            "type": "video" if item["type"] == "video" else "photo",
            "media": f"attach://{media_id}",
        }
        if item["type"] == "video":
            entry["supports_streaming"] = True
        if idx == 0:
            entry["caption"] = caption
            entry["parse_mode"] = "HTML"
        group.append(entry)
        files[media_id] = (item["filename"], item["bytes"], item["content_type"])

    data = {
        "chat_id": str(CHANNEL_ID),
        "media": json.dumps(group, ensure_ascii=False),
    }
    try:
        return requests.post(url, data=data, files=files, timeout=90).json()
    except Exception as e:
        print(f"[DEBUG] Network error calling sendMediaGroup: {e}")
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
        print(f"[DEBUG] Detected {len(post.get('media', []))} media item(s) on source post.")

        media_items = download_post_media(post)
        print(f"[DEBUG] Successfully downloaded {len(media_items)} media item(s) for upload.")

        translated_text = translate_to_persian(post["text"])

        # Attempt 1: Rich Message with directly uploaded media bytes (attach://)
        rich_html = build_rich_html(post, translated_text, media_items=media_items)
        print(f"[DEBUG] Generated Rich HTML:\n{rich_html}\n")

        res = send_rich_to_telegram(rich_html, media_items=media_items, is_rtl=True)
        print(f"[DEBUG] sendRichMessage Response for {post['id']}: {res}")

        if res and res.get("ok"):
            print(f"[DEBUG] Successfully posted rich message ID {post['id']} (media={len(media_items)}).")
        elif media_items:
            # Attempt 2: Keep media using classic sendPhoto/sendVideo/sendMediaGroup (uploading bytes)
            print(f"[DEBUG] Rich media post failed. Falling back to classic media upload for {post['id']}.")
            classic_caption = build_classic_caption(post, translated_text, max_len=1024)
            fallback_res = send_classic_with_bytes(media_items, classic_caption)
            print(f"[DEBUG] Classic media fallback Response: {fallback_res}")

            if not (fallback_res and fallback_res.get("ok")):
                # Attempt 3: Send Rich Message text-only so the post isn't lost
                print(f"[DEBUG] Classic media failed. Retrying rich text-only for {post['id']}.")
                text_rich_html = build_rich_html(post, translated_text, media_items=None)
                text_res = send_rich_to_telegram(text_rich_html, media_items=None, is_rtl=True)
                print(f"[DEBUG] Rich text-only fallback Response: {text_res}")
        else:
            # Attempt 2 for text-only: classic sendMessage fallback
            print(f"[DEBUG] Rich text post failed. Falling back to classic sendMessage for {post['id']}.")
            classic_text = build_classic_caption(post, translated_text, max_len=4096)
            fallback_res = send_classic_with_bytes(None, classic_text)
            print(f"[DEBUG] Classic text fallback Response: {fallback_res}")

        last_id = post["id"]
        save_last_processed_id(last_id)


if __name__ == "__main__":
    main()
