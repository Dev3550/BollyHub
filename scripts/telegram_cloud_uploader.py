#!/usr/bin/env python3
"""
BollyHub Telegram Cloud Movie Uploader (MTProto 2GB Streaming)
Uploads full HD movies directly to Telegram channels with native video streaming support,
dynamic IMDb movie posters, ratings, cast, summaries, and zero user data/PC usage via GitHub Actions.
Connected to BollyFlix 7,500+ Categorized Movies Database with Auto-Retry and 10-Minute Auto-Pilot.
STRICT FILTER: Excludes any movie already on the website, strictly picks Latest 2024-2026 Blockbusters,
and strictly filters Hollywood for Dual Audio (Hindi + English) only!
"""

import os
import sys
import json
import time
import re
import gc
import hashlib
import random
import argparse
import asyncio
from pathlib import Path
import requests
import urllib.parse
import secrets
import subprocess
import shutil
from datetime import datetime, timezone, timedelta

# Try importing Telethon
try:
    from telethon import TelegramClient, events
    from telethon.errors import FloodWaitError
    from telethon.sessions import StringSession
    from telethon.tl.types import DocumentAttributeVideo, InputFileBig
    from telethon.tl.functions.upload import SaveBigFilePartRequest
except ImportError:
    print("Telethon not installed. Run: pip install telethon cryptg")

# Load .env file if present
env_file = Path(__file__).resolve().parent.parent / ".env"
if env_file.exists():
    with open(env_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k not in os.environ:
                    os.environ[k] = v

# Configuration from Environment Variables
API_ID = os.environ.get("TELEGRAM_API_ID") or "37457570"
API_HASH = os.environ.get("TELEGRAM_API_HASH") or "fcd9e2be074ba2e591fbf663f4cec898"
BOT_TOKEN = os.environ.get("BOLLYHUB_TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "9096712179:AAF2t72UJJQUnW5P12MxDphEHFfWFJd1SV4"
CHAT_ID = os.environ.get("BOLLYHUB_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "-1004487173033"
CHANNEL_LINK = os.environ.get("BOLLYHUB_TELEGRAM_CHANNEL") or "https://t.me/+mu3upENk3GFmZTFl"
STORAGE_CHAT_ID = os.environ.get("BOLLYHUB_STORAGE_CHAT_ID") or "-1005967420430"
STORAGE_CHANNEL_LINK = os.environ.get("BOLLYHUB_STORAGE_CHANNEL") or "https://t.me/+SQa3oZMjtbBmY2Vl"
TRAILER_CHAT_ID = os.environ.get("BOLLYHUB_TRAILER_CHAT_ID") or "-1005650458513"
TRAILER_CHANNEL_LINK = os.environ.get("BOLLYHUB_TRAILER_CHANNEL") or "https://t.me/c/5650458513"

BOT_TOKEN_ID = str(BOT_TOKEN).split(":")[0] if ":" in str(BOT_TOKEN) else "default"

def free_unused_ram():
    """Runs Python GC and returns unused glibc heap arenas to Linux kernel (prevents 512MB Render OOM)."""
    gc.collect()
    try:
        if os.name == "posix":
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass

def drop_fd_page_cache(fd, offset=0, length=0):
    """Tells Linux kernel to evict clean file pages from container cgroup page cache."""
    if os.name != "posix" or not hasattr(os, "posix_fadvise"):
        return
    try:
        os.posix_fadvise(fd, int(offset), int(length), os.POSIX_FADV_DONTNEED)
    except Exception:
        pass

def drop_path_page_cache(path_obj):
    try:
        p = Path(path_obj)
        if not p.exists():
            return
        with open(p, "rb") as _cf:
            drop_fd_page_cache(_cf.fileno(), 0, 0)
    except Exception:
        pass

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MOVIES_FILE = DATA_DIR / "movies.json"
LINKS_FILE = DATA_DIR / "bollyflix_categorized_download_links.json"
POSTED_FILE = DATA_DIR / "telegram_cloud_uploaded.json"
TG_POSTED_LOG_FILE = DATA_DIR / "telegram-posted.json"
SKIPPED_FILE = DATA_DIR / "telegram_cloud_skipped.json"
LARGE_DEFERRED_FILE = DATA_DIR / "telegram_large_deferred.json"
DAILY_STATS_FILE = DATA_DIR / "daily_upload_stats.json"
LAST_DOWNLOAD_DEFERRED = False
DEFAULT_THUMB = DATA_DIR / "default_thumb.jpg"

_TG_STATE_CACHE = None

def normalize_movie_key(title: str, year: str = "") -> str:
    """Canonical dedup key stripping edition/audio/quality clutter so duplicate slugs never repeat."""
    t = re.sub(r"\(\d{4}\)", " ", str(title or "").lower())
    t = re.sub(r"[-_]+", " ", t)
    t = re.sub(
        r"\b(19\d{2}|20\d{2}|download|dual\s*audio|multi\s*audio|hindi\s*dubbed|hindi\s*hq\s*dub|hq\s*dub|hindi|english|tamil|telugu|malayalam|kannada|punjabi|marathi|bengali|dubbed|full\s*movie|movie|extended\s*version|directors?\s*cut|theatrical\s*cut|uncut|unrated|remastered|imax|480p|540p|720p|1080p|2160p|4k|hd|web\s*dl|webrip|hdrip|bluray|esub|esubs)\b",
        " ",
        t,
    )
    t = re.sub(r"[^a-z0-9]+", "", t)
    y = str(year or "").strip()
    if y and not re.match(r"^(19|20)\d{2}$", y):
        y = ""
    return f"{t}:{y}" if (t and y) else t

def _hash10(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()[:10]

def load_telegram_state(force_refresh: bool = False) -> dict:
    """Reads persistent pinned state (BH_STATE_V1) from STORAGE_CHAT_ID via Bot API so repeats/quota never reset even if Git push fails."""
    global _TG_STATE_CACHE
    if _TG_STATE_CACHE is not None and not force_refresh:
        return _TG_STATE_CACHE
    state = {"msg_id": None, "date": "", "main_count": 0, "hashes": []}
    if not BOT_TOKEN or not STORAGE_CHAT_ID:
        _TG_STATE_CACHE = state
        return state
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getChat",
            params={"chat_id": str(STORAGE_CHAT_ID)},
            timeout=6,
        )
        data = r.json() if r.status_code == 200 else {}
        pm = (data.get("result") or {}).get("pinned_message") or {}
        txt = str(pm.get("text") or "").strip()
        if txt.startswith("BH_STATE_V1|"):
            parts = txt.split("|")
            state["msg_id"] = pm.get("message_id")
            for p in parts[1:]:
                if p.startswith("DATE="):
                    state["date"] = p[5:].strip()
                elif p.startswith("MAIN="):
                    try:
                        state["main_count"] = int(p[5:].strip())
                    except Exception:
                        pass
                elif p:
                    state["hashes"] = [h.strip() for h in p.split(",") if h.strip()]
    except Exception:
        pass
    _TG_STATE_CACHE = state
    return state

def save_telegram_state(slug: str, title: str, year: str, today_str: str, main_count: int):
    """Updates pinned BH_STATE_V1 message in STORAGE_CHAT_ID with latest uploaded hashes & today's IST count."""
    global _TG_STATE_CACHE
    if not BOT_TOKEN or not STORAGE_CHAT_ID:
        return
    try:
        state = load_telegram_state(force_refresh=True)
        hashes = list(state.get("hashes") or [])
        nkey = normalize_movie_key(title, year)
        for cand in (slug, nkey):
            if cand:
                h = _hash10(cand)
                if h not in hashes:
                    hashes.append(h)
        hashes = hashes[-300:]
        eff_main = main_count
        if state.get("date") == today_str:
            eff_main = max(main_count, int(state.get("main_count") or 0))
        text = f"BH_STATE_V1|DATE={today_str}|MAIN={eff_main}|{','.join(hashes)}"
        if state.get("msg_id"):
            er = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText",
                json={"chat_id": str(STORAGE_CHAT_ID), "message_id": int(state["msg_id"]), "text": text},
                timeout=8,
            )
            if er.status_code == 200 and er.json().get("ok"):
                _TG_STATE_CACHE = {"msg_id": state["msg_id"], "date": today_str, "main_count": eff_main, "hashes": hashes}
                return
        sr = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": str(STORAGE_CHAT_ID), "text": text, "disable_notification": True},
            timeout=8,
        )
        sdata = sr.json() if sr.status_code == 200 else {}
        new_mid = (sdata.get("result") or {}).get("message_id")
        if new_mid:
            requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/pinChatMessage",
                json={"chat_id": str(STORAGE_CHAT_ID), "message_id": int(new_mid), "disable_notification": True},
                timeout=8,
            )
            _TG_STATE_CACHE = {"msg_id": new_mid, "date": today_str, "main_count": eff_main, "hashes": hashes}
    except Exception:
        pass

def get_today_ist():
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")

def load_daily_stats():
    today = get_today_ist()
    data = {"date": today, "count": 0, "auto_count": 0, "manual_count": 0, "main_count": 0, "storage_count": 0}
    if DAILY_STATS_FILE.exists():
        try:
            with open(DAILY_STATS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if loaded.get("date") == today:
                data = loaded
                if "auto_count" not in data:
                    data["auto_count"] = int(data.get("count", 0))
                if "manual_count" not in data:
                    data["manual_count"] = 0
                if "main_count" not in data:
                    data["main_count"] = int(data["auto_count"])
                if "storage_count" not in data:
                    data["storage_count"] = 0
        except Exception:
            pass
    tg_state = load_telegram_state()
    if tg_state.get("date") == today and int(tg_state.get("main_count") or 0) > int(data.get("main_count") or 0):
        data["main_count"] = int(tg_state["main_count"])
        data["auto_count"] = int(data["main_count"]) + int(data.get("storage_count") or 0)
        data["count"] = int(data["auto_count"]) + int(data.get("manual_count") or 0)
    return data

def increment_daily_stats(is_scheduled: bool = False, channel_role: str = "main"):
    stats = load_daily_stats()
    if is_scheduled:
        if channel_role == "storage":
            stats["storage_count"] = int(stats.get("storage_count", 0)) + 1
        else:
            stats["main_count"] = int(stats.get("main_count", 0)) + 1
        stats["auto_count"] = int(stats.get("main_count", 0)) + int(stats.get("storage_count", 0))
    else:
        stats["manual_count"] = int(stats.get("manual_count", 0)) + 1
    stats["count"] = int(stats.get("auto_count", 0)) + int(stats.get("manual_count", 0))
    DAILY_STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(DAILY_STATS_FILE, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2)
    return stats["auto_count"], stats["count"]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive"
}

def load_posted():
    merged = set()
    for pfile in (POSTED_FILE, TG_POSTED_LOG_FILE):
        if pfile.exists():
            try:
                with open(pfile, "r", encoding="utf-8") as f:
                    items = json.load(f)
                if isinstance(items, list):
                    merged.update(str(x).strip() for x in items if x)
            except Exception:
                pass
    return merged

def save_posted(slug):
    posted = set()
    if POSTED_FILE.exists():
        try:
            with open(POSTED_FILE, "r", encoding="utf-8") as f:
                posted = set(json.load(f))
        except Exception:
            pass
    posted.add(slug)
    POSTED_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(POSTED_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(posted)), f, indent=2)

def load_skipped():
    if SKIPPED_FILE.exists():
        try:
            with open(SKIPPED_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()

def save_skipped(slug):
    skipped = load_skipped()
    skipped.add(slug)
    SKIPPED_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SKIPPED_FILE, "w", encoding="utf-8") as f:
        json.dump(list(skipped), f, indent=2)

def get_container_mem_limit_mb():
    """Returns container cgroup memory limit in MB when running inside a low-RAM container (e.g. Render 512MB)."""
    try:
        for lim_p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
            if os.path.exists(lim_p):
                raw_lim = Path(lim_p).read_text().strip()
                if raw_lim.isdigit():
                    val_mb = int(raw_lim) / (1024 * 1024)
                    if val_mb < 65536:
                        return val_mb
    except Exception:
        pass
    return 0

def load_large_deferred():
    if LARGE_DEFERRED_FILE.exists():
        try:
            with open(LARGE_DEFERRED_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()

def save_large_deferred(slug):
    deferred = load_large_deferred()
    deferred.add(slug)
    LARGE_DEFERRED_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LARGE_DEFERRED_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(list(deferred)), f, indent=2)

def sync_movie_to_website_catalog(movie, msg_id, target_chat, direct_url=None, audio_streams=None, channel_link_override=None, stream_prefix=""):
    """
    Automatically syncs newly posted Telegram movie/series to BollyHub website catalog (data/movies.json).
    Ensures that as soon as a movie is uploaded to Telegram, it instantly appears on the website homepage
    and watch pages with its HD poster, IMDb rating, cast, and direct Telegram & FastDL download buttons!
    """
    if not MOVIES_FILE.exists():
        website_movies = []
    else:
        try:
            with open(MOVIES_FILE, "r", encoding="utf-8") as f:
                website_movies = json.load(f)
        except Exception:
            website_movies = []

    slug = movie.get("slug")
    if not slug:
        return

    active_channel_link = channel_link_override or CHANNEL_LINK

    # Build direct Telegram post URL
    clean_chat = str(target_chat).replace("-100", "")
    tg_post_link = f"https://t.me/c/{clean_chat}/{msg_id}"
    if active_channel_link and not active_channel_link.endswith("+") and "+" not in active_channel_link:
        channel_user = active_channel_link.rstrip("/").split("/")[-1]
        tg_post_link = f"https://t.me/{channel_user}/{msg_id}"

    title = movie.get("title", "Movie")
    year = str(movie.get("year") or movie.get("year_num") or "2024")
    category = movie.get("category", "Bollywood")
    poster = movie.get("poster_url")
    imdb_data = movie.get("imdb", {})
    rating = imdb_data.get("rating") or "7.5"
    director = imdb_data.get("director") or "N/A"
    cast = imdb_data.get("cast") or []
    genres = imdb_data.get("genres") or f"{category}, Action, Drama"
    summary = imdb_data.get("summary") or f"Watch {title} in Full HD online with zero buffering on BollyHub."
    bg_url = imdb_data.get("background_url") or poster

    fastdl = movie.get("fastdlUrl") or movie.get("fastdlPagesUrl")

    tg_stream_url = f"https://bollyhub-streamer.onrender.com/stream/{stream_prefix}{msg_id}.mp4"

    # Format movie entry for website
    movie_entry = {
        "id": slug,
        "title": title,
        "slug": slug,
        "categories": [category.upper(), "HD MOVIES"],
        "release_year": year,
        "poster_url": poster,
        "backdrop_url": bg_url,
        "imdb": {
            "id": imdb_data.get("id") or imdb_data.get("imdb_id") or f"tt{int(time.time())}",
            "rating": str(rating),
            "title": title,
            "director": director,
            "cast": cast,
            "genres": genres,
            "summary": summary
        },
        "telegram": {
            "chat_id": str(target_chat),
            "message_id": msg_id,
            "post_link": tg_post_link,
            "stream_url": tg_stream_url,
            "channel_link": active_channel_link,
            "audio_streams": audio_streams or {}
        },
        "canplay": 1,
        "direct_url": tg_stream_url,
        "stream_url": tg_stream_url,
        "audio_streams": audio_streams or {},
        "has_dual_audio": bool(audio_streams or "dual" in title.lower() or "dual" in category.lower() or "hollywood" in category.lower()),
        "has_subtitles": bool(audio_streams or "dual" in title.lower() or "dual" in category.lower() or "hollywood" in category.lower()),
        "fastdl_url": fastdl,
        "qualities": [
            {
                "quality_name": movie.get("qualityName") or "720p HD",
                "file_id": slug,
                "filecode": slug,
                "direct_url": tg_stream_url,
                "stream_url": tg_stream_url,
                "embed_url": "",
                "mirrors": [
                    {
                        "provider": "BollyHub Telegram Cloud Stream (Permanent No-Expiry)",
                        "url": tg_stream_url
                    },
                    {
                        "provider": "Telegram Cloud HD Stream (Optional App Link)",
                        "url": tg_post_link
                    }
                ]
            }
        ]
    }

    if fastdl:
        movie_entry["qualities"][0]["mirrors"].append({
            "provider": "BollyHub FastDL Direct Download",
            "url": fastdl
        })

    # Intelligent Web Series Grouping: Keep series grouped under 1 single card on homepage
    if movie.get("is_series"):
        series_slug = movie.get("series_slug") or re.sub(r'-ep\d+$', '', slug)
        series_title = movie.get("series_title") or re.sub(r'\s*-\s*Episode\s*\d+.*', '', title, flags=re.IGNORECASE).strip()
        ep_num = movie.get("episode_num") or 1
        ep_label = movie.get("episode_label") or f"Episode {ep_num:02d}"

        existing_series = next((m for m in website_movies if m.get("slug") == series_slug or m.get("id") == series_slug), None)
        if existing_series:
            existing_series["is_series"] = True
            if "episodes" not in existing_series or not isinstance(existing_series["episodes"], list):
                existing_series["episodes"] = []
            ep_idx = next((i for i, ep in enumerate(existing_series["episodes"]) if ep.get("episode_num") == ep_num or ep.get("message_id") == msg_id), None)
            ep_obj = {
                "episode_num": ep_num,
                "title": ep_label,
                "message_id": msg_id,
                "stream_url": tg_stream_url,
                "post_link": tg_post_link,
                "audio_streams": audio_streams or {}
            }
            if ep_idx is not None:
                existing_series["episodes"][ep_idx] = ep_obj
            else:
                existing_series["episodes"].append(ep_obj)
            existing_series["episodes"].sort(key=lambda x: x.get("episode_num", 0))
            if ep_num == 1 or not existing_series.get("stream_url"):
                existing_series["stream_url"] = tg_stream_url
                existing_series["direct_url"] = tg_stream_url
                existing_series["audio_streams"] = audio_streams or {}
                if audio_streams:
                    existing_series["has_dual_audio"] = True
                    existing_series["has_subtitles"] = True
                existing_series["telegram"] = {
                    "chat_id": str(target_chat),
                    "message_id": msg_id,
                    "post_link": tg_post_link,
                    "stream_url": tg_stream_url,
                    "channel_link": CHANNEL_LINK,
                    "audio_streams": audio_streams or {}
                }
            print(f"  🌐 Updated episode {ep_label} in existing series: {series_title}")
        else:
            movie_entry["id"] = series_slug
            movie_entry["slug"] = series_slug
            movie_entry["title"] = series_title
            movie_entry["is_series"] = True
            movie_entry["audio_streams"] = audio_streams or {}
            if audio_streams:
                movie_entry["has_dual_audio"] = True
                movie_entry["has_subtitles"] = True
            movie_entry["episodes"] = [{
                "episode_num": ep_num,
                "title": ep_label,
                "message_id": msg_id,
                "stream_url": tg_stream_url,
                "post_link": tg_post_link,
                "audio_streams": audio_streams or {}
            }]
            website_movies.insert(0, movie_entry)
            print(f"  🌐 Synced new series to website catalog: {series_title} ({ep_label})")
    else:
        # Standalone Movie: If already in catalog, update it; otherwise prepend to the beginning (top of homepage)
        existing_idx = next((i for i, m in enumerate(website_movies) if m.get("slug") == slug or m.get("id") == slug), None)
        if existing_idx is not None:
            website_movies[existing_idx] = movie_entry
            print(f"  🌐 Updated existing website catalog entry: {title}")
        else:
            website_movies.insert(0, movie_entry)
            print(f"  🌐 Synced new movie to website catalog (data/movies.json): {title}")

    try:
        with open(MOVIES_FILE, "w", encoding="utf-8") as f:
            json.dump(website_movies, f, indent=2, ensure_ascii=False)
        public_movies_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(MOVIES_FILE))), "public", "data", "movies.json")
        os.makedirs(os.path.dirname(public_movies_file), exist_ok=True)
        with open(public_movies_file, "w", encoding="utf-8") as pf:
            json.dump(website_movies, pf, indent=2, ensure_ascii=False)
        print(f"  ✅ Website catalog successfully updated! Total movies on website: {len(website_movies)}")
    except Exception as e:
        print(f"  ⚠️ Failed to save website catalog: {e}")

