import os
import re
import json
import time
import base64
from io import BytesIO
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageFilter, ImageEnhance, ImageDraw, ImageFont, ImageOps

SITE_BASE = "https://filmeks." + "ru"
BLOG_MAP_URL = f"{SITE_BASE}/karta-bloga/"
WP_API_POSTS = f"{SITE_BASE}/wp-json/wp/v2/posts"
SOURCE_CHANNEL = "filmeks"
STATE_FILE = "meta_state.json"
IG_COVER_FILE = "ig_cover.jpg"

FB_PAGE_ID = os.environ["FB_PAGE_ID"].strip()
IG_USER_ID = os.environ["IG_USER_ID"].strip()
META_ACCESS_TOKEN = os.environ["META_ACCESS_TOKEN"].strip()
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()

GRAPH_BASE = "https://graph." + "facebook.com"
TG_WEB_BASE = "https://t." + "me/s/" + SOURCE_CHANNEL
AI_GATEWAY_URL = "https://text." + "pollinations.ai/"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_BASE}/"
}

def normalize_url(url):
    return url.split("?")[0].split("#")[0].rstrip("/")

def text_to_hashtag(raw_text):
    words = re.findall(r"[А-Яа-яЁёA-Za-z0-9]+", raw_text.lower())
    snake = "_".join(words)
    return f"#{snake}" if snake and len(snake) > 2 else ""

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
            resp = requests.get(url, headers=HEADERS, timeout=10)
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
    """Читает последние 15 постов со страницы Facebook, чтобы никогда не дублировать уже опубликованное."""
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
    resp = requests.get(BLOG_MAP_URL, headers=HEADERS, timeout=15)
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

def clean_paragraphs(raw_paragraphs):
    bad_phrases = [
        "гид по кинематографу",
        "все права защищены",
        "перейти к содержимому",
        "о проекте filmeks"
    ]
    cleaned = []
    for p in raw_paragraphs:
        txt = p.strip()
        if len(txt) < 55:
            continue
        if any(bad in txt.lower() for bad in bad_phrases):
            continue
        cleaned.append(txt)
    return cleaned

def get_article_via_wp_api(url):
    slug = url.rstrip("/").split("/")[-1]
    if not slug:
        return None, "", [], []

    try:
        api_url = f"{WP_API_POSTS}?slug={slug}&_embed=1"
        resp = requests.get(api_url, headers=HEADERS, timeout=15)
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
                        tag_hash = text_to_hashtag(term["name"])
                        if tag_hash:
                            wp_tags.append(tag_hash)

        content_html = post.get("content", {}).get("rendered", "")
        soup = BeautifulSoup(content_html, "html.parser")

        if not image_url:
            img = soup.find("img", src=True)
            if img and not img["src"].startswith("data:"):
                image_url = img["src"]

        raw_p = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        paragraphs = clean_paragraphs(raw_p)
        full_text = "\n\n".join(paragraphs)[:4000]
        return image_url, full_text, paragraphs, wp_tags
    except Exception:
        return None, "", [], []

def get_article_details(url):
    image_url, full_text, paragraphs, wp_tags = get_article_via_wp_api(url)
    if paragraphs:
        return image_url, full_text, paragraphs, wp_tags

    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    if not image_url:
        og_img = soup.find("meta", property="og:image")
        if og_img and og_img.get("content"):
            image_url = og_img["content"]

    for a in soup.find_all("a", rel="tag"):
        tag_hash = text_to_hashtag(a.get_text(strip=True))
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

    raw_p = [p.get_text(" ", strip=True) for p in content_area.find_all("p")]
    paragraphs = clean_paragraphs(raw_p)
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

