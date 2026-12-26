import os
import re
import json
import time
import random
import base64
from io import BytesIO
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageFilter, ImageEnhance, ImageDraw, ImageFont

SITE_BASE = "https://filmeks." + "ru"
BLOG_MAP_URL = f"{SITE_BASE}/karta-bloga/"
WP_API_POSTS = f"{SITE_BASE}/wp-json/wp/v2/posts"
SOURCE_CHANNEL = "filmeks"
STATE_FILE = "meta_state.json"
IG_COVER_FILE = "ig_cover.jpg"
FONT_FILE = "Montserrat-Regular.ttf"

# Официальный Pantone 2027 Aqua Splash (#7CCBD4) для названия сайта и чисто белый для рубрики
PANTONE_2027_AQUA = (124, 203, 212, 255)
PURE_WHITE = (255, 255, 255, 255)

FB_PAGE_ID = os.environ["FB_PAGE_ID"].strip()
IG_USER_ID = os.environ["IG_USER_ID"].strip()
META_ACCESS_TOKEN = os.environ["META_ACCESS_TOKEN"].strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PINTEREST_ACCESS_TOKEN = os.environ.get("PINTEREST_ACCESS_TOKEN", "").strip()
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()

GRAPH_BASE = "https://graph." + "facebook.com"
TG_WEB_BASE = "https://t." + "me/s/" + SOURCE_CHANNEL
GEMINI_API_HOST = "https://generativelanguage." + "googleapis.com"
AI_GATEWAY_URL = "https://text." + "pollinations.ai/"
PINTEREST_PROD_BASE = "https://api." + "pinterest.com" + "/v5"
PINTEREST_SANDBOX_BASE = "https://api-sandbox." + "pinterest.com" + "/v5"
FONT_DOWNLOAD_URL = "https://raw." + "githubusercontent.com"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_BASE}/"
}

def normalize_url(url):
    return url.split("?")[0].split("#")[0].rstrip("/")

def text_to_hashtag(raw_text, cyrillic_only=False):
    words = re.findall(r"[А-Яа-яЁёA-Za-z0-9]+", raw_text.lower())
    snake = "_".join(words)
    if not snake or len(snake) <= 2:
        return ""
    if cyrillic_only and not re.search(r"[а-яё]", snake):
        return ""
    if cyrillic_only and re.search(r"[a-z]", snake):
        return ""
    return f"#{snake}"

def sanitize_russian_text(text):
    text = re.sub(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0600-\u06ff]+", "", text)
    text = re.sub(r"([А-Яа-яЁё]+)[A-Za-z]+([А-Яа-яЁё]*)", r"\1\2", text)
    text = re.sub(r"([A-Za-z]+)([А-Яа-яЁё]+)", r"\2", text)

    allowed_latin = {"filmeks", "imax", "cgi", "3d", "vr", "ai", "tv", "hd", "netflix", "hbo"}
    cleaned_lines = []
    for line in text.splitlines():
        if line.strip().startswith("#"):
            cleaned_lines.append(line.strip())
            continue
        words = line.split(" ")
        new_words = []
        for w in words:
            pure = re.sub(r"[^\w]", "", w)
            if pure and re.fullmatch(r"[A-Za-z]+", pure) and pure.lower() not in allowed_latin:
                continue
            new_words.append(w)
        line_clean = re.sub(r"\s{2,}", " ", " ".join(new_words)).strip()
        line_clean = re.sub(r"\s+([,.!?:;])", r"\1", line_clean)
        cleaned_lines.append(line_clean)

    result = "\n".join(cleaned_lines)
    result = re.sub(r"\.{2,}|…", ".", result)
    result = re.sub(r",\.", ".", result)
    result = re.sub(r"\n{3,}", "\n\n", result).strip()
    return result

def cut_to_complete_sentences(text, max_chars):
    text = text.strip()
    if len(text) <= max_chars:
        return text

    candidate = text[:max_chars]
    last_end = max(candidate.rfind("."), candidate.rfind("!"), candidate.rfind("?"))
    if last_end > int(max_chars * 0.45):
        return candidate[:last_end + 1].strip()

    trimmed = candidate.rsplit(" ", 1)[0].rstrip(",;:-— ")
    return trimmed + "."

def extract_clean_post_text(msg_div):
    text_div = msg_div.find("div", class_="tgme_widget_message_text")
    if not text_div:
        return ""

    for br in text_div.find_all("br"):
        br.replace_with("\n")

    raw_text = text_div.get_text()
    lines = [line.strip().lstrip("\u2060") for line in raw_text.splitlines()]

    cleaned_lines = []
    for line in lines:
        if "filmeks.ru" in line.lower() or "читать статью" in line.lower() or "слушать" in line.lower():
            continue
        cleaned_lines.append(line)

    result = "\n".join(cleaned_lines).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result