def parse_year_num(raw_title, year_val=""):
    y_str = str(year_val or "").strip()
    if y_str.isdigit() and len(y_str) == 4:
        return int(y_str)
    m = re.search(r'\b(20\d\d|19\d\d)\b', raw_title or "")
    if m:
        return int(m.group(1))
    return 1900

def get_imdb_meta(clean_title, year=""):
    """
    Dynamically fetches real IMDb poster, rating, cast, director,
    and storyline from Cinemeta Stremio Catalog without requiring any API key.
    """
    try:
        clean_name = re.sub(r'[\{\[\(].*?[\}\]\)]', '', clean_title)
        clean_name = re.split(r'\s+(?:Dual|Hindi|Audio|Movie|WEB-DL|HDRip|BluRay|HDTC|ESub)', clean_name, flags=re.IGNORECASE)[0].strip()
        query = f'{clean_name} {year}'.strip() if year else clean_name
        encoded = requests.compat.quote(query)
        search_url = f'https://v3-cinemeta.strem.io/catalog/movie/top/search={encoded}.json'
        r = requests.get(search_url, headers=BROWSER_HEADERS, timeout=6)
        metas = r.json().get('metas', []) if r.status_code == 200 else []
        if not metas:
            # Fallback search without year
            fallback_url = f'https://v3-cinemeta.strem.io/catalog/movie/top/search={requests.compat.quote(clean_name)}.json'
            fr = requests.get(fallback_url, headers=BROWSER_HEADERS, timeout=6)
            if fr.status_code == 200:
                metas = fr.json().get('metas', [])

        if metas:
            imdb_id = metas[0].get('imdb_id') or metas[0].get('id')
            search_poster = metas[0].get('poster')
            search_bg = metas[0].get('background')
            if imdb_id and imdb_id.startswith('tt'):
                detail_url = f'https://v3-cinemeta.strem.io/meta/movie/{imdb_id}.json'
                dr = requests.get(detail_url, headers=BROWSER_HEADERS, timeout=6)
                if dr.status_code == 200:
                    m = dr.json().get('meta', {})
                    poster = m.get('poster') or search_poster
                    if poster and '/small/' in poster:
                        poster = poster.replace('/small/', '/medium/')
                    background = m.get('background') or search_bg
                    if background and '/small/' in background:
                        background = background.replace('/small/', '/medium/')
                    return {
                        'imdb_id': imdb_id,
                        'title': m.get('name') or clean_name,
                        'year': m.get('year') or year,
                        'rating': str(m.get('imdbRating') or '7.5'),
                        'genres': ', '.join(m.get('genres', [])) if m.get('genres') else None,
                        'director': ', '.join(m.get('director', [])) if m.get('director') else None,
                        'cast': m.get('cast', [])[:4] if m.get('cast') else [],
                        'poster_url': poster,
                        'background_url': background,
                        'trailer': m.get('trailer') or (m.get('trailers', [{}])[0].get('source') if m.get('trailers') else None),
                        'summary': m.get('description') or ''
                    }
    except Exception as e:
        print(f"  ⚠️ Cinemeta metadata fetch warning: {e}")
    return None

def fetch_bollyspice_cover(title):
    """
    Directly scrapes the authentic movie cover poster from bollyspice.in
    as a high-fidelity fallback when IMDb or Cinemeta lacks a poster.
    """
    try:
        from bs4 import BeautifulSoup
        clean = re.sub(r'[\{\[\(].*?[\}\]\)]', '', title)
        words = [w for w in re.split(r'[^a-zA-Z0-9]+', clean) if len(w) > 2 and w.lower() not in ['hindi', 'dual', 'audio', 'movie', 'full', 'download', '720p', '480p', '1080p']]
        query = ' '.join(words[:3])
        if not query:
            return None
        s = requests.Session()
        s.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Referer': 'https://bollyspice.in/'
        })
        s.get('https://bollyspice.in/', timeout=5)
        r = s.post('https://bollyspice.in/index.php?do=search', data={'do': 'search', 'subaction': 'search', 'story': query}, timeout=8)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, 'html.parser')
            for a in soup.find_all('a'):
                img = a.find('img')
                if img and img.get('src'):
                    src = img['src']
                    if '/uploads/posts/covers/' in src:
                        src_lower = src.lower()
                        if any(w.lower() in src_lower for w in words):
                            full_url = f'https://bollyspice.in{src}' if src.startswith('/') else src
                            return full_url
    except Exception as e:
        print(f"  ⚠️ BollySpice cover fetch warning: {e}")
    return None

def clean_movie_title(raw_title):
    clean = re.sub(r'^(?:Download|Watch)\s+', '', raw_title or "", flags=re.IGNORECASE)
    clean = re.sub(r'[\{\[\(].*?[\}\]\)]', '', clean)
    clean = re.sub(r'~\s*BollyFlix.*$', '', clean, flags=re.IGNORECASE)
    clean = re.split(r'\s+(?:480p|720p|1080p|2160p|WEB-DL|HDRip|BluRay|HDTC|Pre-DVDRip|Full Movie|Dual Audio|Hindi|Movie)', clean, flags=re.IGNORECASE)[0].strip()
    return clean

def detect_link_quality(a_tag):
    """
    Accurately detects video resolution ('720p', '1080p', '480p') for a download link anchor tag.
    Looks at:
    1. Anchor text, title attribute, and URL
    2. Parent and immediate sibling text
    3. Closest preceding heading / paragraph / span that has a SINGLE quality mention (avoiding multi-quality title lines)
    4. Size indicator in brackets e.g. [250MB] -> 480p, [850MB] -> 720p, [2.5GB] -> 1080p
    """
    if not a_tag:
        return "unknown"

    txt = (a_tag.get_text() + " " + (a_tag.get("title") or "") + " " + (a_tag.get("href") or "")).lower()
    for q in ["720p", "1080p", "480p", "2160p"]:
        if q in txt:
            return q

    parent = a_tag.parent
    if parent:
        p_txt = parent.get_text().strip().lower()
        has_720 = "720p" in p_txt
        has_480 = "480p" in p_txt
        has_1080 = "1080p" in p_txt
        if sum([has_720, has_480, has_1080]) == 1:
            if has_720: return "720p"
            if has_1080: return "1080p"
            if has_480: return "480p"

    # Walk backwards through preceding DOM elements to find closest quality badge / heading
    for el in a_tag.find_all_previous(["h1", "h2", "h3", "h4", "h5", "h6", "p", "b", "strong", "span"]):
        t = el.get_text().strip().lower()
        if not t:
            continue
        has_720 = "720p" in t
        has_480 = "480p" in t
        has_1080 = "1080p" in t
        has_2160 = "2160p" in t
        count = sum([has_720, has_480, has_1080, has_2160])
        if count == 1:
            if has_720: return "720p"
            if has_1080: return "1080p"
            if has_480: return "480p"
            if has_2160: return "2160p"

    # Fallback to size indication in anchor or parent text e.g. [350MB], [800MB], [1.2GB]
    size_txt = txt + " " + (parent.get_text().strip().lower() if parent else "")
    sz_match = re.search(r'\[\s*([0-9.]+)\s*(mb|gb)\s*\]', size_txt)
    if sz_match:
        val = float(sz_match.group(1))
        unit = sz_match.group(2)
        total_mb = val * 1024 if unit == "gb" else val
        if total_mb < 550:
            return "480p"
        elif 550 <= total_mb < 1800:
            return "720p"
        else:
            return "1080p"

    return "unknown"

def extract_from_bollyflix_html(html, page_url):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    raw_title = ""
    h1 = soup.find(["h1", "h2"], class_=lambda c: c and ("entry-title" in c or "title" in c))
    if h1:
        raw_title = h1.get_text().strip()
    if not raw_title:
        t_tag = soup.find("title")
        if t_tag:
            raw_title = t_tag.get_text().strip()
            
    clean_title = clean_movie_title(raw_title)
    year_num = parse_year_num(raw_title)
    
    # Poster
    poster_url = None
    meta_img = soup.find("meta", property="og:image")
    if meta_img and meta_img.get("content"):
        poster_url = meta_img["content"]
    if not poster_url:
        for img in soup.find_all("img"):
            src = img.get("src") or img.get("data-src") or ""
            if src and any(k in src.lower() for k in ["poster", "cover", "uploads"]) and not any(k in src.lower() for k in ["logo", "icon", "banner"]):
                poster_url = src
                break
                
    # Download Qualities
    qualities = []
    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href in seen_urls:
            continue
        if any(k in href.lower() for k in ["fastdlserver", "fast-dl", "fxlinks", "gdflix", "instadl", "linksmod", "nexdrive", "drive"]):
            q = detect_link_quality(a)
            seen_urls.add(href)
            qualities.append({
                "quality": f"{q} HD" if q in ["720p", "1080p"] else f"{q} SD",
                "raw_q": q,
                "url": href,
                "label": a.get_text().strip()
            })
            
    # STRICT 720p HD SELECTION:
    # 1. We ONLY select 720p HD links as the primary download link.
    # 2. Prefer direct FastDL / GDFlix servers over external link aggregators.
    # 3. Fallbacks can ONLY be alternative 720p mirrors.
    # 4. 480p is STRICTLY EXCLUDED and NEVER chosen or fallen back to!
    q720_list = [q for q in qualities if q.get("raw_q") == "720p"]
    # Order so fastdlserver / gdflix links come first before linksmod
    fast_720 = [q for q in q720_list if any(k in q["url"].lower() for k in ["fastdlserver", "fast-dl", "gdflix", "nexdrive"])]
    other_720 = [q for q in q720_list if q not in fast_720]
    q720_ordered = fast_720 + other_720

    if q720_ordered:
        chosen = q720_ordered[0]
        fallback_urls = [q["url"] for q in q720_ordered[1:]]
    else:
        # Check 1080p if available
        q1080_list = [q for q in qualities if q.get("raw_q") == "1080p"]
        fast_1080 = [q for q in q1080_list if any(k in q["url"].lower() for k in ["fastdlserver", "fast-dl", "gdflix", "nexdrive"])]
        other_1080 = [q for q in q1080_list if q not in fast_1080]
        q1080_ordered = fast_1080 + other_1080
        if q1080_ordered:
            print("  ℹ️ 720p link not found on page, using 1080p FHD as HD alternative.")
            chosen = q1080_ordered[0]
            fallback_urls = [q["url"] for q in q1080_ordered[1:]]
        else:
            print("  ⚠️ No 720p HD link found on page! 480p is strictly rejected.")
            return None

    slug = page_url.rstrip("/").split("/")[-1].replace(".html", "").replace("download-", "")
    cat = "Hollywood" if any(w in raw_title.lower() for w in ["dual", "english", "hollywood"]) else ("South Hindi Dubbed" if any(w in raw_title.lower() for w in ["south", "telugu", "tamil"]) else "Bollywood")

    return {
        "slug": slug,
        "title": clean_title,
        "raw_title": raw_title,
        "year": str(year_num) if year_num > 1900 else "2024",
        "year_num": year_num,
        "category": cat,
        "qualityName": chosen["quality"],
        "fastdlUrl": chosen["url"],
        "fastdlPagesUrl": chosen["url"],
        "fallbackUrls": fallback_urls,
        "poster_url": poster_url,
        "imdb": {}
    }

