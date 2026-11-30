import os
import sys
import json
import re
from pathlib import Path
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import requests

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MOVIES_FILE = DATA_DIR / "movies.json"
MESSAGES_FILE = DATA_DIR / "channel_messages.json"

STREAMER_BASE_URL = "https://bollyhub-streamer.onrender.com"
CHAT_ID = "-1004487173033"
CHANNEL_LINK = "https://t.me/+mu3upENk3GFmZTFl"
CLEAN_CHAT = "4487173033"

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

def clean_movie_title(raw_text):
    if not raw_text:
        return "Movie"
    t = raw_text.replace("👑 **BOLLYHUB™ OFFICIAL RELEASE** 👑", "")
    t = re.sub(r'[*_`]', '', t)
    t = re.sub(r'\[18\+\]', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\b(?:DUAL|MULTI)\s+AUDIO\b.*', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\{.*?\}', '', t)
    t = re.sub(r'\b(?:HINDI|ENGLISH|TAMIL|TELUGU)\s+MOVIE\b', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\b(?:IMAX|HDTC|HDRip|WEB-DL|BluRay|720p|1080p|480p)\b', '', t, flags=re.IGNORECASE)
    # Remove duplicate year occurrences like (2020) (2020)
    t = re.sub(r'(\(\d{4}\))\s*\1+', r'\1', t)
    t = re.sub(r'\s+', ' ', t).strip(' -:•')
    # If title ends with year in parens, clean it for display
    t = re.sub(r'\s*\(\d{4}\)$', '', t).strip()
    return t

def slugify(text):
    text = text.lower()
    text = re.sub(r'[^a-z0-9]+', '-', text)
    return text.strip('-')

def normalize_title(t):
    t = re.sub(r'[^a-zA-Z0-9]+', ' ', t.lower())
    words = [w for w in t.split() if w not in ['hindi', 'movie', 'dual', 'audio', 'season', 'episode', 'ep']]
    return " ".join(words)

def fetch_cinemeta_poster(title, year):
    clean_name = re.sub(r'[\{\[\(].*?[\}\]\)]', '', title).strip()
    query = f'{clean_name} {year}'.strip() if year else clean_name
    encoded = urllib.parse.quote(query)
    try:
        url = f'https://v3-cinemeta.strem.io/catalog/movie/top/search={encoded}.json'
        r = requests.get(url, headers=BROWSER_HEADERS, timeout=3)
        metas = r.json().get('metas', []) if r.status_code == 200 else []
        if not metas:
            url_s = f'https://v3-cinemeta.strem.io/catalog/series/top/search={encoded}.json'
            r_s = requests.get(url_s, headers=BROWSER_HEADERS, timeout=3)
            metas = r_s.json().get('metas', []) if r_s.status_code == 200 else []
        if metas:
            m = metas[0]
            poster = m.get('poster') or ''
            bg = m.get('background') or poster
            if poster and '/small/' in poster:
                poster = poster.replace('/small/', '/medium/')
            if bg and '/small/' in bg:
                bg = bg.replace('/small/', '/medium/')
            imdb_id = m.get('imdb_id') or m.get('id') or ''
            return poster, bg, imdb_id
    except Exception:
        pass
    return None, None, None

def parse_channel_caption(caption, msg_id):
    lines = [l.strip() for l in caption.splitlines() if l.strip()]
    raw_title = ""
    for line in lines:
        if "🎬" in line and "Director" not in line:
            raw_title = line.replace("🎬", "").strip()
            break
    if not raw_title and len(lines) > 1:
        raw_title = lines[1]

    # Year
    year_match = re.search(r'\b(19\d\d|20\d\d)\b', caption)
    year = year_match.group(1) if year_match else "2024"

    title = clean_movie_title(raw_title)

    # Rating
    rating_match = re.search(r'★\s*\*?([0-9.]+)\s*/\s*10', caption)
    rating = rating_match.group(1) if rating_match else "7.0"

    # Category & Genres
    cat_match = re.search(r'🎭\s*\*{0,2}Category:\*{0,2}\s*_{0,2}(.*?)_{0,2}$', caption, re.MULTILINE)
    category = "BOLLYWOOD"
    genres = "Drama, Action"
    if cat_match:
        cat_line = cat_match.group(1).replace("_", "").strip()
        parts = cat_line.split("•")
        if len(parts) >= 1:
            category_raw = parts[0].strip().upper()
            if "HOLLYWOOD" in category_raw:
                category = "HOLLYWOOD"
            elif "SOUTH" in category_raw:
                category = "SOUTH HINDI DUBBED"
            elif "SERIES" in category_raw or "WEB" in category_raw:
                category = "WEB SERIES"
            else:
                category = "BOLLYWOOD"
        if len(parts) >= 2:
            genres = parts[1].strip()

    # Starring
    cast = []
    cast_match = re.search(r'👥\s*\*{0,2}Starring:\*{0,2}\s*_{0,2}(.*?)_{0,2}$', caption, re.MULTILINE)
    if cast_match:
        cast_line = cast_match.group(1).replace("_", "").strip()
        cast = [c.strip() for c in cast_line.split(",") if c.strip()]

    # Director
    director = "N/A"
    dir_match = re.search(r'🎬\s*\*{0,2}Director:\*{0,2}\s*_{0,2}(.*?)_{0,2}$', caption, re.MULTILINE)
    if dir_match:
        director = dir_match.group(1).replace("_", "").strip()

    # Storyline
    story_match = re.search(r'📖\s*\*{0,2}Storyline:\*{0,2}\s*\n_{0,2}["\']?(.*?)["\']?_{0,2}\s*(?:\n|━━━━━━━━|$)', caption, re.DOTALL)
    summary = story_match.group(1).strip() if story_match else f"Watch {title} in Full HD online with zero buffering on BollyHub."

    slug = slugify(f"{title}-{year}")
    # Handle Series / episodes
    ep_match = re.search(r'EPISODE\s*(\d+)', caption, re.IGNORECASE)
    is_series = bool(ep_match)
    ep_num = int(ep_match.group(1)) if ep_match else None
    series_title = title
    series_slug = slug
    if is_series:
        series_title = re.sub(r'\s*-\s*EPISODE\s*\d+.*', '', title, flags=re.IGNORECASE).strip()
        series_title = re.sub(r'\s*EPISODE\s*\d+.*', '', series_title, flags=re.IGNORECASE).strip()
        series_slug = slugify(series_title)
        if "season" in series_slug:
            pass
        else:
            season_m = re.search(r'SEASON\s*(\d+)', caption, re.IGNORECASE)
            if season_m:
                series_slug = f"{series_slug}-season-{season_m.group(1)}"
        slug = f"{series_slug}-ep{ep_num:02d}"

    return {
        "title": title,
        "series_title": series_title,
        "is_series": is_series,
        "ep_num": ep_num,
        "series_slug": series_slug,
        "year": year,
        "rating": rating,
        "category": category,
        "genres": genres,
        "cast": cast,
        "director": director,
        "summary": summary,
        "slug": slug,
        "msg_id": msg_id
    }

def main():
    with open(MESSAGES_FILE, "r", encoding="utf-8") as f:
        channel_msgs = json.load(f)

    with open(MOVIES_FILE, "r", encoding="utf-8") as f:
        catalog = json.load(f)

    print(f"Loaded {len(channel_msgs)} channel messages and {len(catalog)} existing movies.")

    by_slug = {m.get("slug"): m for m in catalog if m.get("slug")}
    by_msg_id = {}
    for m in catalog:
        if m.get("telegram", {}).get("message_id"):
            by_msg_id[m["telegram"]["message_id"]] = m
        if m.get("episodes"):
            for ep in m["episodes"]:
                if ep.get("message_id"):
                    by_msg_id[ep["message_id"]] = m
    by_norm = {normalize_title(m.get("title", "")): m for m in catalog if m.get("title")}

    # Prepare parsed data for all messages
    parsed_items = []
    for item in channel_msgs:
        parsed = parse_channel_caption(item.get("full_caption", ""), item["message_id"])
        parsed_items.append(parsed)

    # Concurrently fetch Cinemeta posters
    print("Fetching Cinemeta posters concurrently...")
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = {executor.submit(fetch_cinemeta_poster, p["title"], p["year"]): p for p in parsed_items}
        for f in futures:
            p = futures[f]
            try:
                poster, bg, imdb_id = f.result()
                p["meta_poster"] = poster
                p["meta_bg"] = bg
                p["meta_imdb_id"] = imdb_id
            except Exception:
                p["meta_poster"] = None
                p["meta_bg"] = None
                p["meta_imdb_id"] = None

    updated = 0
    added = 0

    # Process items in chronological order
    for p in parsed_items:
        msg_id = p["msg_id"]
        tg_post_link = f"https://t.me/c/{CLEAN_CHAT}/{msg_id}"
        tg_stream_url = f"{STREAMER_BASE_URL}/stream/{msg_id}.mp4"
        norm = normalize_title(p["title"])

        matched = by_msg_id.get(msg_id) or by_slug.get(p["slug"]) or by_norm.get(norm)
        if not matched and p.get("is_series"):
            matched = by_slug.get(p.get("series_slug")) or by_norm.get(normalize_title(p.get("series_title", "")))

        if matched:
            if p.get("is_series"):
                matched["is_series"] = True
                if "episodes" not in matched or not isinstance(matched["episodes"], list):
                    matched["episodes"] = []
                ep_num = p.get("ep_num") or len(matched["episodes"]) + 1
                ep_entry = next((e for e in matched["episodes"] if e.get("episode_num") == ep_num or e.get("message_id") == msg_id), None)
                if ep_entry:
                    ep_entry["stream_url"] = tg_stream_url
                    ep_entry["post_link"] = tg_post_link
                    ep_entry["message_id"] = msg_id
                else:
                    matched["episodes"].append({
                        "episode_num": ep_num,
                        "title": f"Episode {ep_num:02d}",
                        "message_id": msg_id,
                        "stream_url": tg_stream_url,
                        "post_link": tg_post_link
                    })
                matched["episodes"].sort(key=lambda x: x.get("episode_num", 0))

            if not p.get("is_series") or p.get("ep_num") == 1 or not matched.get("stream_url"):
                matched["telegram"] = {
                    "chat_id": CHAT_ID,
                    "message_id": msg_id,
                    "post_link": tg_post_link,
                    "channel_link": CHANNEL_LINK,
                    "stream_url": tg_stream_url
                }
                matched["direct_url"] = tg_stream_url
                matched["stream_url"] = tg_stream_url
                matched["canplay"] = 1

            if not matched.get("poster_url") or "unsplash" in matched.get("poster_url", ""):
                if p["meta_poster"]:
                    matched["poster_url"] = p["meta_poster"]
            updated += 1
            print(f"  [UPDATE] {matched.get('title')} -> Msg ID {msg_id}")
        else:
            poster = p["meta_poster"] or "https://images.unsplash.com/photo-1489599849927-2ee91cede3ba?w=500&auto=format&fit=crop&q=60"
            bg = p["meta_bg"] or poster
            imdb_id = p["meta_imdb_id"] or f"tt{msg_id}0099"

            display_title = f"{p['title']} ({p['year']}) Hindi Movie" if "hindi" not in p['title'].lower() else f"{p['title']} ({p['year']})"

            new_movie = {
                "id": p["slug"],
                "title": display_title,
                "slug": p["slug"],
                "categories": [p["category"], "HD MOVIES"],
                "release_year": p["year"],
                "poster_url": poster,
                "backdrop_url": bg,
                "imdb": {
                    "id": imdb_id,
                    "rating": p["rating"],
                    "title": p["title"],
                    "director": p["director"],
                    "cast": p["cast"],
                    "genres": p["genres"],
                    "summary": p["summary"]
                },
                "telegram": {
                    "chat_id": CHAT_ID,
                    "message_id": msg_id,
                    "post_link": tg_post_link,
                    "channel_link": CHANNEL_LINK,
                    "stream_url": tg_stream_url
                },
                "canplay": 1,
                "direct_url": tg_stream_url,
                "stream_url": tg_stream_url,
                "fastdl_url": "",
                "qualities": [
                    {
                        "quality_name": f"{p['title']} 720p HD",
                        "file_id": p["slug"],
                        "filecode": p["slug"],
                        "direct_url": tg_stream_url,
                        "stream_url": tg_stream_url,
                        "embed_url": "",
                        "mirrors": [
                            {
                                "provider": "BollyHub Direct HD Stream (Telegram MTProto)",
                                "url": tg_stream_url
                            },
                            {
                                "provider": "Telegram Cloud HD Post",
                                "url": tg_post_link
                            }
                        ]
                    }
                ]
            }
            catalog.insert(0, new_movie)
            by_slug[p["slug"]] = new_movie
            by_msg_id[msg_id] = new_movie
            by_norm[norm] = new_movie
            added += 1
            print(f"  [ADD] {display_title} -> Msg ID {msg_id}")

    # Save to catalog
    with open(MOVIES_FILE, "w", encoding="utf-8") as f:
        json.dump(catalog, f, indent=2, ensure_ascii=False)

    print("\n=======================================================")
    print(f"SUCCESS! Updated: {updated}, Added: {added}, Total Catalog: {len(catalog)}")
    print("=======================================================")

if __name__ == "__main__":
    main()