def scrape_channel_history(max_pages=150):
    posts_by_url = {}
    before_id = None

    for _ in range(max_pages):
        url = f"{TG_WEB_BASE}?before={before_id}" if before_id else TG_WEB_BASE
        try:
            resp = requests.get(url, headers=HEADERS, timeout=12)
            if not resp.ok:
                break
        except Exception:
            break

        soup = BeautifulSoup(resp.text, "html.parser")
        messages = soup.find_all("div", class_="tgme_widget_message")
        if not messages:
            break

        msg_ids = []
        for msg in messages:
            data_post = msg.get("data-post", "")
            if "/" in data_post:
                try:
                    msg_ids.append(int(data_post.split("/")[-1]))
                except ValueError:
                    pass

            post_text = extract_clean_post_text(msg)

            for a in msg.find_all("a", href=True):
                href = a["href"]
                if "filmeks.ru/" in href and "/karta-bloga" not in href:
                    clean = normalize_url(href)
                    if post_text and clean not in posts_by_url:
                        posts_by_url[clean] = post_text
                    elif clean not in posts_by_url:
                        posts_by_url[clean] = ""

        if not msg_ids:
            break
        min_id = min(msg_ids)
        if min_id <= 1 or min_id == before_id:
            break
        before_id = min_id

    return posts_by_url