def expand_series_episodes(base_movie, referer=""):
    """
    Intelligently detects whether a resolved movie item is a Web Series / TV Show.
    If it is a Web Series:
    - If landing page has multiple episodes (FastDL links), expands into individual episode items (Ep 01, Ep 02...).
    - If landing page has a single Batch / Complete Zip pack, returns a single batch item.
    - Otherwise returns [base_movie].
    """
    if not base_movie or not base_movie.get("fastdlUrl"):
        return [base_movie] if base_movie else []

    landing_url = base_movie["fastdlUrl"]
    raw_title = base_movie.get("raw_title", "").lower()
    cat = base_movie.get("category", "").lower()

    # Check if this could be a series / season
    is_series_title = any(k in raw_title for k in ["season", "episode", "ep-", "ep ", "series", "s0", "s1", "s2", "s3", "s4", "s5", "tv shows"]) or "series" in cat

    # Only inspect landing pages (like fxlinks, nexdrive, linksmod, fast-dl aggregators)
    is_landing_page = any(k in landing_url.lower() for k in ["fxlinks", "nexdrive", "linksmod", "fast-dl.one/dl", "fastdl"])
    if not (is_series_title or is_landing_page):
        return [base_movie]

    try:
        from bs4 import BeautifulSoup
        res = requests.get(landing_url, headers={**BROWSER_HEADERS, "Referer": referer or "https://bollyflixnew.in/"}, timeout=12)
        if res.status_code != 200:
            return [base_movie]

        soup = BeautifulSoup(res.text, "html.parser")
        page_title = soup.title.string if soup.title else ""
        if any(k in page_title.lower() for k in ["season", "episode", "ep-", "series"]):
            is_series_title = True

        fastdl_links = []
        zip_links = []
        mirror_links = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            a_txt = a.get_text(" ", strip=True).lower()
            is_zip = any(z in a_txt for z in ["zip", "pack", "batch", "complete"])
            if any(d in href for d in ["fast-dl", "fastdl", "instadl", "g-direct"]):
                if is_zip:
                    if href not in zip_links:
                        zip_links.append(href)
                elif href not in fastdl_links:
                    fastdl_links.append((a.get_text(" ", strip=True), href))
            elif any(d in href for d in ["vgmlinks", "gdflix", "gdrive"]):
                if href not in mirror_links:
                    mirror_links.append(href)

        # Case A: Multiple episode links found (Episode-wise release)
        if len(fastdl_links) > 1:
            season_num = base_movie.get("season_num")
            print(f"  🎬 Web Series detected: Found {len(fastdl_links)} episodes on landing page" + (f" (Season {season_num})" if season_num else "") + "!")
            episodes = []
            for idx, (ep_txt, ep_url) in enumerate(fastdl_links, 1):
                ep_m = re.search(r'(?:episode|ep)[\s_-]*0*(\d+)', ep_txt, re.I)
                ep_num = int(ep_m.group(1)) if ep_m else idx
                m_copy = dict(base_movie)
                m_copy["is_series"] = True
                m_copy["episode_num"] = ep_num
                m_copy["total_episodes"] = len(fastdl_links)
                if season_num:
                    m_copy["episode_label"] = f"S{int(season_num):02d} • Episode {ep_num:02d}"
                    m_copy["title"] = f"{base_movie['title']} - Episode {ep_num:02d}"
                    m_copy["slug"] = f"{base_movie['slug']}-ep{ep_num:02d}"
                else:
                    m_copy["episode_label"] = f"Episode {ep_num:02d}"
                    m_copy["title"] = f"{base_movie['title']} - Episode {ep_num:02d}"
                    m_copy["slug"] = f"{base_movie['slug']}-ep{ep_num:02d}"
                m_copy["fastdlUrl"] = ep_url
                m_copy["fastdlPagesUrl"] = ep_url
                m_copy["fallbackUrls"] = [mirror_links[idx-1]] if idx-1 < len(mirror_links) else []
                episodes.append(m_copy)
            return episodes

        # Case B: Single link on series landing page (Complete Season / Batch Pack)
        elif (len(fastdl_links) == 1 or len(zip_links) == 1) and is_series_title:
            only_url = fastdl_links[0][1] if fastdl_links else zip_links[0]
            print(f"  📦 Complete Web Series Batch / Single Pack detected!")
            m_copy = dict(base_movie)
            m_copy["is_series"] = True
            m_copy["is_batch"] = True
            m_copy["episode_num"] = 1
            m_copy["episode_label"] = "Complete Season Batch"
            m_copy["title"] = f"{base_movie['title']} (Complete Season Batch)"
            m_copy["fastdlUrl"] = only_url
            m_copy["fastdlPagesUrl"] = only_url
            m_copy["fallbackUrls"] = mirror_links[:1]
            return [m_copy]

    except Exception as e:
        print(f"  ⚠️ Landing page series expansion notice: {e}")

    return [base_movie]