def load_serif_font(size, bold=True):
    font_paths = [
        "/usr/share/fonts/truetype/noto/NotoSerif-Bold.ttf" if bold else "/usr/share/fonts/truetype/noto/NotoSerif-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSerif-Bold.otf" if bold else "/usr/share/fonts/opentype/noto/NotoSerif-Regular.otf",
        "/usr/share/fonts/truetype/liberation2/LiberationSerif-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    ]
    for path in font_paths:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()

def draw_tracked_text(draw, pos, text, font, fill, tracking=10, shadow=True):
    """Рисует текст с аккуратным межбуквенным интервалом и мягкой тенью."""
    x, y = pos
    for ch in text:
        if shadow:
            draw.text((x + 3, y + 4), ch, font=font, fill=(0, 0, 0, 185))
        draw.text((x, y), ch, font=font, fill=fill)
        bbox = draw.textbbox((0, 0), ch, font=font)
        ch_w = bbox[2] - bbox[0]
        x += ch_w + tracking

def get_tracked_text_size(draw, text, font, tracking=10):
    total_w = 0
    max_h = 0
    for i, ch in enumerate(text):
        bbox = draw.textbbox((0, 0), ch, font=font)
        total_w += (bbox[2] - bbox[0]) + (tracking if i < len(text) - 1 else 0)
        max_h = max(max_h, bbox[3] - bbox[1])
    return total_w, max_h

def fit_serif_font(draw, text, max_width, start_size=84, min_size=44, bold=False):
    """Подбирает максимально крупный размер журнальной антиквы под ширину карточки."""
    for size in range(start_size, min_size - 2, -2):
        font = load_serif_font(size, bold=bold)
        bbox = draw.textbbox((0, 0), text, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            return font
    return load_serif_font(min_size, bold=bold)

def build_instagram_card_and_upload(image_url, cat_name):
    """Генерирует журнальную карточку 1080x1350 (4:5): крупный FILMEKS сверху, рубрика антиквой снизу."""
    if not image_url or not GITHUB_REPOSITORY or not GITHUB_TOKEN:
        return image_url

    try:
        img_resp = requests.get(image_url, headers=HEADERS, timeout=20)
        if not img_resp.ok:
            return image_url

        src_img = Image.open(BytesIO(img_resp.content)).convert("RGB")
        target_w, target_h = 1080, 1350

        # 1. Глубокий насыщенный размытый фон
        src_ratio = src_img.width / src_img.height
        target_ratio = target_w / target_h
        if src_ratio > target_ratio:
            bg_h = target_h
            bg_w = int(target_h * src_ratio)
        else:
            bg_w = target_w
            bg_h = int(target_w / src_ratio)

        bg = src_img.resize((bg_w, bg_h), Image.Resampling.LANCZOS)
        left = (bg_w - target_w) // 2
        top = (bg_h - target_h) // 2
        bg = bg.crop((left, top, left + target_w, top + target_h))
        bg = ImageEnhance.Color(bg).enhance(1.38)
        bg = bg.filter(ImageFilter.GaussianBlur(radius=45))
        bg = ImageEnhance.Brightness(bg).enhance(0.32).convert("RGBA")

        # 2. Основной кадр со скругленными углами (32px) и глубокой мягкой тенью
        fg_max_w = 1008
        fg_max_h = 850
        scale = min(fg_max_w / src_img.width, fg_max_h / src_img.height)
        fg_w = int(src_img.width * scale)
        fg_h = int(src_img.height * scale)
        fg = src_img.resize((fg_w, fg_h), Image.Resampling.LANCZOS).convert("RGBA")
        fg = add_rounded_corners(fg, rad=32)

        fg_x = (target_w - fg_w) // 2
        fg_y = (target_h - fg_h) // 2

        shadow_pad = 48
        shadow = Image.new("RGBA", (fg_w + shadow_pad * 2, fg_h + shadow_pad * 2), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow)
        shadow_draw.rounded_rectangle(
            [shadow_pad, shadow_pad + 16, fg_w + shadow_pad, fg_h + shadow_pad + 16],
            radius=32,
            fill=(0, 0, 0, 215)
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=26))
        bg.alpha_composite(shadow, (fg_x - shadow_pad, fg_y - shadow_pad))
        bg.alpha_composite(fg, (fg_x, fg_y))

        overlay = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        # 3. ВЕРХНИЙ БЛОК: Крупный журнальный заголовок FILMEKS антиквой с засечками (104px)
        brand_text = "FILMEKS"
        brand_tracking = 12
        brand_font = load_serif_font(104, bold=True)
        tw_top, th_top = get_tracked_text_size(draw, brand_text, brand_font, tracking=brand_tracking)
        top_x = (target_w - tw_top) // 2
        top_y = max(38, (fg_y - th_top) // 2 - 12)
        draw_tracked_text(
            draw,
            (top_x, top_y),
            brand_text,
            font=brand_font,
            fill=(255, 255, 255, 255),
            tracking=brand_tracking,
            shadow=True
        )

        # 4. НИЖНИЙ БЛОК: Название рубрики с заглавной буквы в журнальной антикве (до 84px)
        raw_cat = cat_name.strip()
        cat_label = raw_cat[0].upper() + raw_cat[1:] if raw_cat else ""
        cat_font = fit_serif_font(draw, cat_label, max_width=980, start_size=84, min_size=44, bold=False)
        bbox_bot = draw.textbbox((0, 0), cat_label, font=cat_font)
        tw_bot = bbox_bot[2] - bbox_bot[0]
        th_bot = bbox_bot[3] - bbox_bot[1]

        bottom_space_start = fg_y + fg_h
        bot_x = (target_w - tw_bot) // 2
        bot_y = bottom_space_start + (target_h - bottom_space_start - th_bot) // 2 - 10

        draw.text((bot_x + 3, bot_y + 4), cat_label, font=cat_font, fill=(0, 0, 0, 185))
        draw.text((bot_x, bot_y), cat_label, font=cat_font, fill=(250, 248, 245, 255))

        final_img = Image.alpha_composite(bg, overlay).convert("RGB")
        final_img.save(IG_COVER_FILE, "JPEG", quality=94)

        # 5. Загружаем/обновляем ig_cover.jpg в репозитории через GitHub Contents API
        with open(IG_COVER_FILE, "rb") as f:
            b64_content = base64.b64encode(f.read()).decode("utf-8")

        gh_api_url = "https://api." + "github.com" + "\x2f" + "repos" + "\x2f" + GITHUB_REPOSITORY + "\x2f" + "contents" + "\x2f" + IG_COVER_FILE
        gh_headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json"
        }

        sha = None
        get_res = requests.get(gh_api_url, headers=gh_headers, timeout=15)
        if get_res.ok:
            sha = get_res.json().get("sha")

        put_payload = {
            "message": "Update Instagram vertical cover",
            "content": b64_content,
            "branch": "main"
        }
        if sha:
            put_payload["sha"] = sha

        put_res = requests.put(gh_api_url, headers=gh_headers, json=put_payload, timeout=25)
        if put_res.ok:
            time.sleep(3)
            raw_url = "https://raw." + "githubusercontent.com" + "\x2f" + GITHUB_REPOSITORY + "\x2f" + "main" + "\x2f" + IG_COVER_FILE + f"?v={int(time.time())}"
            print(f"Вертикальная обложка для Instagram загружена: {raw_url}", flush=True)
            return raw_url

        print(f"Не удалось загрузить обложку в GitHub ({put_res.status_code}), используем оригинал.", flush=True)
        return image_url
    except Exception as e:
        print(f"Ошибка генерации карточки Instagram ({e}), используем оригинал.", flush=True)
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

    if title.lower() not in body[:len(title) + 20].lower():
        return f"🎬 {title}\n\n{body}"
    return body

def extract_topic_tags_from_title(title):
    tags = []
    quoted = re.findall(r"«([^»]+)»", title)
    for q in quoted:
        h = text_to_hashtag(q)
        if h:
            tags.append(h)
    return tags

def build_hashtags_line(text, cat_name, wp_tags, title):
    cat_tag = text_to_hashtag(cat_name)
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
        clean_t = re.sub(r"[^\w#]", "", t.lower())
        if len(clean_t) > 3 and clean_t not in final_tags:
            final_tags.append(clean_t)
        if len(final_tags) >= 5:
            break

    return f"{body}\n\n{' '.join(final_tags)}"

def is_valid_ai_response(text):
    if not text or len(text) < 120:
        return False
    bad_markers = ["pollinations", "sponsor", "discord.gg", "error", "rate limit", "<!doctype", "<html"]
    lower = text.lower()
    return not any(m in lower for m in bad_markers)

def generate_meta_post(title, url, text, paragraphs, cat_name, saved_posts, wp_tags):
    cat_tag = text_to_hashtag(cat_name)
    tags_hint = ", ".join(wp_tags[:4]) if wp_tags else "подбери по названию фильма, режиссёру или актёрам"
    prompt = (
        f"Ты автор киноблога Filmeks. Напиши законченный, самодостаточный редакционный пост для Instagram и Facebook на основе этой статьи.\n"
        f"Рубрика: {cat_name}\n"
        f"Заголовок: {title}\n"
        f"Текст статьи:\n{text}\n\n"
        f"Требования:\n"
        f"1. Первая строка: цепляющий заголовок с 1 эмодзи (без HTML-тегов и звездочек).\n"
        f"2. Основная часть (3-4 коротких абзаца): раскрой суть темы, приведи 2-3 главных тезиса или факта из статьи и сформулируй законченный вывод. Пост должен читаться как полноценная мини-статья, а не обрезанный анонс.\n"
        f"3. Органично вплети в текст одно упоминание бренда Filmeks (например: «В редакции Filmeks разобрались...»).\n"
        f"4. В конце задай 1 вовлекающий вопрос читателям по теме поста.\n"
        f"5. Последняя строка: обязательные хэштеги #filmeks {cat_tag} и 2-3 узких тематических хэштега строго по теме статьи ({tags_hint}). Не используй общие слова вроде #кино или #разбор.\n"
        f"6. Длина от 900 до 1500 символов.\n"
        f"7. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО писать призывы «ссылка в шапке профиля», «читайте продолжение на сайте», а также вставлять любые URL и HTML-теги."
    )

    try:
        response = requests.post(
            AI_GATEWAY_URL,
            headers={"Content-Type": "application/json"},
            json={
                "messages": [{"role": "user", "content": prompt}],
                "model": "openai",
                "seed": 42
            },
            timeout=15
        )
        if response.ok:
            clean_text = strip_html_and_links(response.text.strip())
            if is_valid_ai_response(clean_text):
                return build_hashtags_line(clean_text, cat_name, wp_tags, title)
    except Exception:
        pass

    archived_text = saved_posts.get(url, "").strip()
    if archived_text and len(archived_text) > 80:
        polished = strip_html_and_links(polish_archived_text(archived_text, title))
        return build_hashtags_line(polished, cat_name, wp_tags, title)

    if len(paragraphs) >= 3:
        selected_paras = [paragraphs[0], paragraphs[1], paragraphs[-1]]
    else:
        selected_paras = paragraphs

    excerpt = "\n\n".join(selected_paras) if selected_paras else text[:1200]
    if len(excerpt) > 1400:
        excerpt = excerpt[:1397].rsplit(" ", 1)[0] + "..."
    base_post = strip_html_and_links(f"🎬 {title}\n\n{excerpt}")
    return build_hashtags_line(base_post, cat_name, wp_tags, title)

def publish_to_facebook(caption, image_url):
    if image_url:
        try:
            img_resp = requests.get(image_url, headers=HEADERS, timeout=20)
            if img_resp.ok:
                img = Image.open(BytesIO(img_resp.content)).convert("RGB")
                buf = BytesIO()
                img.save(buf, format="JPEG", quality=92)
                buf.seek(0)

                fb_url = f"{GRAPH_BASE}/{FB_PAGE_ID}/photos"
                res = requests.post(
                    fb_url,
                    data={"caption": caption, "access_token": META_ACCESS_TOKEN},
                    files={"source": ("cover.jpg", buf, "image/jpeg")},
                    timeout=30
                )
                if not res.ok:
                    raise RuntimeError(f"Ошибка публикации в Facebook ({res.status_code}): {res.text}")
                print("Успешно опубликовано в Facebook Page (как конвертированный JPG).", flush=True)
                return
        except Exception as e:
            print(f"Не удалось загрузить фото напрямую ({e}), публикуем текстовый пост...", flush=True)

    fb_url = f"{GRAPH_BASE}/{FB_PAGE_ID}/feed"
    payload = {
        "message": caption,
        "access_token": META_ACCESS_TOKEN
    }
    res = requests.post(fb_url, data=payload, timeout=30)
    if not res.ok:
        raise RuntimeError(f"Ошибка публикации в Facebook ({res.status_code}): {res.text}")
    print("Успешно опубликовано в Facebook Page.", flush=True)

def publish_to_instagram(caption, image_url):
    if not image_url:
        print("У статьи нет картинки — публикация в Instagram пропущена.", flush=True)
        return

    if len(caption) > 2150:
        caption = caption[:2147] + "..."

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

    # В Facebook отправляем оригинальную обложку 16:9
    publish_to_facebook(post_text, image_url)

    # Для Instagram собираем минималистичную журнальную карточку 4:5 (1080x1350)
    ig_image_url = build_instagram_card_and_upload(image_url, selected_cat)
    publish_to_instagram(post_text, ig_image_url)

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