def fetch_already_posted_on_fb():
    posted_titles = set()
    try:
        url = f"{GRAPH_BASE}/{FB_PAGE_ID}/posts?fields=message&limit=15&access_token={META_ACCESS_TOKEN}"
        res = requests.get(url, timeout=15)
        if res.ok:
            for item in res.json().get("data", []):
                msg = item.get("message", "")
                if msg:
                    first_line = msg.splitlines()[0].strip()
                    clean_first = re.sub(r"[^\w\s]", "", first_line.lower()).strip()
                    if len(clean_first) > 10:
                        posted_titles.add(clean_first)
    except Exception:
        pass
    return posted_titles

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            saved_posts = data.get("saved_posts", {})
            if saved_posts:
                return {
                    "used_categories": data.get("used_categories", []),
                    "posted_by_cat": data.get("posted_by_cat", {}),
                    "global_posted": data.get("global_posted", []),
                    "saved_posts": saved_posts
                }

    print(f"Сканируем архив @{SOURCE_CHANNEL} для базы подводок...", flush=True)
    posts_by_url = scrape_channel_history(max_pages=150)
    return {
        "used_categories": [],
        "posted_by_cat": {},
        "global_posted": [],
        "saved_posts": posts_by_url
    }

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def fetch_categories_and_articles():
    resp = requests.get(BLOG_MAP_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    categories = {}
    for li in soup.find_all("li"):
        strong = li.find("strong")
        if strong and "Рубрика:" in strong.get_text():
            cat_name = strong.get_text(strip=True).replace("Рубрика:", "").strip()
            sub_ul = li.find("ul")
            if not sub_ul:
                continue
            articles = []
            for a in sub_ul.find_all("a", href=True):
                articles.append({
                    "title": a.get_text(strip=True),
                    "url": normalize_url(a["href"])
                })
            if articles:
                categories[cat_name] = list(reversed(articles))

    return categories

def clean_paragraphs(soup_container):
    bad_phrases = [
        "гид по кинематографу",
        "все права защищены",
        "перейти к содержимому",
        "о проекте filmeks",
        "читать статью",
        "поделиться"
    ]
    cleaned = []
    for p in soup_container.find_all("p"):
        if p.find_parent(["h1", "h2", "h3", "h4", "h5", "h6", "header", "nav", "footer"]):
            continue
        txt = p.get_text(" ", strip=True)
        if len(txt) < 55:
            continue
        if any(bad in txt.lower() for bad in bad_phrases):
            continue
        strong_tag = p.find(["strong", "b"])
        if strong_tag and len(strong_tag.get_text(strip=True)) >= len(txt) - 2 and not txt.endswith((".", "!", "?")):
            continue
        cleaned.append(txt)
    return cleaned

def get_article_via_wp_api(url):
    slug = url.rstrip("/").split("/")[-1]
    if not slug:
        return None, "", [], []

    try:
        api_url = f"{WP_API_POSTS}?slug={slug}&_embed=1"
        resp = requests.get(api_url, headers=HEADERS, timeout=20)
        if not resp.ok:
            return None, "", [], []
        items = resp.json()
        if not items:
            return None, "", [], []

        post = items[0]
        image_url = None
        wp_tags = []

        embedded = post.get("_embedded", {})
        media_list = embedded.get("wp:featuredmedia", [])
        if media_list and isinstance(media_list, list):
            image_url = media_list[0].get("source_url")

        terms_groups = embedded.get("wp:term", [])
        for group in terms_groups:
            if isinstance(group, list):
                for term in group:
                    if term.get("taxonomy") == "post_tag" and term.get("name"):
                        tag_hash = text_to_hashtag(term["name"], cyrillic_only=True)
                        if tag_hash:
                            wp_tags.append(tag_hash)

        content_html = post.get("content", {}).get("rendered", "")
        soup = BeautifulSoup(content_html, "html.parser")

        if not image_url:
            img = soup.find("img", src=True)
            if img and not img["src"].startswith("data:"):
                image_url = img["src"]

        paragraphs = clean_paragraphs(soup)
        full_text = "\n\n".join(paragraphs)[:4000]
        return image_url, full_text, paragraphs, wp_tags
    except Exception:
        return None, "", [], []

def get_article_details(url):
    image_url, full_text, paragraphs, wp_tags = get_article_via_wp_api(url)
    if paragraphs:
        return image_url, full_text, paragraphs, wp_tags

    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    if not image_url:
        og_img = soup.find("meta", property="og:image")
        if og_img and og_img.get("content"):
            image_url = og_img["content"]

    for a in soup.find_all("a", rel="tag"):
        tag_hash = text_to_hashtag(a.get_text(strip=True), cyrillic_only=True)
        if tag_hash and tag_hash not in wp_tags:
            wp_tags.append(tag_hash)

    content_area = (
        soup.find("div", class_=re.compile(r"entry-content|post-content|article-content|single-content"))
        or soup.find("article")
        or soup.find("main")
        or soup
    )

    if not image_url and content_area:
        for img in content_area.find_all("img", src=True):
            src = img["src"]
            if src.startswith("data:") or "mc.yandex" in src or "logo" in src.lower():
                continue
            image_url = src
            break

    paragraphs = clean_paragraphs(content_area)
    full_text = "\n\n".join(paragraphs)[:4000]
    return image_url, full_text, paragraphs, wp_tags

def add_rounded_corners(im, rad):
    circle = Image.new("L", (rad * 2, rad * 2), 0)
    draw = ImageDraw.Draw(circle)
    draw.ellipse((0, 0, rad * 2 - 1, rad * 2 - 1), fill=255)
    alpha = Image.new("L", im.size, 255)
    w, h = im.size
    alpha.paste(circle.crop((0, 0, rad, rad)), (0, 0))
    alpha.paste(circle.crop((0, rad, rad, rad * 2)), (0, h - rad))
    alpha.paste(circle.crop((rad, 0, rad * 2, rad)), (w - rad, 0))
    alpha.paste(circle.crop((rad, rad, rad * 2, rad * 2)), (w - rad, h - rad))
    im.putalpha(alpha)
    return im

def load_montserrat_regular(size):
    if not os.path.exists(FONT_FILE):
        try:
            r = requests.get(FONT_DOWNLOAD_URL, timeout=15)
            if r.ok and len(r.content) > 20000:
                with open(FONT_FILE, "wb") as f:
                    f.write(r.content)
        except Exception:
            pass

    if os.path.exists(FONT_FILE):
        try:
            font = ImageFont.truetype(FONT_FILE, size)
            try:
                font.set_variation_by_axes([400])
            except Exception:
                pass
            return font
        except Exception:
            pass

    fallback_sans = [
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in fallback_sans:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()

def draw_tracked_text(draw, pos, text, font, fill, tracking=8, shadow=True):
    x, y = pos
    for ch in text:
        if shadow:
            draw.text((x + 2, y + 3), ch, font=font, fill=(0, 0, 0, 175))
        draw.text((x, y), ch, font=font, fill=fill)
        bbox = draw.textbbox((0, 0), ch, font=font)
        ch_w = bbox[2] - bbox[0]
        x += ch_w + tracking

def get_tracked_text_size(draw, text, font, tracking=8):
    total_w = 0
    max_h = 0
    for i, ch in enumerate(text):
        bbox = draw.textbbox((0, 0), ch, font=font)
        total_w += (bbox[2] - bbox[0]) + (tracking if i < len(text) - 1 else 0)
        max_h = max(max_h, bbox[3] - bbox[1])
    return total_w, max_h

def fit_sans_font(draw, text, max_width, start_size=44, min_size=28):
    for size in range(start_size, min_size - 2, -2):
        font = load_montserrat_regular(size)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return font
    return load_montserrat_regular(min_size)

def build_instagram_card_and_upload(image_url, cat_name):
    if not image_url or not GITHUB_REPOSITORY or not GITHUB_TOKEN:
        return image_url

    # === НАСТРОЙКИ ТИПОГРАФИКИ (меняй эти числа под свой вкус) ===
    BRAND_FONT_SIZE = 32      # Размер шрифта названия сайта FILMEKS
    BRAND_TRACKING = 6        # Расстояние между буквами в FILMEKS
    BRAND_RIGHT_PADDING = 44  # Отступ названия сайта от правого края карточки
    CAT_FONT_SIZE = 38        # Желаемый размер шрифта рубрики снизу
    # ============================================================

    try:
        img_resp = requests.get(image_url, headers=HEADERS, timeout=20)
        if not img_resp.ok:
            return image_url

        src_img = Image.open(BytesIO(img_resp.content)).convert("RGB")
        target_w, target_h = 1080, 1350

        src_ratio = src_img.width / src_img.height
        target_ratio = target_w / target_h
        if src_ratio > target_ratio:
            bg_h = target_h
            bg_w = int(target_h * src_ratio)
        else:
            bg_w = target_w
            bg_h = int(target_w / src_ratio)

        canvas = src_img.resize((bg_w, bg_h), Image.Resampling.LANCZOS)
        left = (bg_w - target_w) // 2
        top = (bg_h - target_h) // 2
        canvas = canvas.crop((left, top, left + target_w, top + target_h))
        canvas = ImageEnhance.Color(canvas).enhance(1.25)
        canvas = canvas.filter(ImageFilter.GaussianBlur(radius=48))
        canvas = ImageEnhance.Brightness(canvas).enhance(0.18).convert("RGBA")

        card_w = 1004
        center_h = int(card_w * 9 / 16)
        card_x = (target_w - card_w) // 2
        gap = 26
        radius = 28

        fill_scale = max(card_w / src_img.width, center_h / src_img.height)
        rw = int(src_img.width * fill_scale)
        rh = int(src_img.height * fill_scale)
        base_16_9 = src_img.resize((rw, rh), Image.Resampling.LANCZOS)
        cx_crop = (rw - card_w) // 2
        cy_crop = (rh - center_h) // 2
        base_16_9 = base_16_9.crop((cx_crop, cy_crop, cx_crop + card_w, cy_crop + center_h))

        center_card = add_rounded_corners(base_16_9.convert("RGBA"), rad=radius)
        dark_16_9 = ImageEnhance.Brightness(base_16_9).enhance(0.42).convert("RGBA")
        dark_card = add_rounded_corners(dark_16_9, rad=radius)

        center_y = (target_h - center_h) // 2
        top_card_y = center_y - gap - center_h
        bottom_card_y = center_y + center_h + gap

        canvas.alpha_composite(dark_card, (card_x, top_card_y))

        shadow_pad = 36
        shadow = Image.new("RGBA", (card_w + shadow_pad * 2, center_h + shadow_pad * 2), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(shadow)
        s_draw.rounded_rectangle(
            [shadow_pad, shadow_pad + 10, card_w + shadow_pad, center_h + shadow_pad + 10],
            radius=radius,
            fill=(0, 0, 0, 210)
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=22))
        canvas.alpha_composite(shadow, (card_x - shadow_pad, center_y - shadow_pad))
        canvas.alpha_composite(center_card, (card_x, center_y))

        canvas.alpha_composite(dark_card, (card_x, bottom_card_y))

        overlay = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        visible_strip_h = center_y - gap

        brand_text = "FILMEKS"
        brand_font = load_montserrat_regular(BRAND_FONT_SIZE)
        tw_top, th_top = get_tracked_text_size(draw, brand_text, brand_font, tracking=BRAND_TRACKING)
        bx = card_x + card_w - tw_top - BRAND_RIGHT_PADDING
        by = (visible_strip_h - th_top) // 2 - 4
        draw_tracked_text(
            draw,
            (bx, by),
            brand_text,
            font=brand_font,
            fill=PANTONE_2027_AQUA,
            tracking=BRAND_TRACKING,
            shadow=True
        )

        raw_cat = cat_name.strip()
        cat_label = raw_cat[0].upper() + raw_cat[1:] if raw_cat else ""
        cat_font = fit_sans_font(draw, cat_label, max_width=920, start_size=CAT_FONT_SIZE, min_size=24)
        bbox_bot = draw.textbbox((0, 0), cat_label, font=cat_font)
        tw_bot = bbox_bot[2] - bbox_bot[0]
        th_bot = bbox_bot[3] - bbox_bot[1]
        cx = (target_w - tw_bot) // 2
        cy = bottom_card_y + (visible_strip_h - th_bot) // 2 - 4

        draw.text((cx + 2, cy + 3), cat_label, font=cat_font, fill=(0, 0, 0, 175))
        draw.text((cx, cy), cat_label, font=cat_font, fill=PURE_WHITE)

        unique_filename = f"ig_cover_{int(time.time())}.jpg"
        final_img = Image.alpha_composite(canvas, overlay).convert("RGB")
        final_img.save(unique_filename, "JPEG", quality=94)

        with open(unique_filename, "rb") as f:
            b64_content = base64.b64encode(f.read()).decode("utf-8")

        try:
            os.remove(unique_filename)
        except Exception:
            pass

        gh_headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json"
        }

        try:
            root_url = "https://api." + "github.com" + "\x2f" + "repos" + "\x2f" + GITHUB_REPOSITORY + "\x2f" + "contents"
            root_res = requests.get(root_url, headers=gh_headers, timeout=15)
            if root_res.ok:
                for item in root_res.json():
                    name = item.get("name", "")
                    if name.startswith("ig_cover") and name.endswith(".jpg"):
                        del_url = f"{root_url}/{name}"
                        requests.delete(
                            del_url,
                            headers=gh_headers,
                            json={"message": f"Clean old {name}", "sha": item["sha"], "branch": "main"},
                            timeout=15
                        )
        except Exception:
            pass

        gh_api_url = "https://api." + "github.com" + "\x2f" + "repos" + "\x2f" + GITHUB_REPOSITORY + "\x2f" + "contents" + "\x2f" + unique_filename
        put_payload = {
            "message": f"Upload {unique_filename}",
            "content": b64_content,
            "branch": "main"
        }

        put_res = requests.put(gh_api_url, headers=gh_headers, json=put_payload, timeout=25)
        if put_res.ok:
            time.sleep(3)
            raw_url = "https://raw." + "githubusercontent.com" + "\x2f" + GITHUB_REPOSITORY + "\x2f" + "main" + "\x2f" + unique_filename
            print(f"Тройная карточка 16:9 загружена: {raw_url}", flush=True)
            return raw_url

        print(f"Не удалось загрузить обложку в GitHub ({put_res.status_code}), используем оригинал.", flush=True)
        return image_url
    except Exception as e:
        print(f"Ошибка генерации карточки ({e}), используем оригинал.", flush=True)
        return image_url

def strip_html_and_links(text):
    no_html = re.sub(r"<[^>]+>", "", text)
    no_md = re.sub(r"\*\*(.*?)\*\*", r"\1", no_html)
    no_links = re.sub(r"https?://\S+", "", no_md)
    no_domains = re.sub(r"\bfilmeks\.ru\b", "Filmeks", no_links, flags=re.IGNORECASE)
    return re.sub(r"\n{3,}", "\n\n", no_domains).strip()

def polish_archived_text(archived_text, title):
    lines = [l.strip().lstrip("\u2060") for l in archived_text.splitlines() if l.strip()]
    body_lines = []
    title_clean = re.sub(r"[^\w\s]", "", title.lower()).strip()

    for line in lines:
        if line.startswith("#"):
            continue
        line_clean = re.sub(r"[^\w\s]", "", line.lower()).strip()
        if line_clean == title_clean:
            continue
        body_lines.append(line)

    body = "\n\n".join(body_lines)
    replacements = [
        (r"\bВ этом эпизоде\b", "В новом разборе Filmeks"),
        (r"\bв этом эпизоде\b", "в новом разборе Filmeks"),
        (r"\bВ этой статье\b", "В материале Filmeks"),
        (r"\bв этой статье\b", "в материале Filmeks"),
        (r"\bЭпизод будет полезен\b", "Материал будет полезен"),
        (r"\bэпизод будет полезен\b", "материал будет полезен"),
        (r"\bВ выпуске\b", "В разборе Filmeks"),
        (r"\bв выпуске\b", "в разборе Filmeks"),
    ]
    for pattern, repl in replacements:
        body = re.sub(pattern, repl, body)

    body = sanitize_russian_text(body)
    if title.lower() not in body[:len(title) + 20].lower():
        return f"🎬 {title}\n\n{body}"
    return body

def extract_topic_tags_from_title(title):
    tags = []
    quoted = re.findall(r"«([^»]+)»", title)
    for q in quoted:
        h = text_to_hashtag(q, cyrillic_only=True)
        if h:
            tags.append(h)
    return tags

def build_hashtags_line(text, cat_name, wp_tags, title):
    cat_tag = text_to_hashtag(cat_name, cyrillic_only=True)
    mandatory = ["#filmeks"]
    if cat_tag:
        mandatory.append(cat_tag)

    lines = text.splitlines()
    ai_tags = []
    if lines and lines[-1].strip().startswith("#"):
        ai_tags = [t.lower() for t in lines[-1].strip().split() if t.startswith("#")]
        body = "\n".join(lines[:-1]).strip()
    else:
        body = text.strip()

    topic_candidates = wp_tags + ai_tags + extract_topic_tags_from_title(title)

    final_tags = list(mandatory)
    for t in topic_candidates:
        clean_t = re.sub(r"[^а-яё0-9_#]", "", t.lower())
        if len(clean_t) > 3 and re.search(r"[а-яё]", clean_t) and clean_t not in final_tags:
            final_tags.append(clean_t)
        if len(final_tags) >= 5:
            break

    return f"{body}\n\n{' '.join(final_tags)}"

def is_valid_ai_response(text):
    if not text or len(text) < 250:
        return False
    bad_markers = [
        "pollinations", "sponsor", "discord.gg", "error", "rate limit",
        "<!doctype", "<html", "502 bad", "504 gateway", "quota exceeded"
    ]
    lower = text.lower()
    if any(m in lower for m in bad_markers):
        return False
    cyrillic_count = len(re.findall(r"[А-Яа-яЁё]", text))
    return cyrillic_count >= 200

def get_available_gemini_models():
    fallback = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash"]
    try:
        resp = requests.get(
            f"{GEMINI_API_HOST}/v1beta/models",
            headers={"x-goog-api-key": GEMINI_API_KEY},
            timeout=15
        )
        if resp.ok:
            models = []
            for m in resp.json().get("models", []):
                name = m.get("name", "").replace("models/", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" in methods and "flash" in name.lower():
                    models.append(name)
            if models:
                models.sort(reverse=True)
                return models[:4]
    except Exception as e:
        print(f"Не удалось получить список моделей Gemini: {e}", flush=True)
    return fallback

def call_gemini(prompt):
    if not GEMINI_API_KEY:
        return None
    models_to_try = get_available_gemini_models()
    for model_name in models_to_try:
        for attempt in range(2):
            try:
                url = f"{GEMINI_API_HOST}/v1beta/models/{model_name}:generateContent"
                resp = requests.post(
                    url,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": GEMINI_API_KEY
                    },
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {
                            "temperature": 0.55,
                            "maxOutputTokens": 1400
                        }
                    },
                    timeout=25
                )
                if resp.ok:
                    data = resp.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        parts = candidates[0].get("content", {}).get("parts", [])
                        text = "".join(p.get("text", "") for p in parts).strip()
                        if is_valid_ai_response(text):
                            print(f"Текст сгенерирован через Google Gemini ({model_name}).", flush=True)
                            return text
                else:
                    print(f"Gemini ({model_name}) ответ {resp.status_code}: {resp.text[:200]}", flush=True)
            except Exception as e:
                print(f"Gemini ({model_name}) попытка #{attempt + 1} не удалась: {e}", flush=True)
            time.sleep(2)
    return None