def extract_series_seasons_from_bollyflix_html(html, page_url):
    """Detects multi-season BollyFlix pages (e.g. Season 1..5) and returns ordered season base items."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find(["h1", "h2"], class_=lambda c: c and ("entry-title" in c or "title" in c)) or soup.find("h1")
    raw_title = h1.get_text(" ", strip=True) if h1 else ""
    base_clean = clean_movie_title(re.sub(r'\(\s*Season\s*\d+\s*[-–]\s*\d+\s*\)', '', raw_title, flags=re.I))
    year_num = parse_year_num(raw_title)
    base_slug = page_url.rstrip("/").split("/")[-1].replace(".html", "").replace("download-", "")
    poster_url = None
    meta_img = soup.find("meta", property="og:image")
    if meta_img and meta_img.get("content"):
        poster_url = meta_img["content"]

    season_buckets = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not any(k in href.lower() for k in ["fxlinks", "fastdlserver", "fast-dl", "gdflix", "instadl", "linksmod", "nexdrive"]):
            continue
        h_txt = ""
        for hel in a.find_all_previous(["h3", "h4", "h5", "h2"], limit=3):
            cand_t = hel.get_text(" ", strip=True)
            if re.search(r'season\s*0*(\d+)', cand_t, re.I):
                h_txt = cand_t
                break
        if not h_txt:
            for hel in a.find_all_previous(["p", "strong"], limit=4):
                cand_t = hel.get_text(" ", strip=True)
                if re.search(r'season\s*0*(\d+)', cand_t, re.I):
                    h_txt = cand_t
                    break
        sm = re.search(r'season\s*0*(\d+)', h_txt, re.I)
        if not sm:
            continue
        s_num = int(sm.group(1))
        q = detect_link_quality(a)
        if q not in ("720p", "1080p"):
            if "720p" in h_txt.lower():
                q = "720p"
            elif "1080p" in h_txt.lower():
                q = "1080p"
            else:
                continue
        is_10bit = ("10bit" in h_txt.lower()) or ("hevc" in h_txt.lower())
        priority = (0 if q == "720p" else 1, 1 if is_10bit else 0)
        season_buckets.setdefault(s_num, []).append((priority, q, href))

    if len(season_buckets) < 2:
        return []

    cat = "Hollywood" if any(w in raw_title.lower() for w in ["dual", "english", "hollywood"]) else ("South Hindi Dubbed" if any(w in raw_title.lower() for w in ["south", "telugu", "tamil"]) else "Bollywood")
    seasons = []
    for s_num in sorted(season_buckets.keys()):
        opts = sorted(season_buckets[s_num], key=lambda x: x[0])
        chosen = opts[0]
        fallbacks = [o[2] for o in opts[1:] if o[1] == chosen[1]]
        seasons.append({
            "slug": f"{base_slug}-s{s_num:02d}",
            "title": f"{base_clean} (Season {s_num})",
            "raw_title": f"{raw_title} Season {s_num}",
            "year": str(year_num) if year_num > 1900 else "2024",
            "year_num": year_num,
            "category": cat,
            "qualityName": f"{chosen[1]} HD",
            "fastdlUrl": chosen[2],
            "fastdlPagesUrl": chosen[2],
            "fallbackUrls": fallbacks,
            "poster_url": poster_url,
            "season_num": s_num,
            "imdb": {},
        })
    return seasons

def extract_from_bollyspice_html(html, page_url):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find(["h1", "h2"], id="news-title") or soup.find("h1")
    raw_title = h1.get_text().strip() if h1 else (soup.find("title").get_text().strip() if soup.find("title") else "Movie")
    
    clean_title = clean_movie_title(raw_title)
    year_num = parse_year_num(raw_title)
    
    poster_url = None
    meta_img = soup.find("meta", property="og:image")
    if meta_img and meta_img.get("content"):
        poster_url = meta_img["content"]
    if not poster_url:
        st_img = soup.select_one(".story_img img, .full-story img")
        if st_img and st_img.get("src"):
            poster_url = st_img["src"]
            if poster_url.startswith("/"):
                poster_url = f"https://bollyspice.in{poster_url}"
                
    qualities = []
    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href in seen_urls:
            continue
        if any(k in href.lower() for k in ["nexdrive", "fastdl", "gdflix", "drive"]):
            q = detect_link_quality(a)
            seen_urls.add(href)
            qualities.append({
                "quality": f"{q} HD" if q in ["720p", "1080p"] else f"{q} SD",
                "raw_q": q,
                "url": href,
                "label": a.get_text().strip()
            })
            
    # STRICT 720p PRIORITY:
    # Always prefer 720p HD as primary download quality.
    # Fallbacks will only attempt alternative 720p mirrors. 480p is strictly excluded!
    q720_list = [q for q in qualities if q.get("raw_q") == "720p"]
    if q720_list:
        chosen = q720_list[0]
        fallback_urls = [q["url"] for q in q720_list[1:]]
    else:
        q1080_list = [q for q in qualities if q.get("raw_q") == "1080p"]
        if q1080_list:
            chosen = q1080_list[0]
            fallback_urls = [q["url"] for q in q1080_list[1:]]
        else:
            print("  ⚠️ No 720p HD link found on BollySpice! 480p is strictly rejected.")
            return None

    slug = page_url.rstrip("/").split("/")[-1].replace(".html", "")
    cat = "Hollywood" if any(w in raw_title.lower() for w in ["dual", "english", "hollywood"]) else ("South Hindi Dubbed" if any(w in raw_title.lower() for w in ["south", "telugu", "tamil"]) else "Bollywood")

    return {
        "slug": slug,
        "title": clean_title,
        "raw_title": raw_title,
        "year": str(year_num) if year_num > 1900 else "2024",
        "year_num": year_num,
        "category": cat,
        "qualityName": chosen["quality"],
        "fastdlUrl": chosen["url"],
        "fastdlPagesUrl": chosen["url"],
        "fallbackUrls": fallback_urls,
        "poster_url": poster_url,
        "imdb": {}
    }

def search_bollyflix_tours(query):
    """Searches BollyFlix Tours (Site 1) for query and returns extracted movie dict if found."""
    from bs4 import BeautifulSoup
    domains = ["https://new1.bollyflix.tours", "https://bollyflix.tours"]
    words = [w.lower() for w in re.split(r'[^a-zA-Z0-9]+', query) if len(w) > 2 and w.lower() not in ['hindi', 'dual', 'audio', 'movie', 'download', '720p', '480p', '1080p']]
    clean_q = " ".join(words) if words else query
    encoded_q = urllib.parse.quote_plus(clean_q)
    
    for domain in domains:
        try:
            url = f"{domain}/?s={encoded_q}"
            r = requests.get(url, headers=BROWSER_HEADERS, timeout=10)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                candidates = []
                for a in soup.find_all("a", href=True):
                    href = a["href"].strip()
                    title = a.get("title") or a.get_text()
                    title = title.strip()
                    if href.startswith(domain) and not any(x in href for x in ["/category/", "/page/", "/tag/", "/contact", "/dmca"]):
                        href_lower = href.lower()
                        title_lower = title.lower()
                        score = sum(1 for w in words if w in href_lower or w in title_lower)
                        if score > 0:
                            candidates.append((score, href))
                if candidates:
                    candidates.sort(key=lambda x: x[0], reverse=True)
                    best_url = candidates[0][1]
                    print(f"  🌐 [Site 1: BollyFlix Tours] Found candidate page: {best_url}")
                    page_res = requests.get(best_url, headers=BROWSER_HEADERS, timeout=12)
                    if page_res.status_code == 200:
                        movie = extract_from_bollyflix_html(page_res.text, best_url)
                        if movie and movie.get("fastdlUrl"):
                            return movie
        except Exception as e:
            print(f"  ⚠️ BollyFlix Tours search error ({domain}): {e}")
    return None

def search_bollyspice(query):
    """Searches BollySpice (Site 2) for query and returns extracted movie dict if found."""
    from bs4 import BeautifulSoup
    words = [w.lower() for w in re.split(r'[^a-zA-Z0-9]+', query) if len(w) > 2 and w.lower() not in ['hindi', 'dual', 'audio', 'movie', 'download', '720p', '480p', '1080p']]
    clean_q = " ".join(words[:3]) if words else query
    try:
        s = requests.Session()
        s.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
            'Referer': 'https://bollyspice.in/'
        })
        s.get('https://bollyspice.in/', timeout=6)
        r = s.post('https://bollyspice.in/index.php?do=search', data={'do': 'search', 'subaction': 'search', 'story': clean_q}, timeout=10)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            candidates = []
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if re.search(r'/\d+-[a-zA-Z0-9-]+\.html', href):
                    full_href = f"https://bollyspice.in{href}" if href.startswith("/") else href
                    href_lower = href.lower()
                    score = sum(1 for w in words if w in href_lower)
                    candidates.append((score, full_href))
            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                best_url = candidates[0][1]
                print(f"  🌐 [Site 2: BollySpice] Found candidate page: {best_url}")
                page_res = s.get(best_url, timeout=12)
                if page_res.status_code == 200:
                    movie = extract_from_bollyspice_html(page_res.text, best_url)
                    if movie and movie.get("fastdlUrl"):
                        return movie
    except Exception as e:
        print(f"  ⚠️ BollySpice search error: {e}")
    return None

def search_bollyflixi(query):
    """Searches BollyFlixi (Site 3) for query and returns extracted movie dict if found."""
    from bs4 import BeautifulSoup
    words = [w.lower() for w in re.split(r'[^a-zA-Z0-9]+', query) if len(w) > 2 and w.lower() not in ['hindi', 'dual', 'audio', 'movie', 'download', '720p', '480p', '1080p']]
    clean_q = " ".join(words) if words else query
    try:
        url = f"https://bollyflixi.com/?s={urllib.parse.quote_plus(clean_q)}"
        r = requests.get(url, headers=BROWSER_HEADERS, timeout=10)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            candidates = []
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if href.startswith("https://bollyflixi.com/") and not any(x in href for x in ["/category/", "/page/", "/tag/"]):
                    href_lower = href.lower()
                    score = sum(1 for w in words if w in href_lower)
                    if score > 0:
                        candidates.append((score, href))
            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                best_url = candidates[0][1]
                print(f"  🌐 [Site 3: BollyFlixi] Found candidate page: {best_url}")
                page_res = requests.get(best_url, headers=BROWSER_HEADERS, timeout=12)
                if page_res.status_code == 200:
                    movie = extract_from_bollyflix_html(page_res.text, best_url)
                    if movie and movie.get("fastdlUrl"):
                        return movie
    except Exception as e:
        print(f"  ⚠️ BollyFlixi search error: {e}")
    return None

def smart_search_and_resolve_movie(raw_input, all_movies):
    """
    Intelligently resolves any movie query:
    1. Direct FastDL/GDFlix/CDN URL -> Synthetic movie object
    2. Specific Webpage URL (BollyFlix Tours, BollySpice, BollyFlixi) -> Scrapes and extracts movie
    3. Movie Title / Name / Slug (e.g. 'eternals', 'war-2019', 'pushpa 2'):
       - Checks local 7,500+ database first
       - If not found locally, live-searches all 3 websites in order:
         [Site 1: BollyFlix Tours] -> [Site 2: BollySpice] -> [Site 3: BollyFlixi]
       - Enriches with Cinemeta IMDb metadata (HD Poster, Rating, Cast, Genres)
    """
    raw_input = raw_input.strip()
    
    # 1. Direct Download Link provided
    if raw_input.startswith("http") and any(d in raw_input for d in ["dl.fastdlserver.site", "instadl.rest", "gdflix", "googleusercontent", "fast-dl.one", "nexdrive.help"]):
        return [{
            "slug": f"custom-url-{int(time.time())}",
            "title": "Custom Movie Release",
            "year": "2024",
            "year_num": 2024,
            "category": "Bollywood",
            "qualityName": "720p HD",
            "fastdlUrl": raw_input,
            "fastdlPagesUrl": raw_input,
            "poster_url": None,
            "imdb": {}
        }]
        
    # 2. Specific Movie Webpage URL provided
    if raw_input.startswith("http"):
        print(f"🔍 Direct Webpage URL provided: {raw_input}")
        try:
            r = requests.get(raw_input, headers=BROWSER_HEADERS, timeout=12)
            if r.status_code == 200:
                if "bollyspice.in" in raw_input:
                    movie = extract_from_bollyspice_html(r.text, raw_input)
                    if movie and movie.get("fastdlUrl"):
                        print(f"  ✅ Extracted movie: {movie['title']} ({movie['year']}) with {movie['qualityName']}")
                        return expand_series_episodes(movie, referer=raw_input)
                else:
                    seasons = extract_series_seasons_from_bollyflix_html(r.text, raw_input)
                    if seasons:
                        print(f"  📺 Multi-Season Web Series detected: {len(seasons)} season(s) found! Expanding all episodes...")
                        all_eps = []
                        for s_item in seasons:
                            all_eps.extend(expand_series_episodes(s_item, referer=raw_input))
                        if all_eps:
                            return all_eps
                    movie = extract_from_bollyflix_html(r.text, raw_input)
                    if movie and movie.get("fastdlUrl"):
                        print(f"  ✅ Extracted movie: {movie['title']} ({movie['year']}) with {movie['qualityName']}")
                        return expand_series_episodes(movie, referer=raw_input)
        except Exception as e:
            print(f"  ⚠️ Error scraping direct webpage URL: {e}")
            
    # 3. Movie Slug or Name provided (e.g. 'eternals', 'war 2019', 'Download Eternals (2021)...')
    # 3A. First search local database
    query = raw_input.lower()
    clean_q = clean_movie_title(raw_input).lower()
    
    local_matches = [m for m in all_movies if query in m.get("slug", "").lower() or query in m.get("title", "").lower()]
    if not local_matches and clean_q:
        local_matches = [m for m in all_movies if clean_q in m.get("slug", "").lower() or clean_q in m.get("title", "").lower()]
    if not local_matches:
        # Fuzzy tokens
        tokens = [t for t in re.split(r'[^a-zA-Z0-9]+', clean_q or query) if len(t) > 3 and not t.isdigit()]
        if tokens:
            local_matches = [m for m in all_movies if all(t in m.get("slug", "").lower() or t in m.get("title", "").lower() for t in tokens)]
            
    if local_matches:
        print(f"📚 Found {len(local_matches)} matching movie(s) in local catalog snapshot!")
        return local_matches
        
    # 3B. Not found in local snapshot! Launch Multi-Site Live Search across all 3 websites!
    search_term = clean_movie_title(raw_input) or raw_input
    print(f"🌐 '{raw_input}' not in local catalog snapshot.")
    print(f"🚀 Launching Live Multi-Site Search for '{search_term}' across 3 platforms...")
    
    # Try Site 1: BollyFlix Tours (https://new1.bollyflix.tours)
    movie = search_bollyflix_tours(search_term)
    if movie:
        print(f"  🎯 Successfully resolved from [Site 1: BollyFlix Tours]: {movie['title']} ({movie['year']})")
        return expand_series_episodes(movie, referer="")
        
    # Try Site 2: BollySpice (https://bollyspice.in)
    movie = search_bollyspice(search_term)
    if movie:
        print(f"  🎯 Successfully resolved from [Site 2: BollySpice]: {movie['title']} ({movie['year']})")
        return expand_series_episodes(movie, referer="")
        
    # Try Site 3: BollyFlixi (https://bollyflixi.com)
    movie = search_bollyflixi(search_term)
    if movie:
        print(f"  🎯 Successfully resolved from [Site 3: BollyFlixi]: {movie['title']} ({movie['year']})")
        return expand_series_episodes(movie, referer="")
        
    print(f"❌ '{search_term}' could not be found across any of the 3 websites.")
    return []

def load_all_categorized_movies():
    """
    Loads all movies from bollyflix_categorized_download_links.json.
    1. EXCLUDES movies already on the website (movies.json) or Telegram history (files + pinned state) by BOTH slug AND normalized title key.
    2. STRICTLY filters Hollywood/South for Dual Audio / Hindi content only!
    3. SORTS all categories by year descending (2026, 2025, 2024 newest first!).
    """
    website_slugs = set()
    excluded_norm_keys = set()
    enrich_map = {}
    if MOVIES_FILE.exists():
        try:
            with open(MOVIES_FILE, "r", encoding="utf-8") as f:
                for m in json.load(f):
                    s = m.get("slug") or m.get("id") or ""
                    y = str(m.get("release_year") or "")
                    if s:
                        website_slugs.add(s)
                        enrich_map[s] = m
                        n_s = normalize_movie_key(s, y)
                        if n_s:
                            excluded_norm_keys.add(n_s)
                    raw_t = m.get("title", "")
                    t = raw_t.lower()
                    if t:
                        website_slugs.add(t)
                        enrich_map[t] = m
                        n_t = normalize_movie_key(raw_t, y)
                        if n_t:
                            excluded_norm_keys.add(n_t)
        except Exception:
            pass

    posted_all = load_posted()
    for ps in posted_all:
        website_slugs.add(ps)
        ym = re.search(r"\b(19\d{2}|20\d{2})\b", ps)
        n_ps = normalize_movie_key(ps, ym.group(1) if ym else "")
        if n_ps:
            excluded_norm_keys.add(n_ps)

    tg_hashes = set(load_telegram_state().get("hashes") or [])

    categories = {"Bollywood": [], "South Hindi Dubbed": [], "Hollywood": []}
    seen_slugs = set()
    seen_norm_keys = set()

    if LINKS_FILE.exists():
        with open(LINKS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        for cat_name, cat_data in data.items():
            matched_cat = "Bollywood"
            if "south" in cat_name.lower():
                matched_cat = "South Hindi Dubbed"
            elif "hollywood" in cat_name.lower():
                matched_cat = "Hollywood"

            q720 = cat_data.get("qualities", {}).get("720p", [])
            for item in q720:
                movie_id = item.get("movieId")
                fastdl = item.get("fastdlUrl")
                if not movie_id or not fastdl:
                    continue

                if movie_id in seen_slugs or movie_id in website_slugs:
                    continue

                raw_title = item.get("title", "")

                # STRICT FILTER: For Hollywood & South movies, ensure it actually has Hindi Audio!
                if matched_cat in ("Hollywood", "South Hindi Dubbed"):
                    title_lower = raw_title.lower()
                    if "hindi" not in title_lower:
                        continue

                # STRICT FILTER: Ensure quality is strictly 720p HD (reject any 480p)
                q_label = item.get("qualityName", "")
                if "480p" in q_label.lower():
                    continue

                year_str = item.get("year", "")
                year_num = parse_year_num(raw_title, year_str)

                clean_title = re.sub(r'^Download\s+', '', raw_title, flags=re.IGNORECASE)
                clean_title = re.split(r'\s+(?:480p|720p|1080p|2160p|WEB-DL|HDRip|BluRay|HDTC|Pre-DVDRip|Full Movie)', clean_title, flags=re.IGNORECASE)[0].strip()

                nkey = normalize_movie_key(clean_title or movie_id, str(year_num) if year_num > 1900 else "")
                if nkey and (nkey in excluded_norm_keys or nkey in seen_norm_keys):
                    continue
                if _hash10(movie_id) in tg_hashes or (nkey and _hash10(nkey) in tg_hashes):
                    continue

                seen_slugs.add(movie_id)
                if nkey:
                    seen_norm_keys.add(nkey)

                enriched = enrich_map.get(movie_id) or enrich_map.get(clean_title.lower()) or {}

                movie_obj = {
                    "slug": movie_id,
                    "title": clean_title,
                    "year": str(year_num) if year_num > 1900 else (enriched.get("release_year") or "2024"),
                    "year_num": year_num,
                    "category": matched_cat,
                    "qualityName": item.get("qualityName", "720p HD"),
                    "fastdlUrl": fastdl,
                    "fastdlPagesUrl": item.get("fastdlPagesUrl"),
                    "fallbackUrls": [m["url"] for m in item.get("mirrors", []) if m.get("url") and "480p" not in m.get("url", "").lower()],
                    "poster_url": enriched.get("poster_url"),
                    "imdb": enriched.get("imdb", {})
                }
                categories[matched_cat].append(movie_obj)

    # Free the 24MB raw JSON & lookup maps from RAM immediately!
    try:
        del data
    except NameError:
        pass
    enrich_map.clear()
    website_slugs.clear()
    excluded_norm_keys.clear()
    seen_slugs.clear()
    seen_norm_keys.clear()
    free_unused_ram()

    # Sort each category: LATEST RELEASES FIRST (2026 -> 2025 -> 2024...)
    for cat in categories:
        categories[cat].sort(key=lambda m: m["year_num"], reverse=True)

    return categories

FASTDL_CF_IPS = ["104.21.19.167", "172.67.186.252"]

def resolve_fast_dl_one(url, session=None):
    """
    Resolves fast-dl.one landing pages (e.g. https://fast-dl.one/dl/845d5c)
    by interacting with their dynamic prepare=1 AJAX API to obtain direct Google CDN URL.
    Includes Cloudflare IP resolution fallback in case local ISP DNS is poisoned.
    """
    from bs4 import BeautifulSoup

    if not session:
        session = requests.Session()
    session.headers.update(BROWSER_HEADERS)

    html = None
    try:
        r = session.get(url, headers={"Referer": url}, timeout=12)
        if r.status_code == 200:
            html = r.text
    except Exception as e:
        print(f"      ℹ️ fast-dl.one fetch notice: {e}. Trying Cloudflare IP direct...")

    if not html or "<title>Fast Download Server</title>" not in html:
        for ip in FASTDL_CF_IPS:
            try:
                res = subprocess.run([
                    "curl", "-s", "-L",
                    "--resolve", f"fast-dl.one:443:{ip}",
                    "-H", f"User-Agent: {BROWSER_HEADERS['User-Agent']}",
                    url
                ], capture_output=True, text=True, timeout=12)
                if "<title>Fast Download Server</title>" in res.stdout:
                    html = res.stdout
                    break
            except Exception:
                continue

    if not html:
        return None

    soup = BeautifulSoup(html, "html.parser")
    btn = soup.find("a", id="download-button") or soup.find("a", href=lambda h: h and "dl.php" in h)
    if not btn or not btn.get("href"):
        return None

    href = btn["href"]
    base_url = urllib.parse.urljoin(url, href)
    parsed = urllib.parse.urlparse(base_url)
    qs = urllib.parse.parse_qs(parsed.query)

    qs['prepare'] = ['1']
    qs['hash'] = [secrets.token_hex(12)]
    qs['cfs'] = [secrets.token_hex(8)]

    flat_qs = {k: v[0] for k, v in qs.items()}
    prepare_url = urllib.parse.urlunparse((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        parsed.params,
        urllib.parse.urlencode(flat_qs),
        parsed.fragment
    ))

    json_text = None
    try:
        jr = session.get(prepare_url, headers={
            "Accept": "application/json",
            "Referer": url
        }, timeout=15)
        if jr.status_code == 200:
            json_text = jr.text
    except Exception:
        pass

    if not json_text or '"url"' not in json_text:
        for ip in FASTDL_CF_IPS:
            try:
                res = subprocess.run([
                    "curl", "-s",
                    "--resolve", f"fast-dl.one:443:{ip}",
                    "-H", f"User-Agent: {BROWSER_HEADERS['User-Agent']}",
                    "-H", "Accept: application/json",
                    "-H", f"Referer: {url}",
                    prepare_url
                ], capture_output=True, text=True, timeout=12)
                if '"url"' in res.stdout:
                    json_text = res.stdout
                    break
            except Exception:
                continue

    if json_text:
        try:
            data = json.loads(json_text)
            if data.get("ok") and data.get("url"):
                cdn_url = data["url"]
                print(f"      ⚡ Successfully resolved fast-dl.one to Google CDN: {cdn_url[:65]}...")
                return cdn_url
        except Exception:
            pass

    return None

LAST_RESOLVE_BLOCKED = False

def _cf_safe_get(session, url, referer=None, allow_redirects=False, timeout=20):
    global LAST_RESOLVE_BLOCKED
    headers = {**BROWSER_HEADERS}
    if referer:
        headers["Referer"] = referer
    res = session.get(url, headers=headers, allow_redirects=allow_redirects, timeout=timeout)
    if res.status_code in (403, 429, 503) or (res.status_code == 200 and ("Just a moment" in res.text or "cf-browser-verification" in res.text)):
        try:
            from curl_cffi import requests as cf_requests
            cf_res = cf_requests.get(
                url,
                headers=headers,
                impersonate="chrome",
                allow_redirects=allow_redirects,
                timeout=timeout,
            )
            if cf_res.status_code < 400 or cf_res.status_code != res.status_code:
                return cf_res
            res = cf_res
        except Exception:
            pass
        if res.status_code in (403, 429, 503) or (res.status_code == 200 and ("Just a moment" in res.text or "cf-browser-verification" in res.text)):
            LAST_RESOLVE_BLOCKED = True
    return res

def resolve_single_chain(start_url, session):
    """
    Follows redirects through fastdl, gdflix, instadl, and pages.dev to obtain direct Google CDN URL.
    Uses requests.Session + curl_cffi Chrome TLS fallback for Cloudflare-protected domains.
    """
    curr = start_url
    for hop in range(8):
        try:
            if "fast-dl.one" in curr:
                direct = resolve_fast_dl_one(curr, session)
                if direct:
                    return direct
            res = _cf_safe_get(session, curr, referer=curr, allow_redirects=False, timeout=20)
            
            if res.status_code in (301, 302, 307, 308):
                loc = res.headers.get("Location")
                if not loc:
                    break
                loc_clean = loc if loc.startswith("http") else requests.compat.urljoin(curr, loc)
                
                # Check for fastdl-one.pages.dev query wrapper: ?url=https://...
                if "url=" in loc_clean:
                    parsed = urllib.parse.urlparse(loc_clean)
                    params = urllib.parse.parse_qs(parsed.query)
                    if "url" in params and params["url"]:
                        unwrapped = params["url"][0]
                        if "googleusercontent.com" in unwrapped:
                            return unwrapped
                        curr = unwrapped
                        continue
                        
                if "googleusercontent.com" in loc_clean:
                    return loc_clean
                curr = loc_clean
                continue
                
            elif res.status_code == 200:
                html = res.text
                if "googleusercontent.com" in html:
                    m = re.search(r'https?://[^\'"\s]*googleusercontent\.com[^\'"\s]*', html)
                    if m:
                        return m.group(0)
                        
                # Match InstaDL direct button/link
                match = re.search(r'href=[\'"]([^\'"]*instadl\.rest[^\'"]*)[\'"]', html)
                if match:
                    inst_url = match.group(1)
                    dl_res = _cf_safe_get(session, inst_url, referer=curr, allow_redirects=False, timeout=20)
                    dl_loc = dl_res.headers.get("Location")
                    if dl_loc:
                        if "url=" in dl_loc:
                            parsed = urllib.parse.urlparse(dl_loc)
                            params = urllib.parse.parse_qs(parsed.query)
                            if "url" in params and params["url"]:
                                unwrapped = params["url"][0]
                                if "googleusercontent.com" in unwrapped:
                                    return unwrapped
                                curr = unwrapped
                                continue
                        if "googleusercontent.com" in dl_loc:
                            return dl_loc
                        curr = dl_loc if dl_loc.startswith("http") else requests.compat.urljoin(inst_url, dl_loc)
                        continue
                        
                # Generic download button
                btn_match = re.search(r'<a[^>]+href=[\'"]([^\'"]+)[\'"][^>]*>(?:[^<]*(?:Instant|Direct|Fast Cloud|Download)[^<]*)</a>', html, re.IGNORECASE)
                if btn_match:
                    btn_link = btn_match.group(1)
                    if not btn_link.startswith("http"):
                        btn_link = requests.compat.urljoin(curr, btn_link)
                    curr = btn_link
                    continue
                break
            else:
                print(f"      ⚠️ Hop HTTP {res.status_code} on {curr[:55]}")
                break
        except Exception as e:
            print(f"      ⚠️ Hop error on {curr[:45]}: {e}")
            break
    return None

def resolve_direct_link(start_url):
    """
    Robust multi-path resolver with Session cookie handling and active mirror fallbacks.
    """
    if not start_url:
        return None
        
    if "googleusercontent.com" in start_url:
        return start_url

    session = requests.Session()

    if "fast-dl.one" in start_url:
        direct = resolve_fast_dl_one(start_url, session)
        if direct:
            return direct

    # Path A: Try primary start URL chain
    direct = resolve_single_chain(start_url, session)
    if direct:
        return direct

    # Path B: Fallback via active GDFlix mirror domains if primary wrapper/domain failed
    file_id = ""
    if "id=" in start_url:
        m = re.search(r'id=([a-zA-Z0-9%=-]+)', start_url)
        if m: file_id = m.group(1)
    elif "/file/" in start_url:
        m = re.search(r'/file/([a-zA-Z0-9%=-]+)', start_url)
        if m: file_id = m.group(1)

    if file_id:
        fallback_domains = ["https://new10.gdflix.io", "https://gdflix.dev"]
        for domain in fallback_domains:
            fallback_url = f"{domain}/file/{file_id}"
            direct = resolve_single_chain(fallback_url, session)
            if direct:
                return direct

    return None

def download_file(url, target_path):
    """
    High-speed stream download with progress reporting, HTTP error checking,
    and container-RAM-aware size cap. Returns True if successful, False if broken or too large.
    """
    global LAST_DOWNLOAD_DEFERRED
    LAST_DOWNLOAD_DEFERRED = False
    print(f"⬇️ Downloading to {target_path.name}...")
    try:
        with requests.get(url, stream=True, headers=BROWSER_HEADERS, timeout=30) as r:
            if r.status_code >= 400:
                print(f"  ❌ CDN returned HTTP {r.status_code} (Link expired or DMCA blocked on Google Drive).")
                return False

            r.raise_for_status()
            total_size = int(r.headers.get("content-length", 0))

            # Render 512MB Free container safely streams <=950MB movies; larger >1GB movies are deferred for high-RAM runners (<=1950MB)
            mem_lim = get_container_mem_limit_mb()
            is_low_ram = bool(mem_lim and mem_lim <= 600)
            MAX_SAFE_BYTES = (950 if is_low_ram else 1950) * 1024 * 1024
            if total_size > MAX_SAFE_BYTES:
                if is_low_ram:
                    LAST_DOWNLOAD_DEFERRED = True
                    print(f"  ⚠️ Video size ({total_size / (1024*1024):.1f} MB) exceeds 950 MB safe limit for 512 MB Render container. Deferring for high-RAM runner & moving to next movie...")
                else:
                    print(f"  ⚠️ Video size ({total_size / (1024*1024):.1f} MB) exceeds Telegram Bot MTProto limit (1950 MB). Skipping.")
                return False

            downloaded = 0
            last_pct = 0
            last_drop_at = 0
            with open(target_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024): # 1MB chunks
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if downloaded - last_drop_at >= 16 * 1024 * 1024:
                            f.flush()
                            try:
                                os.fsync(f.fileno())
                            except Exception:
                                pass
                            drop_fd_page_cache(f.fileno(), last_drop_at, downloaded - last_drop_at)
                            last_drop_at = downloaded
                        if total_size > 0:
                            pct = int((downloaded / total_size) * 100)
                            if pct >= last_pct + 20:
                                print(f"  ⬇️ Downloaded: {pct}% ({downloaded / (1024*1024):.1f} MB / {total_size / (1024*1024):.1f} MB)")
                                last_pct = pct
                f.flush()
                drop_fd_page_cache(f.fileno(), 0, 0)

        file_size_mb = target_path.stat().st_size / (1024 * 1024)
        print(f"  ✅ Download complete: {file_size_mb:.1f} MB")
        return True
    except Exception as e:
        print(f"  ❌ Download error: {e}")
        return False

def download_thumbnail(poster_url, target_path):
    """
    Downloads poster as JPG thumbnail for video player preview.
    STRICT TELEGRAM MTPROTO COMPLIANCE:
    - Normalizes ANY format (WebP, PNG, JPEG, AVIF) to standard RGB JPEG.
    - Scales down to max 320x320 maintaining aspect ratio so Telegram never strips or drops it.
    - Ensures file size is <= 100 KB for lightning-fast preview rendering.
    """
    if not poster_url:
        return None
    try:
        headers = {**BROWSER_HEADERS}
        if 'bollyspice.in' in poster_url:
            headers['Referer'] = 'https://bollyspice.in/'
        r = requests.get(poster_url, headers=headers, timeout=12)
        if r.status_code == 200 and len(r.content) > 500:
            from PIL import Image
            import io
            img = Image.open(io.BytesIO(r.content)).convert('RGB')
            # Telegram MTProto strictly requires video thumb max dimension <= 320px
            img.thumbnail((320, 320), Image.Resampling.LANCZOS)
            target_path = Path(target_path)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(str(target_path), 'JPEG', quality=85, optimize=True)
            if target_path.exists() and target_path.stat().st_size > 100:
                return str(target_path)
    except Exception as e:
        print(f"  ⚠️ Thumbnail download failed ({poster_url[:50]}): {e}")
    return None

def format_caption(movie):
    title = movie.get("title", "Movie")
    year = movie.get("year") or movie.get("release_year", "2024")
    category = movie.get("category", "Bollywood")
    rating = movie.get("imdb", {}).get("rating") or "7.8"
    genres = movie.get("imdb", {}).get("genres") or f"{category}, Action, Drama"
    summary = movie.get("imdb", {}).get("summary") or f"Watch {title} in Full HD online with zero buffering on BollyHub."
    cast = ", ".join(movie.get("imdb", {}).get("cast", [])[:4]) if movie.get("imdb", {}).get("cast") else ""
    director = movie.get("imdb", {}).get("director")
    is_series = movie.get("is_series", False)
    ep_label = movie.get("episode_label", "")

    tip_line = ""
    if "South" in category:
        audio_lang = "Hindi Dubbed [Dual Audio HQ]"
        tip_line = "💡 <i>Audio Note: Tap ⋮ (3-dots) on player to switch Audio Track to Hindi</i>\n"
    elif "Hollywood" in category or "dual" in movie.get("raw_title", "").lower():
        audio_lang = "Hindi + English [Dual Audio 5.1]"
        tip_line = "💡 <i>Audio Note: Tap ⋮ (3-dots) on player to switch Audio Track to Hindi</i>\n"
    else:
        audio_lang = "Hindi Original [Clean 5.1 DD]"

    details = []
    if is_series and ep_label:
        details.append(f"📺 <b>Episode:</b> <code>{ep_label}</code>")
    if cast:
        details.append(f"👥 <b>Starring:</b> <i>{cast}</i>")
    if director:
        details.append(f"🎬 <b>Director:</b> <i>{director}</i>")

    details_str = ("\n" + "\n".join(details)) if details else ""
    quality_str = f"720p HD • {ep_label} Stream" if (is_series and ep_label) else "720p HD • Native In-Telegram Stream"

    caption = (
        f"👑 <b>BOLLYHUB™ OFFICIAL RELEASE</b> 👑\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎬 <b>{title.upper()}</b> ({year})\n"
        f"⭐️ <b>IMDb:</b> ★ <b>{rating} / 10</b>\n\n"
        f"🔊 <b>Audio:</b> <code>{audio_lang}</code>\n"
        f"💿 <b>Quality:</b> <code>{quality_str}</code>\n"
        f"🎭 <b>Category:</b> <i>{category} • {genres}</i>"
        f"{details_str}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"📖 <b>Storyline:</b>\n"
        f"<i>\"{summary[:200]}...\"</i>\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"{tip_line}"
        f"🍿 <b>Play directly inside Telegram with zero buffering!</b>\n"
        f"📢 <b>Official Community:</b> {CHANNEL_LINK}"
    )
    return caption

def resolve_ffmpeg_exe():
    exe = shutil.which("ffmpeg") or (r"d:\BollyHub\bin\ffmpeg.exe" if os.path.exists(r"d:\BollyHub\bin\ffmpeg.exe") else None)
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        cand = imageio_ffmpeg.get_ffmpeg_exe()
        if cand and os.path.exists(cand):
            return cand
    except Exception:
        pass
    return None

async def fast_upload_file(client, file_path, progress_callback=None, max_workers=4):
    """
    Memory-safe FastTelethon 4-worker Parallel Chunk Streaming Uploader (~4MB peak RAM).
    Uploads large video files to Telegram in 512KB chunks using bounded queue streaming.
    """
    file_size = os.path.getsize(file_path)
    part_size = 512 * 1024  # 512KB per Telegram part
    total_parts = (file_size + part_size - 1) // part_size

    # Guard against Telegram MTProto 4000-part absolute limit
    if total_parts > 4000:
        raise ValueError(f"File parts ({total_parts}) exceeds Telegram MTProto limit 4000. File size: {file_size / (1024*1024):.1f} MB")

    file_id = random.getrandbits(63)
    file_name = os.path.basename(file_path)

    queue = asyncio.Queue(maxsize=max(4, max_workers + 2))
    uploaded_bytes = 0
    lock = asyncio.Lock()

    async def producer():
        with open(file_path, "rb") as f:
            part_idx = 0
            last_drop_off = 0
            cur_off = 0
            while True:
                chunk = f.read(part_size)
                if not chunk:
                    break
                cur_off += len(chunk)
                if cur_off - last_drop_off >= 8 * 1024 * 1024:
                    drop_fd_page_cache(f.fileno(), last_drop_off, cur_off - last_drop_off)
                    last_drop_off = cur_off
                await queue.put((part_idx, chunk))
                part_idx += 1
            drop_fd_page_cache(f.fileno(), 0, 0)
        for _ in range(max_workers):
            await queue.put(None)

    async def upload_worker():
        nonlocal uploaded_bytes
        while True:
            item = await queue.get()
            if item is None:
                queue.task_done()
                break
            part_index, data = item
            for attempt in range(4):
                try:
                    req = SaveBigFilePartRequest(
                        file_id=file_id,
                        file_part=part_index,
                        file_total_parts=total_parts,
                        bytes=data
                    )
                    await client(req)
                    del req
                    break
                except Exception as e:
                    if attempt == 3:
                        queue.task_done()
                        raise e
                    await asyncio.sleep(2 * (attempt + 1))
            async with lock:
                uploaded_bytes += len(data)
                if progress_callback:
                    progress_callback(uploaded_bytes, file_size)
            del data
            queue.task_done()

    prod_task = asyncio.create_task(producer())
    workers = [asyncio.create_task(upload_worker()) for _ in range(max_workers)]
    await asyncio.gather(prod_task, *workers)
    return InputFileBig(id=file_id, parts=total_parts, name=file_name)

def get_video_metadata(file_path):
    """
    Accurately extracts video duration and resolution using ffprobe or pure Python MP4 box parser.
    """
    duration = 7200
    w = 1280
    h = 720
    try:
        import subprocess
        cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height", "-of", "json", str(file_path)]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=8)
        if res.returncode == 0:
            data = json.loads(res.stdout)
            dur = data.get("format", {}).get("duration")
            if dur:
                duration = int(float(dur))
            for st in data.get("streams", []):
                if st.get("width") and st.get("height"):
                    w = int(st["width"])
                    h = int(st["height"])
                    return duration, w, h
    except Exception:
        pass

    # Pure Python MP4 atom inspection fallback
    try:
        import struct
        with open(file_path, "rb") as f:
            data = f.read(1500000)
            idx = data.find(b"tkhd")
            if idx != -1 and len(data) >= idx + 100:
                version = data[idx + 4]
                offset = idx + (88 if version == 1 else 76)
                dw, dh = struct.unpack(">II", data[offset:offset+8])
                dw = dw >> 16
                dh = dh >> 16
                if 200 < dw < 8000 and 150 < dh < 5000:
                    w, h = dw, dh
    except Exception:
        pass

    return duration, w, h

def is_track_web_ready_aac(stream_info):
    if not stream_info:
        return False
    codec = (stream_info.get("codec_name") or "").lower()
    channels = int(stream_info.get("channels") or 2)
    return codec == "aac" and channels <= 2

def probe_audio_streams(file_path):
    """
    Returns list of audio stream dicts with index, language, title, codec, channels via ffprobe or ffmpeg fallback.
    """
    ffprobe_exe = shutil.which("ffprobe") or (r"d:\BollyHub\bin\ffprobe.exe" if os.path.exists(r"d:\BollyHub\bin\ffprobe.exe") else None)
    if ffprobe_exe:
        try:
            cmd = [
                ffprobe_exe, "-v", "error",
                "-select_streams", "a",
                "-show_entries", "stream=index,codec_name,channels:stream_tags=language,title",
                "-of", "json",
                str(file_path)
            ]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=12)
            if res.returncode == 0:
                data = json.loads(res.stdout)
                return data.get("streams", [])
        except Exception as e:
            print(f"  ⚠️ Audio probe notice: {e}")

    ffmpeg_exe = resolve_ffmpeg_exe()
    if not ffmpeg_exe:
        return []
    try:
        res = subprocess.run([ffmpeg_exe, "-i", str(file_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=12)
        streams = []
        for idx, line in enumerate(res.stderr.splitlines()):
            m = re.search(r"Stream #\d+:\d+(?:\(([^)]+)\))?[^:]*:\s*Audio:\s*([a-zA-Z0-9_]+)(?:,\s*[^,]+,\s*([^,]+))?", line)
            if m:
                lang = (m.group(1) or "").strip()
                codec = (m.group(2) or "").lower().strip()
                ch_str = (m.group(3) or "").lower()
                channels = 2 if ("stereo" in ch_str or "mono" in ch_str) else (6 if "5.1" in ch_str else 2)
                streams.append({
                    "index": idx,
                    "codec_name": codec,
                    "channels": channels,
                    "tags": {"language": lang, "title": ""}
                })
        return streams
    except Exception as e:
        print(f"  ⚠️ FFmpeg audio probe fallback notice: {e}")
    return []

async def upload_movie_to_telegram(client, chat_target, movie, video_path, thumb_path, caption=None):
    """Uploads large video file up to 2GB via memory-safe 4-worker parallel MTProto."""
    print(f"\n🚀 Initiating FastTelethon 4-Worker Stream Upload to Telegram ({chat_target})...")
    free_unused_ram()
    if caption is None:
        caption = format_caption(movie)

    last_pct = 0
    start_time = time.time()

    def progress_callback(current, total):
        nonlocal last_pct
        pct = int((current / total) * 100)
        if pct >= last_pct + 10:
            elapsed = time.time() - start_time
            speed = (current / (1024 * 1024)) / elapsed if elapsed > 0 else 0
            print(f"  ⬆️ Uploading to Telegram (4-Worker Stream): {pct}% ({current / (1024*1024):.1f} MB / {total / (1024*1024):.1f} MB) @ {speed:.2f} MB/s")
            last_pct = pct

    # Native Telegram Video Attributes with real duration & resolution
    vid_dur, vid_w, vid_h = get_video_metadata(video_path)
    attributes = [
        DocumentAttributeVideo(
            duration=vid_dur,
            w=vid_w,
            h=vid_h,
            supports_streaming=True
        )
    ]

    # Memory-safe 4-worker parallel upload (bounds queue to 6 parts = 3MB)
    input_file = await fast_upload_file(client, str(video_path), progress_callback=progress_callback, max_workers=4)

    # Send video file with supports_streaming=True so Telegram enables in-app instant video streaming
    msg = await client.send_file(
        chat_target,
        input_file,
        caption=caption,
        parse_mode="html",
        thumb=thumb_path if thumb_path and Path(thumb_path).exists() else None,
        supports_streaming=True,
        attributes=attributes
    )

    print(f"\n🎉🎉 MOVIE SUCCESSFULLY UPLOADED & STORED IN TELEGRAM! 🎉🎉")
    print(f"   Message ID: {msg.id}")
    return msg.id

def search_dailymotion_trailer(title, year, is_hindi=False):
    """Searches Dailymotion for official trailer with multi-query and duration filter."""
    clean = re.sub(r'[\{\[\(].*?[\}\]\)]', '', title)
    clean = re.split(r'\s+(?:Dual|Hindi|Audio|Movie|WEB-DL|HDRip|BluRay|HDTC|ESub)', clean, flags=re.IGNORECASE)[0].strip()
    words = [w for w in re.split(r'[^a-zA-Z0-9]+', clean) if len(w) > 1]
    clean_q = " ".join(words[:4])

    queries = []
    if is_hindi:
        if year:
            queries.append(f"{clean_q} {year} hindi trailer")
        queries.append(f"{clean_q} hindi trailer")
        queries.append(f"{clean_q} hindi dubbed trailer")
        queries.append(f"{clean_q} official trailer")
    else:
        if year:
            queries.append(f"{clean_q} {year} official trailer")
        queries.append(f"{clean_q} official trailer")
        queries.append(f"{clean_q} trailer")

    for q in queries:
        try:
            url = f"https://api.dailymotion.com/videos?search={urllib.parse.quote_plus(q)}&limit=5&fields=id,title,url,duration"
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
            if r.status_code == 200:
                items = r.json().get("list", [])
                candidates = []
                for it in items:
                    dur = it.get("duration", 0)
                    if 20 <= dur <= 360:
                        candidates.append(it)
                if candidates:
                    if is_hindi:
                        candidates.sort(
                            key=lambda x: (
                                "hindi" in x.get("title", "").lower(),
                                "trailer" in x.get("title", "").lower(),
                            ),
                            reverse=True,
                        )
                    else:
                        candidates.sort(key=lambda x: "trailer" in x.get("title", "").lower(), reverse=True)
                    top_urls = [c["url"] for c in candidates[:3] if c.get("url")]
                    if top_urls:
                        print(f"  🎬 Found {len(top_urls)} Dailymotion trailer(s): {candidates[0]['title']} ({top_urls[0]})")
                        return top_urls
        except Exception:
            pass
    return []

def search_ddg_video_trailer(title, year, is_hindi=False):
    """Searches DuckDuckGo Video (multi-platform: YouTube, Dailymotion, Vimeo) for official trailer."""
    clean = re.sub(r'[\{\[\(].*?[\}\]\)]', '', title)
    clean = re.split(r'\s+(?:Dual|Hindi|Audio|Movie|WEB-DL|HDRip|BluRay|HDTC|ESub)', clean, flags=re.IGNORECASE)[0].strip()
    q = f"{clean} {year} hindi trailer" if (is_hindi and year) else (f"{clean} hindi trailer" if is_hindi else f"{clean} {year} official trailer")
    try:
        try:
            from curl_cffi import requests as cf_requests
            s = cf_requests.Session(impersonate="chrome")
        except Exception:
            s = requests.Session()
            s.headers.update({
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
            })
        res = s.get(f"https://duckduckgo.com/?q={urllib.parse.quote_plus(q)}", timeout=4)
        m = re.search(r'vqd=[\'"]([0-9-]+)[\'"]', res.text)
        vqd = m.group(1) if m else None
        if not vqd:
            m2 = re.search(r'vqd=([0-9-]+)&', res.text)
            if m2: vqd = m2.group(1)
        if vqd:
            v_url = f"https://duckduckgo.com/v.js?l=us-en&o=json&q={urllib.parse.quote_plus(q)}&vqd={vqd}"
            vr = s.get(v_url, timeout=4)
            if vr.status_code == 200:
                results = vr.json().get('results', [])
                candidates = []
                for v in results[:6]:
                    url = v.get('content')
                    v_title = v.get('title', '')
                    if url and any(d in url for d in ['youtube.com', 'youtu.be', 'dailymotion.com', 'vimeo.com']):
                        candidates.append({
                            "url": url,
                            "title": v_title,
                            "is_hindi": "hindi" in v_title.lower()
                        })
                if candidates:
                    if is_hindi:
                        candidates.sort(key=lambda x: x["is_hindi"], reverse=True)
                    best = candidates[0]
                    print(f"  🎬 Found Multi-Platform trailer via DDG: {best['title']} ({best['url']})")
                    return [c["url"] for c in candidates]
    except Exception as e:
        print(f"  ⚠️ Multi-platform video search notice: {e}")
    return []

def download_dailymotion_m3u8_direct(dm_url, target_path):
    """Extracts Dailymotion HLS manifest via curl_cffi player metadata API and saves MP4 via FFmpeg."""
    ffmpeg_exe = resolve_ffmpeg_exe()
    if not ffmpeg_exe:
        return False
    m = re.search(r'/video/([a-zA-Z0-9]+)', str(dm_url))
    if not m:
        return False
    vid = m.group(1)
    meta_url = f"https://www.dailymotion.com/player/metadata/video/{vid}"
    try:
        try:
            from curl_cffi import requests as cf_requests
            r = cf_requests.get(meta_url, impersonate="chrome", timeout=8)
        except Exception:
            r = requests.get(meta_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        if r.status_code != 200:
            return False
        data = r.json()
        if data.get("error"):
            print(f"  ⚠️ Dailymotion API blocked/error for {vid}: {data.get('error')}")
            return False
        qualities = data.get("qualities", {})
        stream_url = None
        for key in ["720", "480", "380", "auto", "1080"]:
            entries = qualities.get(key)
            if isinstance(entries, list) and entries:
                for entry in entries:
                    if entry.get("url"):
                        stream_url = entry["url"]
                        break
            if stream_url:
                break
        if not stream_url:
            return False

        # If master playlist is returned, select <=720p variant playlist when available
        try:
            if ".m3u8" in stream_url:
                try:
                    from curl_cffi import requests as cf_requests
                    mr = cf_requests.get(stream_url, impersonate="chrome", timeout=8)
                except Exception:
                    mr = requests.get(stream_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
                if mr.status_code == 200 and "#EXT-X-STREAM-INF" in mr.text:
                    lines = [ln.strip() for ln in mr.text.splitlines() if ln.strip()]
                    best_variant = None
                    best_res = 0
                    for idx, ln in enumerate(lines):
                        if ln.startswith("#EXT-X-STREAM-INF") and idx + 1 < len(lines) and not lines[idx + 1].startswith("#"):
                            rm = re.search(r'RESOLUTION=\d+x(\d+)', ln)
                            h_val = int(rm.group(1)) if rm else 480
                            var_url = urllib.parse.urljoin(stream_url, lines[idx + 1])
                            if h_val <= 720 and h_val >= best_res:
                                best_res = h_val
                                best_variant = var_url
                    if best_variant:
                        stream_url = best_variant
        except Exception:
            pass

        cmd = [
            ffmpeg_exe, "-nostdin", "-y", "-threads", "1",
            "-user_agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "-i", stream_url,
            "-t", "240",
            "-c", "copy", "-bsf:a", "aac_adtstoasc",
            "-movflags", "+faststart",
            str(target_path),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
        if res.returncode == 0 and target_path.exists() and target_path.stat().st_size > 100 * 1024:
            if target_path.stat().st_size <= 85 * 1024 * 1024:
                return True
        if target_path.exists():
            try: target_path.unlink()
            except Exception: pass
    except Exception as e:
        print(f"  ⚠️ Dailymotion direct HLS attempt failed ({vid}): {e}")
    return False

def extract_hd_preview_clip(source_video_path, target_path):
    """Guaranteed fallback: extracts a crisp 45s 720p Stereo AAC preview clip directly from downloaded movie."""
    if not source_video_path or not Path(source_video_path).exists():
        return False
    ffmpeg_exe = resolve_ffmpeg_exe()
    if not ffmpeg_exe:
        return False
    try:
        dur, _, _ = get_video_metadata(source_video_path)
        start_sec = min(300, max(25, int(dur * 0.12))) if dur and dur > 90 else 10
        cmd = [
            ffmpeg_exe, "-nostdin", "-y", "-threads", "1",
            "-ss", str(start_sec),
            "-i", str(source_video_path),
            "-t", "45",
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale='min(1280,iw)':-2",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
            "-c:a", "aac", "-b:a", "128k", "-ac", "2",
            "-movflags", "+faststart",
            str(target_path),
        ]
        print(f"  🎬 Generating 45s HD Movie Preview Clip fallback (start={start_sec}s)...")
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=90)
        if res.returncode == 0 and target_path.exists() and target_path.stat().st_size > 150 * 1024:
            size_mb = target_path.stat().st_size / (1024 * 1024)
            print(f"  ✅ HD Preview Clip generated cleanly: {size_mb:.1f} MB")
            return True
        print(f"  ⚠️ Preview clip FFmpeg failed (rc={res.returncode}): {res.stderr[-200:]}")
    except Exception as e:
        print(f"  ⚠️ Preview clip extraction notice: {e}")
    if target_path.exists():
        try: target_path.unlink()
        except Exception: pass
    return False

def download_official_trailer(movie, target_path):
    """
    Downloads official HD trailer across multiple platforms:
    1. Dailymotion API + Direct curl_cffi HLS / yt-dlp
    2. DuckDuckGo Multi-Platform Video Search via curl_cffi
    3. Cinemeta / IMDb Trailer metadata
    4. YouTube search with android_vr / ios / mweb / tv_embedded player clients
    """
    try:
        import yt_dlp
    except ImportError:
        yt_dlp = None

    title = movie.get("title", "")
    raw_title = movie.get("raw_title", "")
    year = movie.get("year", "")
    category = movie.get("category", "")
    trailer_key = movie.get("imdb", {}).get("trailer")

    clean = re.sub(r'[\{\[\(].*?[\}\]\)]', '', title)
    clean = re.split(r'\s+(?:Dual|Hindi|Audio|Movie|WEB-DL|HDRip|BluRay|HDTC|ESub)', clean, flags=re.IGNORECASE)[0].strip()

    is_hollywood = "Hollywood" in category or any(w in raw_title.lower() for w in ["dual", "english", "hollywood"])
    is_south = "South" in category or any(w in raw_title.lower() for w in ["south", "telugu", "tamil", "kannada", "malayalam"])
    is_hindi_needed = is_hollywood or is_south

    sources = []

    # 1. Dailymotion multi-candidate search (API + curl_cffi HLS)
    dm_urls = search_dailymotion_trailer(clean, year, is_hindi=is_hindi_needed)
    for u in dm_urls:
        if u not in sources:
            sources.append(u)

    # 2. Multi-platform video search (DuckDuckGo via curl_cffi)
    ddg_urls = search_ddg_video_trailer(clean, year, is_hindi=is_hindi_needed)
    if ddg_urls:
        for u in ddg_urls:
            if u not in sources:
                sources.append(u)

    # 3. Cinemeta / IMDb trailer key
    if trailer_key:
        tk_str = str(trailer_key)
        tk_url = tk_str if tk_str.startswith("http") else f"https://www.youtube.com/watch?v={tk_str}"
        if tk_url not in sources:
            sources.append(tk_url)

    # 4. YouTube search queries: Hindi trailer first for Hollywood/South, then official trailer
    if is_hindi_needed:
        if year:
            sources.append(f"ytsearch1:{clean} {year} official trailer hindi")
        sources.append(f"ytsearch1:{clean} official trailer hindi dubbed")
        sources.append(f"ytsearch1:{clean} official trailer hindi")
        sources.append(f"ytsearch1:{clean} hindi trailer")
    else:
        if year:
            sources.append(f"ytsearch1:{clean} {year} official trailer")
        sources.append(f"ytsearch1:{clean} official trailer")
        sources.append(f"ytsearch1:{clean} trailer")

    lang_label = "Hindi Dubbed" if is_hindi_needed else "Official"
    print(f"  🎬 Searching & downloading {lang_label} HD trailer for: {clean} ({year})...")

    ffmpeg_exe = resolve_ffmpeg_exe()
    base_ydl_opts = {
        'format': 'best[height<=720][ext=mp4]/bestvideo[height<=720]+bestaudio/best[height<=720]/best',
        'merge_output_format': 'mp4',
        'outtmpl': str(target_path),
        'max_filesize': 85 * 1024 * 1024,
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
        'socket_timeout': 10,
    }
    if ffmpeg_exe:
        base_ydl_opts['ffmpeg_location'] = str(Path(ffmpeg_exe).parent)

    cookie_file = Path("/tmp/youtube_cookies.txt")
    if not cookie_file.exists():
        cookie_file = Path("youtube_cookies.txt")
    if cookie_file.exists() and cookie_file.stat().st_size > 50:
        base_ydl_opts['cookiefile'] = str(cookie_file)

    for src in sources:
        # Fast direct curl_cffi HLS route for Dailymotion before invoking yt-dlp
        if "dailymotion.com" in src:
            if download_dailymotion_m3u8_direct(src, target_path):
                size_mb = target_path.stat().st_size / (1024 * 1024)
                print(f"  ✅ {lang_label} trailer downloaded via Dailymotion HLS: {size_mb:.1f} MB ({src[:50]})")
                return True

        if not yt_dlp:
            continue

        ydl_opts = dict(base_ydl_opts)
        if "youtube.com" in src or "youtu.be" in src or src.startswith("ytsearch"):
            ydl_opts['extractor_args'] = {
                'youtube': {
                    'player_client': ['android_vr', 'ios', 'mweb', 'tv_embedded'],
                }
            }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([src])
            found_file = target_path if target_path.exists() else None
            if not found_file:
                for alt in target_path.parent.glob(f"{target_path.stem}.*"):
                    if alt.is_file() and alt.stat().st_size > 100 * 1024:
                        found_file = alt
                        break
            if found_file and found_file.stat().st_size > 100 * 1024:
                size_mb = found_file.stat().st_size / (1024 * 1024)
                print(f"  ✅ {lang_label} trailer downloaded successfully: {size_mb:.1f} MB (Source: {src[:50]})")
                return True
        except Exception as e:
            print(f"  ⚠️ Trailer source attempt notice ({src[:45]}): {e}")
            for alt in target_path.parent.glob(f"{target_path.stem}.*"):
                try: alt.unlink()
                except Exception: pass
    return False

def format_trailer_caption(movie, main_post_link, is_preview_clip=False):
    title = movie.get("title", "Movie")
    raw_title = movie.get("raw_title", "")
    year = movie.get("year", "2024")
    category = movie.get("category", "HD Movie")
    imdb_data = movie.get("imdb", {})
    rating = imdb_data.get("rating", "7.5")
    genres = imdb_data.get("genres") or category
    cast = ", ".join(imdb_data.get("cast", [])) if imdb_data.get("cast") else None

    is_hollywood = "Hollywood" in category or any(w in raw_title.lower() for w in ["dual", "english", "hollywood"])
    is_south = "South" in category or any(w in raw_title.lower() for w in ["south", "telugu", "tamil", "kannada", "malayalam"])
    hdr_label = "Hindi Dubbed" if (is_hollywood or is_south) else "Official"
    clip_heading = f"{hdr_label} HD Movie Preview Clip" if is_preview_clip else f"{hdr_label} HD Trailer"

    caption = (
        f"🎬 <b>{clip_heading}: {title} ({year})</b>\n\n"
        f"⭐ <b>IMDb:</b> ★ {rating}/10 | <b>Category:</b> {category}\n"
        f"🎭 <b>Genres:</b> {genres}\n"
    )
    if cast:
        caption += f"👥 <b>Starring:</b> {cast}\n"

    caption += (
        f"\n🔥 <b>Full Movie hamare Main Channel par upload ho chuki hai!</b>\n\n"
        f"📥 <b>Full Movie Dekhne / Download Karne Ke Liye Yahan Click Karein:</b>\n"
        f"👉 <a href=\"{main_post_link}\"><b>Click Here To Download Full Movie</b></a>\n\n"
        f"📢 <b>Join Main Movie Channel:</b>\n"
        f"🔗 <a href=\"{CHANNEL_LINK}\"><b>{CHANNEL_LINK}</b></a>"
    )
    return caption

async def post_official_trailer_to_promo(client, trailer_chat, main_chat, main_msg_id, movie, thumb_path, work_dir, source_video_path=None):
    """Uploads official trailer (or 45s HD movie preview clip fallback) to Promo Channel."""
    temp_trailer = work_dir / f"{movie['slug']}_official_trailer.mp4"
    try:
        # Calculate main post direct URL
        main_chat_str = str(main_chat)
        if main_chat_str.startswith("-100"):
            clean_id = main_chat_str[4:]
            main_post_link = f"https://t.me/c/{clean_id}/{main_msg_id}"
        elif main_chat_str.startswith("@"):
            main_post_link = f"https://t.me/{main_chat_str[1:]}/{main_msg_id}"
        else:
            main_post_link = CHANNEL_LINK

        used_preview_clip = False
        success = download_official_trailer(movie, temp_trailer)
        found_trailer = temp_trailer if temp_trailer.exists() else None
        if not found_trailer:
            for alt in temp_trailer.parent.glob(f"{temp_trailer.stem}.*"):
                if alt.is_file() and alt.stat().st_size > 100 * 1024:
                    found_trailer = alt
                    break

        if (not success or not found_trailer) and source_video_path:
            if extract_hd_preview_clip(source_video_path, temp_trailer):
                success = True
                found_trailer = temp_trailer
                used_preview_clip = True

        if not success or not found_trailer:
            print(f"  ⚠️ Could not obtain official trailer or preview clip for {movie['title']}. Skipping promo post.")
            return None

        caption = format_trailer_caption(movie, main_post_link, is_preview_clip=used_preview_clip)
        print(f"  📢 Posting official trailer to Promo Channel ({trailer_chat})...")
        
        t_dur, t_w, t_h = get_video_metadata(found_trailer)
        trailer_attributes = [
            DocumentAttributeVideo(
                duration=t_dur if t_dur > 0 else 120,
                w=t_w if t_w > 0 else 1280,
                h=t_h if t_h > 0 else 720,
                supports_streaming=True
            )
        ]

        trailer_input = await fast_upload_file(client, str(found_trailer), max_workers=2)
        promo_msg = await client.send_file(
            trailer_chat,
            trailer_input,
            caption=caption,
            parse_mode="html",
            thumb=thumb_path if thumb_path and Path(thumb_path).exists() else None,
            supports_streaming=True,
            attributes=trailer_attributes
        )
        print(f"  ⭐ Official trailer successfully posted to Promo Channel! (Message ID: {promo_msg.id})")
        return promo_msg.id
    except Exception as e:
        print(f"  ⚠️ Failed to post official trailer to promo channel: {e}")
        return None
    finally:
        for alt in temp_trailer.parent.glob(f"{temp_trailer.stem}.*"):
            try: alt.unlink()
            except Exception: pass

def interleave_latest_and_mid(items):
    """Prioritizes NEW releases (2026 -> 2025 -> 2024) with light variety inside the same year; older movies only as fallback."""
    recent_2026 = [m for m in items if int(m.get("year_num") or 0) >= 2026]
    recent_2025 = [m for m in items if int(m.get("year_num") or 0) == 2025]
    recent_2024 = [m for m in items if int(m.get("year_num") or 0) == 2024]
    older = [m for m in items if int(m.get("year_num") or 0) < 2024]
    random.shuffle(recent_2026)
    random.shuffle(recent_2025)
    random.shuffle(recent_2024)
    return recent_2026 + recent_2025 + recent_2024 + older

def build_balanced_candidate_pool(bolly_candidates, south_candidates, holly_candidates):
    """
    Balances category order dynamically based on recent website posts (data/movies.json)
    so Bollywood, Hollywood Dual Audio, and South Hindi Dubbed rotate equally!
    """
    cat_counts = {"Bollywood": 0, "Hollywood": 0, "South Hindi Dubbed": 0}
    last_cat = None
    if MOVIES_FILE.exists():
        try:
            with open(MOVIES_FILE, "r", encoding="utf-8") as f:
                recent = json.load(f)[:12]
            for idx, m in enumerate(recent):
                cats_str = " ".join(m.get("categories") or []).lower()
                if "hollywood" in cats_str:
                    cat_name = "Hollywood"
                elif "south" in cats_str:
                    cat_name = "South Hindi Dubbed"
                else:
                    cat_name = "Bollywood"
                cat_counts[cat_name] += 1
                if idx == 0:
                    last_cat = cat_name
        except Exception:
            pass

    mixed_map = {
        "Hollywood": interleave_latest_and_mid(holly_candidates),
        "South Hindi Dubbed": interleave_latest_and_mid(south_candidates),
        "Bollywood": interleave_latest_and_mid(bolly_candidates),
    }

    # Rotate starting category: prioritize least-recently-posted / underrepresented categories!
    ordered_cats = sorted(
        ["Hollywood", "South Hindi Dubbed", "Bollywood"],
        key=lambda c: (cat_counts.get(c, 0), 1 if c == last_cat else 0)
    )
    print(f"📊 Recent Catalog Mix (Last 12): {cat_counts} | Next Priority Order: {' -> '.join(ordered_cats)}")

    queues = [mixed_map[c] for c in ordered_cats if mixed_map[c]]
    pool = []
    q_idx = 0
    while any(queues) and len(pool) < 400:
        q = queues[q_idx % len(queues)]
        if q:
            pool.append(q.pop(0))
        q_idx += 1
    return pool

async def main():
    parser = argparse.ArgumentParser(description="BollyHub Telegram Cloud Movie Uploader")
    parser.add_argument("--slug", help="Movie slug to upload")
    parser.add_argument("--auto", action="store_true", help="Auto-rotate balanced across all categories (Bollywood, South, Hollywood Dual Audio)")
    parser.add_argument("--latest", action="store_true", help="Upload the latest verified movie")
    parser.add_argument("--all", action="store_true", help="Upload all unposted movies sequentially")
    parser.add_argument("--chat", help="Target channel ID (e.g. -100...) or @channel_username")
    parser.add_argument("--trailer-chat", help="Promo / Trailer channel ID (e.g. -100...)")
    parser.add_argument("--limit", type=int, default=1, help="Target number of SUCCESSFUL uploads (Default: 1)")
    parser.add_argument("--scheduled", action="store_true", help="Enforce daily dual-channel auto-pilot limits")
    parser.add_argument("--daily-limit", type=int, default=35, help="Max total auto uploads per day IST (Default: 35 = 5 Main + 30 Storage)")
    parser.add_argument("--main-limit", type=int, default=5, help="Max showcase uploads to Main Channel per day IST (Default: 5)")
    parser.add_argument("--storage-limit", type=int, default=30, help="Max archive uploads to Storage Channel per day IST (Default: 30)")
    parser.add_argument("--main-only", action="store_true", help="Upload only to Main Channel (skip Storage & Trailer channels)")
    parser.add_argument("--dump-candidates", help="Internal low-RAM helper: dump top candidate pool JSON and exit")
    args = parser.parse_args()

    def _build_candidates_in_proc(max_keep=120):
        categorized_movies = load_all_categorized_movies()
        bolly_all = categorized_movies.get("Bollywood", [])
        south_all = categorized_movies.get("South Hindi Dubbed", [])
        holly_all = categorized_movies.get("Hollywood", [])

        total_pool = len(bolly_all) + len(south_all) + len(holly_all)
        print(f"📚 Total Fresh Latest HD Movies in Catalog Pool: {total_pool}")
        print(f"   • Bollywood (2024-2026): {len(bolly_all)}")
        print(f"   • South Hindi Dubbed (2024-2026): {len(south_all)}")
        print(f"   • Hollywood Dual Audio (2024-2026): {len(holly_all)}")

        posted = load_posted()
        skipped = load_skipped()
        mem_lim = get_container_mem_limit_mb()
        if mem_lim and mem_lim <= 600:
            deferred = load_large_deferred()
            skipped |= deferred
        print(f"✅ Already uploaded: {len(posted)} movies | 🚫 Skipped dead links: {len(skipped)}")

        bolly_candidates = [m for m in bolly_all if m["slug"] not in posted and m["slug"] not in skipped]
        south_candidates = [m for m in south_all if m["slug"] not in posted and m["slug"] not in skipped]
        holly_candidates = [m for m in holly_all if m["slug"] not in posted and m["slug"] not in skipped]

        pool = []
        if args.slug:
            raw_input = args.slug.strip()
            all_movies = bolly_all + south_all + holly_all
            pool = smart_search_and_resolve_movie(raw_input, all_movies)
        elif args.latest:
            bolly_mix = interleave_latest_and_mid(bolly_candidates)
            south_mix = interleave_latest_and_mid(south_candidates)
            holly_mix = interleave_latest_and_mid(holly_candidates)
            max_len = max(len(bolly_mix), len(south_mix), len(holly_mix), 1)
            for i in range(max_len):
                if i < len(holly_mix): pool.append(holly_mix[i])
                if i < len(south_mix): pool.append(south_mix[i])
                if i < len(bolly_mix): pool.append(bolly_mix[i])
        else:
            pool = build_balanced_candidate_pool(bolly_candidates, south_candidates, holly_candidates)
        if not args.slug and len(pool) > max_keep:
            pool = pool[:max_keep]
        return pool

    if args.dump_candidates:
        pool_out = _build_candidates_in_proc(max_keep=150)
        Path(args.dump_candidates).write_text(json.dumps(pool_out, ensure_ascii=False), encoding="utf-8")
        return

    if args.scheduled and not args.slug:
        stats = load_daily_stats()
        main_done = int(stats.get("main_count", 0))
        storage_done = int(stats.get("storage_count", 0))
        rem_main = max(0, args.main_limit - main_done)
        rem_storage = max(0, args.storage_limit - storage_done)
        remaining_today = rem_main + rem_storage
        if remaining_today <= 0:
            print(f"✅ Daily quota complete for {stats['date']} (Main: {main_done}/{args.main_limit}, Storage: {storage_done}/{args.storage_limit}). Manual runs still work anytime!")
            return
        if args.limit > remaining_today:
            args.limit = remaining_today
        print(f"📅 Daily Quota ({stats['date']} IST): Main {main_done}/{args.main_limit} | Storage {storage_done}/{args.storage_limit} | Target this run: {args.limit}")

    if not API_ID or not API_HASH:
        print("❌ Error: TELEGRAM_API_ID and TELEGRAM_API_HASH are required for MTProto 2GB uploads!")
        sys.exit(1)

    target_chat = args.chat or CHAT_ID
    if not target_chat:
        print("❌ Error: Target Chat ID / Channel Username is required!")
        sys.exit(1)

    try:
        if str(target_chat).startswith("-100") or str(target_chat).startswith("-"):
            target_chat = int(target_chat)
    except ValueError:
        pass

    main_only_mode = bool(args.main_only or (args.scheduled and args.storage_limit <= 0))
    trailer_chat = None if main_only_mode else (args.trailer_chat or TRAILER_CHAT_ID)
    try:
        if trailer_chat and (str(trailer_chat).startswith("-100") or str(trailer_chat).startswith("-")):
            trailer_chat = int(trailer_chat)
    except ValueError:
        pass

    # Load candidate pool via 2s isolated helper subprocess so 24MB catalog JSON heap dies completely before download/upload!
    candidate_pool = []
    if not args.slug and not args.all:
        cand_tmp = Path(f"/tmp/bh_cands_{os.getpid()}.json") if os.path.exists("/tmp") else (DATA_DIR / f".tmp_cands_{os.getpid()}.json")
        try:
            helper_cmd = [sys.executable, "-u", __file__, "--dump-candidates", str(cand_tmp)]
            if args.latest:
                helper_cmd.append("--latest")
            h_res = subprocess.run(helper_cmd, timeout=90)
            if h_res.returncode == 0 and cand_tmp.exists():
                candidate_pool = json.loads(cand_tmp.read_text(encoding="utf-8"))
        except Exception as he:
            print(f"  ⚠️ Candidate helper notice: {he}")
        finally:
            if cand_tmp.exists():
                try: cand_tmp.unlink()
                except Exception: pass

    if not candidate_pool:
        candidate_pool = _build_candidates_in_proc(max_keep=max(args.limit * 80, 150))

    if not candidate_pool:
        print("🎉 No pending candidates left to process!")
        return

    free_unused_ram()

    print("===============================================================")
    print("🚀 BOLLYHUB TELEGRAM CLOUD MOVIE UPLOADER (MTPROTO 2GB)")
    print(f"🎯 Target Successful Uploads: {args.limit}")
    print(f"📌 Target Channel: {target_chat}")
    print("===============================================================")

    # Initialize Telethon Client with bot-ID-keyed StringSession in /tmp
    sess_cache_paths = [
        Path(f"/tmp/bollyhub_cloud_session_{BOT_TOKEN_ID}.txt"),
        Path(f"/tmp/bollyhub_tg_session_{BOT_TOKEN_ID}.txt"),
        Path(__file__).resolve().parent / f".cloud_uploader_session_{BOT_TOKEN_ID}",
    ]
    cached_session_str = (
        os.environ.get("BOLLY_TG_SESSION")
        or os.environ.get("TG_SHARED_STRING_SESSION")
        or ""
    ).strip()
    if not cached_session_str:
        for sp in sess_cache_paths:
            try:
                if sp.exists():
                    val = sp.read_text(encoding="utf-8").strip()
                    if val:
                        cached_session_str = val
                        break
            except Exception:
                pass

    client = TelegramClient(StringSession(cached_session_str), int(API_ID), API_HASH)
    client.flood_sleep_threshold = 60
    authed = False
    try:
        await client.connect()
        if await client.is_user_authorized():
            authed = True
        else:
            for auth_attempt in range(2):
                try:
                    await client.start(bot_token=BOT_TOKEN)
                    authed = True
                    break
                except FloodWaitError as fw:
                    wait_s = int(getattr(fw, "seconds", 60)) + 10
                    if auth_attempt == 0 and wait_s <= 180:
                        print(f"⏳ Telegram bot login FloodWait: waiting {wait_s}s before retrying...")
                        await asyncio.sleep(wait_s)
                    else:
                        print(f"⏳ Telegram bot login FloodWait active ({wait_s}s remaining). Exiting cleanly instead of hammering login API.")
                        await client.disconnect()
                        return
    except FloodWaitError as fw:
        wait_s = int(getattr(fw, "seconds", 60)) + 10
        print(f"⏳ Telegram FloodWait active ({wait_s}s). Exiting cleanly so cooldown finishes naturally.")
        return

    if authed:
        try:
            saved_s = StringSession.save(client.session)
            if saved_s:
                for sp in sess_cache_paths[:1]:
                    try:
                        sp.write_text(saved_s, encoding="utf-8")
                    except Exception:
                        pass
        except Exception:
            pass
    print("✅ Telegram MTProto Bot Client Authenticated!")

    work_dir = Path(__file__).resolve().parent / "temp_cloud_movies"
    work_dir.mkdir(parents=True, exist_ok=True)

    target_limit = args.limit
    if args.slug:
        already_posted_slugs = load_posted()
        before_len = len(candidate_pool)
        candidate_pool = [m for m in candidate_pool if m.get("slug") not in already_posted_slugs]
        if before_len != len(candidate_pool):
            print(f"  ⏭️ Skipped {before_len - len(candidate_pool)} already-posted episode(s)/movie(s). Remaining: {len(candidate_pool)}")
        if not candidate_pool:
            print("🎉 All matching episodes/movies are already posted!")
            return
    if args.slug and len(candidate_pool) > args.limit:
        print(f"  🎬 Web Series / Multi-Episode query detected: Expanding upload target from {args.limit} to all {len(candidate_pool)} episodes!")
        target_limit = len(candidate_pool)

    successful_uploads = 0
    max_attempts = max(target_limit * 80, 150)
    attempt_count = 0
    blocked_streak = 0

    for movie in candidate_pool:
        if successful_uploads >= target_limit:
            break
        if attempt_count >= max_attempts:
            print(f"⚠️ Reached max attempt limit ({max_attempts}). Stopping.")
            break
        if blocked_streak >= 10 and successful_uploads == 0:
            print("⚠️ Stopped early: 10 consecutive movies returned HTTP 403/Cloudflare on this server IP.")
            break

        attempt_count += 1
        slug = movie.get("slug")
        title = movie.get("title")
        year = movie.get("year")
        category = movie.get("category")
        fastdl_url = movie.get("fastdlUrl") or movie.get("fastdlPagesUrl")

        if not args.slug:
            live_posted = load_posted()
            live_tg_hashes = set(load_telegram_state().get("hashes") or [])
            nkey_chk = normalize_movie_key(title or slug, str(year or ""))
            if slug in live_posted or _hash10(slug) in live_tg_hashes or (nkey_chk and _hash10(nkey_chk) in live_tg_hashes):
                print(f"  ⏭️ Duplicate guard caught already-posted movie: {title} ({slug}). Skipping...")
                continue

        print(f"\n[Attempt {attempt_count} | Goal: {successful_uploads}/{target_limit}] [{category} - {year}] {title} ({slug})")

        if not fastdl_url:
            print(f"  ⚠️ No FastDL URL found, marking skipped.")
            save_skipped(slug)
            continue

        # Dynamic IMDb & Official HD Poster Enrichment
        if not movie.get("poster_url") or not movie.get("imdb", {}).get("rating"):
            live_meta = get_imdb_meta(movie["title"], movie.get("year", ""))
            if live_meta:
                print(f"  🌟 IMDb Enriched: {live_meta['title']} ({live_meta['year']}) | ★ {live_meta['rating']}")
                if live_meta.get("poster_url"):
                    movie["poster_url"] = live_meta["poster_url"]
                elif live_meta.get("background_url"):
                    movie["poster_url"] = live_meta["background_url"]
                movie_imdb = movie.setdefault("imdb", {})
                if live_meta.get("rating"): movie_imdb["rating"] = live_meta["rating"]
                if live_meta.get("genres"): movie_imdb["genres"] = live_meta["genres"]
                if live_meta.get("director"): movie_imdb["director"] = live_meta["director"]
                if live_meta.get("cast"): movie_imdb["cast"] = live_meta["cast"]
                if live_meta.get("summary"): movie_imdb["summary"] = live_meta["summary"]
                if live_meta.get("background_url"): movie_imdb["background_url"] = live_meta["background_url"]
                if live_meta.get("trailer"): movie_imdb["trailer"] = live_meta["trailer"]

        # Fallback to authentic source website cover from bollyspice.in
        if not movie.get("poster_url"):
            spice_cover = fetch_bollyspice_cover(movie["title"])
            if spice_cover:
                print(f"  🌐 Found source website poster from BollySpice: {spice_cover[:70]}...")
                movie["poster_url"] = spice_cover

        global LAST_RESOLVE_BLOCKED
        LAST_RESOLVE_BLOCKED = False

        # 1. Resolve Google CDN direct URL
        direct_url = resolve_direct_link(fastdl_url)
        if not direct_url and movie.get("fastdlPagesUrl") and movie["fastdlPagesUrl"] != fastdl_url:
            direct_url = resolve_direct_link(movie["fastdlPagesUrl"])

        if not direct_url and movie.get("fallbackUrls"):
            for fb_url in movie["fallbackUrls"]:
                print(f"  🔄 Trying alternative quality link: {fb_url[:65]}...")
                direct_url = resolve_direct_link(fb_url)
                if direct_url:
                    break

        if not direct_url:
            if LAST_RESOLVE_BLOCKED:
                blocked_streak += 1
                print(f"  ⚠️ Host blocked resolver (HTTP 403/Cloudflare). Not marking skipped permanently; trying next movie...")
            else:
                blocked_streak = 0
                print(f"  ❌ CDN direct link could not be resolved. Marking as broken & auto-trying next movie...")
                save_skipped(slug)
            continue
        blocked_streak = 0

        temp_video = work_dir / f"{slug}.mp4"
        temp_thumb = work_dir / f"{slug}_thumb.jpg"

        try:
            # 2. Prepare Thumbnail (Real Movie Poster, Backdrop, or Source Website Cover)
            thumb_path = None
            if movie.get("poster_url"):
                print(f"  🖼️ Fetching HD poster: {movie['poster_url'][:70]}...")
                thumb_path = download_thumbnail(movie["poster_url"], temp_thumb)

            if not thumb_path and movie.get("imdb", {}).get("background_url"):
                bg_url = movie["imdb"]["background_url"]
                print(f"  🖼️ Fetching IMDb backdrop image: {bg_url[:70]}...")
                thumb_path = download_thumbnail(bg_url, temp_thumb)
                if thumb_path:
                    movie["poster_url"] = bg_url

            if not thumb_path:
                spice_cover = fetch_bollyspice_cover(movie["title"])
                if spice_cover:
                    print(f"  🖼️ Fetching BollySpice source cover: {spice_cover[:70]}...")
                    thumb_path = download_thumbnail(spice_cover, temp_thumb)
                    if thumb_path:
                        movie["poster_url"] = spice_cover

            if not thumb_path and DEFAULT_THUMB.exists():
                print("  ⚠️ All poster sources failed. Using default channel logo.")
                try:
                    from PIL import Image
                    img = Image.open(str(DEFAULT_THUMB)).convert('RGB')
                    img.thumbnail((320, 320), Image.Resampling.LANCZOS)
                    img.save(str(temp_thumb), 'JPEG', quality=85, optimize=True)
                    thumb_path = str(temp_thumb)
                except Exception:
                    thumb_path = str(DEFAULT_THUMB)

            # 3. High-Speed Download with HTTP Error Check
            download_success = download_file(direct_url, temp_video)
            if not download_success:
                if LAST_DOWNLOAD_DEFERRED:
                    print(f"  ⏭️ Deferred large movie ({title}) so 512 MB Render worker stays fast. Auto-trying next movie...")
                    save_large_deferred(slug)
                else:
                    print(f"  ⚠️ Skipping dead link ({title}) & saving to skipped catalog. Auto-trying next movie...")
                    save_skipped(slug)
                continue

            # STRICT 720p HD VERIFICATION: Inspect actual video stream dimensions
            v_dur, v_w, v_h = get_video_metadata(temp_video)
            print(f"  🎬 Downloaded Video Dimensions: {v_w}x{v_h} | Duration: {v_dur}s")
            # If height is below 700 and width is below 1200, it's 480p or 360p SD!
            if v_h < 700 and v_w < 1200:
                print(f"  ❌ REJECTED: Video resolution ({v_w}x{v_h}) is 480p SD! User policy strictly enforces 720p HD. Skipping movie.")
                if temp_video.exists():
                    temp_video.unlink()
                save_skipped(slug)
                continue

            # 4. WEB AUDIO OPTIMIZATION & DUAL-AUDIO ROUTING
            # If video has Dual Audio (Hindi + English/Tamil/Telugu/etc.):
            # - Primary Hindi stream is uploaded to Main Channel (target_chat)
            # - Secondary Language stream is uploaded to Trailer Channel (trailer_chat)
            # - Website player receives both streams for seamless language switching!
            ffmpeg_exe = resolve_ffmpeg_exe()
            audio_streams = probe_audio_streams(temp_video)
            num_audio = len(audio_streams)
            is_dual_audio = num_audio >= 2 or "dual" in title.lower() or "dual" in category.lower()

            print(f"  🔊 Detected Audio Streams: {num_audio} | Dual Audio Eligible: {is_dual_audio}")

            upload_video_path = temp_video
            web_hindi_video = temp_video.with_suffix('.web_hin.mp4')
            web_sec_video = temp_video.with_suffix('.web_sec.mp4')

            hindi_idx = 0
            sec_idx = 1
            sec_lang_key = "english"
            ordered_tracks = []  # [(stream_idx, lang_key), ...]

            def _map_lang_key(st, pos):
                lang = (st.get("tags", {}).get("language") or "").lower()
                st_title = (st.get("tags", {}).get("title") or "").lower()
                if lang in ["hin", "hi"] or "hindi" in st_title:
                    return "hindi"
                if lang in ["eng", "en"] or "english" in st_title:
                    return "english"
                if lang in ["tam", "ta"] or "tamil" in st_title:
                    return "tamil"
                if lang in ["tel", "te"] or "telugu" in st_title:
                    return "telugu"
                if lang in ["mal", "ml"] or "malayalam" in st_title:
                    return "malayalam"
                if lang in ["kan", "kn"] or "kannada" in st_title:
                    return "kannada"
                if lang in ["kor", "ko"] or "korean" in st_title:
                    return "korean"
                if lang in ["jpn", "ja"] or "japanese" in st_title:
                    return "japanese"
                if pos == 0:
                    return "hindi"
                if "tamil" in title.lower(): return "tamil"
                if "telugu" in title.lower(): return "telugu"
                if "malayalam" in title.lower(): return "malayalam"
                if "kannada" in title.lower(): return "kannada"
                return f"audio{pos + 1}" if pos > 1 else "english"

            if num_audio >= 1:
                seen_langs = set()
                mapped = []
                for i, st in enumerate(audio_streams):
                    lk = _map_lang_key(st, i)
                    if lk in seen_langs:
                        continue
                    seen_langs.add(lk)
                    mapped.append((i, lk))
                # Ensure Hindi (if present) comes first as primary track
                hin_pair = next((p for p in mapped if p[1] == "hindi"), None)
                if hin_pair:
                    hindi_idx = hin_pair[0]
                    ordered_tracks = [hin_pair] + [p for p in mapped if p[0] != hindi_idx]
                else:
                    ordered_tracks = mapped
                    hindi_idx = ordered_tracks[0][0] if ordered_tracks else 0
                if len(ordered_tracks) >= 2:
                    sec_idx, sec_lang_key = ordered_tracks[1]
            primary_lang_key = ordered_tracks[0][1] if ordered_tracks else "hindi"

            # Decide target channel for this movie (5/day Main Showcase + 30/day Bollyhub Private Storage)
            active_role = "main"
            active_primary_chat = target_chat
            active_prefix = ""
            active_ch_link = CHANNEL_LINK
            if args.scheduled and not args.slug:
                cur_stats = load_daily_stats()
                if int(cur_stats.get("main_count", 0)) >= args.main_limit and STORAGE_CHAT_ID:
                    active_role = "storage"
                    active_primary_chat = int(STORAGE_CHAT_ID)
                    active_prefix = "s"
                    active_ch_link = STORAGE_CHANNEL_LINK

            # 4A. Optimize Hindi-Primary MP4 (use -c:a copy whenever track is already Stereo AAC -> 5s instead of 15m!)
            if ffmpeg_exe:
                try:
                    hindi_ok = num_audio > hindi_idx and is_track_web_ready_aac(audio_streams[hindi_idx])
                    sec_ok = num_audio > sec_idx and is_track_web_ready_aac(audio_streams[sec_idx])
                    if num_audio >= 2:
                        if hindi_ok and sec_ok:
                            print(f"  ⚡ Fast-Remuxing Dual-Audio MP4 (Track {hindi_idx} & {sec_idx} already Stereo AAC -> copy + FastStart)...")
                            audio_flags = ["-c:a", "copy"]
                        else:
                            print(f"  ⚡ Optimizing {primary_lang_key.title()}-Primary MP4 (Track {hindi_idx} -> Web Stereo AAC + FastStart)...")
                            audio_flags = [
                                "-c:a:0", "copy" if hindi_ok else "aac",
                                *([] if hindi_ok else ["-b:a:0", "128k", "-ac:a:0", "2"]),
                                "-c:a:1", "copy" if sec_ok else "aac",
                                *([] if sec_ok else ["-b:a:1", "128k", "-ac:a:1", "2"]),
                            ]
                        cmd_hin = [
                            ffmpeg_exe, "-nostdin", "-loglevel", "warning", "-y", "-threads", "1", "-i", str(temp_video),
                            "-map", "0:v:0",
                            "-map", f"0:a:{hindi_idx}",
                            "-map", f"0:a:{sec_idx}",
                            "-sn", "-dn",
                            "-c:v", "copy",
                            *audio_flags,
                            "-disposition:a:0", "default",
                            "-disposition:a:1", "0",
                            "-max_muxing_queue_size", "512",
                            "-movflags", "+faststart",
                            "-f", "mp4",
                            str(web_hindi_video)
                        ]
                    else:
                        single_ok = num_audio >= 1 and is_track_web_ready_aac(audio_streams[0])
                        if single_ok:
                            print("  ⚡ Fast-Remuxing single-track Stereo AAC MP4 (No audio re-encode -> copy + FastStart)...")
                            audio_flags = ["-c:a", "copy"]
                        else:
                            print(f"  ⚡ Optimizing {primary_lang_key.title()}-Primary MP4 (Track {hindi_idx} -> Web Stereo AAC + FastStart)...")
                            audio_flags = ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
                        cmd_hin = [
                            ffmpeg_exe, "-nostdin", "-loglevel", "warning", "-y", "-threads", "1", "-i", str(temp_video),
                            "-map", "0:v:0", "-map", "0:a?",
                            "-sn", "-dn",
                            "-c:v", "copy",
                            *audio_flags,
                            "-disposition:a:0", "default",
                            "-max_muxing_queue_size", "512",
                            "-movflags", "+faststart",
                            "-f", "mp4",
                            str(web_hindi_video)
                        ]
                    free_unused_ram()
                    res_hin = subprocess.run(cmd_hin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    drop_path_page_cache(temp_video)
                    drop_path_page_cache(web_hindi_video)
                    if res_hin.returncode == 0 and web_hindi_video.exists() and web_hindi_video.stat().st_size > 1024*1024:
                        upload_video_path = web_hindi_video
                        print(f"  ✅ {primary_lang_key.title()} MP4 Optimization complete! Size: {web_hindi_video.stat().st_size / (1024*1024):.1f} MB")
                    else:
                        print(f"  ⚠️ Primary FFmpeg stderr: {res_hin.stderr[-300:]}")
                except Exception as fe:
                    print(f"  ⚠️ Primary audio optimization notice: {fe}")

            # 5. Upload Primary Video to Active Target Channel (Main Showcase 5/day OR Storage Channel 30/day)
            msg_id = await upload_movie_to_telegram(client, active_primary_chat, movie, upload_video_path, thumb_path)
            if web_hindi_video.exists() and upload_video_path == web_hindi_video:
                try:
                    web_hindi_video.unlink()
                except Exception:
                    pass
            if msg_id:
                save_posted(slug)
                auto_total, today_total = increment_daily_stats(is_scheduled=bool(args.scheduled and not args.slug), channel_role=active_role)
                try:
                    cur_stats = load_daily_stats()
                    save_telegram_state(slug, title, str(year or ""), get_today_ist(), int(cur_stats.get("main_count") or 0))
                except Exception:
                    pass

                audio_streams_map = {
                    primary_lang_key: f"https://bollyhub-streamer.onrender.com/stream/{active_prefix}{msg_id}.mp4"
                }

                # 4B & 5B. Upload EVERY additional language track (English/Tamil/Telugu/Kannada/etc.) as Single-Track MP4 into Storage Channel!
                extra_target_chat = None if main_only_mode else (int(STORAGE_CHAT_ID) if STORAGE_CHAT_ID else trailer_chat)
                extra_prefix = "s" if STORAGE_CHAT_ID else "t"
                extra_posted_notes = []
                if ffmpeg_exe and len(ordered_tracks) >= 2 and extra_target_chat:
                    main_post_link = f"https://t.me/c/{str(active_primary_chat)[4:]}/{msg_id}" if str(active_primary_chat).startswith("-100") else active_ch_link
                    for extra_idx, extra_lang in ordered_tracks[1:]:
                        extra_file = temp_video.with_suffix(f".web_{extra_lang}.mp4")
                        try:
                            ex_ok = num_audio > extra_idx and is_track_web_ready_aac(audio_streams[extra_idx])
                            ex_audio_flags = ["-c:a", "copy"] if ex_ok else ["-c:a", "aac", "-b:a", "128k", "-ac", "2"]
                            print(f"  ⚡ {'Fast-Remuxing' if ex_ok else 'Optimizing'} {extra_lang.title()}-ONLY MP4 (Track {extra_idx} -> Single-Track Stereo AAC + FastStart)...")
                            cmd_ex = [
                                ffmpeg_exe, "-nostdin", "-loglevel", "warning", "-y", "-threads", "1", "-i", str(temp_video),
                                "-map", "0:v:0",
                                "-map", f"0:a:{extra_idx}",
                                "-sn", "-dn",
                                "-c:v", "copy",
                                *ex_audio_flags,
                                "-disposition:a:0", "default",
                                "-max_muxing_queue_size", "512",
                                "-movflags", "+faststart",
                                "-f", "mp4",
                                str(extra_file)
                            ]
                            free_unused_ram()
                            res_ex = subprocess.run(cmd_ex, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                            drop_path_page_cache(temp_video)
                            drop_path_page_cache(extra_file)
                            if res_ex.returncode == 0 and extra_file.exists() and extra_file.stat().st_size > 1024*1024:
                                print(f"  ✅ {extra_lang.title()}-Only MP4 complete! Size: {extra_file.stat().st_size / (1024*1024):.1f} MB")
                                ex_caption = (
                                    f"🎬 <b>{title}</b>\n"
                                    f"🎧 <b>Audio:</b> {extra_lang.title()} Track (Cloud Multi-Audio Feed)\n"
                                    f"⚡ <b>Format:</b> 720p HD • Web-FastStart AAC Stereo\n\n"
                                    f"📥 <b>Primary Movie Post:</b> {main_post_link}"
                                )
                                ex_msg_id = await upload_movie_to_telegram(client, extra_target_chat, movie, extra_file, thumb_path, caption=ex_caption)
                                if ex_msg_id:
                                    audio_streams_map[extra_lang] = f"https://bollyhub-streamer.onrender.com/stream/{extra_prefix}{ex_msg_id}.mp4"
                                    extra_posted_notes.append(f"{extra_lang.title()}: Msg {ex_msg_id}")
                                    print(f"  ✅ {extra_lang.title()} Stream stored in Storage Channel ({extra_target_chat})! Msg ID: {ex_msg_id}")
                            else:
                                print(f"  ⚠️ {extra_lang.title()} FFmpeg stderr: {res_ex.stderr[-300:]}")
                        except Exception as ue:
                            print(f"  ⚠️ {extra_lang.title()} track upload notice: {ue}")
                        finally:
                            if extra_file.exists():
                                try:
                                    extra_file.unlink()
                                except Exception:
                                    pass

                sync_movie_to_website_catalog(
                    movie,
                    msg_id,
                    active_primary_chat,
                    direct_url=direct_url,
                    audio_streams=audio_streams_map,
                    channel_link_override=active_ch_link,
                    stream_prefix=active_prefix,
                )
                successful_uploads += 1
                notes_str = (", " + ", ".join(extra_posted_notes)) if extra_posted_notes else ""
                print(f"  ⭐ Successfully posted [{successful_uploads}/{target_limit}] {title} -> {active_role.upper()} (Today IST Auto: {auto_total} | Primary Msg {msg_id}{notes_str})!")

                # 5C. Post Official HD Trailer to Promo / Trailer Channel! (Only for Main Showcase or Episode 1)
                if trailer_chat and active_role == "main" and (not movie.get("is_series") or movie.get("episode_num") == 1):
                    await post_official_trailer_to_promo(
                        client, trailer_chat, active_primary_chat, msg_id, movie, thumb_path, work_dir,
                        source_video_path=temp_video,
                    )
        except Exception as e:
            print(f"  ❌ Error processing {title}: {e}")
            save_skipped(slug)
        finally:
            if 'web_hindi_video' in locals() and web_hindi_video.exists():
                web_hindi_video.unlink()
            if 'web_sec_video' in locals() and web_sec_video.exists():
                web_sec_video.unlink()
            if temp_video.exists():
                temp_video.unlink()
            if temp_thumb.exists():
                temp_thumb.unlink()
            print("  🧹 Local temporary video cleaned up.")

        if successful_uploads < target_limit:
            print("Waiting 5 seconds before next attempt...")
            await asyncio.sleep(5)

    await client.disconnect()
    print("\n===============================================================")
    print(f"🎉 BATCH COMPLETE: Successfully uploaded {successful_uploads}/{target_limit} movie(s)/episode(s) to Telegram!")
    print("===============================================================")

if __name__ == "__main__":
    asyncio.run(main())
