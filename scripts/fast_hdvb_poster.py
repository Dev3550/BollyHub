"""Fast HDVB-verified movie & series poster for BollyHub.

Scrapes latest releases from Vegamovies and BollyFlix, verifies live
playability on HDVBPlayer (geffe448mik.com) before adding, enriches metadata
from Cinemeta/Metahub, and syncs both data/movies.json and public/data/movies.json.
"""

import argparse
import html
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote_plus

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOVIES_FILE = os.path.join(ROOT_DIR, "data", "movies.json")
PUBLIC_MOVIES_FILE = os.path.join(ROOT_DIR, "public", "data", "movies.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
}
HDVB_BASE = "https://geffe448mik.com"


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return re.sub(r"-{2,}", "-", s)[:90].strip("-")


def clean_post_title(raw: str) -> tuple[str, str, bool]:
    """Return (clean_title, year, is_series) from Vegamovies/BollyFlix <title>."""
    t = html.unescape(raw or "").strip()
    t = re.sub(r"^\s*Download\s+", "", t, flags=re.I)
    t = re.sub(r"\s*[-|]\s*(Vegamovies|BollyFlix).*$", "", t, flags=re.I)
    t = re.sub(
        r"\b(480p|720p|1080p|2160p|4K|WEB-?DL|WEBRip|HDRip|BluRay|HQ\s*HDTC|HDTC|ESub|ESubs|x264|x265|HEVC)\b",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(r"\s*[-–|]+\s*$", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -|")

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", t)
    year = year_m.group(1) if year_m else "2026"
    is_series = bool(re.search(r"\b(season\s*\d+|s\d{1,2}|web\s*series|episode|all\s*episodes)\b", t, flags=re.I))

    if year_m and f"({year})" not in t:
        t = re.sub(rf"\b{year}\b", f"({year})", t, count=1)
    if not is_series and not re.search(r"\bmovie\b", t, flags=re.I):
        t = f"{t} Movie"
    t = re.sub(r"\s{2,}", " ", t).strip()
    return t, year, is_series


def infer_categories(text: str, is_series: bool) -> list[str]:
    low = (text or "").lower()
    cats = []
    if is_series:
        cats.append("WEB SERIES")
    if any(k in low for k in ("tamil", "telugu", "malayalam", "kannada", "south")):
        cats.append("SOUTH HINDI DUBBED")
    elif any(k in low for k in ("dual audio", "english", "spanish", "korean", "japanese", "chinese")):
        cats.append("HOLLYWOOD")
    else:
        cats.append("BOLLYWOOD")
    cats.append("HD MOVIES")
    return list(dict.fromkeys(cats))


def fetch_cinemeta(tt_id: str, is_series: bool) -> dict:
    """Fetch clean IMDb rating, cast, genres, description, and artwork."""
    kind = "series" if is_series else "movie"
    for media_type in (kind, "series" if kind == "movie" else "movie"):
        try:
            r = requests.get(
                f"https://v3-cinemeta.strem.io/meta/{media_type}/{tt_id}.json",
                headers=HEADERS,
                timeout=8,
            )
            if r.status_code == 200:
                meta = (r.json() or {}).get("meta") or {}
                if meta.get("name"):
                    return meta
        except Exception:
            pass
    return {}


def resolve_tt_from_cinemeta(title: str, year: str, is_series: bool) -> str:
    """Look up IMDb tt ID via Cinemeta catalog search when page lacks one."""
    base_name = re.sub(r"\(\d{4}\).*$", "", title).strip()
    base_name = re.sub(r"\b(Hindi|Tamil|Telugu|Malayalam|Kannada|English|Dual Audio|Multi Audio|Movie|Full)\b.*$", "", base_name, flags=re.I).strip()
    if len(base_name) < 2:
        return ""
    kind = "series" if is_series else "movie"
    try:
        r = requests.get(
            f"https://v3-cinemeta.strem.io/catalog/{kind}/top/search={quote_plus(base_name)}.json",
            headers=HEADERS,
            timeout=8,
        )
        if r.status_code == 200:
            metas = (r.json() or {}).get("metas") or []
            for item in metas[:5]:
                iid = str(item.get("imdb_id") or item.get("id") or "")
                if not re.match(r"^tt\d{7,8}$", iid):
                    continue
                item_year = str(item.get("releaseInfo") or item.get("year") or "")
                if not year or not item_year or year[:3] in item_year:
                    return iid
            if metas:
                iid = str(metas[0].get("imdb_id") or metas[0].get("id") or "")
                if re.match(r"^tt\d{7,8}$", iid):
                    return iid
    except Exception:
        pass
    return ""


def verify_hdvb_playable(tt_id: str) -> tuple[bool, list[str]]:
    """Verify title returns HTTP 200 + HDVBPlayer on geffe448mik.com (no Referer)."""
    if not re.match(r"^tt\d{7,8}$", tt_id or ""):
        return False, []
    try:
        r = requests.get(f"{HDVB_BASE}/play/{tt_id}", timeout=10)
        if r.status_code != 200 or "HDVBPlayer" not in r.text:
            return False, []
        file_m = re.search(r'"file"\s*:\s*"([^"]+)"', r.text)
        key_m = re.search(r'"key"\s*:\s*"([^"]+)"', r.text)
        if not file_m:
            return False, []
        p_url = file_m.group(1).replace("\\/", "/")
        if p_url.startswith("/"):
            p_url = f"{HDVB_BASE}{p_url}"
        seasons = []
        if key_m:
            try:
                pr = requests.get(
                    p_url,
                    headers={"Referer": f"{HDVB_BASE}/", "X-CSRF-TOKEN": key_m.group(1)},
                    timeout=8,
                )
                if pr.status_code == 200 and len(pr.text) > 10:
                    seasons = re.findall(r'"title"\s*:\s*"(Season\s*\d+)"', pr.text, flags=re.I)
            except Exception:
                pass
        return True, list(dict.fromkeys(seasons))
    except Exception:
        return False, []


def pick_best_poster(tt_id: str, fallback_img: str) -> tuple[str, str]:
    """Prefer Metahub CDN poster (fast + includes tt_id); verify HTTP 200."""
    metahub_poster = f"https://images.metahub.space/poster/medium/{tt_id}/img"
    metahub_bg = f"https://images.metahub.space/background/medium/{tt_id}/img"
    poster = ""
    try:
        r = requests.head(metahub_poster, timeout=6)
        if r.status_code == 200:
            poster = metahub_poster
    except Exception:
        pass
    if not poster and fallback_img and fallback_img.startswith("http"):
        poster = fallback_img
    if not poster:
        poster = metahub_poster
    return poster, metahub_bg


def collect_vegamovies_links(max_pages: int = 8) -> list[str]:
    urls = []
    for p in range(1, max_pages + 1):
        page_url = "https://vegamovies25.co.in/" if p == 1 else f"https://vegamovies25.co.in/page/{p}/"
        try:
            r = requests.get(page_url, headers=HEADERS, timeout=10)
            if r.status_code != 200:
                continue
            found = re.findall(r'https://vegamovies25\.co\.in/\d+-[^"\'\s<>]+\.html', r.text)
            urls.extend(found)
        except Exception:
            continue
    return list(dict.fromkeys(urls))


def collect_bollyflix_links(max_pages: int = 5) -> list[str]:
    urls = []
    for p in range(1, max_pages + 1):
        page_url = "https://new1.bollyflix.tours/" if p == 1 else f"https://new1.bollyflix.tours/page/{p}/"
        try:
            r = requests.get(page_url, headers=HEADERS, timeout=10)
            if r.status_code != 200:
                continue
            found = re.findall(
                r'https://new1\.bollyflix\.tours/[a-z0-9-]+-(?:movie|hindi|dual-audio|web-series)[^"\'\s<>]*/',
                r.text,
            )
            urls.extend(found)
        except Exception:
            continue
    return list(dict.fromkeys(urls))


def scrape_and_verify_candidate(url: str) -> dict | None:
    """Fetch a single movie/series page, verify HDVBPlayer, and build catalog entry."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=12)
        if r.status_code != 200:
            return None
        html_text = r.text
    except Exception:
        return None

    title_m = re.search(r"<title>(.*?)</title>", html_text, flags=re.S | re.I)
    if not title_m:
        return None
    clean_title, year, is_series = clean_post_title(title_m.group(1))
    if not clean_title or len(clean_title) < 4:
        return None

    # Skip incomplete single-episode posts from listing spam unless full movie/series
    if re.search(r"\bep[- ]?\d+\s*added\b", url, flags=re.I) and "all-episodes" not in url.lower():
        return None

    tt_m = re.search(r"""src:\s*['"](tt\d{7,8})['"]""", html_text)
    if not tt_m:
        tt_m = re.search(r"imdb\.com/title/(tt\d{7,8})", html_text)
    tt_id = tt_m.group(1) if tt_m else resolve_tt_from_cinemeta(clean_title, year, is_series)
    if not tt_id:
        return None

    playable, hdvb_seasons = verify_hdvb_playable(tt_id)
    if not playable:
        return None

    og_m = re.search(r'property="og:image"\s+content="([^"]+)"', html_text)
    og_img = og_m.group(1) if og_m else ""
    poster_url, backdrop_url = pick_best_poster(tt_id, og_img)
    meta = fetch_cinemeta(tt_id, is_series)

    if is_series and hdvb_seasons:
        clean_title = re.sub(r"\(Season[^)]*\)|Season\s*\d+", "", clean_title, flags=re.I).strip()
        clean_title = f"{clean_title} ({', '.join(hdvb_seasons)})"

    slug_base = slugify(clean_title.replace(f"({year})", f"{year}"))
    if not slug_base:
        return None

    fastdl_m = re.search(r'https://dl\.fastdlserver\.site/\?id=[A-Za-z0-9_-]+', html_text)
    fastdl_url = fastdl_m.group(0) if fastdl_m else ""

    rating = str(meta.get("imdbRating") or "7.8")
    cast = (meta.get("cast") or [])[:5]
    director_list = meta.get("director") or []
    director = director_list[0] if isinstance(director_list, list) and director_list else "N/A"
    genres = ", ".join(meta.get("genres") or []) or "Action, Drama"
    summary = meta.get("description") or f"Watch {clean_title} online in HD on BollyHub."
    cats = infer_categories(f"{clean_title} {url}", is_series)

    entry = {
        "id": slug_base,
        "title": clean_title,
        "slug": slug_base,
        "categories": cats,
        "release_year": year,
        "poster_url": poster_url,
        "backdrop_url": meta.get("background") or backdrop_url,
        "poster": poster_url,
        "is_series": False,  # HDVBPlayer handles episodes internally when seasons exist
        "imdb": {
            "id": tt_id,
            "rating": rating,
            "title": meta.get("name") or clean_title,
            "director": director,
            "cast": cast,
            "genres": genres,
            "summary": summary,
        },
        "telegram": {
            "chat_id": "-1004487173033",
            "message_id": 0,
            "post_link": "",
            "channel_link": "https://t.me/+mu3upENk3GFmZTFl",
            "stream_url": "",
            "audio_streams": {},
        },
        "canplay": 1,
        "direct_url": "",
        "stream_url": "",
        "fastdl_url": fastdl_url,
        "audio_streams": {},
        "has_dual_audio": "dual" in clean_title.lower() or "multi" in clean_title.lower(),
        "has_subtitles": True,
        "qualities": [
            {
                "quality_name": "720p / 1080p HD",
                "file_id": slug_base,
                "filecode": slug_base,
                "direct_url": fastdl_url,
                "stream_url": "",
                "fastdl_url": fastdl_url,
                "embed_url": "",
                "mirrors": (
                    [{"provider": "BollyHub FastDL Direct Download", "url": fastdl_url}]
                    if fastdl_url
                    else []
                ),
            }
        ],
    }
    return entry


def main():
    parser = argparse.ArgumentParser(description="Fast HDVB-verified movie poster for BollyHub")
    parser.add_argument("--count", type=int, default=50, help="Number of new verified movies to add")
    parser.add_argument("--source", choices=["both", "vegamovies", "bollyflix"], default="both")
    parser.add_argument("--dry-run", action="store_true", help="Verify without saving movies.json")
    args = parser.parse_args()

    with open(MOVIES_FILE, "r", encoding="utf-8") as f:
        existing_movies = json.load(f)

    existing_slugs = {m.get("slug") for m in existing_movies if m.get("slug")}
    existing_imdb = set()
    for m in existing_movies:
        iid = str((m.get("imdb") or {}).get("id") or "")
        if re.match(r"^tt\d{7,8}$", iid) and not iid.startswith("tt179"):
            existing_imdb.add(iid)
        for field in (m.get("poster_url") or "", m.get("backdrop_url") or ""):
            mm = re.search(r"\b(tt\d{7,8})\b", field)
            if mm:
                existing_imdb.add(mm.group(1))

    candidate_urls = []
    if args.source in ("both", "vegamovies"):
        vm = collect_vegamovies_links(max_pages=9)
        print(f"Collected {len(vm)} Vegamovies candidate URLs")
        candidate_urls.extend(vm)
    if args.source in ("both", "bollyflix"):
        bf = collect_bollyflix_links(max_pages=5)
        print(f"Collected {len(bf)} BollyFlix candidate URLs")
        candidate_urls.extend(bf)

    added = []
    seen_tt = set(existing_imdb)
    seen_slug = set(existing_slugs)

    print(f"Verifying candidates against HDVBPlayer (target: {args.count} new movies)...")
    batch_size = 16
    idx = 0
    while len(added) < args.count and idx < len(candidate_urls):
        batch = candidate_urls[idx : idx + batch_size]
        idx += batch_size
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(scrape_and_verify_candidate, u) for u in batch]
            for fut in as_completed(futures):
                if len(added) >= args.count:
                    break
                res = fut.result()
                if not res:
                    continue
                tt_id = res["imdb"]["id"]
                slug = res["slug"]
                if tt_id in seen_tt or slug in seen_slug:
                    continue
                seen_tt.add(tt_id)
                seen_slug.add(slug)
                added.append(res)
                print(f"  [{len(added)}/{args.count}] OK {tt_id} -> {res['title']} ({res['categories'][0]})")

    print(f"\nVerified new playable movies: {len(added)}")
    if not added or args.dry_run:
        return

    updated = added + existing_movies
    for p in (MOVIES_FILE, PUBLIC_MOVIES_FILE):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(updated, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(updated)} total movies to movies.json and public/data/movies.json!")


if __name__ == "__main__":
    main()