def call_pollinations(prompt):
    for attempt in range(2):
        try:
            resp = requests.post(
                AI_GATEWAY_URL,
                headers={"Content-Type": "application/json"},
                json={
                    "messages": [{"role": "user", "content": prompt}],
                    "model": "openai",
                    "seed": random.randint(100, 999999)
                },
                timeout=30
            )
            if resp.ok:
                text = resp.text.strip()
                if is_valid_ai_response(text):
                    print("Текст сгенерирован через резервный Pollinations.", flush=True)
                    return text
        except Exception as e:
            print(f"Pollinations попытка #{attempt + 1} не удалась: {e}", flush=True)
        time.sleep(2)
    return None

def build_first_and_last_excerpt(paragraphs, fallback_text, max_chars=1250):
    if len(paragraphs) >= 3:
        selected = [sanitize_russian_text(paragraphs[0]), sanitize_russian_text(paragraphs[1]), sanitize_russian_text(paragraphs[-1])]
        combined = "\n\n".join(selected)
        return cut_to_complete_sentences(combined, max_chars)
    elif len(paragraphs) == 2:
        combined = f"{sanitize_russian_text(paragraphs[0])}\n\n{sanitize_russian_text(paragraphs[-1])}"
        return cut_to_complete_sentences(combined, max_chars)
    elif len(paragraphs) == 1:
        return cut_to_complete_sentences(sanitize_russian_text(paragraphs[0]), max_chars)
    else:
        return cut_to_complete_sentences(sanitize_russian_text(fallback_text[:1300]), max_chars)

def generate_meta_post(title, url, text, paragraphs, cat_name, saved_posts, wp_tags):
    cat_tag = text_to_hashtag(cat_name, cyrillic_only=True)
    tags_hint = ", ".join(wp_tags[:4]) if wp_tags else "названия фильмов, режиссёров и актёров кириллицей"
    prompt = (
        f"Ты опытный киножурналист и автор киноблога Filmeks. Напиши законченный, увлекательный редакционный пост на основе этой статьи.\n"
        f"Рубрика: {cat_name}\n"
        f"Заголовок: {title}\n"
        f"Текст статьи:\n{text}\n\n"
        f"СТРОГИЕ ПРАВИЛА:\n"
        f"1. Пиши ИСКЛЮЧИТЕЛЬНО на чистом, грамотном русском языке с обязательным использованием буквы «ё» (ждёт, ещё, чёрный, съёмки). Категорически запрещены английские слова, латиница и иероглифы.\n"
        f"2. Запрещены штампы вроде «Сегодня в Instagram и Facebook мы поговорим...» — начинай сразу с сути и яркого факта.\n"
        f"3. Запрещены многоточия (...) и обрывы фраз — каждое предложение должно быть полностью законченным.\n"
        f"4. Первая строка: цепляющий заголовок с 1 подходящим эмодзи (без HTML-тегов и звёздочек).\n"
        f"5. Основная часть (3–4 плотных абзаца): раскрой суть темы, назови 2–3 конкретных фильма, режиссёров или ярких детали из статьи и сделай цельный вывод.\n"
        f"6. Органично вплети в текст одно упоминание бренда Filmeks (например: «В редакции Filmeks разобрались...»).\n"
        f"7. В конце основного текста задай 1 живой вопрос читателям по теме поста.\n"
        f"8. Последняя строка: обязательные хэштеги #filmeks {cat_tag} и 2-3 узких тематических хэштега строго на русском языке кириллицей ({tags_hint}). Латиница в хэштегах строго запрещена.\n"
        f"9. Длина строго от 900 до 1350 символов с пробелами.\n"
        f"10. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать призывы «ссылка в шапке профиля», «читайте на сайте», а также вставлять любые URL и HTML-теги."
    )

    for provider in (call_gemini, call_pollinations):
        raw_ai = provider(prompt)
        if raw_ai:
            clean_text = strip_html_and_links(raw_ai)
            clean_text = sanitize_russian_text(clean_text)
            return build_hashtags_line(clean_text, cat_name, wp_tags, title)

    archived_text = saved_posts.get(url, "").strip()
    if archived_text and len(archived_text) > 80:
        polished = strip_html_and_links(polish_archived_text(archived_text, title))
        return build_hashtags_line(polished, cat_name, wp_tags, title)

    excerpt = build_first_and_last_excerpt(paragraphs, text, max_chars=1250)
    base_post = strip_html_and_links(f"🎬 {title}\n\n{excerpt}")
    return build_hashtags_line(base_post, cat_name, wp_tags, title)

def prepare_fb_jpeg(raw_bytes, max_side=1600, max_bytes=1_500_000):
    img = Image.open(BytesIO(raw_bytes)).convert("RGB")
    if max(img.width, img.height) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    for q in (90, 84, 78, 72):
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=q, optimize=True)
        if buf.tell() <= max_bytes or q == 72:
            buf.seek(0)
            return buf
    buf.seek(0)
    return buf

def publish_to_facebook(message, image_url):
    if image_url:
        fb_photo_url = f"{GRAPH_BASE}/{FB_PAGE_ID}/photos"
        res = requests.post(
            fb_photo_url,
            data={
                "url": image_url,
                "caption": message,
                "access_token": META_ACCESS_TOKEN
            },
            timeout=30
        )
        if res.ok:
            print("Успешно опубликовано в Facebook с обложкой.", flush=True)
            return

        try:
            img_resp = requests.get(image_url, headers=HEADERS, timeout=20)
            if img_resp.ok:
                buf = prepare_fb_jpeg(img_resp.content)
                res_file = requests.post(
                    fb_photo_url,
                    data={
                        "caption": message,
                        "access_token": META_ACCESS_TOKEN
                    },
                    files={"source": ("fb_cover.jpg", buf, "image/jpeg")},
                    timeout=30
                )
                if res_file.ok:
                    print("Успешно опубликовано в Facebook с обложкой (загрузка файлом).", flush=True)
                    return
                print(f"Facebook ответ при загрузке файлом ({res_file.status_code}): {res_file.text[:200]}", flush=True)
        except Exception as e:
            print(f"Ошибка подготовки фото для Facebook: {e}", flush=True)

    fb_feed_url = f"{GRAPH_BASE}/{FB_PAGE_ID}/feed"
    res_feed = requests.post(
        fb_feed_url,
        data={
            "message": message,
            "access_token": META_ACCESS_TOKEN
        },
        timeout=30
    )
    if not res_feed.ok:
        raise RuntimeError(f"Ошибка публикации в Facebook ({res_feed.status_code}): {res_feed.text}")
    print("Успешно опубликовано в Facebook (текст).", flush=True)

def publish_to_instagram(caption, image_url):
    if not image_url:
        print("У статьи нет картинки — публикация в Instagram пропущена.", flush=True)
        return

    if len(caption) > 2150:
        lines = caption.splitlines()
        tags_line = ""
        if lines and lines[-1].strip().startswith("#"):
            tags_line = "\n\n" + lines[-1].strip()
            body = "\n".join(lines[:-1]).strip()
        else:
            body = caption
        caption = cut_to_complete_sentences(body, 2140 - len(tags_line)) + tags_line

    create_url = f"{GRAPH_BASE}/{IG_USER_ID}/media"
    create_res = requests.post(
        create_url,
        data={
            "image_url": image_url,
            "caption": caption,
            "access_token": META_ACCESS_TOKEN
        },
        timeout=30
    )
    if not create_res.ok:
        raise RuntimeError(f"Ошибка создания контейнера Instagram ({create_res.status_code}): {create_res.text}")

    creation_id = create_res.json().get("id")
    if not creation_id:
        raise RuntimeError("Instagram не вернул creation_id.")

    time.sleep(5)

    publish_url = f"{GRAPH_BASE}/{IG_USER_ID}/media_publish"
    pub_res = requests.post(
        publish_url,
        data={
            "creation_id": creation_id,
            "access_token": META_ACCESS_TOKEN
        },
        timeout=30
    )
    if not pub_res.ok:
        raise RuntimeError(f"Ошибка публикации в Instagram ({pub_res.status_code}): {pub_res.text}")
    print("Успешно опубликовано в Instagram.", flush=True)

def resolve_pinterest_api_base():
    """Проверяет, активен ли боевой API Pinterest или приложение ещё в режиме Sandbox."""
    headers = {"Authorization": f"Bearer {PINTEREST_ACCESS_TOKEN}"}
    for base in (PINTEREST_PROD_BASE, PINTEREST_SANDBOX_BASE):
        try:
            r = requests.get(f"{base}/user_account", headers=headers, timeout=12)
            if r.ok:
                return base
        except Exception:
            pass
    return PINTEREST_SANDBOX_BASE

def get_or_create_pinterest_board(api_base, board_name):
    headers = {
        "Authorization": f"Bearer {PINTEREST_ACCESS_TOKEN}",
        "Content-Type": "application/json"
    }
    try:
        res = requests.get(f"{api_base}/boards", headers=headers, timeout=15)
        if res.ok:
            for item in res.json().get("items", []):
                if item.get("name", "").strip().lower() == board_name.strip().lower():
                    return item["id"]

        create_res = requests.post(
            f"{api_base}/boards",
            headers=headers,
            json={
                "name": board_name[:50],
                "description": f"{board_name} — разборы фильмов, истории создания, режиссёры и киноаналитика на Filmeks.ru.",
                "privacy": "PUBLIC"
            },
            timeout=15
        )
        if create_res.ok:
            return create_res.json().get("id")
        print(f"Pinterest создание доски ({create_res.status_code}): {create_res.text[:200]}", flush=True)
    except Exception as e:
        print(f"Ошибка при работе с досками Pinterest: {e}", flush=True)
    return None

def build_pinterest_seo_fields(title, post_text, cat_name, wp_tags):
    lines = [l.strip() for l in post_text.splitlines() if l.strip()]
    if lines and lines[-1].startswith("#"):
        lines = lines[:-1]
    if len(lines) > 1:
        lines = lines[1:]

    clean_body = re.sub(r"#\w+", "", "\n\n".join(lines)).strip()
    keywords = [t.lstrip("#").replace("_", " ") for t in wp_tags[:3]]
    kw_tail = f" Темы: {cat_name.lower()}, {', '.join(keywords)}." if keywords else f" Рубрика: {cat_name}."

    max_body = 485 - len(kw_tail)
    description = cut_to_complete_sentences(clean_body, max_body) + kw_tail
    alt_text = f"{title}. Киноразбор из рубрики «{cat_name}» на сайте Filmeks."[:450]
    return description[:500], alt_text

def publish_to_pinterest(title, post_text, article_url, image_url, cat_name, wp_tags):
    if not (PINTEREST_ACCESS_TOKEN and image_url):
        return

    api_base = resolve_pinterest_api_base()
    board_id = get_or_create_pinterest_board(api_base, cat_name or "Разборы фильмов — Filmeks")
    if not board_id:
        return

    description, alt_text = build_pinterest_seo_fields(title, post_text, cat_name, wp_tags)
    payload = {
        "board_id": board_id,
        "title": title[:100],
        "description": description,
        "alt_text": alt_text,
        "link": article_url,
        "media_source": {
            "source_type": "image_url",
            "url": image_url
        }
    }

    try:
        res = requests.post(
            f"{api_base}/pins",
            headers={
                "Authorization": f"Bearer {PINTEREST_ACCESS_TOKEN}",
                "Content-Type": "application/json"
            },
            json=payload,
            timeout=25
        )
        mode_label = "боевой ленте" if api_base == PINTEREST_PROD_BASE else "песочнице Sandbox"
        if res.ok:
            print(f"Успешно опубликовано в Pinterest ({mode_label}) на доску [{cat_name}].", flush=True)
        else:
            print(f"Ошибка Pinterest ({res.status_code}): {res.text[:250]}", flush=True)
    except Exception as e:
        print(f"Сбой при отправке в Pinterest: {e}", flush=True)

def is_already_on_fb(title, fb_posted_titles):
    clean_t = re.sub(r"[^\w\s]", "", title.lower()).strip()
    if not clean_t:
        return False
    for fb_line in fb_posted_titles:
        if clean_t in fb_line or fb_line in clean_t:
            return True
    return False

def main():
    categories = fetch_categories_and_articles()
    if not categories:
        raise RuntimeError("Не удалось получить список рубрик с карты блога.")

    state = load_state()
    used_categories = state["used_categories"]
    posted_by_cat = state["posted_by_cat"]
    global_posted = set(state.get("global_posted", []))
    saved_posts = state.get("saved_posts", {})

    fb_posted_titles = fetch_already_posted_on_fb()

    recent_posts = scrape_channel_history(max_pages=2)
    for u, txt in recent_posts.items():
        if txt and u not in saved_posts:
            saved_posts[u] = txt

    all_cat_names = list(categories.keys())
    available_cats = [c for c in all_cat_names if c not in used_categories]

    if not available_cats:
        used_categories = []
        available_cats = all_cat_names

    selected_cat = available_cats[0]
    cat_articles = categories[selected_cat]
    cat_posted = set(posted_by_cat.get(selected_cat, []))

    unposted = [
        a for a in cat_articles
        if a["url"] not in cat_posted
        and a["url"] not in global_posted
        and not is_already_on_fb(a["title"], fb_posted_titles)
    ]

    if not unposted:
        posted_by_cat[selected_cat] = []
        cat_urls = {a["url"] for a in cat_articles}
        global_posted -= cat_urls
        unposted = [a for a in cat_articles if not is_already_on_fb(a["title"], fb_posted_titles)] or cat_articles

    article = unposted[0]
    print(f"Выбрана рубрика: [{selected_cat}] | Статья: {article['title']}", flush=True)

    image_url, full_text, paragraphs, wp_tags = get_article_details(article["url"])
    post_text = generate_meta_post(
        article["title"], article["url"], full_text, paragraphs, selected_cat, saved_posts, wp_tags
    )

    publish_to_facebook(post_text, image_url)

    ig_image_url = build_instagram_card_and_upload(image_url, selected_cat)
    publish_to_instagram(post_text, ig_image_url)
    publish_to_pinterest(article["title"], post_text, article["url"], ig_image_url, selected_cat, wp_tags)

    used_categories.append(selected_cat)
    posted_by_cat.setdefault(selected_cat, []).append(article["url"])
    global_posted.add(article["url"])

    state["used_categories"] = used_categories
    state["posted_by_cat"] = posted_by_cat
    state["global_posted"] = list(global_posted)
    state["saved_posts"] = saved_posts
    save_state(state)
    print("Готово и сохранено в meta_state.json.", flush=True)

if __name__ == "__main__":
    main()
